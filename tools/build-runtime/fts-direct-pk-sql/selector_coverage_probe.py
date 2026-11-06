#!/usr/bin/env python3
"""Bounded hidden-PK and sequence fallback SQL controls, outside timed workloads."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import secrets
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable


HERE = Path(__file__).resolve().parent
MODULE = "functional_match_calibration_probe"
MODULE_PATH = HERE / (MODULE + ".py")
existing = sys.modules.get(MODULE)
if getattr(existing, "__file__", None) is not None and Path(existing.__file__).resolve() == MODULE_PATH:
    functional = existing
else:
    spec = importlib.util.spec_from_file_location(MODULE, MODULE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load sibling functional probe")
    functional = importlib.util.module_from_spec(spec)
    sys.modules[MODULE] = functional
    spec.loader.exec_module(functional)
base = functional.base
catalog = functional.catalog
INDEX = "selector_fts"
TOKEN = "alpha"
MAX_CALLS = 160


@dataclass(frozen=True)
class Scenario:
    table: str
    key_type: str
    primary_key: str
    placement: str
    expected_kind: str
    suffix: str = ""


SCENARIOS = (
    Scenario("selector_hidden", "BIGINT", "", "standalone", "hidden_increment"),
    Scenario("selector_composite", "BIGINT", "PRIMARY KEY(id,shard)", "standalone", "sequence"),
    Scenario("selector_text_pk", "VARCHAR(32)", "PRIMARY KEY(id)", "standalone", "sequence"),
    Scenario("selector_partitioned", "BIGINT", "PRIMARY KEY(id)", "standalone", "sequence",
             " PARTITION BY HASH(id) PARTITIONS 2"),
    Scenario("selector_alter", "BIGINT", "PRIMARY KEY(id)", "alter", "sequence"),
    Scenario("selector_inline", "BIGINT", "PRIMARY KEY(id)", "inline", "sequence"),
)


class RecordingRunner:
    def __init__(self, runner: Any, queries: list[dict[str, Any]]) -> None:
        self.runner = runner
        self.queries = queries
        self.failure: Exception | None = None

    def run(self, sql: str) -> list[list[str]]:
        query: dict[str, Any] = {"sql": sql}
        self.queries.append(query)
        self.failure = None
        try:
            rows = self.runner.run(sql)
            query["rows"] = rows
            return rows
        except Exception as exc:
            self.failure = exc
            query.update(error_type=type(exc).__name__, error=str(exc)[:2000])
            raise


def table_sql(db: str, scenario: Scenario) -> str:
    columns = [f"id {scenario.key_type} NOT NULL", "shard BIGINT NOT NULL", "body TEXT NOT NULL"]
    if scenario.primary_key:
        columns.append(scenario.primary_key)
    if scenario.placement == "inline":
        columns.append(f"FULLTEXT INDEX {base.ident(INDEX)}(body) WITH PARSER beng")
    return (f"CREATE TABLE {base.ident(db)}.{base.ident(scenario.table)}("
            + ",".join(columns) + ")" + scenario.suffix)


def index_sql(db: str, scenario: Scenario) -> str:
    table = f"{base.ident(db)}.{base.ident(scenario.table)}"
    if scenario.placement == "standalone":
        return f"CREATE FULLTEXT INDEX {base.ident(INDEX)} ON {table}(body) WITH PARSER beng"
    if scenario.placement == "alter":
        return f"ALTER TABLE {table} ADD FULLTEXT INDEX {base.ident(INDEX)}(body) WITH PARSER beng"
    raise ValueError("inline index is created with the table")


def insert_sql(db: str, scenario: Scenario, state: dict[int, str]) -> str:
    values = ",".join(f"({key},7,{base.sql_text(body)})" for key, body in sorted(state.items()))
    return f"INSERT INTO {base.ident(db)}.{base.ident(scenario.table)}(id,shard,body) VALUES {values}"


def verify_catalog(runner: RecordingRunner, db: str, scenario: Scenario,
                   evidence: dict[str, Any]) -> Any:
    evidence["status"] = "RUNNING"
    try:
        try:
            snapshot = catalog.read_multi_fts_catalog(runner, db, scenario.table)
        except base.CoverageBoundary:
            # Catalog transport/deadline errors must not become unavailable coverage.
            if runner.failure is not None:
                raise runner.failure
            raise
        evidence["snapshot"] = asdict(snapshot)
        resolution = catalog.resolve_multi_fts_families(
            snapshot.base_row, snapshot.base_columns, snapshot.all_aux, snapshot.show_index_rows,
            (catalog.ExpectedFamily(INDEX, scenario.expected_kind, ("body",)),))
        evidence.update(status="PASS", resolution=asdict(resolution))
        return resolution
    except Exception as exc:
        evidence.update(status="COVERAGE_BOUNDARY" if isinstance(exc, base.CoverageBoundary) else "FAIL",
                        error_type=type(exc).__name__, error=str(exc)[:2000])
        raise


def verify_semantics(runner: RecordingRunner, db: str, scenario: Scenario,
                     state: dict[int, str], evidence: dict[str, Any]) -> None:
    table = f"{base.ident(db)}.{base.ident(scenario.table)}"
    expected_rows = [[str(key), "7", body] for key, body in sorted(state.items())]
    evidence.update(status="RUNNING", expected_rows=expected_rows)
    actual = runner.run(f"SELECT CAST(id AS CHAR),CAST(shard AS CHAR),body FROM {table} ORDER BY id")
    evidence["base_rows"] = actual
    if actual != expected_rows:
        raise base.ProbeFailure("visible base rows differ from the independent fixture")
    expected_ids = [key for key, body in sorted(state.items()) if TOKEN in body.split()]
    score = f"MATCH(body) AGAINST('{TOKEN}')"
    sql = (f"SELECT /*+ INDEX({scenario.table} {INDEX}) */ CAST(id AS CHAR),CAST({score} AS CHAR) "
           f"FROM {table} WHERE {score} ORDER BY id")
    evidence.update(sql=sql, expected_match_ids=expected_ids)
    before = runner.run("EXPLAIN " + sql)
    evidence["explain_before"] = before
    selected_before = functional.parse_selected_plan(
        before, scenario.table, INDEX, "body", ("body",), False, query_token=TOKEN)
    evidence["selected_before"] = selected_before
    rows = runner.run(sql)
    evidence["match_rows"] = rows
    functional.parse_score_rows(rows, expected_ids, 1)
    after = runner.run("EXPLAIN " + sql)
    evidence["explain_after"] = after
    selected_after = functional.parse_selected_plan(
        after, scenario.table, INDEX, "body", ("body",), False, query_token=TOKEN)
    evidence["selected_after"] = selected_after
    if selected_before["fingerprint"] != selected_after["fingerprint"]:
        raise base.ProbeFailure("selected FTS plan changed around the exact query")
    evidence["status"] = "PASS"


def run_case(runner: RecordingRunner, db: str, scenario: Scenario,
             progress: dict[str, Any]) -> None:
    state = {1: "alpha atlas", 2: "gamma grove", 3: "alpha amber"}
    runner.run(table_sql(db, scenario))
    runner.run(insert_sql(db, scenario, state))
    if scenario.placement != "inline":
        runner.run(index_sql(db, scenario))
    progress["catalog_before"] = {}
    before = verify_catalog(runner, db, scenario, progress["catalog_before"])
    progress["initial_semantics"] = {}
    verify_semantics(runner, db, scenario, state, progress["initial_semantics"])
    table = f"{base.ident(db)}.{base.ident(scenario.table)}"
    runner.run(f"UPDATE {table} SET body={base.sql_text('gamma granite')} WHERE id=1")
    state[1] = "gamma granite"
    runner.run(f"DELETE FROM {table} WHERE id=3")
    del state[3]
    runner.run(insert_sql(db, scenario, {4: "alpha azure"}))
    state[4] = "alpha azure"
    progress["mutated_semantics"] = {}
    verify_semantics(runner, db, scenario, state, progress["mutated_semantics"])
    progress["catalog_after"] = {}
    after = verify_catalog(runner, db, scenario, progress["catalog_after"])
    if (before.base_table_id, before.families, before.mapping_table_ids) != (
            after.base_table_id, after.families, after.mapping_table_ids):
        raise base.ProbeFailure("FTS family identity changed across DML")
    progress["status"] = "PASS"


def verify_nullable_rejection(runner: RecordingRunner, db: str,
                              evidence: dict[str, Any]) -> None:
    # Source: OB_ERR_PRIMARY_CANT_HAVE_NULL -> ER_PRIMARY_CANT_HAVE_NULL (1171).
    sql = f"CREATE TABLE {base.ident(db)}.nullable_pk(id BIGINT NULL,PRIMARY KEY(id))"
    evidence.update(sql=sql, status="RUNNING")
    try:
        runner.run(sql)
    except base.ProbeFailure as exc:
        evidence["error"] = str(exc)[:2000]
        if re.search(r"\bERROR\s+1171(?:\s|\()", str(exc), re.IGNORECASE) is None:
            raise
    else:
        raise base.ProbeFailure("explicitly nullable PRIMARY KEY was unexpectedly accepted")
    rows = runner.run(
        "SELECT CAST(COUNT(*) AS CHAR) FROM oceanbase.__all_table t "
        "JOIN oceanbase.__all_database d ON d.database_id=t.database_id "
        f"WHERE d.database_name={base.sql_text(db)} AND t.table_name='nullable_pk'")
    evidence["remaining_table_count"] = rows
    if rows != [["0"]]:
        raise base.ProbeFailure("rejected nullable primary key left a catalog table")
    evidence["status"] = "PASS"


def run_probe(client: Any, *, token: str | None = None, overall_timeout: float = 540,
              clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    db = base.database_name(token or secrets.token_hex(8))
    report: dict[str, Any] = {
        "status": "FAIL", "database": db, "live_sql_executed": False,
        "queries": [], "tables": [], "nullable_pk_rejection": {}, "cleanup": None,
        "coverage": "persisted hidden/fallback family plus selected-scan logical membership",
        "not_proven": ["signed/unsigned activation", "internal encoded key bytes",
                       "durable task/restart/fault cuts", "compaction/GC", "performance"],
        "max_sql_calls": MAX_CALLS, "overall_timeout_seconds": overall_timeout,
    }
    deadline = functional.DeadlineRunner(client, overall_timeout, clock, max_calls=MAX_CALLS)
    runner = RecordingRunner(deadline, report["queries"])
    owned = False
    try:
        runner.run(f"CREATE DATABASE {base.ident(db)}")
        owned = True
        report["live_sql_executed"] = True
        verify_nullable_rejection(runner, db, report["nullable_pk_rejection"])
        for scenario in SCENARIOS:
            progress: dict[str, Any] = {**asdict(scenario), "status": "RUNNING"}
            report["tables"].append(progress)
            run_case(runner, db, scenario, progress)
        report["status"] = "SCOPED_PASS"
    except base.CoverageBoundary as exc:
        report.update(status="COVERAGE_BOUNDARY", error_type=type(exc).__name__, error=str(exc)[:2000])
    except Exception as exc:
        report.update(status="FAIL", error_type=type(exc).__name__, error=str(exc)[:2000])
    finally:
        report["main_sql_calls"] = deadline.calls
        if owned:
            report["cleanup"] = {"attempted": True, "passed": False, "queries": [],
                                 "exact_owned_database": db, "separate_timeout_seconds": 30}
            cleanup = RecordingRunner(functional.DeadlineRunner(client, 30, clock, max_calls=1),
                                      report["cleanup"]["queries"])
            try:
                cleanup.run(f"DROP DATABASE {base.ident(db)}")
                report["cleanup"]["passed"] = True
            except Exception as exc:
                report["cleanup"].update(error_type=type(exc).__name__, error=str(exc)[:1000])
                report.update(prior_status=report["status"], status="FAIL")
        else:
            report["cleanup"] = {"attempted": False, "passed": None if deadline.dispatched_calls else True,
                                 "reason": "database ownership was not acknowledged"}
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--obclient", required=True, type=Path)
    parser.add_argument("--host", default="127.0.0.1", choices=("127.0.0.1", "localhost", "::1"))
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--user", default="root")
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--overall-timeout", type=float, default=540)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    report = run_probe(base.Client(args.obclient, args.host, args.port, args.user, args.timeout),
                       overall_timeout=args.overall_timeout)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_name(args.output.name + f".tmp.{os.getpid()}")
    temporary.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    temporary.replace(args.output)
    print(json.dumps({"status": report["status"], "output": str(args.output)}))
    return {"SCOPED_PASS": 0, "FAIL": 2, "COVERAGE_BOUNDARY": 3}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
