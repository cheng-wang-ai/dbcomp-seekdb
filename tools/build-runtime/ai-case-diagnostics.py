#!/usr/bin/env python3
"""Capture a bounded, non-sensitive snapshot of a stalled AI mysqltest case."""

import argparse
import json
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

MARKER_HEADER = "seekdb-instance-v1"
MAX_THREADS = 128
MAX_PROC_BYTES = 2048
MAX_OUTPUT_BYTES = 2 * 1024 * 1024
MAX_TYPED_OUTPUT_BYTES = 64 * 1024
MAX_MOCK_EVENTS = 32
MAX_MOCK_BYTES = 256 * 1024
GROUP_TERM_GRACE = 0.25
SQL_OPERATIONS = ("COMMIT", "SELECT", "UPDATE", "ALTER", "INSERT", "DELETE")
CHILDREN = set()
EARLY_SAMPLE_DELAYS = (2.0, 4.0, 6.0)
MOCK_ROOT = Path("/tmp")
CASE_DIAGNOSTICS = {
    "ai_column.ai_column_t1_dml": {
        "database": "ai_column_p0_t1", "table": "docs", "port": 19121,
        "row_sql": ("SELECT id,IF(tags IS NULL,'NULL',JSON_TYPE(tags)),"
                    "LEFT(CAST(tags AS CHAR),4096) FROM ai_column_p0_t1.docs "
                    "ORDER BY id LIMIT 32"),
    },
    "ai_column.ai_column_vector_index": {
        "database": "ai_column_p0_vector", "table": "docs", "port": 19123,
        "row_sql": ("SELECT id,emb IS NULL,LEFT(CAST(emb AS CHAR),4096) "
                    "FROM ai_column_p0_vector.docs ORDER BY id LIMIT 32"),
    },
}


def processlist_sql():
    operation = (
        "CASE SUBSTRING_INDEX(UPPER(TRIM(INFO)),' ',1) "
        + " ".join("WHEN '{0}' THEN '{0}'".format(item) for item in SQL_OPERATIONS)
        + " ELSE 'OTHER' END AS SQL_OPERATION"
    )
    fields = ("ID,COMMAND,TIME,STATE,{},SQL_ID,TRANS_ID,THREAD_ID,TRACE_ID,TRANS_STATE"
              .format(operation))
    return ("SELECT {} FROM oceanbase.V$OB_PROCESSLIST "
            "WHERE ID <> CONNECTION_ID() AND COMMAND <> 'Sleep' ORDER BY ID".format(fields))


def read_owned_pid(base_dir):
    marker = base_dir / ".sdb-instance"
    pid_file = base_dir / "run" / "seekdb.pid"
    if marker.is_symlink() or pid_file.is_symlink():
        raise RuntimeError("instance metadata must not be symbolic links")
    lines = marker.read_text(encoding="utf-8").splitlines()
    if len(lines) != 2 or lines[0] != MARKER_HEADER:
        raise RuntimeError("invalid instance marker")
    binary = Path(lines[1]).resolve(strict=True)
    pid = int(pid_file.read_text(encoding="utf-8").strip())
    if pid <= 0:
        raise RuntimeError("invalid seekdb pid")
    proc = Path("/proc") / str(pid)
    if Path(os.readlink(str(proc / "exe"))).resolve() != binary:
        raise RuntimeError("seekdb pid executable does not match instance marker")
    arguments = (proc / "cmdline").read_bytes().split(b"\0")
    expected = "--base-dir={}".format(base_dir).encode()
    if expected not in arguments:
        raise RuntimeError("seekdb pid does not belong to the requested base-dir")
    return pid


def stop_process(process):
    def group_exists():
        try:
            os.killpg(process.pid, 0)
            return True
        except ProcessLookupError:
            return False

    if group_exists():
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + GROUP_TERM_GRACE
        while group_exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        if group_exists():
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=2)


def run_bounded(command, timeout, limit=MAX_OUTPUT_BYTES):
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, start_new_session=True)
    CHILDREN.add(process)
    try:
        try:
            output, _ = process.communicate(timeout=timeout)
            status = "complete"
        except subprocess.TimeoutExpired:
            stop_process(process)
            try:
                output, _ = process.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                if process.stdout is not None:
                    process.stdout.close()
                output = ""
            status = "timeout"
        return {"status": status, "exit": process.returncode,
                "output": (output or "")[-limit:]}
    finally:
        stop_process(process)
        CHILDREN.discard(process)


def capture_processlist(args, destination):
    command = [args.client, "-h", args.host, "-P", str(args.port),
               "-u{}".format(args.user), "-A", "-N", "-B", "-s", "-e",
               processlist_sql()]
    result = run_bounded(command, 10, 256 * 1024)
    (destination / "processlist.tsv").write_text(result.pop("output"), encoding="utf-8")
    return result


def task_sql(database, table):
    return (
        "SELECT task.table_id,task.column_id,task.state,task.retry_count,"
        "task.max_retries,task.staged_is_null,LEFT(task.staged_result,4096),"
        "LEFT(task.last_error,4096),LEFT(task.rowkey_predicate,512) "
        "FROM oceanbase.__all_ai_column_task task "
        "JOIN oceanbase.__all_table t ON t.table_id=task.table_id "
        "JOIN oceanbase.__all_database d ON d.database_id=t.database_id "
        "WHERE d.database_name='{}' AND t.table_name='{}' "
        "ORDER BY task.table_id,task.column_id,task.request_id LIMIT 32"
    ).format(database, table)


def metadata_sql(database, table):
    return (
        "SELECT meta.table_id,meta.column_id,meta.state_column_id,"
        "meta.request_column_id,meta.result_spec_column_id,meta.result_type,"
        "meta.vector_dim,meta.definition_version "
        "FROM oceanbase.__all_ai_column meta "
        "JOIN oceanbase.__all_table t ON t.table_id=meta.table_id "
        "JOIN oceanbase.__all_database d ON d.database_id=t.database_id "
        "WHERE d.database_name='{}' AND t.table_name='{}' "
        "ORDER BY meta.table_id,meta.column_id LIMIT 32"
    ).format(database, table)


def capture_fixed_sql(args, sql):
    command = [args.client, "-h", args.host, "-P", str(args.port),
               "-u{}".format(args.user), "-A", "-N", "-B", "-s", "-e", sql]
    return run_bounded(command, 10, MAX_TYPED_OUTPUT_BYTES)


def capture_mock_events(port):
    directory = MOCK_ROOT / "seekdb_ai_column_mock_{}".format(port)
    result = {"status": "unavailable", "events": []}
    directory_fd = None
    event_fd = None
    try:
        directory_fd = os.open(
            directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        directory_info = os.fstat(directory_fd)
        if (not stat.S_ISDIR(directory_info.st_mode)
                or directory_info.st_uid != os.getuid()):
            return result
        event_fd = os.open(
            "events.jsonl", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
        info = os.fstat(event_fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_size > MAX_MOCK_BYTES):
            return result
        chunks = []
        remaining = MAX_MOCK_BYTES + 1
        while remaining > 0:
            chunk = os.read(event_fd, min(64 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        payload = b"".join(chunks)
        if len(payload) > MAX_MOCK_BYTES:
            return result
        events = []
        for line in payload.decode("utf-8").splitlines():
            if len(events) >= MAX_MOCK_EVENTS:
                result["truncated"] = True
                break
            event = json.loads(line)
            if not isinstance(event, dict):
                continue
            safe = {}
            for key in ("path", "status", "attempt", "system", "user"):
                value = event.get(key)
                if isinstance(value, str):
                    safe[key] = value[:4096]
                elif key in ("status", "attempt") and isinstance(value, int):
                    safe[key] = value
            events.append(safe)
        result.update(status="complete", events=events)
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
        pass
    finally:
        if event_fd is not None:
            os.close(event_fd)
        if directory_fd is not None:
            os.close(directory_fd)
    return result


def capture_typed_case(args, destination, case_name, sample_name):
    config = CASE_DIAGNOSTICS[case_name]
    sample = destination / "typed-samples" / sample_name
    sample.mkdir(parents=True, exist_ok=True)
    row_result = capture_fixed_sql(args, config["row_sql"])
    task_result = capture_fixed_sql(args, task_sql(config["database"], config["table"]))
    metadata_result = capture_fixed_sql(
        args, metadata_sql(config["database"], config["table"]))
    status = {
        "case": case_name,
        "hidden_columns": "not queried; ordinary SQL visibility must remain denied",
        "rows": {key: value for key, value in row_result.items() if key != "output"},
        "tasks": {key: value for key, value in task_result.items() if key != "output"},
        "metadata": {key: value for key, value in metadata_result.items()
                     if key != "output"},
        "mock": capture_mock_events(config["port"]),
    }
    (sample / "rows.tsv").write_text(row_result["output"], encoding="utf-8")
    (sample / "tasks.tsv").write_text(task_result["output"], encoding="utf-8")
    (sample / "metadata.tsv").write_text(metadata_result["output"], encoding="utf-8")
    (sample / "status.json").write_text(
        json.dumps(status, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8")


def capture_proc(pid, destination):
    target = destination / "proc"
    target.mkdir()
    statuses = []
    task_root = Path("/proc") / str(pid) / "task"
    for task in sorted(task_root.iterdir(), key=lambda item: int(item.name))[:MAX_THREADS]:
        record = {"tid": int(task.name)}
        for name in ("comm", "wchan", "stack"):
            try:
                data = (task / name).read_bytes()[:MAX_PROC_BYTES]
                (target / "{}-{}.txt".format(task.name, name)).write_bytes(data)
                record[name] = "captured"
            except OSError as exc:
                record[name] = "unavailable: {}".format(exc)
        statuses.append(record)
    return {"threads_seen": len(list(task_root.iterdir())),
            "threads_captured": len(statuses), "details": statuses}


def terminate_children(_signum=None, _frame=None):
    for process in list(CHILDREN):
        stop_process(process)
    raise InterruptedError("diagnostic capture interrupted")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-dir", type=Path, required=True)
    parser.add_argument("--client", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--user", default="root")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--delay", type=float, default=120)
    parser.add_argument("--case-name")
    args = parser.parse_args(argv)
    old_term = signal.signal(signal.SIGTERM, terminate_children)
    old_int = signal.signal(signal.SIGINT, terminate_children)
    try:
        if args.delay < 0:
            raise ValueError("delay must not be negative")
        if args.host not in ("127.0.0.1", "localhost") or args.user != "root":
            raise ValueError("diagnostic SQL requires loopback root")
        if args.case_name is not None and args.case_name not in CASE_DIAGNOSTICS:
            raise ValueError("case is not allowlisted for typed diagnostics")
        args.output_dir.mkdir(parents=True, exist_ok=True)
        (args.output_dir / "status.json").write_text(
            json.dumps({"status": "waiting", "delay_seconds": args.delay}, sort_keys=True) + "\n",
            encoding="utf-8")
        base_dir = args.base_dir.resolve(strict=True)
        started = time.monotonic()
        if args.case_name is not None:
            for number, target in enumerate(EARLY_SAMPLE_DELAYS, 1):
                if target >= args.delay:
                    break
                time.sleep(max(0, target - (time.monotonic() - started)))
                read_owned_pid(base_dir)
                capture_typed_case(args, args.output_dir, args.case_name,
                                   "early-{}".format(number))
        time.sleep(max(0, args.delay - (time.monotonic() - started)))
        pid = read_owned_pid(base_dir)
        if args.case_name is not None:
            capture_typed_case(args, args.output_dir, args.case_name, "final")
        status = {"status": "captured", "server_pid": pid,
                  "processlist": capture_processlist(args, args.output_dir),
                  "proc": capture_proc(pid, args.output_dir),
                  "gdb": {"status": "not_run",
                          "reason": "ptrace could pause the server and change case behavior"}}
        (args.output_dir / "status.json").write_text(
            json.dumps(status, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return 0
    except InterruptedError:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        (args.output_dir / "status.json").write_text(
            json.dumps({"status": "cancelled"}, sort_keys=True) + "\n", encoding="utf-8")
        return 130
    except (OSError, RuntimeError, ValueError) as exc:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        (args.output_dir / "status.json").write_text(
            json.dumps({"status": "unavailable", "error": str(exc)}, sort_keys=True) + "\n",
            encoding="utf-8")
        return 0
    finally:
        for process in list(CHILDREN):
            stop_process(process)
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, old_int)


if __name__ == "__main__":
    sys.exit(main())
