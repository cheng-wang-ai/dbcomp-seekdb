#!/usr/bin/env python3
"""Fail-closed CREATE TABLE LIKE probe for BIGINT FTS index families."""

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
BUILD_PATH = HERE / "direct_pk_build_probe.py"
INDEX_NAME = "ft_body"
LIKE_MARKERS = ("likealpha", "likebravo", "likecharlie", "likedelta")


def _load(name: str, path: Path) -> Any:
    existing = sys.modules.get(name)
    existing_path = getattr(existing, "__file__", None)
    if existing_path is not None and Path(existing_path).resolve() == path:
        return existing
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import sibling probe: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


base = _load("direct_pk_correctness_probe", BASE_PATH)
build = _load("direct_pk_build_probe", BUILD_PATH)
Client = base.Client
Row = base.Row
Scenario = base.Scenario


def named_scenario(scenario: Scenario, table: str) -> Scenario:
    return Scenario(table, scenario.unsigned, scenario.initial, scenario.text_key,
                    scenario.pk_old, scenario.pk_new, scenario.reinsert_key,
                    scenario.same_replace_key, scenario.conflict_key,
                    scenario.odku_key, scenario.rollback_key)


def source_state(scenario: Scenario) -> dict[int, Row]:
    state = base.initial_state(scenario)
    for offset in range(8):
        row = Row(1000 + offset, 20000 + offset, LIKE_MARKERS[offset // 2])
        if row.key in state or any(old.slot == row.slot for old in state.values()):
            raise AssertionError("LIKE filler collides with boundary state")
        state[row.key] = row
    return state


def tokens_for(state: dict[int, Row]) -> set[str]:
    tokens = {token for row in state.values() for token in row.body.split()}
    if not all(token.isascii() and token.isalpha() for token in tokens):
        raise AssertionError("LIKE markers must be pure ASCII words")
    return tokens


def create_table_sql(db: str, scenario: Scenario) -> str:
    key_type = "BIGINT UNSIGNED" if scenario.unsigned else "BIGINT"
    return (f"CREATE TABLE {base.ident(db)}.{base.ident(scenario.table)}("
            f"id {key_type} NOT NULL,slot BIGINT NOT NULL,body TEXT NOT NULL,"
            "PRIMARY KEY(id),UNIQUE KEY uq_slot(slot))")


def create_fts_sql(db: str, table: str) -> str:
    return (f"CREATE FULLTEXT INDEX {base.ident(INDEX_NAME)} ON "
            f"{base.ident(db)}.{base.ident(table)}(body) WITH PARSER beng")


def drop_fts_sql(db: str, table: str) -> str:
    return (f"DROP INDEX {base.ident(INDEX_NAME)} ON "
            f"{base.ident(db)}.{base.ident(table)}")


def show_index_sql(db: str, table: str) -> str:
    return f"SHOW INDEX FROM {base.ident(db)}.{base.ident(table)}"


def validated_index_rows(client: Client, db: str, table: str,
                         stage: str) -> tuple[str, list[list[str]]]:
    sql = show_index_sql(db, table)
    try:
        rows = client.run(sql)
    except Exception as exc:
        raise base.ProbeFailure(
            f"{stage}: SHOW INDEX failed; sql={sql}; cause={type(exc).__name__}: {str(exc)[:240]}"
        ) from exc
    if not rows or any(len(row) < 12 or row[0] != table for row in rows):
        raise base.ProbeFailure(
            f"{stage}: malformed SHOW INDEX result; sql={sql}; rows={rows[:10]!r}"
        )
    primary = [row for row in rows if row[2] == "PRIMARY"]
    unique_slot = [row for row in rows if row[2] == "uq_slot"]
    def valid_anchor(group: list[list[str]], column: str) -> bool:
        return (len(group) == 1 and group[0][3] == "1" and group[0][4] == column
                and group[0][10].upper() == "BTREE"
                and group[0][11].lower() == "available")
    if not valid_anchor(primary, "id") or not valid_anchor(unique_slot, "slot"):
        raise base.ProbeFailure(
            f"{stage}: SHOW INDEX base anchors missing; sql={sql}; rows={rows[:10]!r}"
        )
    return sql, rows


def require_fulltext(client: Client, db: str, table: str, stage: str) -> dict[str, Any]:
    sql, rows = validated_index_rows(client, db, table, stage)
    named = [row for row in rows if row[2] == INDEX_NAME]
    valid = (len(named) == 1 and named[0][3] == "1" and named[0][4] == "body"
             and named[0][10].upper() == "FULLTEXT"
             and named[0][11].lower() == "available")
    if not valid:
        raise base.ProbeFailure(
            f"{stage}: required inherited FULLTEXT missing; sql={sql}; rows={rows[:10]!r}"
        )
    row = named[0]
    return {"sql": sql, "table": row[0], "key_name": row[2], "column": row[4],
            "index_type": row[10], "comment": row[11], "row_width": len(row)}


def require_no_named_index(client: Client, db: str, table: str,
                           stage: str) -> dict[str, Any]:
    sql, rows = validated_index_rows(client, db, table, stage)
    if any(len(row) >= 3 and row[2] == INDEX_NAME for row in rows):
        raise base.ProbeFailure(f"{stage}: dropped index still present; sql={sql}")
    return {"sql": sql, "named_index_absent": True}


def verify_copied_pair_route(client: Client, db: str, source: Scenario, target: Scenario,
                             source_rows: dict[int, Row], target_rows: dict[int, Row],
                             catalog_client: Client | None = None) -> dict[str, Any]:
    structure = base.verify_aux_structure(catalog_client or client, db, "direct", (source, target))
    if not structure["verified"]:
        raise base.CoverageBoundary(structure["reason"])
    witnesses = [base.make_route_witness(db, scenario, rows, LIKE_MARKERS[0], INDEX_NAME)
                 for scenario, rows in ((source, source_rows), (target, target_rows))]
    route = base.verify_query_routes(client, "direct", structure, witnesses,
                                     (source.table, target.table))
    if not route["query_routing_verified"]:
        raise base.CoverageBoundary(route["reason"])
    return {"stage": "copied_native_route", "aux_structure": structure, "query_route": route}


def has_complete_copied_routes(scenarios: list[dict[str, Any]],
                               expected_pairs: tuple[str, ...] = (
                                   "isolation", "drop_source", "drop_target")) -> bool:
    if len(scenarios) != 2 or [s.get("unsigned") for s in scenarios] != [False, True]:
        return False
    for scenario in scenarios:
        pairs = scenario.get("pairs", [])
        if len(pairs) != 3 or {p.get("pair") for p in pairs} != set(expected_pairs):
            return False
        for pair in pairs:
            routes = [stage for stage in pair.get("stages", [])
                      if stage.get("stage") == "copied_native_route"]
            if (len(routes) != 1 or not routes[0].get("aux_structure", {}).get("verified")
                    or not routes[0].get("query_route", {}).get("query_routing_verified")):
                return False
    return True


def setup_pair(client: Client, db: str, scenario: Scenario,
               label: str, mode: str = "legacy") -> tuple[Scenario, Scenario, dict[int, Row], dict[int, Row], set[str], list[dict[str, Any]]]:
    prefix = "unsigned" if scenario.unsigned else "signed"
    source = named_scenario(scenario, f"{prefix}_{label}_source")
    target = named_scenario(scenario, f"{prefix}_{label}_target")
    expected_source = source_state(source)
    expected_target: dict[int, Row] = {}
    tokens = tokens_for(expected_source)
    stages: list[dict[str, Any]] = []

    client.run(create_table_sql(db, source))
    client.run(build.insert_state_sql(db, source, expected_source))
    stages.append({"stage": "source_prefilled_before_like",
                   "evidence": build.validate_base_only(client, db, source, expected_source)})
    client.run(create_fts_sql(db, source.table))
    stages.append({"stage": "source_fts_ready",
                   "index": require_fulltext(client, db, source.table, label),
                   "evidence": base.validate_state(client, db, source, expected_source, tokens)})

    like_sql = (f"CREATE TABLE {base.ident(db)}.{base.ident(target.table)} LIKE "
                f"{base.ident(db)}.{base.ident(source.table)}")
    try:
        client.run(like_sql)
    except Exception as exc:
        raise base.ProbeFailure(
            f"LIKE pair={label} unsigned={scenario.unsigned} failed; "
            f"sql={like_sql}; cause={type(exc).__name__}: {str(exc)[:240]}"
        ) from exc
    stages.append({"stage": "like_target_empty_with_inherited_fts", "sql": like_sql,
                   "base": build.validate_base_only(client, db, target, expected_target),
                   "index": require_fulltext(client, db, target.table, label)})

    copy_sql = (f"INSERT INTO {base.ident(db)}.{base.ident(target.table)}(id,slot,body) "
                f"SELECT id,slot,body FROM {base.ident(db)}.{base.ident(source.table)}")
    client.run(copy_sql)
    expected_target = dict(expected_source)
    stages.append({"stage": "explicit_target_row_copy", "sql": copy_sql,
                   "evidence": base.validate_state(client, db, target, expected_target, tokens)})
    if mode == "direct":
        stages.append(verify_copied_pair_route(client, db, source, target,
                                               expected_source, expected_target))
    return source, target, expected_source, expected_target, tokens, stages


def run_isolation_pair(client: Client, db: str, scenario: Scenario,
                        mode: str = "legacy") -> dict[str, Any]:
    source, target, source_state_value, target_state, tokens, stages = setup_pair(
        client, db, scenario, "isolation", mode)
    source_ref = f"{base.ident(db)}.{base.ident(source.table)}"
    target_ref = f"{base.ident(db)}.{base.ident(target.table)}"

    old = source_state_value.pop(scenario.pk_old)
    source_updated = Row(scenario.pk_new, old.slot, "likesourceupdate")
    source_state_value[source_updated.key] = source_updated
    tokens.add(source_updated.body)
    client.run(f"UPDATE {source_ref} SET id={source_updated.key},"
               f"body={base.sql_text(source_updated.body)} WHERE id={old.key}")
    stages.append({"stage": "source_only_pk_text_update",
                   "source": base.validate_state(client, db, source, source_state_value, tokens),
                   "target": base.validate_state(client, db, target, target_state, tokens)})

    inserted = Row(scenario.rollback_key, 30000, "liketargetinsert")
    target_state[inserted.key] = inserted
    tokens.add(inserted.body)
    client.run(f"INSERT INTO {target_ref}(id,slot,body) VALUES("
               f"{inserted.key},{inserted.slot},{base.sql_text(inserted.body)})")
    stages.append({"stage": "target_only_insert",
                   "source": base.validate_state(client, db, source, source_state_value, tokens),
                   "target": base.validate_state(client, db, target, target_state, tokens)})

    old = target_state.pop(scenario.reinsert_key)
    target_updated = Row(scenario.conflict_key, old.slot, "liketargetupdate")
    target_state[target_updated.key] = target_updated
    tokens.add(target_updated.body)
    client.run(f"UPDATE {target_ref} SET id={target_updated.key},"
               f"body={base.sql_text(target_updated.body)} WHERE id={old.key}")
    stages.append({"stage": "target_only_pk_text_update",
                   "source": base.validate_state(client, db, source, source_state_value, tokens),
                   "target": base.validate_state(client, db, target, target_state, tokens)})
    return {"pair": "isolation", "stages": stages}


def run_drop_source_pair(client: Client, db: str, scenario: Scenario,
                          mode: str = "legacy") -> dict[str, Any]:
    source, target, source_state_value, target_state, tokens, stages = setup_pair(
        client, db, scenario, "dropsource", mode)
    client.run(drop_fts_sql(db, source.table))
    stages.append({"stage": "drop_source_fts_target_survives",
                   "source_index": require_no_named_index(client, db, source.table, "drop_source"),
                   "source_base": build.validate_base_only(client, db, source, source_state_value),
                   "target_index": require_fulltext(client, db, target.table, "drop_source"),
                   "target": base.validate_state(client, db, target, target_state, tokens)})
    return {"pair": "drop_source", "stages": stages}


def run_drop_target_pair(client: Client, db: str, scenario: Scenario,
                          mode: str = "legacy") -> dict[str, Any]:
    source, target, source_state_value, target_state, tokens, stages = setup_pair(
        client, db, scenario, "droptarget", mode)
    client.run(drop_fts_sql(db, target.table))
    stages.append({"stage": "drop_target_fts_source_survives",
                   "target_index": require_no_named_index(client, db, target.table, "drop_target"),
                   "target_base": build.validate_base_only(client, db, target, target_state),
                   "source_index": require_fulltext(client, db, source.table, "drop_target"),
                   "source": base.validate_state(client, db, source, source_state_value, tokens)})
    return {"pair": "drop_target", "stages": stages}


def run_scenario(client: Client, db: str, scenario: Scenario,
                  mode: str = "legacy") -> dict[str, Any]:
    return {"unsigned": scenario.unsigned,
            "pairs": [run_isolation_pair(client, db, scenario, mode),
                      run_drop_source_pair(client, db, scenario, mode),
                      run_drop_target_pair(client, db, scenario, mode)]}


def run_probe(client: Client, mode: str, token: str | None = None) -> dict[str, Any]:
    if mode not in {"legacy", "direct"}:
        raise ValueError("mode must be legacy or direct")
    db = base.database_name(token or secrets.token_hex(8))
    report: dict[str, Any] = {
        "status": "FAIL", "mode": mode, "database": db,
        "live_sql_executed": False, "semantic_only": True,
        "scenarios": [], "direct_route": {"verified": False,
        "index_used": "unverified", "reason": "direct LIKE query route is unverified"},
        "cleanup": None,
    }
    owned = False
    try:
        client.run(f"CREATE DATABASE {base.ident(db)}")
        owned = True
        report["live_sql_executed"] = True
        for scenario in (base.SIGNED, base.UNSIGNED):
            report["scenarios"].append(run_scenario(client, db, scenario, mode))
        if mode == "direct":
            if not has_complete_copied_routes(report["scenarios"]):
                raise base.CoverageBoundary(report["direct_route"]["reason"])
            report["direct_route"].update(verified=True, index_used=INDEX_NAME,
                proof_kind="bounded_conjunctive_evidence",
                runtime_internal_branch_observed=False, runtime_doc_id_bytes_observed=False,
                reason="all copied source/target families and executed query witnesses verified")
            report["semantic_only"] = False
        report["status"] = "SCOPED_PASS"
    except base.CoverageBoundary as exc:
        report.update(status="COVERAGE_BOUNDARY", error=str(exc))
    except Exception as exc:
        report.update(status="FAIL", error_type=type(exc).__name__, error=str(exc)[:800])
    finally:
        if owned:
            try:
                client.run(f"DROP DATABASE {base.ident(db)}")
                report["cleanup"] = {"attempted": True, "passed": True,
                                     "exact_owned_database": db}
            except Exception as exc:
                report["cleanup"] = {"attempted": True, "passed": False,
                                     "exact_owned_database": db,
                                     "error_type": type(exc).__name__, "error": str(exc)[:300]}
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
    report = run_probe(Client(args.obclient, args.host, args.port, args.user, args.timeout),
                       args.expected_mode)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_name(args.output.name + f".tmp.{os.getpid()}")
    temporary.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    temporary.replace(args.output)
    print(json.dumps({"status": report["status"], "output": str(args.output)}))
    return {"SCOPED_PASS": 0, "COVERAGE_BOUNDARY": 3, "FAIL": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
