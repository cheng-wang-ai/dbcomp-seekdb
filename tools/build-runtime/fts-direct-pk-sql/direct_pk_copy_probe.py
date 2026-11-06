#!/usr/bin/env python3
"""Supported LIKE/FORK semantic probe for BIGINT FTS table families."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterable


HERE = Path(__file__).resolve().parent
LIKE_PATH = HERE / "direct_pk_like_probe.py"
FORK_DDL_TYPE = 10009
FORK_FAIL = 99
FORK_SUCCESS = 100
KNOWN_FORK_STATUSES = {0, 19, 48, 49, FORK_FAIL, FORK_SUCCESS}


def _load_like() -> Any:
    name = "direct_pk_like_probe"
    existing = sys.modules.get(name)
    existing_path = getattr(existing, "__file__", None)
    if existing_path is not None and Path(existing_path).resolve() == LIKE_PATH:
        return existing
    spec = importlib.util.spec_from_file_location(name, LIKE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import sibling probe: {LIKE_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


like = _load_like()
base = like.base
build = like.build
Client = base.Client
Row = base.Row
Scenario = base.Scenario


class TableNotReady(RuntimeError):
    pass


def catalog_preflight(catalog_client: Client) -> dict[str, Any]:
    sql = (
        "SELECT CAST(ddl_type AS CHAR),CAST(status AS CHAR),CAST(task_id AS CHAR),"
        "CAST(object_id AS CHAR),CAST(target_object_id AS CHAR) "
        "FROM oceanbase.__all_ddl_task_status WHERE 1=0"
    )
    try:
        rows = catalog_client.run(sql)
    except Exception as exc:
        raise base.CoverageBoundary(
            f"fork task catalog preflight unavailable; sql={sql}; "
            f"cause={type(exc).__name__}: {str(exc)[:240]}"
        ) from exc
    if rows != []:
        raise base.ProbeFailure(
            f"fork task catalog preflight unexpectedly returned rows; sql={sql}; rows={rows[:10]!r}"
        )
    return {"sql": sql, "readable": True, "expected_empty": True}


def table_id_sql(db: str, table: str) -> str:
    return (
        "SELECT CAST(table_id AS CHAR) FROM oceanbase.__all_table "
        f"WHERE table_name={base.sql_text(table)} AND database_id=("
        "SELECT database_id FROM oceanbase.__all_database "
        f"WHERE database_name={base.sql_text(db)})"
    )


def resolve_table_id(catalog_client: Client, db: str, table: str) -> int:
    sql = table_id_sql(db, table)
    try:
        rows = catalog_client.run(sql)
    except Exception as exc:
        raise base.CoverageBoundary(
            f"catalog table-id lookup unavailable; sql={sql}; "
            f"cause={type(exc).__name__}: {str(exc)[:240]}"
        ) from exc
    if rows == []:
        raise TableNotReady(f"table not visible in catalog: {db}.{table}")
    if len(rows) != 1 or len(rows[0]) != 1:
        raise base.ProbeFailure(
            f"catalog table-id lookup is not unique; sql={sql}; rows={rows[:10]!r}"
        )
    table_id = base.parse_decimal_id(rows[0][0])
    if table_id <= 0:
        raise base.ProbeFailure(f"catalog returned nonpositive table ID; sql={sql}")
    return table_id


def wait_table_id(catalog_client: Client, db: str, table: str, timeout: float,
                  poll_interval: float = 0.1,
                  clock: Callable[[], float] = time.monotonic,
                  sleeper: Callable[[float], None] = time.sleep) -> int:
    deadline = clock() + timeout
    while True:
        try:
            return resolve_table_id(catalog_client, db, table)
        except TableNotReady as exc:
            if clock() >= deadline:
                raise base.ProbeFailure(
                    f"timed out resolving owned target table ID: {db}.{table}"
                ) from exc
            sleeper(poll_interval)


def task_status_sql(source_id: int, target_id: int) -> str:
    if source_id <= 0 or target_id <= 0:
        raise ValueError("task filters require positive table IDs")
    return (
        "SELECT CAST(status AS CHAR),CAST(task_id AS CHAR) "
        "FROM oceanbase.__all_ddl_task_status "
        f"WHERE ddl_type={FORK_DDL_TYPE} AND object_id={source_id} "
        f"AND target_object_id={target_id} ORDER BY task_id"
    )


def read_task_rows(catalog_client: Client, source_id: int,
                   target_id: int) -> tuple[str, list[dict[str, int]]]:
    sql = task_status_sql(source_id, target_id)
    try:
        rows = catalog_client.run(sql)
    except Exception as exc:
        raise base.CoverageBoundary(
            f"fork task catalog unavailable; sql={sql}; "
            f"cause={type(exc).__name__}: {str(exc)[:240]}"
        ) from exc
    parsed = []
    for row in rows:
        if len(row) != 2:
            raise base.ProbeFailure(f"malformed fork task row; sql={sql}; row={row!r}")
        status = base.parse_decimal_id(row[0])
        task_id = base.parse_decimal_id(row[1])
        if status not in KNOWN_FORK_STATUSES or task_id <= 0:
            raise base.ProbeFailure(f"invalid fork task row; sql={sql}; row={row!r}")
        parsed.append({"status": status, "task_id": task_id})
    if len({task["task_id"] for task in parsed}) != len(parsed):
        raise base.ProbeFailure(f"duplicate fork task IDs; sql={sql}; rows={rows!r}")
    return sql, parsed


def wait_fork_completion(catalog_client: Client, source_id: int, target_id: int,
                         timeout: float, ready: Callable[[], dict[str, Any]],
                         poll_interval: float = 0.1,
                         clock: Callable[[], float] = time.monotonic,
                         sleeper: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    deadline = clock() + timeout
    observations: list[dict[str, Any]] = []
    poll_count = 0
    last_ready_error = None
    while True:
        sql, tasks = read_task_rows(catalog_client, source_id, target_id)
        poll_count += 1
        observations.append({"tasks": tasks})
        if len(observations) > 100:
            observations.pop(0)
        if any(task["status"] == FORK_FAIL for task in tasks):
            raise base.ProbeFailure(
                f"owned fork task reached FAIL99; sql={sql}; tasks={tasks!r}"
            )
        terminal = bool(tasks) and all(task["status"] == FORK_SUCCESS for task in tasks)
        if terminal or not tasks:
            try:
                positive = ready()
            except Exception as exc:
                last_ready_error = f"{type(exc).__name__}: {str(exc)[:300]}"
            else:
                if clock() > deadline:
                    raise base.ProbeFailure(
                        f"positive fork evidence completed after deadline; sql={sql}"
                    )
                return {"source_id": source_id, "target_id": target_id,
                        "task_query": sql, "task_terminal_observed": terminal,
                        "task_rows_last": tasks, "poll_count": poll_count,
                        "observations_last_100": observations,
                        "positive_target": positive}
        if clock() >= deadline:
            raise base.ProbeFailure(
                f"timed out waiting for exact fork task pair; sql={sql}; "
                f"tasks={tasks!r}; terminal_success_observed={terminal}; "
                f"poll_count={poll_count}; last_positive_error={last_ready_error}"
            )
        sleeper(poll_interval)


def fork_sql(db: str, source: str, target: str) -> str:
    return (f"USE {base.ident(db)}; FORK TABLE {base.ident(source)} "
            f"TO {base.ident(target)}")


def setup_fork_pair(client: Client, catalog_client: Client, db: str,
                    scenario: Scenario, label: str, task_timeout: float,
                    mode: str = "legacy") -> tuple[
                        Scenario, Scenario, dict[int, Row], dict[int, Row],
                        set[str], list[dict[str, Any]]]:
    prefix = "unsigned" if scenario.unsigned else "signed"
    source = like.named_scenario(scenario, f"{prefix}_fork_{label}_source")
    target = like.named_scenario(scenario, f"{prefix}_fork_{label}_target")
    source_state = like.source_state(source)
    target_state = dict(source_state)
    tokens = like.tokens_for(source_state)
    stages: list[dict[str, Any]] = [
        {"stage": "fork_catalog_preflight", "evidence": catalog_preflight(catalog_client)}
    ]

    client.run(like.create_table_sql(db, source))
    client.run(build.insert_state_sql(db, source, source_state))
    client.run(like.create_fts_sql(db, source.table))
    stages.append({"stage": "fork_source_prefilled_and_indexed",
                   "index": like.require_fulltext(client, db, source.table, label),
                   "source": base.validate_state(client, db, source, source_state, tokens)})
    try:
        source_id = resolve_table_id(catalog_client, db, source.table)
    except TableNotReady as exc:
        raise base.ProbeFailure(
            f"owned fork source lacks catalog identity: pair={label} "
            f"unsigned={scenario.unsigned} table={source.table}"
        ) from exc

    sql = fork_sql(db, source.table, target.table)
    try:
        client.run(sql)
    except Exception as exc:
        raise base.ProbeFailure(
            f"FORK pair={label} unsigned={scenario.unsigned} failed; "
            f"sql={sql}; cause={type(exc).__name__}: {str(exc)[:240]}"
        ) from exc
    deadline = time.monotonic() + task_timeout
    target_id = wait_table_id(catalog_client, db, target.table, task_timeout)
    if source_id == target_id:
        raise base.ProbeFailure(
            f"owned fork source and target IDs are identical: {source_id}"
        )

    def ready() -> dict[str, Any]:
        confirmed = resolve_table_id(catalog_client, db, target.table)
        if confirmed != target_id:
            raise base.ProbeFailure(
                f"owned fork target table ID changed: expected={target_id} actual={confirmed}"
            )
        return {"catalog_target_id": confirmed,
                "index": like.require_fulltext(client, db, target.table, label),
                "rows_and_match": base.validate_state(
                    client, db, target, target_state, tokens)}

    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise base.ProbeFailure(
            f"shared fork deadline exhausted before task wait: pair={label}"
        )
    completion = wait_fork_completion(catalog_client, source_id, target_id,
                                      remaining, ready)
    stages.append({"stage": "fork_copied_nonempty_source", "sql": sql,
                   "completion": completion})
    if mode == "direct":
        stages.append(like.verify_copied_pair_route(client, db, source, target,
                                                    source_state, target_state, catalog_client))
    return source, target, source_state, target_state, tokens, stages


def run_fork_isolation_pair(client: Client, catalog_client: Client, db: str,
                            scenario: Scenario, task_timeout: float,
                            mode: str = "legacy") -> dict[str, Any]:
    source, target, source_state, target_state, tokens, stages = setup_fork_pair(
        client, catalog_client, db, scenario, "isolation", task_timeout, mode)
    source_ref = f"{base.ident(db)}.{base.ident(source.table)}"
    target_ref = f"{base.ident(db)}.{base.ident(target.table)}"

    old = source_state.pop(scenario.pk_old)
    changed = Row(scenario.pk_new, old.slot, "forksourceupdate")
    source_state[changed.key] = changed
    tokens.add(changed.body)
    client.run(f"UPDATE {source_ref} SET id={changed.key},"
               f"body={base.sql_text(changed.body)} WHERE id={old.key}")
    stages.append({"stage": "fork_source_only_pk_body_update",
                   "source": base.validate_state(client, db, source, source_state, tokens),
                   "target": base.validate_state(client, db, target, target_state, tokens)})

    old = target_state.pop(scenario.reinsert_key)
    changed_target = Row(scenario.conflict_key, old.slot, "forktargetupdate")
    target_state[changed_target.key] = changed_target
    tokens.add(changed_target.body)
    client.run(f"UPDATE {target_ref} SET id={changed_target.key},"
               f"body={base.sql_text(changed_target.body)} WHERE id={old.key}")
    stages.append({"stage": "fork_target_only_pk_body_update",
                   "source": base.validate_state(client, db, source, source_state, tokens),
                   "target": base.validate_state(client, db, target, target_state, tokens)})

    client.run(f"DROP TABLE {source_ref}")
    stages.append({"stage": "fork_target_survives_source_table_drop",
                   "target_index": like.require_fulltext(client, db, target.table, "source_drop"),
                   "target": base.validate_state(client, db, target, target_state, tokens)})
    return {"pair": "fork_isolation_source_table_drop", "stages": stages}


def run_fork_drop_source_index_pair(client: Client, catalog_client: Client, db: str,
                                    scenario: Scenario, task_timeout: float,
                                    mode: str = "legacy") -> dict[str, Any]:
    source, target, source_state, target_state, tokens, stages = setup_fork_pair(
        client, catalog_client, db, scenario, "dropsourcefts", task_timeout, mode)
    client.run(like.drop_fts_sql(db, source.table))
    stages.append({"stage": "fork_target_survives_source_fts_drop",
                   "source_index": like.require_no_named_index(
                       client, db, source.table, "fork_source_fts_drop"),
                   "source_base": build.validate_base_only(client, db, source, source_state),
                   "target_index": like.require_fulltext(
                       client, db, target.table, "fork_source_fts_drop"),
                   "target": base.validate_state(client, db, target, target_state, tokens)})
    return {"pair": "fork_drop_source_fts", "stages": stages}


def run_fork_drop_target_index_pair(client: Client, catalog_client: Client, db: str,
                                    scenario: Scenario, task_timeout: float,
                                    mode: str = "legacy") -> dict[str, Any]:
    source, target, source_state, target_state, tokens, stages = setup_fork_pair(
        client, catalog_client, db, scenario, "droptargetfts", task_timeout, mode)
    client.run(like.drop_fts_sql(db, target.table))
    stages.append({"stage": "fork_source_survives_target_fts_drop",
                   "target_index": like.require_no_named_index(
                       client, db, target.table, "fork_target_fts_drop"),
                   "target_base": build.validate_base_only(client, db, target, target_state),
                   "source_index": like.require_fulltext(
                       client, db, source.table, "fork_target_fts_drop"),
                   "source": base.validate_state(client, db, source, source_state, tokens)})
    return {"pair": "fork_drop_target_fts", "stages": stages}


def run_fork_scenario(client: Client, catalog_client: Client, db: str,
                      scenario: Scenario, task_timeout: float,
                      mode: str = "legacy") -> dict[str, Any]:
    return {"unsigned": scenario.unsigned,
            "pairs": [run_fork_isolation_pair(client, catalog_client, db, scenario, task_timeout, mode),
                      run_fork_drop_source_index_pair(
                          client, catalog_client, db, scenario, task_timeout, mode),
                      run_fork_drop_target_index_pair(
                          client, catalog_client, db, scenario, task_timeout, mode)]}


def run_probe(client: Client, mode: str, copy_mode: str, token: str | None = None,
              catalog_client: Client | None = None,
              task_timeout: float = 60.0) -> dict[str, Any]:
    if mode not in {"legacy", "direct"}:
        raise ValueError("mode must be legacy or direct")
    if copy_mode not in {"like", "fork", "both"}:
        raise ValueError("copy_mode must be like, fork or both")
    if not 0 < task_timeout <= 600:
        raise ValueError("task_timeout must be in (0, 600]")
    catalog = catalog_client or client
    db = base.database_name(token or secrets.token_hex(8))
    report: dict[str, Any] = {
        "status": "FAIL", "mode": mode, "copy_mode": copy_mode,
        "database": db, "live_sql_executed": False, "semantic_only": True,
        "like": [], "fork": [], "direct_route": {"verified": False,
        "index_used": "unverified", "reason": "direct copied-family route is unverified"},
        "cleanup": None,
    }
    owned = False
    try:
        client.run(f"CREATE DATABASE {base.ident(db)}")
        owned = True
        report["live_sql_executed"] = True
        if copy_mode in {"like", "both"}:
            for scenario in (base.SIGNED, base.UNSIGNED):
                report["like"].append(like.run_scenario(client, db, scenario, mode))
        if copy_mode in {"fork", "both"}:
            for scenario in (base.SIGNED, base.UNSIGNED):
                report["fork"].append(run_fork_scenario(
                    client, catalog, db, scenario, task_timeout, mode))
        if mode == "direct":
            required = (["like"] if copy_mode == "like" else ["fork"]
                        if copy_mode == "fork" else ["like", "fork"])
            pair_names = {"like": ("isolation", "drop_source", "drop_target"),
                          "fork": ("fork_isolation_source_table_drop", "fork_drop_source_fts",
                                   "fork_drop_target_fts")}
            if not all(like.has_complete_copied_routes(report[kind], pair_names[kind])
                       for kind in required):
                raise base.CoverageBoundary(report["direct_route"]["reason"])
            report["direct_route"].update(verified=True, index_used=like.INDEX_NAME,
                proof_kind="bounded_conjunctive_evidence",
                runtime_internal_branch_observed=False, runtime_doc_id_bytes_observed=False,
                reason="all copied source/target families and executed query witnesses verified")
            report["semantic_only"] = False
        report["status"] = "SCOPED_PASS"
    except base.CoverageBoundary as exc:
        report.update(status="COVERAGE_BOUNDARY", error=str(exc))
    except Exception as exc:
        report.update(status="FAIL", error_type=type(exc).__name__, error=str(exc)[:1000])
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
    parser.add_argument("--task-timeout", default=60, type=float)
    parser.add_argument("--expected-mode", required=True, choices=("legacy", "direct"))
    parser.add_argument("--copy-mode", required=True, choices=("like", "fork", "both"))
    parser.add_argument("--output", required=True, type=Path)
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)
    client = Client(args.obclient, args.host, args.port, args.user, args.timeout)
    report = run_probe(client, args.expected_mode, args.copy_mode,
                       task_timeout=args.task_timeout)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_name(args.output.name + f".tmp.{os.getpid()}")
    temporary.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    temporary.replace(args.output)
    print(json.dumps({"status": report["status"], "output": str(args.output)}))
    return {"SCOPED_PASS": 0, "COVERAGE_BOUNDARY": 3, "FAIL": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
