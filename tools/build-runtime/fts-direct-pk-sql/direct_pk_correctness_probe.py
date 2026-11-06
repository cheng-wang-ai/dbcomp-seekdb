#!/usr/bin/env python3
"""Bounded real-SQL semantic probe for a future direct BIGINT FTS document ID.

This probe is intentionally outside the frozen competition tests. Legacy mode
checks SQL semantics and collects persisted schema evidence when accessible.
Direct mode additionally requires selected FTS plans and execution of the same
score-observing query between them. That is bounded route evidence, not a direct
observation of internal document-ID bytes or a performance claim.
"""

from __future__ import annotations

import argparse
import hashlib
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
# Exact current-source values from ob_obj_type.h, ob_schema_struct.h and
# ob_charset.h. Only low-word column flags are persisted in __all_column.
INT_TYPE, UINT_TYPE, VARCHAR_TYPE, BINARY_COLLATION = 5, 10, 22, 63
DIRECT_FLAG, DOC_ID_FLAG, WORD_FLAG = 1 << 18, 1 << 22, 1 << 25
MAPPING_TYPES = {11, 12, 15, 18}
FTS_TYPES = MAPPING_TYPES | {13, 14, 16, 17, 19, 20}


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
            "checks": checks, "final": validate_state(client, db, scenario, state, tokens),
            "route_witness": make_route_witness(db, scenario, state, snapshot_token, "fti")}


def make_route_witness(db: str, scenario: Scenario, state: dict[int, Row],
                       token: str, index_name: str) -> dict[str, Any]:
    expected_ids = expected_matches(state, token)
    if not expected_ids:
        raise AssertionError("route witness must have an independently expected match")
    return {"table": scenario.table, "index_name": index_name,
            "sql": match_sql(db, scenario.table, token), "expected_ids": expected_ids}


def parse_selected_fts_plan(rows: list[list[str]], table: str,
                            index_name: str) -> dict[str, Any]:
    """Read actual operator cells, never hint text or expression substrings."""
    if not rows or any(len(row) != 1 for row in rows):
        raise CoverageBoundary("EXPLAIN returned an unsupported row shape")
    lines = [row[0] for row in rows]
    header = ["ID", "OPERATOR", "NAME", "EST.ROWS", "EST.TIME(us)"]
    headers = [i for i, line in enumerate(lines)
               if line.startswith("|") and [cell.strip() for cell in line.split("|")[1:-1]] == header]
    if len(headers) != 1:
        raise CoverageBoundary("EXPLAIN operator header is unavailable or ambiguous")
    cursor = headers[0] + 1
    if cursor >= len(lines) or not re.fullmatch(r"-+", lines[cursor]):
        raise CoverageBoundary("EXPLAIN operator table separator is unsupported")
    cursor += 1
    operators = []
    while cursor < len(lines) and lines[cursor].startswith("|"):
        cells = [cell.strip() for cell in lines[cursor].split("|")[1:-1]]
        if len(cells) != 5 or not re.fullmatch(r"[0-9]+", cells[0]):
            raise CoverageBoundary("EXPLAIN operator row cannot be parsed reliably")
        operators.append((cells[0], cells[1].lstrip(" └├─│"), cells[2]))
        cursor += 1
    if not operators or cursor >= len(lines) or not re.fullmatch(r"=+", lines[cursor]):
        raise CoverageBoundary("EXPLAIN operator table is incomplete")
    scans = [operator for operator in operators if operator[1] == "TEXT RETRIEVAL SCAN"]
    if len(scans) != 1 or scans[0][2] != f"{table}({index_name})":
        raise ProbeFailure("EXPLAIN did not select the unique expected FTS scan")
    operator_id, operator, name = scans[0]
    details = []
    selected = False
    seen_ids = set()
    for line in lines[cursor + 1:]:
        match = re.match(r"^\s*([0-9]+)\s+-\s+", line)
        if match:
            if match[1] in seen_ids:
                raise CoverageBoundary("EXPLAIN has repeated operator detail sections")
            seen_ids.add(match[1])
            selected = match[1] == operator_id
        if selected:
            details.append(line)
    relevance = [match[1] for line in details
                 if (match := re.match(r"^\s*calc_relevance=(true|false)(?:,|\s|$)", line))]
    if not relevance:
        raise CoverageBoundary("selected FTS scan has no readable relevance detail")
    if relevance != ["true"]:
        raise ProbeFailure("route witness did not enable relevance on the selected FTS scan")
    return {"operator": operator, "name": name, "calc_relevance": True,
            "fingerprint": [operator, name, True]}


def verify_query_routes(client: Client, mode: str, structure: dict[str, Any],
                        witnesses: list[dict[str, Any]],
                        expected_tables: tuple[str, str] = (SIGNED.table, UNSIGNED.table)) -> dict[str, Any]:
    report: dict[str, Any] = {
        "proof_kind": "bounded_conjunctive_evidence", "query_routing_verified": False,
        "persisted_native_verified": False, "mapping_absence_verified": False,
        "selected_index_verified": False, "runtime_query_executed": False,
        "runtime_internal_branch_observed": False, "runtime_doc_id_bytes_observed": False,
        "tables": [], "limits": ["single fresh FTS family and score-observing MATCH only",
            "no mixed, functional, index-merge, restart or performance claim"],
    }
    try:
        if not structure.get("verified"):
            raise CoverageBoundary("query route requires positive persisted-schema evidence")
        if (len(expected_tables) != 2 or len(set(expected_tables)) != 2
                or len(witnesses) != 2
                or {w.get("table") for w in witnesses} != set(expected_tables)):
            raise CoverageBoundary("both independent query witnesses are required")
        report["persisted_native_verified"] = mode == "direct"
        report["mapping_absence_verified"] = mode == "direct"
        for witness in witnesses:
            sql = witness["sql"]
            sql_hash = hashlib.sha256(sql.encode()).hexdigest()
            def explain() -> dict[str, Any]:
                try:
                    rows = client.run("EXPLAIN " + sql)
                except ProbeFailure as exc:
                    raise CoverageBoundary(f"EXPLAIN unavailable: {exc}") from exc
                return {**parse_selected_fts_plan(rows, witness["table"], witness["index_name"]),
                        "inner_sql_sha256": sql_hash, "raw_rows": rows,
                        "plan_sha256": hashlib.sha256(json.dumps(rows).encode()).hexdigest()}
            before = explain()
            result = client.run(sql)
            if any(len(row) != 2 for row in result):
                raise ProbeFailure("runtime route witness returned malformed MATCH rows")
            if [row[0] for row in result] != witness["expected_ids"]:
                raise ProbeFailure("runtime route IDs differ from the independent oracle")
            try:
                if not result or any(not math.isfinite(float(row[1])) or float(row[1]) <= 0
                                     for row in result):
                    raise ValueError("nonpositive score")
            except ValueError as exc:
                raise ProbeFailure("runtime route witness has invalid relevance scores") from exc
            after = explain()
            if before["fingerprint"] != after["fingerprint"]:
                raise ProbeFailure("selected FTS route changed around the runtime query")
            report["tables"].append({"table": witness["table"], "inner_sql_sha256": sql_hash,
                "explain_before": before, "runtime_query_executed": True,
                "runtime_result_verified": True, "runtime_sql_sha256": sql_hash,
                "explain_after": after})
        report["selected_index_verified"] = True
        report["runtime_query_executed"] = True
        report["query_routing_verified"] = mode == "direct"
        report["reason"] = ("native route inferred from direct-only persisted family, matching "
                            "FTS plans and successful execution between them" if mode == "direct"
                            else "legacy FTS plan and execution verified; no native-route claim")
    except CoverageBoundary as exc:
        report["reason"] = str(exc)
    return report


def catalog_integer(value: str, label: str) -> int:
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)", value):
        raise ProbeFailure(f"non-canonical catalog integer: {label}")
    return int(value)


def catalog_query(client: Client, sql: str) -> list[list[str]]:
    try:
        return client.run(sql)
    except ProbeFailure as exc:
        raise CoverageBoundary(f"catalog SQL unavailable: {exc}") from exc


def read_catalog_columns(client: Client, table_id: int) -> list[dict[str, Any]]:
    rows = catalog_query(client,
        "SELECT column_id,column_name,rowkey_position,data_type,data_length,"
        "nullable,collation_type,column_flags FROM oceanbase.__all_column "
        f"WHERE table_id={table_id} ORDER BY column_id")
    if not rows:
        raise ProbeFailure("column catalog returned no rows for a known table")
    columns = []
    names = ("id", "name", "position", "type", "length", "nullable", "collation", "flags")
    for row in rows:
        if len(row) != len(names):
            raise ProbeFailure("successful column catalog read has an unexpected shape")
        columns.append({key: value if key == "name" else catalog_integer(value, key)
                        for key, value in zip(names, row)})
    if len({column["id"] for column in columns}) != len(columns):
        raise ProbeFailure("duplicate catalog column IDs")
    return columns


def check_persisted_family(mode: str, expected_type: int,
                           base_columns: list[dict[str, Any]],
                           auxiliaries: list[dict[str, Any]]) -> dict[str, Any]:
    """Check observed catalog rows, never infer missing mappings from failed reads."""
    if mode not in {"legacy", "direct"}:
        raise ValueError("mode must be legacy or direct")
    primary = [column for column in base_columns if column["position"] > 0]
    if len(primary) != 1 or primary[0]["name"] != "id" or primary[0]["position"] != 1:
        raise ProbeFailure("probe base table has an unexpected primary key")
    primary = primary[0]
    if (primary["type"] != expected_type or primary["nullable"] != 0
            or primary["flags"] & (DIRECT_FLAG | DOC_ID_FLAG)):
        raise ProbeFailure("base primary-key metadata or marker provenance is wrong")
    families = [aux for aux in auxiliaries if aux["index_type"] in FTS_TYPES]
    if len({aux["id"] for aux in families}) != len(families):
        raise ProbeFailure("duplicate auxiliary table IDs")
    expected_types = [13, 14] if mode == "direct" else [11, 12, 13, 14]
    if sorted(aux["index_type"] for aux in families) != expected_types:
        raise ProbeFailure("observed FTS family contradicts the expected mapping mode")
    if any(aux["status"] != 2 for aux in families):
        raise ProbeFailure("FTS auxiliary is not available after successful CREATE")
    inverse = next(aux for aux in families if aux["index_type"] == 13)
    docword = next(aux for aux in families if aux["index_type"] == 14)
    if docword["name"] != inverse["name"] + "_fts_doc_word":
        raise ProbeFailure("inverse/docword auxiliary names are not an exact pair")
    generated = [column for column in base_columns if column["flags"] & DOC_ID_FLAG]
    if any(column["flags"] & DIRECT_FLAG for column in base_columns):
        raise ProbeFailure("direct marker must exist only on auxiliary column copies")
    if mode == "direct" and generated:
        raise ProbeFailure("fresh direct-only probe table unexpectedly has a generated DOC_ID")
    if mode == "legacy" and len(generated) != 1:
        raise ProbeFailure("legacy base must have exactly one generated DOC_ID")
    if mode == "legacy":
        generated_doc = generated[0]
        if ((generated_doc["type"], generated_doc["length"], generated_doc["collation"],
             generated_doc["nullable"], generated_doc["position"])
                != (VARCHAR_TYPE, 16, BINARY_COLLATION, 0, 0)
                or generated_doc["flags"] & WORD_FLAG):
            raise ProbeFailure("base generated DOC_ID metadata is inconsistent")
    expected_id = primary["id"] if mode == "direct" else generated[0]["id"]
    word_ids = []
    word_metadata = []
    for aux, doc_position, word_position in ((inverse, 2, 1), (docword, 1, 2)):
        columns = aux["columns"]
        doc_flag = DIRECT_FLAG if mode == "direct" else DOC_ID_FLAG
        docs = [column for column in columns if column["flags"] & doc_flag]
        words = [column for column in columns if column["flags"] & WORD_FLAG]
        if len(docs) != 1 or len(words) != 1:
            raise ProbeFailure("auxiliary lacks a unique persisted docID/word marker")
        doc, word = docs[0], words[0]
        if (doc["id"] != expected_id or doc["position"] != doc_position
                or word["position"] != word_position or doc["id"] == word["id"]
                or doc["nullable"] != 0
                or sorted(column["position"] for column in columns
                          if column["position"] > 0) != [1, 2]):
            raise ProbeFailure("auxiliary source identity or rowkey order is wrong")
        if word["flags"] & (DIRECT_FLAG | DOC_ID_FLAG):
            raise ProbeFailure("word marker conflicts with a docID role")
        # WORD_SEGMENT retains the source column's default nullable metadata;
        # becoming an auxiliary rowkey does not change it to NOT NULL.
        if (word["type"] != VARCHAR_TYPE or word["length"] <= 0
                or word["nullable"] not in (0, 1) or word["collation"] <= 0):
            raise ProbeFailure("word column metadata is invalid")
        forbidden = DOC_ID_FLAG if mode == "direct" else DIRECT_FLAG
        if any(column["flags"] & forbidden for column in columns) or doc["flags"] & WORD_FLAG:
            raise ProbeFailure("conflicting generated/native docID markers")
        if mode == "direct":
            if doc["type"] != expected_type:
                raise ProbeFailure("native docID signedness differs from the base PK")
        elif (doc["type"], doc["length"], doc["collation"]) != (VARCHAR_TYPE, 16, BINARY_COLLATION):
            raise ProbeFailure("generated DOC_ID is not binary varchar(16)")
        word_ids.append(word["id"])
        word_metadata.append(tuple(word[key] for key in ("type", "length", "nullable", "collation")))
    if len(set(word_ids)) != 1:
        raise ProbeFailure("inverse/docword word-column identities differ")
    if len(set(word_metadata)) != 1:
        raise ProbeFailure("inverse/docword word-column metadata differs")
    return {"verified": True, "doc_id_column_id": expected_id,
            "inverse_table_id": inverse["id"], "docword_table_id": docword["id"],
            "mapping_table_ids": [aux["id"] for aux in families
                                  if aux["index_type"] in MAPPING_TYPES],
            "doc_id_type": expected_type if mode == "direct" else VARCHAR_TYPE}


def verify_aux_structure(client: Client, db: str, mode: str,
                         scenarios: tuple[Scenario, Scenario] = (SIGNED, UNSIGNED)) -> dict[str, Any]:
    result: dict[str, Any] = {
        "mode": mode, "verified": False, "scope": "persisted_schema_only",
        "index_used": "unverified", "query_routing_verified": False, "tables": [],
    }
    try:
        if len(scenarios) != 2 or len({scenario.table for scenario in scenarios}) != 2:
            raise ProbeFailure("catalog inspection requires two distinct owned probe tables")
        for scenario in scenarios:
            rows = catalog_query(client,
                "SELECT b.table_id FROM oceanbase.__all_database d "
                "JOIN oceanbase.__all_table b ON b.database_id=d.database_id "
                f"WHERE d.database_name={sql_text(db)} AND b.table_name={sql_text(scenario.table)}")
            if len(rows) != 1 or len(rows[0]) != 1:
                raise ProbeFailure("successful base catalog read is empty, ambiguous or malformed")
            base_id = catalog_integer(rows[0][0], "base table ID")
            base_columns = read_catalog_columns(client, base_id)
            # Read every child, including every mapping type; never select only FTS pairs.
            rows = catalog_query(client,
                "SELECT table_id,index_type,index_status,table_name FROM oceanbase.__all_table "
                f"WHERE data_table_id={base_id} ORDER BY table_id")
            if not rows:
                raise ProbeFailure("auxiliary catalog returned no rows after successful CREATE")
            auxiliaries = []
            for row in rows:
                if len(row) != 4:
                    raise ProbeFailure("successful auxiliary catalog read has an unexpected shape")
                aux = {"id": catalog_integer(row[0], "auxiliary table ID"),
                       "index_type": catalog_integer(row[1], "index type"),
                       "status": catalog_integer(row[2], "index status"), "name": row[3]}
                if aux["index_type"] in {13, 14}:
                    aux["columns"] = read_catalog_columns(client, aux["id"])
                auxiliaries.append(aux)
            result["tables"].append({"table": scenario.table, "base_table_id": base_id,
                "base_columns": base_columns, "auxiliaries": auxiliaries,
                **check_persisted_family(mode, UINT_TYPE if scenario.unsigned else INT_TYPE,
                                         base_columns, auxiliaries)})
        result["verified"] = True
        result["reason"] = "persisted schema verified; query routing still requires independent evidence"
    except CoverageBoundary as exc:
        result["reason"] = str(exc)
    return result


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
        report["query_route"] = verify_query_routes(client, mode, report["aux_structure"],
            [scenario.get("route_witness", {}) for scenario in report["scenarios"]])
        if mode == "direct" and not report["query_route"]["query_routing_verified"]:
            raise CoverageBoundary(report["query_route"]["reason"])
        report["semantic_only"] = mode != "direct"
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
