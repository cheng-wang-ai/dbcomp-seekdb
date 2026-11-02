#!/usr/bin/env python3
"""Capture a bounded, non-sensitive snapshot of a stalled AI mysqltest case."""

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

MARKER_HEADER = "seekdb-instance-v1"
MAX_THREADS = 128
MAX_PROC_BYTES = 2048
MAX_OUTPUT_BYTES = 2 * 1024 * 1024
GROUP_TERM_GRACE = 0.25
SQL_OPERATIONS = ("COMMIT", "SELECT", "UPDATE", "ALTER", "INSERT", "DELETE")
CHILDREN = set()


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
    args = parser.parse_args(argv)
    old_term = signal.signal(signal.SIGTERM, terminate_children)
    old_int = signal.signal(signal.SIGINT, terminate_children)
    try:
        if args.delay < 0:
            raise ValueError("delay must not be negative")
        args.output_dir.mkdir(parents=True, exist_ok=True)
        (args.output_dir / "status.json").write_text(
            json.dumps({"status": "waiting", "delay_seconds": args.delay}, sort_keys=True) + "\n",
            encoding="utf-8")
        time.sleep(args.delay)
        base_dir = args.base_dir.resolve(strict=True)
        pid = read_owned_pid(base_dir)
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
