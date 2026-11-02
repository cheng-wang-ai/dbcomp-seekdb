#!/usr/bin/env python3
"""CI-only runtime proof for AI completion max_concurrency (no remote network)."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import NamedTuple


ROWS = 24
NAME_RE = re.compile(r"^[a-z]+_[0-9a-f]{16}$")
DB_RE = re.compile(r"^ai_mc_probe_[0-9a-f]{16}$")
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
ORDINARY_SUFFIX_PROMPT = "ordinary-suffix Return exactly one valid JSON value."


class ProbeHTTPServer(ThreadingHTTPServer):
    request_queue_size = 128


def sql_literal(value: str) -> str:
    return f"CONVERT(UNHEX('{value.encode('utf-8').hex().upper()}') USING utf8mb4)"


def sql_identifier(value: str) -> str:
    return f"`{value.replace('`', '``')}`"


def parse_rows(stdout: str) -> list[list[str]]:
    return [line.split("\t") for line in stdout.splitlines()]


class Owned(NamedTuple):
    database: str
    model: str
    endpoint: str
    token: str


class Tracker:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with getattr(self, "lock", threading.Lock()):
            self.active = self.peak = self.request_count = 0
            self.completion_order: list[str] = []

    def begin(self, prompt: str) -> None:
        with self.lock:
            self.active += 1
            self.request_count += 1
            self.peak = max(self.peak, self.active)

    def end(self, prompt: str) -> None:
        with self.lock:
            self.active -= 1
            self.completion_order.append(prompt)

    def snapshot(self) -> dict:
        with self.lock:
            return {"request_count": self.request_count, "peak": self.peak,
                    "completion_order": list(self.completion_order)}


class Client:
    def __init__(self, executable: Path, host: str, port: int, user: str,
                 timeout: int) -> None:
        if host not in LOCAL_HOSTS:
            raise ValueError("only a localhost database is permitted")
        if not 1 <= port <= 65535:
            raise ValueError("port must be in 1..65535")
        if not re.fullmatch(r"[A-Za-z0-9_.@%+-]+", user):
            raise ValueError("unsafe database user")
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise ValueError(f"obclient is not executable: {executable}")
        self.command = [str(executable), "--no-defaults", f"-h{host}", f"-P{port}",
                        f"-u{user}", "-N", "-s", "-A",
                        "--default-character-set=utf8mb4"]
        self.timeout = timeout

    def run(self, sql: str, *, check: bool = True) -> dict:
        proc = subprocess.run(self.command + ["-e", sql], text=True,
                              capture_output=True, timeout=self.timeout,
                              check=False, env={"LC_ALL": "C.UTF-8"})
        result = {"ok": proc.returncode == 0, "rows": parse_rows(proc.stdout),
                  "returncode": proc.returncode}
        if proc.returncode:
            result["error"] = " ".join(proc.stderr.split())[:300]
            if check:
                raise RuntimeError(result["error"])
        return result


def handler_for(tracker: Tracker):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, _format, *_args):
            return

        def do_POST(self):
            try:
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                body = json.loads(raw.decode("utf-8"))
                prompt = body["messages"][-1]["content"]
                if not isinstance(prompt, str):
                    raise ValueError("prompt is not text")
            except (KeyError, ValueError, TypeError, json.JSONDecodeError, UnicodeError):
                self.send_error(400)
                return
            tracker.begin(prompt)
            ended = False
            try:
                match = re.search(r"(\d+)$", prompt)
                number = int(match.group(1)) if match else 0
                time.sleep(0.025 + (7 - number % 7) * 0.012)
                payload = json.dumps({"choices": [{"message": {
                    "content": f"reply:{prompt}"}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                tracker.end(prompt)
                ended = True
                self.wfile.write(payload)
            finally:
                if not ended:
                    tracker.end(prompt)

    return Handler


def validate_owned(owned: Owned) -> None:
    if not DB_RE.fullmatch(owned.database):
        raise ValueError("unsafe probe database name")
    if not NAME_RE.fullmatch(owned.model) or not NAME_RE.fullmatch(owned.endpoint):
        raise ValueError("unsafe probe object name")
    if not re.fullmatch(r"[0-9a-f]{16}", owned.token):
        raise ValueError("unsafe probe token")


def cleanup(client: Client, owned: Owned, endpoint_created: bool,
            model_created: bool, database_created: bool) -> dict:
    validate_owned(owned)
    steps = {}

    def attempt(label: str, sql: str) -> dict:
        try:
            result = client.run(sql, check=False)
            steps[label] = bool(result.get("ok"))
            return result
        except Exception:
            steps[label] = False
            return {"ok": False, "rows": []}

    if endpoint_created:
        attempt("drop_endpoint", "CALL DBMS_AI_SERVICE.DROP_AI_MODEL_ENDPOINT"
                f"({sql_literal(owned.endpoint)})")
    if model_created:
        attempt("drop_model", f"CALL DBMS_AI_SERVICE.DROP_AI_MODEL({sql_literal(owned.model)})")
    if database_created:
        marker = attempt("verify_marker", f"SELECT token FROM `{owned.database}`.probe_marker")
        if marker["ok"] and marker["rows"] == [[owned.token]]:
            attempt("drop_database", f"DROP DATABASE `{owned.database}`")
        else:
            steps["verify_marker"] = False
    return {"ok": all(steps.values()), "steps": steps}


def alter_cap(client: Client, endpoint: str, value) -> dict:
    config = json.dumps({"max_concurrency": value}, separators=(",", ":"))
    return client.run("CALL DBMS_AI_SERVICE.ALTER_AI_MODEL_ENDPOINT"
                      f"({sql_literal(endpoint)},{sql_literal(config)})", check=False)


def read_cap(client: Client, endpoint: str) -> int:
    result = client.run("SELECT MAX_CONCURRENCY FROM oceanbase.DBA_OB_AI_MODEL_ENDPOINTS "
                        f"WHERE ENDPOINT_NAME={sql_literal(endpoint)}")
    if len(result["rows"]) != 1 or len(result["rows"][0]) != 1:
        raise RuntimeError("endpoint concurrency view returned an unexpected shape")
    return int(result["rows"][0][0])


def validate_result_rows(rows: list[list[str]]) -> tuple[bool, dict | None]:
    if len(rows) != ROWS:
        return False, {"reason": "wrong_row_count", "count": len(rows)}
    for index, row in enumerate(rows, 1):
        if len(row) != 2 or row[0] != str(index):
            return False, {"reason": "wrong_row_shape_or_id", "row": index}
        # call_completion[_vector] uses ObJsonBase::print(buf, 0); the second
        # argument is is_quoted=false, so SQL returns exact unquoted text.
        if row[1] != f"reply:probe-{index:03d}":
            return False, {"reason": "response_format_or_value_mismatch",
                           "row": index, "expected_format": "plain_text"}
    return True, None


def classify_peak(peak: int, cap: int) -> str:
    if peak > cap:
        return "failed"
    if peak == cap:
        return "passed"
    return "inconclusive"


def run_batch(client: Client, owned: Owned, tracker: Tracker, cap: int) -> dict:
    tracker.reset()
    result = client.run(f"SELECT id,AI_COMPLETE({sql_literal(owned.model)},prompt) "
                        f"FROM `{owned.database}`.probe_inputs ORDER BY id")
    stats = tracker.snapshot()
    mapping_ok, mapping_diagnostic = validate_result_rows(result["rows"])
    count_ok = stats["request_count"] == ROWS
    if not mapping_ok or not count_ok:
        status = "failed"
    else:
        status = classify_peak(stats["peak"], cap)
    return {"status": status, "cap": cap,
            "observed_peak_active_handlers_until_response_ready": stats["peak"],
            "exercised_configured_bound": stats["peak"] == cap,
            "expected_response_format": "plain_text",
            "request_count": stats["request_count"], "mapping_ok": mapping_ok,
            "mapping_diagnostic": mapping_diagnostic,
            "varied_completion_order": stats["completion_order"] !=
            [f"probe-{i:03d}" for i in range(1, ROWS + 1)]}


def run_ordinary_suffix_echo(client: Client, owned: Owned, tracker: Tracker) -> bool:
    before = tracker.snapshot()["request_count"]
    result = client.run(
        f"SELECT AI_COMPLETE({sql_literal(owned.model)},"
        f"{sql_literal(ORDINARY_SUFFIX_PROMPT)})")
    after = tracker.snapshot()["request_count"]
    return (result.get("rows") == [[f"reply:{ORDINARY_SUFFIX_PROMPT}"]]
            and after - before == 1)


def run_nested_transaction_regression(client: Client, database: str) -> list[int]:
    if not DB_RE.fullmatch(database):
        raise ValueError("unsafe probe database name")
    parent = "fk_parent"
    child = "fk_child"
    sql = (
        f"USE `{database}`;"
        f"CREATE TABLE {parent}(id INT PRIMARY KEY);"
        f"CREATE TABLE {child}(id INT PRIMARY KEY,parent_id INT,"
        f"CONSTRAINT fk_probe_parent FOREIGN KEY(parent_id) REFERENCES {parent}(id) "
        "ON UPDATE CASCADE ON DELETE CASCADE);"
        f"INSERT INTO {parent} VALUES(1),(2);"
        f"INSERT INTO {child} VALUES(10,1),(20,2);"
        "START TRANSACTION;"
        f"UPDATE {parent} SET id=3 WHERE id=1;"
        f"SELECT parent_id FROM {child} WHERE id=10;"
        "ROLLBACK;"
        f"SELECT parent_id FROM {child} WHERE id=10;"
        "START TRANSACTION;"
        f"DELETE FROM {parent} WHERE id=2;"
        f"SELECT COUNT(*) FROM {child} WHERE id=20;"
        "COMMIT;"
        f"SELECT COUNT(*) FROM {child} WHERE id=20;"
        f"SELECT COUNT(*) FROM {parent} WHERE id=2"
    )
    rows = client.run(sql)["rows"]
    if len(rows) != 5 or any(len(row) != 1 for row in rows):
        raise RuntimeError("nested transaction regression returned an unexpected shape")
    try:
        return [int(row[0]) for row in rows]
    except ValueError as exc:
        raise RuntimeError("nested transaction regression returned a non-integer") from exc


def run_vector_update_regression(client: Client, database: str, restart=None) -> dict:
    if not DB_RE.fullmatch(database):
        raise ValueError("unsafe probe database name")
    table = f"{sql_identifier(database)}.{sql_identifier('vector_update_regression')}"
    report = {"status": "failed", "stages": [], "duplicate_primary_key_1062": False,
              "duplicate_unique_key_1062": False,
              "rollback_restored": False, "delete_rollback_restored": False,
              "recovery_restored": False,
              "cleanup": False}

    def stage(name: str, update: str, value_check: str, ann_sql: str,
              expected_ann: list[list[str]]) -> bool:
        update_result = client.run(update, check=False)
        value_result = client.run(value_check, check=False)
        ann_result = client.run(ann_sql, check=False)
        passed = (update_result.get("ok") and value_result.get("ok")
                  and value_result.get("rows") == [["1"]]
                  and ann_result.get("ok") and ann_result.get("rows") == expected_ann)
        report["stages"].append({"name": name, "passed": bool(passed),
                                 "update_ok": bool(update_result.get("ok")),
                                 "value_rows": value_result.get("rows", []),
                                 "ann_rows": ann_result.get("rows", [])})
        return bool(passed)

    try:
        created = client.run(
            f"CREATE TABLE {table}(id INT PRIMARY KEY,u INT UNIQUE,v VECTOR(4))", check=False)
        inserted = client.run(
            f"INSERT INTO {table} VALUES(1,10,'[0,0,0,0]'),(2,20,'[10,0,0,0]'),"
            "(3,30,'[20,0,0,0]')", check=False)
        indexed = client.run(
            f"CREATE VECTOR INDEX idx_vector_regression ON {table}(v) "
            "WITH(distance=l2,type=hnsw,lib=vsag,m=10,ef_construction=12,ef_search=40)",
            check=False)
        setup_ok = all(item.get("ok") for item in (created, inserted, indexed))
        report["setup"] = bool(setup_ok)
        if not setup_ok:
            report["failure_stage"] = "setup"
            return report
        stages_ok = setup_ok
        stages_ok = stage(
            "insert_after_index", f"INSERT INTO {table} VALUES(4,40,'[4,0,0,0]')",
            f"SELECT v=[4,0,0,0] FROM {table} WHERE id=4",
            f"SELECT id FROM {table} WHERE v IS NOT NULL "
            "ORDER BY l2_distance(v,[4,0,0,0]) APPROXIMATE LIMIT 1", [["4"]]) and stages_ok
        for name, value in (("vector_30", "[30,0,0,0]"),
                            ("vector_5", "[5,0,0,0]")):
            stages_ok = stage(
                name, f"UPDATE {table} SET v={value} WHERE id=2",
                f"SELECT v={value} FROM {table} WHERE id=2",
                f"SELECT id FROM {table} WHERE v IS NOT NULL "
                f"ORDER BY l2_distance(v,{value}) APPROXIMATE LIMIT 1", [["2"]]) and stages_ok
        stages_ok = stage(
            "null", f"UPDATE {table} SET v=NULL WHERE id=2",
            f"SELECT v IS NULL FROM {table} WHERE id=2",
            f"SELECT id FROM {table} WHERE v IS NOT NULL "
            "ORDER BY l2_distance(v,[0,0,0,0]) APPROXIMATE LIMIT 3",
            [["1"], ["4"], ["3"]]) and stages_ok
        stages_ok = stage(
            "vector_1", f"UPDATE {table} SET v=[1,0,0,0] WHERE id=2",
            f"SELECT v=[1,0,0,0] FROM {table} WHERE id=2",
            f"SELECT id FROM {table} WHERE v IS NOT NULL "
            "ORDER BY l2_distance(v,[1,0,0,0]) APPROXIMATE LIMIT 1", [["2"]]) and stages_ok
        rollback = client.run(
            f"START TRANSACTION;UPDATE {table} SET v=[40,0,0,0] WHERE id=2;"
            f"SELECT v=[40,0,0,0] FROM {table} WHERE id=2;ROLLBACK;"
            f"SELECT v=[1,0,0,0] FROM {table} WHERE id=2;"
            f"SELECT id FROM {table} WHERE v IS NOT NULL "
            "ORDER BY l2_distance(v,[1,0,0,0]) APPROXIMATE LIMIT 1", check=False)
        report["rollback_restored"] = rollback.get("ok") and rollback.get("rows") == [
            ["1"], ["1"], ["2"]]
        report["rollback_rows"] = rollback.get("rows", [])
        key_update = client.run(
            f"UPDATE {table} SET id=5 WHERE id=2;"
            f"SELECT COUNT(*)=0 FROM {table} WHERE id=2;"
            f"SELECT v=[1,0,0,0] FROM {table} WHERE id=5;"
            f"SELECT id FROM {table} WHERE v IS NOT NULL "
            "ORDER BY l2_distance(v,[1,0,0,0]) APPROXIMATE LIMIT 1", check=False)
        report["primary_key_update_rows"] = key_update.get("rows", [])
        report["primary_key_update"] = (
            key_update.get("ok") and key_update.get("rows") == [["1"], ["1"], ["5"]])
        duplicate_primary = client.run(
            f"INSERT INTO {table} VALUES(5,50,'[2,0,0,0]')", check=False)
        duplicate_unique = client.run(
            f"INSERT INTO {table} VALUES(6,20,'[2,0,0,0]')", check=False)
        report["duplicate_primary_key_1062"] = (
            not duplicate_primary.get("ok")
            and re.search(r"\bERROR\s+1062\b",
                          duplicate_primary.get("error", "")) is not None)
        report["duplicate_unique_key_1062"] = (
            not duplicate_unique.get("ok")
            and re.search(r"\bERROR\s+1062\b",
                          duplicate_unique.get("error", "")) is not None)
        report["duplicate_primary_error"] = duplicate_primary.get("error", "")[:300]
        report["duplicate_unique_error"] = duplicate_unique.get("error", "")[:300]
        delete_rollback = client.run(
            f"START TRANSACTION;DELETE FROM {table} WHERE id=5;"
            f"SELECT COUNT(*)=0 FROM {table} WHERE id=5;"
            f"SELECT id FROM {table} WHERE v IS NOT NULL "
            "ORDER BY l2_distance(v,[0,0,0,0]) APPROXIMATE LIMIT 3;ROLLBACK;"
            f"SELECT v=[1,0,0,0] FROM {table} WHERE id=5;"
            f"SELECT id FROM {table} WHERE v IS NOT NULL "
            "ORDER BY l2_distance(v,[1,0,0,0]) APPROXIMATE LIMIT 1", check=False)
        report["delete_rollback_rows"] = delete_rollback.get("rows", [])
        report["delete_rollback_restored"] = (
            delete_rollback.get("ok")
            and delete_rollback.get("rows") == [["1"], ["1"], ["4"], ["3"], ["1"], ["5"]])
        delete_ok = stage(
            "delete", f"DELETE FROM {table} WHERE id=5",
            f"SELECT COUNT(*)=0 FROM {table} WHERE id=5",
            f"SELECT id FROM {table} WHERE v IS NOT NULL "
            "ORDER BY l2_distance(v,[0,0,0,0]) APPROXIMATE LIMIT 3",
            [["1"], ["4"], ["3"]])
        restart_result = {"ok": False, "error": "restart callback missing"}
        if restart is not None:
            restart_result = restart()
        recovery = client.run(
            f"SELECT v=[4,0,0,0] FROM {table} WHERE id=4;"
            f"SELECT id FROM {table} WHERE v IS NOT NULL "
            "ORDER BY l2_distance(v,[0,0,0,0]) APPROXIMATE LIMIT 3", check=False)
        report["restart"] = restart_result
        report["recovery_rows"] = recovery.get("rows", [])
        report["recovery_restored"] = (
            restart_result.get("ok") and recovery.get("ok")
            and recovery.get("rows") == [["1"], ["1"], ["4"], ["3"]])
        if (stages_ok and report["rollback_restored"]
                and report["primary_key_update"]
                and report["duplicate_primary_key_1062"]
                and report["duplicate_unique_key_1062"]
                and report["delete_rollback_restored"] and delete_ok
                and report["recovery_restored"]):
            report["status"] = "passed"
    except Exception as exc:
        report["error"] = str(exc)[:300]
    finally:
        try:
            dropped = client.run(f"DROP TABLE IF EXISTS {table}", check=False)
            report["cleanup"] = bool(dropped.get("ok"))
        except Exception:
            report["cleanup"] = False
        if not report["cleanup"]:
            report["status"] = "failed"
    return report


def restart_owned_instance(args, read_pid=None, read_exe=None,
                           run_command=subprocess.run) -> dict:
    if args.host not in LOCAL_HOSTS or args.user != "root" or args.base_dir.is_symlink():
        raise RuntimeError("owned restart requires loopback root and a non-symlink base-dir")
    base_dir = args.base_dir.resolve(strict=True)
    repo_root = Path(__file__).resolve().parents[3]
    diagnostics_path = repo_root / "tools" / "build-runtime" / "ai-case-diagnostics.py"
    sdb = repo_root / ".github" / "script" / "seekdb" / "sdb.py"
    if read_pid is None:
        spec = importlib.util.spec_from_file_location("ai_case_diagnostics", diagnostics_path)
        diagnostics = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(diagnostics)
        read_pid = diagnostics.read_owned_pid
    old_pid = read_pid(base_dir)
    if read_exe is None:
        read_exe = lambda pid: Path(os.readlink(f"/proc/{pid}/exe")).resolve(strict=True)
    binary = read_exe(old_pid)
    marker_path = base_dir / ".sdb-instance"
    if marker_path.is_symlink():
        raise RuntimeError("owned instance marker must not be a symbolic link")
    marker = marker_path.read_text(encoding="utf-8").splitlines()
    if len(marker) != 2 or marker[0] != "seekdb-instance-v1":
        raise RuntimeError("invalid owned instance marker")
    if Path(marker[1]).resolve(strict=True) != binary:
        raise RuntimeError("owned instance marker changed after process proof")
    common = {"text": True, "capture_output": True, "check": False, "timeout": 180}
    commands = [
        [sys.executable, str(sdb), "stop", "--base-dir", str(base_dir),
         "--require-match"],
        [sys.executable, str(sdb), "start", "--binary", str(binary), "--base-dir",
         str(base_dir), "--port", str(args.port), "--log-level", "WDIAG",
         "--parameter", "memory_budget=2G", "--parameter", "datafile_size=2G",
         "--parameter", "log_disk_size=2G", "--parameter", "cpu_count=2",
         "--parameter", "syslog_level=WDIAG", "--parameter", "enable_async_syslog=false"],
        [sys.executable, str(sdb), "wait-ready", "--client", str(args.obclient),
         "--base-dir", str(base_dir), "--host", args.host, "--port", str(args.port),
         "--user", args.user, "--timeout", "90"],
    ]
    for command in commands:
        result = run_command(command, **common)
        if result.returncode:
            raise RuntimeError("owned instance restart command failed")
    new_pid = read_pid(base_dir)
    if new_pid == old_pid:
        raise RuntimeError("owned instance did not acquire a new pid")
    if read_exe(new_pid) != binary:
        raise RuntimeError("restarted process executable does not match pinned binary")
    return {"ok": True, "old_pid": old_pid, "new_pid": new_pid}


def run_companion_visibility(client: Client, owned: Owned) -> tuple[dict, bool]:
    validate_owned(owned)
    table = "companion_visibility"
    table_ref = f"{sql_identifier(owned.database)}.{sql_identifier(table)}"
    created = client.run(
        f"CREATE TABLE {table_ref}(id INT PRIMARY KEY,content VARCHAR(64),"
        f"result VARCHAR(400) AI COLUMN (AI_COMPLETE('{owned.model}',content)) "
        "WITH (sync_mode='async',max_retries=0))", check=False)
    report = {"status": "failed", "table_created": bool(created.get("ok"))}
    if not report["table_created"]:
        report["failure_stage"] = "create_table"
        return report, False
    metadata = client.run(
        "SELECT a.table_id,c.column_name FROM oceanbase.__all_ai_column a "
        "JOIN oceanbase.__all_table t ON t.table_id=a.table_id "
        "JOIN oceanbase.__all_database d ON d.database_id=t.database_id "
        "JOIN oceanbase.__all_column c ON c.table_id=a.table_id AND c.column_id IN "
        "(a.state_column_id,a.request_column_id,a.result_spec_column_id) "
        f"WHERE d.database_name={sql_literal(owned.database)} "
        f"AND t.table_name={sql_literal(table)} ORDER BY c.column_id", check=False)
    rows = metadata.get("rows", [])
    try:
        table_ids = {int(row[0]) for row in rows}
    except (ValueError, TypeError, IndexError):
        table_ids = set()
    if (not metadata.get("ok") or len(rows) != 3 or any(len(row) != 2 for row in rows)
            or len(table_ids) != 1 or next(iter(table_ids), 0) <= 0):
        report["failure_stage"] = "companion_metadata"
        return report, True
    report["table_id"] = next(iter(table_ids))
    visible = client.run(f"SELECT content FROM {table_ref} LIMIT 0", check=False)
    select_results = [client.run(
        f"SELECT {sql_identifier(row[1])} FROM {table_ref} LIMIT 0", check=False) for row in rows]
    update_results = [client.run(
        f"UPDATE {table_ref} SET {sql_identifier(row[1])}=NULL", check=False) for row in rows]

    def denied_1054(result: dict) -> bool:
        return (not result.get("ok")
                and re.search(r"\bERROR\s+1054\b", result.get("error", "")) is not None)

    report.update({"metadata_count": len(rows),
                   "visible_select_ok": bool(visible.get("ok")),
                   "select_denied_1054": sum(map(denied_1054, select_results)),
                   "update_denied_1054": sum(map(denied_1054, update_results))})
    if (report["visible_select_ok"] and report["select_denied_1054"] == 3
            and report["update_denied_1054"] == 3):
        report["status"] = "passed"
    else:
        report["failure_stage"] = "ordinary_visibility"
    return report, True


def cleanup_companion_visibility(client: Client, owned: Owned, table_id) -> dict:
    validate_owned(owned)
    try:
        dropped = client.run(
            "SET @dbcomp_prev_rb=@@SESSION.recyclebin;"
            "SET SESSION recyclebin=OFF;"
            f"DROP TABLE IF EXISTS {sql_identifier(owned.database)}."
            f"{sql_identifier('companion_visibility')};"
            "SET SESSION recyclebin=@dbcomp_prev_rb;"
            "SELECT @@SESSION.recyclebin=@dbcomp_prev_rb", check=False)
        verified = ({"ok": False, "rows": []} if not isinstance(table_id, int) or table_id <= 0
                    else client.run("SELECT COUNT(*) FROM oceanbase.__all_ai_column "
                                    f"WHERE table_id={table_id}", check=False))
    except Exception:
        dropped = {"ok": False}
        verified = {"ok": False, "rows": []}
    return {"drop_table": bool(dropped.get("ok")),
            "session_recyclebin_restored": dropped.get("rows") == [["1"]],
            "metadata_absent": verified.get("ok") and verified.get("rows") == [["0"]]}


def execute(args) -> dict:
    token = secrets.token_hex(8)
    owned = Owned(f"ai_mc_probe_{token}", f"aimc_{token}", f"aiep_{token}", token)
    validate_owned(owned)
    client = Client(args.obclient.resolve(), args.host, args.port, args.user, args.timeout)
    tracker = Tracker()
    server = ProbeHTTPServer(("127.0.0.1", 0), handler_for(tracker))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    database_created = model_created = endpoint_created = False
    thread.start()
    report = {"status": "failed", "rows": ROWS, "limits": [1, 1024],
              "nested_transaction_regression": None,
              "vector_update_regression": {"status": "not_run"},
              "ordinary_suffix_echo": False,
              "companion_visibility": {"status": "not_run"}}
    try:
        client.run(f"CREATE DATABASE `{owned.database}`")
        marker_sql = (f"CREATE TABLE `{owned.database}`.probe_marker(token VARCHAR(16));"
                      f"INSERT INTO `{owned.database}`.probe_marker VALUES ({sql_literal(token)});"
                      f"CREATE TABLE `{owned.database}`.probe_inputs(id INT PRIMARY KEY,prompt VARCHAR(64));"
                      f"INSERT INTO `{owned.database}`.probe_inputs VALUES " + ",".join(
                          f"({i},{sql_literal(f'probe-{i:03d}')})" for i in range(1, ROWS + 1)))
        client.run(marker_sql)
        database_created = True
        model_cfg = json.dumps({"type": "completion", "model_name": "runtime-probe"},
                               separators=(",", ":"))
        client.run("CALL DBMS_AI_SERVICE.CREATE_AI_MODEL"
                   f"({sql_literal(owned.model)},{sql_literal(model_cfg)})")
        model_created = True
        endpoint_cfg = json.dumps({"ai_model_name": owned.model, "scope": "all",
                                   "url": f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                                   "access_key": "local-probe", "provider": "openai",
                                   "max_concurrency": 3}, separators=(",", ":"))
        client.run("CALL DBMS_AI_SERVICE.CREATE_AI_MODEL_ENDPOINT"
                   f"({sql_literal(owned.endpoint)},{sql_literal(endpoint_cfg)})")
        endpoint_created = True
        visibility, _ = run_companion_visibility(client, owned)
        visibility["http_request_count"] = tracker.snapshot()["request_count"]
        if visibility["http_request_count"] != 0:
            visibility["status"] = "failed"
            visibility["failure_stage"] = "unexpected_ai_request"
        report["companion_visibility"] = visibility
        report["ordinary_suffix_echo"] = run_ordinary_suffix_echo(client, owned, tracker)
        cap3 = run_batch(client, owned, tracker, 3)
        if not alter_cap(client, owned.endpoint, 7)["ok"] or read_cap(client, owned.endpoint) != 7:
            raise RuntimeError("failed to activate max_concurrency=7")
        cap7 = run_batch(client, owned, tracker, 7)
        invalid = {str(value): not alter_cap(client, owned.endpoint, value)["ok"]
                   for value in (0, 1025, "8")}
        preserved = read_cap(client, owned.endpoint) == 7
        nested = run_nested_transaction_regression(client, owned.database)
        nested_ok = nested == [3, 1, 0, 0, 0]
        vector_update = run_vector_update_regression(
            client, owned.database, lambda: restart_owned_instance(args))
        report.update({"batches": [cap3, cap7], "invalid_rejected": invalid,
                       "invalid_preserved_7": preserved,
                       "nested_transaction_regression": nested,
                       "vector_update_regression": vector_update})
        if (any(batch["status"] == "failed" for batch in (cap3, cap7))
                or visibility["status"] != "passed"
                or not report["ordinary_suffix_echo"]
                or not all(invalid.values()) or not preserved or not nested_ok
                or vector_update["status"] != "passed"):
            report["status"] = "failed"
        elif any(batch["status"] == "inconclusive" for batch in (cap3, cap7)):
            report["status"] = "inconclusive"
        else:
            report["status"] = "passed"
    except Exception as exc:
        report["error"] = str(exc)[:400]
    finally:
        if database_created:
            report["companion_visibility"]["cleanup"] = cleanup_companion_visibility(
                client, owned, report["companion_visibility"].get("table_id"))
            if not all(report["companion_visibility"]["cleanup"].values()):
                report["status"] = "failed"
        else:
            report["companion_visibility"]["cleanup"] = {"required": False}
        cleanup_result = cleanup(client, owned, endpoint_created, model_created,
                                 database_created)
        report["cleanup"] = cleanup_result
        if not cleanup_result["ok"]:
            report["status"] = "failed"
            report["cleanup_error"] = "one or more owned resources were not cleaned up"
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    return report


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--obclient", required=True, type=Path)
    parser.add_argument("--host", default="127.0.0.1", choices=sorted(LOCAL_HOSTS))
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--base-dir", required=True, type=Path)
    parser.add_argument("--user", default="root")
    parser.add_argument("--timeout", default=90, type=int,
                        help="per-obclient timeout seconds (default: 90)")
    return parser.parse_args(argv)


def main() -> int:
    try:
        report = execute(parse_args())
    except (ValueError, OSError) as exc:
        report = {"status": "failed", "error": str(exc)}
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return {"passed": 0, "failed": 1, "inconclusive": 2}[report["status"]]


if __name__ == "__main__":
    sys.exit(main())
