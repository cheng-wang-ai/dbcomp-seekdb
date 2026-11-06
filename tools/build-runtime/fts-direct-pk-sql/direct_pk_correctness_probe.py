#!/usr/bin/env python3
"""Bounded real-SQL semantic probe for a future direct BIGINT FTS document ID.

This probe is intentionally outside the frozen competition tests.  Legacy mode
checks SQL semantics only.  Direct mode cannot pass until a real, source-backed
auxiliary-schema inspector is added; successful SQL semantics alone are then a
COVERAGE_BOUNDARY.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import queue
import re
import secrets
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


DB_PREFIX = "fts_direct_pk_probe_"
DB_RE = re.compile(r"^fts_direct_pk_probe_[0-9a-f]{16}$")
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
INT64_MIN = -(2**63)
INT64_MAX = 2**63 - 1
UINT64_MAX = 2**64 - 1


class ProbeFailure(RuntimeError):
    pass


class CoverageBoundary(RuntimeError):
    pass


def ident(value: str) -> str:
    if not IDENT_RE.fullmatch(value):
        raise ValueError(f"unsafe SQL identifier: {value!r}")
    return f"`{value}`"


def database_name(token: str) -> str:
    value = DB_PREFIX + token
    if not DB_RE.fullmatch(value):
        raise ValueError("unsafe probe database name")
    return value


def sql_text(value: str) -> str:
    """Encode controlled text without SQL string escaping ambiguity."""
    return f"CONVERT(UNHEX('{value.encode().hex().upper()}') USING utf8mb4)"


def safe_error(stderr: str) -> str:
    text = " ".join(stderr.strip().split())
    text = re.sub(r"(?i)(password|authorization|cookie)\s*[:=]\s*\S+", r"\1=[redacted]", text)
    return text[-600:]


def parse_rows(stdout: str) -> list[list[str]]:
    if not stdout:
        return []
    return [line.split("\t") for line in stdout.rstrip("\n").splitlines()]


def parse_decimal_id(value: str) -> int:
    if not re.fullmatch(r"-?(?:0|[1-9][0-9]*)", value):
        raise ProbeFailure("server returned a non-canonical decimal document ID")
    parsed = int(value)
    if str(parsed) != value:
        raise ProbeFailure("server returned a non-canonical decimal document ID")
    return parsed


class Client:
    """One-shot localhost client; credentials are never accepted or placed in argv."""

    def __init__(self, executable: Path, host: str, port: int, user: str, timeout: int) -> None:
        if host not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("probe only permits a localhost server")
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise ValueError(f"obclient is not executable: {executable}")
        if not 1 <= port <= 65535:
            raise ValueError("port must be in [1, 65535]")
        if not IDENT_RE.fullmatch(user):
            raise ValueError("unsafe SQL user")
        if timeout < 1 or timeout > 600:
            raise ValueError("timeout must be in [1, 600]")
        self.command = [str(executable), "--no-defaults", "--protocol=TCP",
                        f"-h{host}", f"-P{port}", f"-u{user}",
                        "--batch", "--raw", "--skip-column-names", "--unbuffered",
                        "--default-character-set=utf8mb4"]
        self.timeout = timeout

    def run(self, sql: str) -> list[list[str]]:
        try:
            result = subprocess.run(self.command + ["-e", sql], text=True,
                                    capture_output=True, timeout=self.timeout, check=False)
        except subprocess.TimeoutExpired as exc:
            raise ProbeFailure("obclient command timed out") from exc
        if result.returncode:
            raise ProbeFailure(f"SQL failed: {safe_error(result.stderr)}")
        return parse_rows(result.stdout)

    def session(self) -> "Session":
        return Session(self.command, self.timeout)


class Session:
    """Persistent, bounded obclient session used for real snapshot visibility."""

    def __init__(self, command: list[str], timeout: int) -> None:
        self.timeout = timeout
        self.proc = subprocess.Popen(command, text=True, bufsize=1, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.stdout: queue.Queue[str | None] = queue.Queue()
        self.stderr: list[str] = []
        self._stderr_lock = threading.Lock()
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    def _read_stdout(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self.stdout.put(line[:8192].rstrip("\n"))
        self.stdout.put(None)

    def _read_stderr(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            with self._stderr_lock:
                if len(self.stderr) < 200:
                    self.stderr.append(line[:2000])

    def execute(self, sql: str) -> list[list[str]]:
        if self.proc.poll() is not None or self.proc.stdin is None:
            raise ProbeFailure("persistent obclient exited")
        marker = "probeend" + secrets.token_hex(12)
        with self._stderr_lock:
            stderr_start = len(self.stderr)
        try:
            self.proc.stdin.write(sql.rstrip().rstrip(";") + ";\n")
            self.proc.stdin.write(f"SELECT '{marker}';\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise ProbeFailure(f"persistent SQL pipe failed: {self.error_excerpt()}") from exc
        rows: list[list[str]] = []
        deadline = time.monotonic() + self.timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.close()
                raise ProbeFailure("persistent SQL command timed out")
            try:
                line = self.stdout.get(timeout=remaining)
            except queue.Empty as exc:
                self.close()
                raise ProbeFailure("persistent SQL command timed out") from exc
            if line is None:
                raise ProbeFailure(f"persistent SQL failed: {self.error_excerpt()}")
            if line == marker:
                with self._stderr_lock:
                    command_stderr = "".join(self.stderr[stderr_start:])
                if re.search(r"\bERROR\b", command_stderr, re.IGNORECASE):
                    raise ProbeFailure(f"persistent SQL failed: {safe_error(command_stderr)}")
                return [row.split("\t") for row in rows]
            rows.append(line)
            if len(rows) > 1000:
                self.close()
                raise ProbeFailure("persistent SQL output exceeded row bound")

    def error_excerpt(self) -> str:
        with self._stderr_lock:
            return safe_error("".join(self.stderr))

    def close(self) -> None:
        if self.proc.stdin is not None:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
        try:
            self.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=2)
        for stream in (self.proc.stdout, self.proc.stderr):
            if stream is not None:
                stream.close()

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


@dataclass(frozen=True)
class Row:
    key: int
    slot: int
    body: str


@dataclass(frozen=True)
class Scenario:
    table: str
    unsigned: bool
    initial: tuple[Row, ...]
    text_key: int
    pk_old: int
    pk_new: int
    reinsert_key: int
    same_replace_key: int
    conflict_key: int
    odku_key: int
    rollback_key: int


SIGNED = Scenario(
    "signed_docs", False,
    (Row(INT64_MIN, 101, "signedminold"), Row(-1, 102, "signednegold"),
     Row(0, 103, "signedzeroold"), Row(INT64_MAX, 104, "signedmaxold")),
    0, -1, -2, INT64_MAX, INT64_MIN, 12, 13, 14,
)
UNSIGNED = Scenario(
    "unsigned_docs", True,
    (Row(0, 201, "unsignedzeroold"), Row(INT64_MAX, 202, "unsignedmaxold"),
     Row(INT64_MAX + 1, 203, "unsignedhighold"),
     Row(UINT64_MAX, 204, "unsignedlimitold")),
    0, INT64_MAX + 1, INT64_MAX + 2, UINT64_MAX, INT64_MAX,
    INT64_MAX + 10, INT64_MAX + 11, INT64_MAX + 12,
)


def initial_state(scenario: Scenario) -> dict[int, Row]:
    return {row.key: row for row in scenario.initial}


def replace_row(state: dict[int, Row], row: Row) -> None:
    """Independent model of MySQL REPLACE across PK and unique slot conflicts."""
    for key, old in list(state.items()):
        if key == row.key or old.slot == row.slot:
            del state[key]
    state[row.key] = row


def odku_change_key(state: dict[int, Row], conflict_slot: int, row: Row) -> None:
    matches = [key for key, old in state.items() if old.slot == conflict_slot]
    if len(matches) != 1 or row.key in state:
        raise AssertionError("invalid independently defined ODKU scenario")
    del state[matches[0]]
    state[row.key] = row


def expected_matches(state: dict[int, Row], token: str) -> list[str]:
    return sorted((str(row.key) for row in state.values() if token in row.body.split()), key=int)


def rows_sql(state: dict[int, Row]) -> list[list[str]]:
    return [[str(row.key), str(row.slot), row.body]
            for row in sorted(state.values(), key=lambda item: item.key)]


def match_sql(db: str, table: str, token: str) -> str:
    score = f"MATCH(body) AGAINST({sql_text(token)})"
    return (f"SELECT CAST(id AS CHAR),CAST({score} AS CHAR) FROM {ident(db)}.{ident(table)} "
            f"WHERE {score} ORDER BY id")


def validate_state(client: Client | Session, db: str, scenario: Scenario,
                   state: dict[int, Row], tokens: set[str]) -> dict[str, Any]:
    table = ident(scenario.table)
    actual = client.run(f"SELECT CAST(id AS CHAR),CAST(slot AS CHAR),body "
                        f"FROM {ident(db)}.{table} ORDER BY id") if isinstance(client, Client) \
        else client.execute(f"SELECT CAST(id AS CHAR),CAST(slot AS CHAR),body "
                            f"FROM {ident(db)}.{table} ORDER BY id")
    expected = rows_sql(state)
    if actual != expected:
        raise ProbeFailure(f"{scenario.table}: base rows differ from independent oracle")
    base_ids = [parse_decimal_id(row[0]) for row in actual if len(row) == 3]
    if len(base_ids) != len(actual) or base_ids != sorted(base_ids):
        raise ProbeFailure(f"{scenario.table}: malformed or unordered base row IDs")
    checked: dict[str, list[str]] = {}
    for token in sorted(tokens):
        result = client.run(match_sql(db, scenario.table, token)) if isinstance(client, Client) \
            else client.execute(match_sql(db, scenario.table, token))
        if any(len(row) != 2 for row in result):
            raise ProbeFailure(f"{scenario.table}: malformed MATCH rows for {token}")
        ids = [row[0] for row in result]
        parsed_ids = [parse_decimal_id(value) for value in ids]
        if len(ids) != len(set(ids)):
            raise ProbeFailure(f"{scenario.table}: malformed or duplicate MATCH rows for {token}")
        if parsed_ids != sorted(parsed_ids):
            raise ProbeFailure(f"{scenario.table}: MATCH IDs are not in numeric order for {token}")
        if ids != expected_matches(state, token):
            raise ProbeFailure(f"{scenario.table}: MATCH IDs differ for {token}")
        try:
            scores = [float(row[1]) for row in result]
            if any(not math.isfinite(score) or score <= 0 for score in scores):
                raise ValueError("nonpositive score")
        except ValueError as exc:
            raise ProbeFailure(f"{scenario.table}: invalid MATCH score for {token}") from exc
        checked[token] = ids
    return {"row_count": len(expected), "tokens": checked}


def insert_sql(db: str, scenario: Scenario) -> str:
    values = ",".join(f"({row.key},{row.slot},{sql_text(row.body)})" for row in scenario.initial)
    return f"INSERT INTO {ident(db)}.{ident(scenario.table)}(id,slot,body) VALUES {values}"


def run_scenario(client: Client, db: str, scenario: Scenario) -> dict[str, Any]:
    state = initial_state(scenario)
    tokens = {row.body for row in state.values()}
    table = f"{ident(db)}.{ident(scenario.table)}"
    client.run(insert_sql(db, scenario))
    checks: list[dict[str, Any]] = []

    def check(stage: str, current: dict[int, Row] = state) -> None:
        checks.append({"stage": stage,
                       "evidence": validate_state(client, db, scenario, current, tokens)})

    check("initial")

    old = state[scenario.text_key]
    prefix = "unsigned" if scenario.unsigned else "signed"
    state[old.key] = Row(old.key, old.slot, prefix + "textnew")
    tokens.add(state[old.key].body)
    client.run(f"UPDATE {table} SET body={sql_text(state[old.key].body)} WHERE id={old.key}")
    check("text_update")

    old = state.pop(scenario.pk_old)
    state[scenario.pk_new] = Row(scenario.pk_new, old.slot, old.body)
    client.run(f"UPDATE {table} SET id={scenario.pk_new} WHERE id={scenario.pk_old}")
    check("primary_key_update")

    old = state.pop(scenario.reinsert_key)
    client.run(f"DELETE FROM {table} WHERE id={old.key}")
    check("delete_before_same_value_reinsert")

    state[old.key] = old
    client.run(f"INSERT INTO {table}(id,slot,body) "
               f"VALUES({old.key},{old.slot},{sql_text(old.body)})")
    check("reinsert_same_value")

    del state[old.key]
    client.run(f"DELETE FROM {table} WHERE id={old.key}")
    check("delete_before_new_text_reinsert")

    reinserted = Row(old.key, old.slot, prefix + "reinsertnew")
    state[old.key] = reinserted
    tokens.add(reinserted.body)
    client.run(f"INSERT INTO {table}(id,slot,body) "
               f"VALUES({old.key},{old.slot},{sql_text(reinserted.body)})")
    check("reinsert_new_text")

    old = state[scenario.same_replace_key]
    same = Row(old.key, old.slot, prefix + "replacesame")
    replace_row(state, same)
    tokens.add(same.body)
    client.run(f"REPLACE INTO {table}(id,slot,body) VALUES({same.key},{same.slot},{sql_text(same.body)})")
    check("replace_same_primary_key")

    conflict_source = state[scenario.pk_new]
    conflict = Row(scenario.conflict_key, conflict_source.slot, prefix + "replaceconflict")
    replace_row(state, conflict)
    tokens.add(conflict.body)
    client.run(f"REPLACE INTO {table}(id,slot,body) VALUES({conflict.key},{conflict.slot},"
               f"{sql_text(conflict.body)})")
    check("replace_unique_conflict_changes_primary_key")

    odku = Row(scenario.odku_key, conflict.slot, prefix + "odkunew")
    odku_change_key(state, conflict.slot, odku)
    tokens.add(odku.body)
    tokens.add("odkuinput")
    client.run(f"INSERT INTO {table}(id,slot,body) VALUES({odku.key},{odku.slot},{sql_text('odkuinput')}) "
               f"ON DUPLICATE KEY UPDATE id=VALUES(id),body={sql_text(odku.body)}")
    check("odku_changes_primary_key")

    rollback_body = prefix + "rollbackstale"
    rollback_update = prefix + "rollbackupdate"
    tokens.update({rollback_body, rollback_update})
    tx_state = {key: row for key, row in state.items()}
    tx_state[scenario.rollback_key] = Row(scenario.rollback_key, 999, rollback_body)
    original = tx_state[scenario.text_key]
    tx_state[original.key] = Row(original.key, original.slot, rollback_update)
    with client.session() as tx:
        tx.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        tx.execute("START TRANSACTION")
        tx.execute(f"INSERT INTO {table}(id,slot,body) VALUES({scenario.rollback_key},999,"
                   f"{sql_text(rollback_body)})")
        tx.execute(f"UPDATE {table} SET body={sql_text(rollback_update)} "
                   f"WHERE id={scenario.text_key}")
        checks.append({"stage": "rollback_transaction_inside_writes_visible",
                       "evidence": validate_state(tx, db, scenario, tx_state, tokens)})
        checks.append({"stage": "rollback_transaction_outside_writes_hidden",
                       "evidence": validate_state(client, db, scenario, state, tokens)})
        tx.execute("ROLLBACK")
    check("rollback_restores_original_state")

    # Establish a genuine old snapshot in one persistent session before committing
    # through a separate connection, then compare it to a fresh connection.
    snapshot_token = prefix + "snapshotnew"
    tokens.add(snapshot_token)
    before = {key: row for key, row in state.items()}
    old_row = state[scenario.text_key]
    after = {key: row for key, row in state.items()}
    del after[old_row.key]
    after[scenario.rollback_key] = Row(scenario.rollback_key, old_row.slot, snapshot_token)
    with client.session() as reader:
        reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        reader.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT")
        checks.append({"stage": "snapshot_old_before_writer_commit",
                       "evidence": validate_state(reader, db, scenario, before, tokens)})
        with client.session() as writer:
            writer.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            writer.execute("START TRANSACTION")
            writer.execute(f"UPDATE {table} SET id={scenario.rollback_key},"
                           f"body={sql_text(snapshot_token)} WHERE id={old_row.key}")
            writer.execute("COMMIT")
        checks.append({"stage": "snapshot_old_after_writer_commit",
                       "evidence": validate_state(reader, db, scenario, before, tokens)})
        checks.append({"stage": "snapshot_fresh_connection_after_commit",
                       "evidence": validate_state(client, db, scenario, after, tokens)})
        reader.execute("ROLLBACK")
    state = after
    return {"table": scenario.table, "unsigned": scenario.unsigned,
            "boundary_keys": [str(row.key) for row in scenario.initial],
            "checks": checks, "final": validate_state(client, db, scenario, state, tokens)}


def verify_aux_structure(_client: Client, _db: str, mode: str) -> dict[str, Any]:
    # Current production selectors are disabled and no stable catalog contract for
    # the new marker exists. Never infer mapping absence from an unreadable catalog.
    return {"mode": mode, "verified": False, "index_used": "unverified",
            "reason": "native direct-ID auxiliary marker inspector is not implemented"}


def run_probe(client: Client, mode: str, token: str | None = None) -> dict[str, Any]:
    if mode not in {"legacy", "direct"}:
        raise ValueError("mode must be legacy or direct")
    db = database_name(token or secrets.token_hex(8))
    report: dict[str, Any] = {"status": "FAIL", "mode": mode, "database": db,
                              "live_sql_executed": False, "semantic_only": True,
                              "scenarios": [], "aux_structure": None, "cleanup": None}
    owned = False
    try:
        client.run(f"CREATE DATABASE {ident(db)}")
        owned = True
        report["live_sql_executed"] = True
        for scenario in (SIGNED, UNSIGNED):
            type_sql = "BIGINT UNSIGNED" if scenario.unsigned else "BIGINT"
            client.run(f"CREATE TABLE {ident(db)}.{ident(scenario.table)}("
                       f"id {type_sql} NOT NULL,slot BIGINT NOT NULL,body TEXT NOT NULL,"
                       "PRIMARY KEY(id),UNIQUE KEY uq_slot(slot))")
            client.run(f"CREATE FULLTEXT INDEX fti ON {ident(db)}.{ident(scenario.table)}(body) "
                       "WITH PARSER beng")
            report["scenarios"].append(run_scenario(client, db, scenario))
        report["aux_structure"] = verify_aux_structure(client, db, mode)
        if mode == "direct" and not report["aux_structure"]["verified"]:
            raise CoverageBoundary(report["aux_structure"]["reason"])
        report["status"] = "SCOPED_PASS"
    except CoverageBoundary as exc:
        report.update(status="COVERAGE_BOUNDARY", error=str(exc))
    except Exception as exc:
        report.update(status="FAIL", error_type=type(exc).__name__, error=str(exc)[:600])
    finally:
        if owned:
            try:
                client.run(f"DROP DATABASE {ident(db)}")
                report["cleanup"] = {"attempted": True, "passed": True, "exact_owned_database": db}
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
    parser.add_argument("--timeout", default=90, type=int)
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
