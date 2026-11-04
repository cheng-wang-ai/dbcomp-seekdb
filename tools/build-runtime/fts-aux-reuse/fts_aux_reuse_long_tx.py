#!/usr/bin/env python3
"""Owned seekdb FTS regression for old-schema long transactions.

This is a diagnostic, not a frozen benchmark.  It proves that a real persistent
transaction predates CREATE FULLTEXT INDEX, that the DDL waits without publishing
both aux indexes or acquiring its snapshot, and that committed mutations appear
in the final base table, MATCH results, and exact domain/docword tuple multiset.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import secrets
import selectors
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Iterable


HERE = Path(__file__).resolve().parent
PROBE_PATH = HERE / "fts_aux_reuse_probe.py"
DB_PREFIX = "fts_aux_longtx_"
DB_RE = re.compile(r"^fts_aux_longtx_[0-9a-f]{16}$")
DDL_CREATE_FTS_INDEX = "7"
DDL_CREATE_INDEX_TYPES = ("5", "10")  # normal and partitioned local index
AVAILABLE = "2"


def _load_probe() -> Any:
    spec = importlib.util.spec_from_file_location("fts_aux_reuse_probe_long_tx_shared", PROBE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import probe helper: {PROBE_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


probe = _load_probe()
Client = probe.Client
ident = probe.ident
sql_hex = probe.sql_hex
utf8 = probe.utf8
process_result = probe.process_result
reap_owned_process = probe.reap_owned_process


class CoverageBoundary(RuntimeError):
    pass


def make_database_name(token: str) -> str:
    name = DB_PREFIX + token
    if not DB_RE.fullmatch(name):
        raise ValueError("unsafe long-tx database name")
    return name


class PersistentTransaction:
    """One interactive obclient whose server transaction survives between commands."""

    def __init__(self, client: Any) -> None:
        command = list(client.command)
        if "-n" not in command:
            command.append("-n")  # mysql/obclient unbuffered output
        self.proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, bufsize=0)
        self.buffer = b""

    def execute(self, sql: str, timeout: float) -> list[list[str]]:
        if self.proc.poll() is not None or self.proc.stdin is None:
            raise RuntimeError("persistent obclient is not running")
        marker = "LONG_TX_MARKER_" + secrets.token_hex(12).upper()
        payload = sql.rstrip().rstrip(";") + f"; SELECT '{marker}';\n"
        self.proc.stdin.write(payload.encode())
        self.proc.stdin.flush()
        text = self._read_until(marker.encode(), timeout)
        if re.search(r"(^|\n)ERROR\s+[0-9]+", text, re.IGNORECASE):
            raise RuntimeError("persistent obclient command returned SQL error")
        lines = [line for line in text.splitlines() if line and marker not in line]
        return [line.split("\t") for line in lines]

    def _read_until(self, marker: bytes, timeout: float) -> str:
        if self.proc.stdout is None:
            raise RuntimeError("persistent obclient stdout is unavailable")
        deadline = time.monotonic() + timeout
        selector = selectors.DefaultSelector()
        selector.register(self.proc.stdout, selectors.EVENT_READ)
        try:
            while marker not in self.buffer:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("persistent obclient marker timed out")
                if not selector.select(remaining):
                    raise TimeoutError("persistent obclient marker timed out")
                chunk = os.read(self.proc.stdout.fileno(), 65536)
                if not chunk:
                    raise RuntimeError("persistent obclient exited before marker")
                self.buffer += chunk
            end = self.buffer.index(marker) + len(marker)
            consumed, self.buffer = self.buffer[:end], self.buffer[end:]
            return consumed.decode("utf-8", errors="replace")
        finally:
            selector.close()

    def close(self, timeout: float = 5.0) -> dict[str, Any]:
        terminated = False
        killed = False
        try:
            if self.proc.poll() is None and self.proc.stdin is not None:
                try:
                    self.proc.stdin.write(b"QUIT;\n")
                    self.proc.stdin.flush()
                except (BrokenPipeError, OSError):
                    pass
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
                terminated = True
                try:
                    self.proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    killed = True
                    self.proc.wait(timeout=timeout)
            return {"reaped": True, "returncode": self.proc.returncode,
                    "terminated": terminated, "killed": killed}
        except Exception as exc:
            return {"reaped": False, "terminated": terminated, "killed": killed,
                    "error_type": type(exc).__name__, "error": str(exc)[:300]}
        finally:
            for stream in (self.proc.stdin, self.proc.stdout):
                if stream is not None and not stream.closed:
                    stream.close()


SEED = ((1, "old update row repeated repeated"),
        (2, "old delete row longtxdeleteq"),
        (3, "stable seed database database"))
MUTATION = {"insert_id": 101, "update_id": 1, "delete_id": 2,
            "insert_body": "committed insert longtxinsertq repeat repeat",
            "update_body": "committed update longtxupdateq database database",
            "tokens": {"insert": "longtxinsertq", "update": "longtxupdateq",
                       "delete": "longtxdeleteq"}}


def create_owned_database(client: Any, db: str, marker: str) -> None:
    client.run(f"CREATE DATABASE {ident(db)} DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci")
    client.run(f"CREATE TABLE {ident(db)}.__probe_owner(marker VARCHAR(64) PRIMARY KEY)")
    client.run(f"INSERT INTO {ident(db)}.__probe_owner VALUES ('{marker}')")


def cleanup_owned(client: Any, db: str, marker: str) -> dict[str, Any]:
    if not DB_RE.fullmatch(db):
        return {"dropped": False, "reason": "unsafe database name"}
    check = client.run(f"SELECT marker FROM {ident(db)}.__probe_owner", check=False)
    if check.get("ok") is not True or check.get("rows") != [[marker]]:
        return {"dropped": False, "reason": "ownership marker mismatch"}
    dropped = client.run(f"DROP DATABASE {ident(db)}", check=False)
    return {"dropped": dropped.get("ok") is True,
            **({} if dropped.get("ok") is True else {"error": dropped.get("error")})}


def setup_table(client: Any, db: str, table: str, partitioned: bool) -> None:
    suffix = " PARTITION BY HASH(id) PARTITIONS 4" if partitioned else ""
    client.run(f"CREATE TABLE {ident(db)}.{ident(table)}"
               f"(id BIGINT PRIMARY KEY,body LONGTEXT){suffix}")
    values = ",".join(f"({row_id},{utf8(body)})" for row_id, body in SEED)
    client.run(f"INSERT INTO {ident(db)}.{ident(table)} VALUES {values}")


def base_id(client: Any, db: str, table: str) -> str:
    result = client.run(
        "SELECT t.table_id FROM oceanbase.__all_database d JOIN oceanbase.__all_table t "
        "ON t.database_id=d.database_id "
        f"WHERE d.database_name='{db}' AND t.table_name='{table}'", check=False)
    return probe.one_row(result, 1, f"base identity for {table}")[0]


def state_rows(client: Any, db: str, table: str) -> dict[str, Any]:
    ids = (MUTATION["update_id"], MUTATION["delete_id"], MUTATION["insert_id"])
    return client.run(
        f"SELECT id,HEX(CAST(body AS BINARY)) FROM {ident(db)}.{ident(table)} "
        f"WHERE id IN ({','.join(map(str, ids))}) ORDER BY id", check=False)


def expected_uncommitted_inside() -> list[list[str]]:
    return [["1", sql_hex(MUTATION["update_body"])],
            ["101", sql_hex(MUTATION["insert_body"])]]


def expected_outside_before_commit() -> list[list[str]]:
    return [["1", sql_hex(SEED[0][1])], ["2", sql_hex(SEED[1][1])]]


def task_rows(client: Any, table_id: str) -> dict[str, Any]:
    return client.run(
        "SELECT task_id,parent_task_id,ddl_type,status,snapshot_version FROM "
        "oceanbase.__all_ddl_task_status "
        f"WHERE object_id={table_id} AND (ddl_type={DDL_CREATE_FTS_INDEX} OR "
        f"ddl_type IN ({','.join(DDL_CREATE_INDEX_TYPES)})) ORDER BY task_id",
        check=False)


def aux_status_rows(client: Any, table_id: str) -> dict[str, Any]:
    return client.run(
        "SELECT index_type,index_status FROM oceanbase.__all_table "
        f"WHERE data_table_id={table_id} AND index_type IN (13,14) ORDER BY index_type",
        check=False)


def evaluate_blocking_observation(ddl_running: bool, tasks: dict[str, Any],
                                  aux: dict[str, Any]) -> dict[str, Any]:
    if tasks.get("ok") is not True or aux.get("ok") is not True:
        return {"classification": "COVERAGE_BOUNDARY", "passed": False,
                "reason": "DDL task or aux catalog unavailable"}
    rows = tasks.get("rows", [])
    if not rows:
        return {"classification": "COVERAGE_BOUNDARY", "passed": False,
                "reason": "DDL task was not observed"}
    if not ddl_running:
        return {"classification": "FAIL", "passed": False,
                "reason": "DDL completed before old transaction commit"}
    if any(len(row) != 5 for row in rows):
        return {"classification": "COVERAGE_BOUNDARY", "passed": False,
                "reason": "malformed DDL task catalog rows"}
    aux_rows = aux.get("rows", [])
    statuses = {row[0]: row[1] for row in aux_rows if len(row) == 2}
    if statuses.get("13") == AVAILABLE and statuses.get("14") == AVAILABLE:
        return {"classification": "FAIL", "passed": False,
                "reason": "both FTS aux indexes AVAILABLE before commit"}
    waiting = [row for row in rows
               if row[2] in DDL_CREATE_INDEX_TYPES and row[3] == "2"]  # WAIT_TRANS_END
    if any(int(row[4]) != 0 for row in waiting):
        return {"classification": "FAIL", "passed": False,
                "reason": "waiting DDL task has snapshot before old transaction commit"}
    if not waiting:
        return {"classification": "COVERAGE_BOUNDARY", "passed": False,
                "reason": "WAIT_TRANS_END task was not observed"}
    return {"classification": "PASS", "passed": True,
            "task_rows": rows, "waiting_task_ids": [row[0] for row in waiting],
            "aux_rows": aux_rows}


def wait_for_blocking(client: Any, ddl: Any, table_id: str,
                      timeout: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last = {"classification": "COVERAGE_BOUNDARY", "passed": False,
            "reason": "DDL task was not observed"}
    while time.monotonic() < deadline and ddl.poll() is None:
        first = evaluate_blocking_observation(True, task_rows(client, table_id),
                                              aux_status_rows(client, table_id))
        if first["classification"] == "FAIL":
            return first
        if first["passed"]:
            stable_start = time.monotonic()
            original_waiters = set(first["waiting_task_ids"])
            observations = 1
            current = first
            while time.monotonic() - stable_start < 1.0:
                time.sleep(0.1)
                current = evaluate_blocking_observation(
                    ddl.poll() is None, task_rows(client, table_id),
                    aux_status_rows(client, table_id))
                if current["classification"] == "FAIL":
                    return current
                original_waiters.intersection_update(current.get("waiting_task_ids", []))
                if not current["passed"] or not original_waiters:
                    last = {"classification": "COVERAGE_BOUNDARY", "passed": False,
                            "reason": "WAIT_TRANS_END waiter did not remain stable"}
                    break
                observations += 1
            else:
                current["stable_observations"] = observations
                current["stable_seconds"] = time.monotonic() - stable_start
                current["scope"] = ("observed a base-object create-index child barrier; "
                                    "not specifically the later docword child")
                return current
        time.sleep(0.05)
    if ddl.poll() is not None:
        return {"classification": "FAIL", "passed": False,
                "reason": "DDL completed before old transaction commit"}
    return last


def verify_mutations(client: Any, db: str, table: str, *,
                     require_partition_routing: bool = False) -> dict[str, Any]:
    base = state_rows(client, db, table)
    expected = expected_uncommitted_inside()
    base_ok = base.get("ok") is True and base.get("rows") == expected
    matches = {}
    expected_ids = {"insert": ["101"], "update": ["1"], "delete": []}
    for action, token in MUTATION["tokens"].items():
        result = client.run(
            f"SELECT id FROM {ident(db)}.{ident(table)} WHERE MATCH(body) "
            f"AGAINST({utf8(token)} IN BOOLEAN MODE) ORDER BY id", check=False)
        actual = [row[0] for row in result.get("rows", []) if len(row) == 1]
        matches[action] = {"passed": result.get("ok") is True
                           and actual == expected_ids[action],
                           "expected": expected_ids[action], "actual": actual}
    routing = {}
    if require_partition_routing:
        for action, token in MUTATION["tokens"].items():
            query = (f"SELECT id FROM {ident(db)}.{ident(table)} "
                     f"WHERE id={MUTATION[action + '_id']} AND MATCH(body) "
                     f"AGAINST({utf8(token)} IN BOOLEAN MODE) ORDER BY id")
            result = client.run(query, check=False)
            plan = client.run("EXPLAIN " + query, check=False)
            expected_rows = [[value] for value in expected_ids[action]]
            routing[action] = {"passed": result.get("ok") is True
                               and result.get("rows") == expected_rows
                               and plan.get("ok") is True and bool(plan.get("rows")),
                               "query": result, "explain": plan,
                               "expected": expected_rows}
    return {"passed": base_ok and all(item["passed"] for item in matches.values())
            and all(item["passed"] for item in routing.values()),
            "base": {"passed": base_ok, "expected": expected, "actual": base.get("rows")},
            "match": matches, "partition_routing": routing}


def wait_task_cleanup(client: Any, captured_ids: list[str], table_id: str,
                      timeout: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    ids = ",".join(captured_ids) or "0"
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        last = client.run(
            "SELECT task_id,snapshot_version FROM oceanbase.__all_ddl_task_status "
            f"WHERE task_id IN ({ids}) OR (object_id={table_id} AND ddl_type IN "
            f"({DDL_CREATE_FTS_INDEX},{','.join(DDL_CREATE_INDEX_TYPES)}))", check=False)
        if last.get("ok") is True and last.get("rows") == []:
            return {"passed": True, "remaining": []}
        time.sleep(0.1)
    return {"passed": False, "remaining": last.get("rows"),
            "catalog_ok": last.get("ok") is True}


def run_table(client: Any, db: str, table: str, partitioned: bool,
              timeout: int) -> dict[str, Any]:
    setup_table(client, db, table, partitioned)
    table_id = base_id(client, db, table)
    tx = PersistentTransaction(client)
    ddl = None
    tx_cleanup = {"reaped": False, "reason": "not closed"}
    try:
        mutation_sql = (
            f"SET autocommit=0; BEGIN; INSERT INTO {ident(db)}.{ident(table)} VALUES "
            f"(101,{utf8(MUTATION['insert_body'])}); UPDATE {ident(db)}.{ident(table)} "
            f"SET body={utf8(MUTATION['update_body'])} WHERE id=1; "
            f"DELETE FROM {ident(db)}.{ident(table)} WHERE id=2; "
            f"SELECT id,HEX(CAST(body AS BINARY)) FROM {ident(db)}.{ident(table)} "
            "WHERE id IN (1,2,101) ORDER BY id"
        )
        inside = tx.execute(mutation_sql, min(timeout, 30))
        outside = state_rows(client, db, table)
        tx_effective = (inside == expected_uncommitted_inside()
                        and outside.get("ok") is True
                        and outside.get("rows") == expected_outside_before_commit()
                        and tx.proc.poll() is None)
        if not tx_effective:
            raise CoverageBoundary("persistent old transaction was not independently proven")
        ddl = client.start(f"CREATE FULLTEXT INDEX fti ON {ident(db)}.{ident(table)}(body) "
                           "WITH PARSER ik")
        blocking = wait_for_blocking(client, ddl, table_id, min(timeout, 30))
        if blocking["classification"] == "FAIL":
            return {"passed": False, "tx_effective": True, "blocking": blocking}
        if not blocking["passed"]:
            raise CoverageBoundary(blocking["reason"])
        captured_ids = [row[0] for row in blocking["task_rows"]]
        commit_rows = tx.execute("COMMIT", min(timeout, 30))
        if commit_rows:
            return {"passed": False, "reason": "unexpected COMMIT output"}
        ddl_result = process_result(ddl, timeout)
        ddl = None
        if ddl_result.get("ok") is not True:
            return {"passed": False, "tx_effective": True, "blocking": blocking,
                    "ddl": ddl_result}
        tuple_result = probe.compare_pair(
            client, db, table, allow_legacy_partition_boundary=partitioned)
        mutation = verify_mutations(client, db, table, require_partition_routing=partitioned)
        cleanup = wait_task_cleanup(client, captured_ids, table_id, min(timeout, 30))
        passed = (probe.comparison_passes_for_scope(
            tuple_result, allow_legacy_partition_boundary=partitioned)
            and mutation["passed"] and cleanup["passed"])
        return {"passed": passed, "tx_effective": True, "blocking": blocking,
                "ddl": {"ok": True}, "tuple": tuple_result, "mutation": mutation,
                "task_snapshot_cleanup": cleanup}
    finally:
        tx_cleanup = tx.close()
        if ddl is not None:
            reap_owned_process(ddl)
        if not tx_cleanup.get("reaped"):
            raise RuntimeError("persistent transaction client was not reaped")


def run_probe(client: Any, timeout: int) -> dict[str, Any]:
    db = make_database_name(secrets.token_hex(8))
    marker = secrets.token_hex(24)
    report: dict[str, Any] = {"database": db, "status": "FAIL"}
    owned = False
    try:
        create_owned_database(client, db, marker)
        owned = True
        report["tables"] = {}
        for table, partitioned in (("normal_docs", False), ("partition_docs", True)):
            report["tables"][table] = run_table(client, db, table, partitioned, timeout)
        report["status"] = ("PASS" if all(item["passed"] for item in report["tables"].values())
                            else "FAIL")
        boundaries = [name for name, item in report["tables"].items()
                      if item.get("tuple", {}).get("legacy_partition_boundary")]
        if report["status"] == "PASS" and boundaries:
            report["status"] = "SCOPED_PASS"
            report["legacy_partition_physical_tuple_boundaries"] = boundaries
    except CoverageBoundary as exc:
        report.update(status="COVERAGE_BOUNDARY", coverage_boundary=str(exc))
    except Exception as exc:
        report.update(status="FAIL", error_type=type(exc).__name__, error=str(exc)[:500])
    try:
        report["cleanup"] = (cleanup_owned(client, db, marker) if owned else
                             {"dropped": False, "reason": "ownership not established"})
    except Exception as exc:
        report["cleanup"] = {"dropped": False, "reason": "cleanup raised",
                             "error_type": type(exc).__name__, "error": str(exc)[:300]}
    if not report["cleanup"].get("dropped"):
        report["prior_status"] = report["status"]
        report["status"] = "FAIL"
    return report


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--obclient", required=True, type=Path)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--host", default="127.0.0.1",
                        choices=("127.0.0.1", "localhost", "::1"))
    parser.add_argument("--user", default="root")
    parser.add_argument("--timeout", default=180, type=int)
    parser.add_argument("--output", required=True, type=Path)
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)
    client = Client(args.obclient, args.host, args.port, args.user, args.timeout)
    report = run_probe(client, args.timeout)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"status": report["status"], "output": str(args.output)}))
    return {"PASS": 0, "SCOPED_PASS": 0, "FAIL": 2,
            "COVERAGE_BOUNDARY": 3}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
