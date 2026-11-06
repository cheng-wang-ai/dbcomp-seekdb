#!/usr/bin/env python3
"""Prefilled FTS index build, drop, mutation, and rebuild semantic probe.

This diagnostic is outside the frozen benchmark and records no performance
measurements. Legacy mode can prove only live SQL semantics. Direct mode remains
a coverage boundary until persisted identity and the selected query route are verified.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import secrets
import sys
from pathlib import Path
from typing import Any, Iterable


HERE = Path(__file__).resolve().parent
BASE_PATH = HERE / "direct_pk_correctness_probe.py"
FILLER_MARKERS = ("buildalpha", "buildbravo", "buildcharlie", "builddelta")
FILLER_COUNT = 128
INDEX_NAME = "direct_build_fts"


def _load_base() -> Any:
    name = "direct_pk_correctness_probe"
    existing = sys.modules.get(name)
    existing_path = getattr(existing, "__file__", None)
    if existing_path is not None and Path(existing_path).resolve() == BASE_PATH:
        return existing
    spec = importlib.util.spec_from_file_location(name, BASE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import sibling probe: {BASE_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


base = _load_base()
Client = base.Client
Row = base.Row
Scenario = base.Scenario


def build_initial_state(scenario: Scenario) -> dict[int, Row]:
    state = base.initial_state(scenario)
    for offset in range(FILLER_COUNT):
        key = 1000 + offset
        marker = FILLER_MARKERS[offset // 32]
        row = Row(key, 10000 + offset, marker)
        if key in state or any(old.slot == row.slot for old in state.values()):
            raise AssertionError("filler collides with a boundary row")
        state[key] = row
    if len(state) != len(scenario.initial) + FILLER_COUNT:
        raise AssertionError("unexpected prefilled state size")
    return state


def historical_tokens(state: dict[int, Row]) -> set[str]:
    tokens = {token for row in state.values() for token in row.body.split()}
    if not all(token.isascii() and token.isalpha() for token in tokens):
        raise AssertionError("all FTS markers must be pure ASCII words")
    return tokens


def validate_base_only(client: Any, db: str, scenario: Scenario,
                       state: dict[int, Row]) -> dict[str, Any]:
    rows = client.run(
        f"SELECT CAST(id AS CHAR),CAST(slot AS CHAR),body FROM "
        f"{base.ident(db)}.{base.ident(scenario.table)} ORDER BY id"
    )
    expected = base.rows_sql(state)
    if rows != expected:
        raise base.ProbeFailure(f"{scenario.table}: base rows differ without FTS")
    if any(len(row) != 3 for row in rows):
        raise base.ProbeFailure(f"{scenario.table}: malformed base rows without FTS")
    parsed = [base.parse_decimal_id(row[0]) for row in rows]
    if parsed != sorted(parsed):
        raise base.ProbeFailure(f"{scenario.table}: base IDs are not numerically ordered")
    return {"row_count": len(rows), "fts_index_expected": False}


def insert_state_sql(db: str, scenario: Scenario, state: dict[int, Row]) -> str:
    values = ",".join(
        f"({row.key},{row.slot},{base.sql_text(row.body)})"
        for row in sorted(state.values(), key=lambda item: item.key)
    )
    return (f"INSERT INTO {base.ident(db)}.{base.ident(scenario.table)}(id,slot,body) "
            f"VALUES {values}")


def create_index_sql(db: str, scenario: Scenario) -> str:
    return (f"CREATE FULLTEXT INDEX {base.ident(INDEX_NAME)} ON "
            f"{base.ident(db)}.{base.ident(scenario.table)}(body) WITH PARSER beng")


def drop_index_sql(db: str, scenario: Scenario) -> str:
    return (f"DROP INDEX {base.ident(INDEX_NAME)} ON "
            f"{base.ident(db)}.{base.ident(scenario.table)}")


def run_table(client: Client, db: str, scenario: Scenario) -> dict[str, Any]:
    state = build_initial_state(scenario)
    tokens = historical_tokens(state)
    table = f"{base.ident(db)}.{base.ident(scenario.table)}"
    stages: list[dict[str, Any]] = []

    def base_stage(stage: str) -> None:
        stages.append({"stage": stage,
                       "evidence": validate_base_only(client, db, scenario, state)})

    client.run(insert_state_sql(db, scenario, state))
    base_stage("prefill_without_fts")

    client.run(create_index_sql(db, scenario))
    stages.append({"stage": "initial_prefilled_index_build",
                   "evidence": base.validate_state(client, db, scenario, state, tokens)})

    client.run(drop_index_sql(db, scenario))
    base_stage("drop_index_preserves_base_rows")

    old_key = scenario.pk_old
    new_key = scenario.pk_new
    old = state.pop(old_key)
    updated = Row(new_key, old.slot, "buildupdated")
    state[new_key] = updated
    tokens.add(updated.body)
    client.run(f"UPDATE {table} SET id={new_key},body={base.sql_text(updated.body)} "
               f"WHERE id={old_key}")
    base_stage("without_index_primary_key_and_text_update")

    reused_key = scenario.reinsert_key
    deleted = state.pop(reused_key)
    client.run(f"DELETE FROM {table} WHERE id={reused_key}")
    base_stage("without_index_delete")

    reused = Row(reused_key, deleted.slot, "buildreused")
    state[reused_key] = reused
    tokens.add(reused.body)
    client.run(f"INSERT INTO {table}(id,slot,body) VALUES("
               f"{reused.key},{reused.slot},{base.sql_text(reused.body)})")
    base_stage("without_index_reuse_deleted_key")

    client.run(create_index_sql(db, scenario))
    stages.append({"stage": "rebuild_after_without_index_mutations",
                   "evidence": base.validate_state(client, db, scenario, state, tokens)})
    return {"table": scenario.table, "unsigned": scenario.unsigned,
            "initial_row_count": len(scenario.initial) + FILLER_COUNT,
            "filler_groups": {marker: 32 for marker in FILLER_MARKERS},
            "historical_tokens": sorted(tokens), "stages": stages,
            "route_witness": base.make_route_witness(db, scenario, state, "buildupdated", INDEX_NAME)}


def run_probe(client: Client, mode: str, token: str | None = None) -> dict[str, Any]:
    if mode not in {"legacy", "direct"}:
        raise ValueError("mode must be legacy or direct")
    db = base.database_name(token or secrets.token_hex(8))
    report: dict[str, Any] = {
        "status": "FAIL", "mode": mode, "database": db,
        "live_sql_executed": False, "semantic_only": True,
        "performance_data": False, "tables": [], "aux_structure": None,
        "build_internal_branch_observed": False,
        "cleanup": None,
    }
    owned = False
    try:
        client.run(f"CREATE DATABASE {base.ident(db)}")
        owned = True
        report["live_sql_executed"] = True
        for scenario in (base.SIGNED, base.UNSIGNED):
            type_sql = "BIGINT UNSIGNED" if scenario.unsigned else "BIGINT"
            client.run(f"CREATE TABLE {base.ident(db)}.{base.ident(scenario.table)}("
                       f"id {type_sql} NOT NULL,slot BIGINT NOT NULL,body TEXT NOT NULL,"
                       "PRIMARY KEY(id),UNIQUE KEY uq_slot(slot))")
            report["tables"].append(run_table(client, db, scenario))
        report["aux_structure"] = base.verify_aux_structure(client, db, mode)
        report["aux_structure"].setdefault("index_used", "unverified")
        report["query_route"] = base.verify_query_routes(client, mode, report["aux_structure"],
            [table.get("route_witness", {}) for table in report["tables"]])
        if mode == "direct" and not report["query_route"]["query_routing_verified"]:
            raise base.CoverageBoundary(report["query_route"]["reason"])
        report["semantic_only"] = mode != "direct"
        report["status"] = "SCOPED_PASS"
    except base.CoverageBoundary as exc:
        report.update(status="COVERAGE_BOUNDARY", error=str(exc))
    except Exception as exc:
        report.update(status="FAIL", error_type=type(exc).__name__, error=str(exc)[:600])
    finally:
        if owned:
            try:
                client.run(f"DROP DATABASE {base.ident(db)}")
                report["cleanup"] = {"attempted": True, "passed": True,
                                     "exact_owned_database": db}
            except Exception as exc:
                report["cleanup"] = {"attempted": True, "passed": False,
                                     "exact_owned_database": db,
                                     "error_type": type(exc).__name__,
                                     "error": str(exc)[:300]}
                report["status"] = "FAIL"
        else:
            report["cleanup"] = {"attempted": False, "passed": True,
                                 "reason": "CREATE DATABASE did not succeed"}
    return report


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--obclient", required=True, type=Path)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--host", default="127.0.0.1",
                        choices=("127.0.0.1", "localhost", "::1"))
    parser.add_argument("--user", default="root")
    parser.add_argument("--timeout", default=120, type=int)
    parser.add_argument("--expected-mode", required=True, choices=("legacy", "direct"))
    parser.add_argument("--output", required=True, type=Path)
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)
    client = Client(args.obclient, args.host, args.port, args.user, args.timeout)
    report = run_probe(client, args.expected_mode)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_name(args.output.name + f".tmp.{os.getpid()}")
    temporary.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    temporary.replace(args.output)
    print(json.dumps({"status": report["status"], "output": str(args.output)}))
    return {"SCOPED_PASS": 0, "COVERAGE_BOUNDARY": 3, "FAIL": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
