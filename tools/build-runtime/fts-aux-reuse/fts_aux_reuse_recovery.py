#!/usr/bin/env python3
"""Crash/restart recovery probe for FTS domain-to-docword physical reuse.

This probe is intentionally CI-only and fail-closed.  It will send SIGKILL only
to the seekdb process belonging to the exact ``RUNNER_TEMP`` FTS instance after
two complete /proc identity proofs.  A scenario is covered only when the domain
is readable while the docword child has a positive persisted DDL snapshot and
matching acquired-snapshot rows.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import signal
import stat
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Iterable


HERE = Path(__file__).resolve().parent
PROBE_PATH = HERE / "fts_aux_reuse_probe.py"
INSTANCE_MARKER = "seekdb-instance-v1"
START_PARAMETERS = ("memory_budget=2G", "datafile_size=2G", "log_disk_size=2G",
                    "cpu_count=2")
REQUIRED_FTS_FAMILY_TYPES = {"11", "12", "13", "14"}
MAX_POST_RESTART_LOG_BYTES = 32 * 1024 * 1024
PROCESSLIST_PROJECTION = (
    "SELECT ID,USER,HOST,DB,COMMAND,TIME,STATE,INFO FROM information_schema.PROCESSLIST")


def _load_probe() -> Any:
    spec = importlib.util.spec_from_file_location("fts_aux_reuse_probe_shared", PROBE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import aux probe: {PROBE_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


probe = _load_probe()


class CoverageBoundary(RuntimeError):
    pass


@dataclass(frozen=True)
class ProcessProof:
    pid: int
    uid: int
    executable: str
    executable_sha256: str
    cwd: str
    command: tuple[str, ...]
    start_ticks: int
    marker_sha256: str


@dataclass(frozen=True)
class BinaryPin:
    path: str
    sha256: str
    identity: tuple[int, int, int, int, int]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def binary_identity(path: Path) -> tuple[int, int, int, int, int]:
    info = path.stat(follow_symlinks=False)
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def pin_binary(path: Path) -> BinaryPin:
    identity = binary_identity(path)
    digest = sha256_file(path)
    if binary_identity(path) != identity:
        raise RuntimeError("seekdb binary changed while hashing")
    return BinaryPin(str(path), digest, identity)


def read_regular_text(path: Path) -> str:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or path.is_symlink():
        raise RuntimeError(f"expected a non-symlink regular file: {path}")
    return path.read_text(encoding="utf-8")


def expected_ci_base(runner_temp: Path) -> Path:
    return (runner_temp.resolve() / "seekdb-direct-runtime" / "fts-instance").resolve()


def validate_instance_paths(base_dir: Path, binary: Path, runner_temp: Path) -> tuple[Path, Path]:
    if base_dir.is_symlink() or binary.is_symlink():
        raise RuntimeError("base-dir and binary must not be symbolic links")
    base = base_dir.resolve(strict=True)
    executable = binary.resolve(strict=True)
    if base != expected_ci_base(runner_temp):
        raise RuntimeError("base-dir is not the exact RUNNER_TEMP FTS instance")
    marker = base / ".sdb-instance"
    lines = read_regular_text(marker).splitlines()
    if lines != [INSTANCE_MARKER, str(executable)]:
        raise RuntimeError("instance marker does not pin the requested binary")
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise RuntimeError("pinned seekdb binary is not executable")
    return base, executable


def _proc_stat_start_ticks(text: str) -> int:
    try:
        tail = text.rsplit(")", 1)[1].strip().split()
        value = int(tail[19])  # proc(5): field 22, with tail beginning at field 3.
    except (IndexError, ValueError) as exc:
        raise RuntimeError("invalid /proc stat payload") from exc
    if value <= 0:
        raise RuntimeError("invalid process start ticks")
    return value


def inspect_owned_process(base: Path, binary: Path, port: int,
                          proc_root: Path = Path("/proc"),
                          binary_pin: BinaryPin | None = None) -> ProcessProof:
    pid_path = base / "run" / "seekdb.pid"
    try:
        pid = int(read_regular_text(pid_path).strip())
    except ValueError as exc:
        raise RuntimeError("invalid seekdb pid file") from exc
    if pid <= 1:
        raise RuntimeError("unsafe seekdb pid")
    proc = proc_root / str(pid)
    try:
        proc_info = proc.stat()
        executable = (proc / "exe").resolve(strict=True)
        cwd = (proc / "cwd").resolve(strict=True)
        command = tuple(item.decode("utf-8", "strict") for item in
                        (proc / "cmdline").read_bytes().split(b"\0") if item)
        start_ticks = _proc_stat_start_ticks((proc / "stat").read_text(encoding="utf-8"))
    except (FileNotFoundError, PermissionError, UnicodeDecodeError, OSError) as exc:
        raise RuntimeError("cannot prove seekdb process identity") from exc
    expected_args = {f"--base-dir={base}", f"--port={port}"}
    if proc_info.st_uid != os.getuid():
        raise RuntimeError("seekdb process UID does not match the probe UID")
    if executable != binary or cwd != base or not expected_args.issubset(command):
        raise RuntimeError("seekdb process executable/cwd/cmdline does not match the instance")
    if binary_pin is None:
        binary_pin = pin_binary(binary)
    elif (binary_pin.path != str(binary) or binary_pin.identity != binary_identity(binary)):
        raise RuntimeError("pinned seekdb binary identity changed")
    marker = base / ".sdb-instance"
    marker_sha = sha256_file(marker)
    return ProcessProof(pid, proc_info.st_uid, str(executable), binary_pin.sha256,
                        str(cwd), command, start_ticks, marker_sha)


def kill_owned_process(first: ProcessProof, inspect_again: Callable[[], ProcessProof],
                       send_signal: Callable[[int, int], None] = os.kill,
                       process_exists: Callable[[int], bool] | None = None,
                       timeout: float = 20.0) -> ProcessProof:
    second = inspect_again()
    if first != second:
        raise RuntimeError("process identity changed before SIGKILL")
    send_signal(first.pid, signal.SIGKILL)
    exists = process_exists or linux_process_exists
    deadline = time.monotonic() + timeout
    while exists(first.pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    if exists(first.pid):
        raise RuntimeError("owned seekdb process did not exit after SIGKILL")
    return second


def linux_process_exists(pid: int) -> bool:
    try:
        tail = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].strip().split()
    except FileNotFoundError:
        return False
    except (OSError, IndexError) as exc:
        raise RuntimeError("cannot inspect killed process state") from exc
    return bool(tail) and tail[0] != "Z"


def run_checked(command: list[str], timeout: int) -> None:
    result = subprocess.run(command, text=True, capture_output=True, timeout=timeout,
                            check=False)
    if result.returncode:
        excerpt = (result.stderr or result.stdout)[-600:]
        raise RuntimeError(f"command failed ({result.returncode}): {excerpt}")


def restart_same_instance(args: argparse.Namespace, base: Path, binary: Path,
                          old: ProcessProof, binary_pin: BinaryPin | None = None) -> ProcessProof:
    pid_path = base / "run" / "seekdb.pid"
    if pid_path.exists():
        if pid_path.is_symlink() or read_regular_text(pid_path).strip() != str(old.pid):
            raise RuntimeError("pid file changed after owned process exited")
        pid_path.unlink()
    start = [sys.executable, str(args.sdb), "start", "--binary", str(binary),
             "--base-dir", str(base), "--port", str(args.port)]
    for value in START_PARAMETERS:
        start.extend(("--parameter", value))
    ready = [sys.executable, str(args.sdb), "wait-ready", "--client", str(args.obclient),
             "--base-dir", str(base), "--host", args.host, "--port", str(args.port),
             "--user", args.user, "--timeout", str(args.timeout)]
    run_checked(start, args.timeout)
    run_checked(ready, args.timeout)
    base2, binary2 = validate_instance_paths(base, binary, args.runner_temp)
    current = inspect_owned_process(base2, binary2, args.port, binary_pin=binary_pin)
    if current.pid == old.pid and current.start_ticks == old.start_ticks:
        raise RuntimeError("restart did not create a new process identity")
    if current.executable_sha256 != old.executable_sha256:
        raise RuntimeError("restarted process does not use the pinned binary bytes")
    return current


def query_rows(client: Any, sql: str, context: str) -> list[list[str]]:
    result = client.run(sql, check=False)
    if result.get("ok") is not True:
        raise CoverageBoundary(f"{context} is not readable")
    return result.get("rows", [])


def tablet_rows(client: Any, table_ids: Iterable[str]) -> list[list[str]]:
    ids = sorted({str(int(value)) for value in table_ids})
    rows = query_rows(client,
        "SELECT tablet_id,table_id FROM oceanbase.__all_tablet_to_table "
        f"WHERE table_id IN ({','.join(ids)}) ORDER BY table_id,tablet_id",
        "tablet mapping")
    if not rows or any(len(row) != 2 or row[1] not in ids for row in rows):
        raise CoverageBoundary("tablet mapping is incomplete")
    return rows


def active_child_snapshot(client: Any, target_id: str) -> list[list[str]]:
    return query_rows(client,
        "SELECT task_id,object_id,target_object_id,snapshot_version,status,parent_task_id "
        "FROM oceanbase.__all_ddl_task_status "
        f"WHERE target_object_id={int(target_id)} AND snapshot_version>0 ORDER BY task_id",
        "DDL task status")


def active_child_metadata(client: Any, target_id: str) -> list[list[str]]:
    return query_rows(client,
        "SELECT task_id,parent_task_id,object_id,target_object_id,snapshot_version,status,"
        "task_version,execution_id,trace_id FROM oceanbase.__all_ddl_task_status "
        f"WHERE target_object_id={int(target_id)} AND snapshot_version>0 ORDER BY task_id",
        "DDL task recovery metadata")


def validate_task_metadata(rows: list[list[str]], tasks: list[list[str]],
                           pair: dict[str, str], source_id: str) -> list[list[str]]:
    expected = {row[0]: row for row in tasks if len(row) == 6}
    selected = [row for row in rows if len(row) == 9 and row[0] in expected]
    if len(selected) != len(expected) or not selected:
        raise CoverageBoundary("copying child recovery metadata is incomplete")
    for row in selected:
        task = expected[row[0]]
        valid = (row[1] == task[5] and row[2] == pair["base_id"]
                 and row[3] == pair["docword_id"] and row[4] == task[3]
                 and row[5] == "3" and row[6] == "2" and int(row[7]) > 0
                 and bool(re.fullmatch(r"Y[0-9A-F]+(?:-[0-9A-F]+)+", row[8])))
        if not valid:
            raise CoverageBoundary("copying child recovery metadata identity is inconsistent")
    if source_id not in {pair["base_id"], pair["domain_id"]}:
        raise CoverageBoundary("physical source identity is outside the owned FTS pair")
    return selected


def assert_copy_window(client: Any, inflight: dict[str, Any]) -> None:
    target_id = inflight["pair"]["docword_id"]
    expected_tasks = {row[0] for row in inflight["tasks"]}
    current = active_child_snapshot(client, target_id)
    copying = {row[0] for row in current if len(row) == 6 and row[4] == "3"}
    if not expected_tasks or not expected_tasks.issubset(copying):
        raise CoverageBoundary("docword child left REDEFINITION before SIGKILL")


def acquired_snapshot_rows(client: Any, tablets: Iterable[str]) -> list[list[str]]:
    ids = sorted({str(int(value)) for value in tablets})
    return query_rows(client,
        "SELECT snapshot_type,snapshot_scn,schema_version,tablet_id "
        "FROM oceanbase.__all_acquired_snapshot "
        f"WHERE snapshot_type=1 AND tablet_id IN ({','.join(ids)}) "
        "ORDER BY snapshot_scn,tablet_id", "acquired snapshots")


def validate_snapshot_evidence(tasks: list[list[str]], mappings: list[list[str]],
                               snapshots: list[list[str]], source_id: str,
                               target_id: str) -> list[list[str]]:
    task_versions = {row[3] for row in tasks if len(row) == 6 and int(row[3]) > 0}
    if len(task_versions) != 1:
        raise CoverageBoundary("copying children do not have one positive snapshot version")
    snapshot_version = next(iter(task_versions))
    expected = {
        source_id: {row[0] for row in mappings if len(row) == 2 and row[1] == source_id},
        target_id: {row[0] for row in mappings if len(row) == 2 and row[1] == target_id},
    }
    if any(not tablets for tablets in expected.values()):
        raise CoverageBoundary("physical source/target tablet mapping is incomplete")
    matching = [row for row in snapshots
                if len(row) == 4 and row[0] == "1" and row[1] == snapshot_version]
    held = {row[3] for row in matching}
    if not expected[source_id].issubset(held) or not expected[target_id].issubset(held):
        raise CoverageBoundary("snapshot hold does not cover every physical source and target tablet")
    return matching


def task_cleanup_where(tasks: list[list[str]]) -> str:
    child_ids = sorted({str(int(row[0])) for row in tasks if len(row) == 6})
    parent_ids = sorted({str(int(row[5])) for row in tasks if len(row) == 6 and int(row[5]) > 0})
    if not child_ids or not parent_ids:
        raise CoverageBoundary("child/parent DDL task identities are incomplete")
    all_ids = sorted(set(child_ids + parent_ids), key=int)
    return (f"task_id IN ({','.join(all_ids)}) OR "
            f"parent_task_id IN ({','.join(parent_ids)})")


def wait_for_inflight(client: Any, db: str, table: str, ddl: subprocess.Popen[str],
                      timeout: int, expect_reuse: bool = True) -> dict[str, Any]:
    deadline = time.monotonic() + min(timeout, 180)
    last: dict[str, Any] = {}
    while ddl.poll() is None and time.monotonic() < deadline:
        try:
            pair = probe.locate_aux_pair(client, db, table)
            last["pair"] = asdict(pair)
            source_ready = pair.domain_status == probe.AVAILABLE or not expect_reuse
            if source_ready and pair.docword_status != probe.AVAILABLE:
                tasks = active_child_snapshot(client, pair.docword_id)
                copying = [row for row in tasks if len(row) == 6 and row[4] == "3"]
                if copying:
                    source_id = pair.domain_id if expect_reuse else pair.base_id
                    mappings = tablet_rows(client, (source_id, pair.docword_id))
                    snapshots = acquired_snapshot_rows(client, (row[0] for row in mappings))
                    matching = validate_snapshot_evidence(
                        copying, mappings, snapshots, source_id, pair.docword_id)
                    metadata = validate_task_metadata(
                        active_child_metadata(client, pair.docword_id), copying,
                        asdict(pair), source_id)
                    return {"pair": asdict(pair), "tasks": copying,
                            "task_metadata": metadata,
                            "expected_reuse": expect_reuse,
                            "physical_source_id": source_id,
                            "physical_source_kind": "domain" if expect_reuse else "base",
                            "task_cleanup_where": task_cleanup_where(copying),
                            "tablet_mappings": mappings,
                            "acquired_snapshots": matching}
        except (probe.CoverageBoundary, CoverageBoundary) as exc:
            last["catalog_boundary"] = str(exc)
        time.sleep(0.01)
    raise CoverageBoundary("active docword snapshot window was not observed: "
                           + json.dumps(last, sort_keys=True)[:400])


def create_recovery_table(client: Any, db: str, table: str, partitioned: bool) -> None:
    suffix = " PARTITION BY HASH(id) PARTITIONS 4" if partitioned else ""
    client.run(f"CREATE TABLE {probe.ident(db)}.{probe.ident(table)}"
               f"(id BIGINT PRIMARY KEY,body LONGTEXT){suffix}")
    # This owned diagnostic corpus keeps the persisted copy window observable.
    for start in range(1, 80001, 250):
        rows = []
        for row_id in range(start, start + 250):
            body = ("recovery repeat repeat database OceanBase "
                    + ("restartupdateseedq " if row_id == 1 else "")
                    + ("restartdeleteq " if row_id == 2 else "")
                    + f"row {row_id} sentinel")
            rows.append(f"({row_id},{probe.utf8(body)})")
        values = ",".join(rows)
        client.run(f"INSERT INTO {probe.ident(db)}.{probe.ident(table)} VALUES {values}")


def activation_lines(base: Path, source_id: str, target_id: str) -> dict[str, list[str]]:
    phrases = {"source": "use FTS domain source for docword build",
               "reorder": "use FTS aux physical direct reorder"}
    found: dict[str, list[str]] = {key: [] for key in phrases}
    source_pattern = re.compile(
        rf"\b(?:build_source_table_id_|source_table_id)={re.escape(source_id)}\b")
    target_pattern = re.compile(
        rf"\b(?:index_table_id_|target_table_id)={re.escape(target_id)}\b")
    for path in sorted((base / "log").glob("seekdb.log*")):
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            for key, phrase in phrases.items():
                if phrase in line and source_pattern.search(line) and target_pattern.search(line):
                    found[key].append(hashlib.sha256(line.encode()).hexdigest())
    return found


def capture_recovery_log_cursor(base: Path) -> dict[str, Any]:
    path = base / "log" / "seekdb.log"
    info = path.stat()
    return {"path": str(path), "inode": info.st_ino, "offset": info.st_size}


def read_log_after_cursor(base: Path, cursor: dict[str, Any]) -> dict[str, Any]:
    path = base / "log" / "seekdb.log"
    evidence: dict[str, Any] = {"cursor": cursor, "validated": False}
    try:
        info = path.stat()
        offset = int(cursor.get("offset", -1))
        if info.st_ino != cursor.get("inode") or offset < 0 or info.st_size < offset:
            evidence["reason"] = "cancel log rotated or truncated"
            return evidence
        size = info.st_size - offset
        evidence.update(bytes=size, max_bytes=MAX_POST_RESTART_LOG_BYTES)
        if size > MAX_POST_RESTART_LOG_BYTES:
            evidence["reason"] = "cancel log interval exceeds bounded read"
            return evidence
        with path.open("rb") as stream:
            stream.seek(offset)
            evidence["text"] = stream.read(MAX_POST_RESTART_LOG_BYTES).decode(
                "utf-8", errors="replace")
        evidence["validated"] = True
    except (OSError, TypeError, ValueError) as exc:
        evidence.update(reason="cancel log cursor is unreadable",
                        error_type=type(exc).__name__, error=str(exc)[:300])
    return evidence


def checkpoint_resume_evidence(base: Path, cursor: dict[str, Any],
                               inflight: dict[str, Any]) -> dict[str, Any]:
    path = base / "log" / "seekdb.log"
    evidence: dict[str, Any] = {"validated": False, "mode": "checkpoint_resume",
                                "cursor": cursor}
    try:
        info = path.stat()
        if info.st_ino != cursor.get("inode") or info.st_size < int(cursor.get("offset", -1)):
            evidence["reason"] = "post-restart log rotated or truncated"
            return evidence
        remaining = info.st_size - int(cursor["offset"])
        evidence["post_restart_bytes"] = remaining
        evidence["max_post_restart_bytes"] = MAX_POST_RESTART_LOG_BYTES
        if remaining > MAX_POST_RESTART_LOG_BYTES:
            evidence["reason"] = "post-restart log interval exceeds bounded read"
            return evidence
        with path.open("rb") as stream:
            stream.seek(int(cursor["offset"]))
            text = stream.read(MAX_POST_RESTART_LOG_BYTES).decode("utf-8", errors="replace")
    except (OSError, TypeError, ValueError) as exc:
        evidence.update(reason="post-restart log cursor is unreadable",
                        error_type=type(exc).__name__, error=str(exc)[:300])
        return evidence

    metadata = inflight.get("task_metadata", [])
    if len(metadata) != 1 or len(metadata[0]) != 9:
        evidence["reason"] = "one complete pre-kill child metadata row is required"
        return evidence
    row = metadata[0]
    task_id, parent_id, base_id, target_id, snapshot, status, version, execution, trace = row
    source_id = str(inflight.get("physical_source_id", ""))
    expected = {"task_id": task_id, "parent_task_id": parent_id, "base_id": base_id,
                "source_id": source_id, "target_id": target_id, "snapshot": snapshot,
                "status": status, "task_version": version, "execution_id": execution,
                "trace_id": trace}
    evidence["expected"] = expected
    if (status != "3" or int(snapshot) <= 0 or version != "2" or int(execution) <= 0
            or base_id != inflight.get("pair", {}).get("base_id")
            or target_id != inflight.get("pair", {}).get("docword_id")
            or source_id not in {inflight.get("pair", {}).get("base_id"),
                                 inflight.get("pair", {}).get("domain_id")}):
        evidence["reason"] = "pre-kill checkpoint identity is invalid"
        return evidence

    lines = text.splitlines()
    token = lambda name, value: re.compile(
        rf"\b{re.escape(name)}[=:]{re.escape(str(value))}(?![0-9A-Za-z_])")
    push_fields = (("task_id", task_id), ("parent_task_id", parent_id),
                   ("object_id_", base_id), ("target_object_id_", target_id),
                   ("snapshot_version_", snapshot), ("task_status_", status),
                   ("task_version", version), ("execution_id_", execution),
                   ("trace_id_", trace), ("build_source_table_id", source_id))
    task_pushes = [(index, line) for index, line in enumerate(lines)
                   if re.search(r"\bpush_task\s+\(", line)
                   and token("task_id", task_id).search(line)]
    pushes = [(index, line) for index, line in task_pushes
              if all(token(name, value).search(line) for name, value in push_fields)]
    evidence["task_bound_push_candidates"] = len(task_pushes)
    evidence["push_task_candidates"] = len(pushes)
    evidence["decoded_identity_validated"] = len(task_pushes) == 1 and len(pushes) == 1
    if not evidence["decoded_identity_validated"]:
        evidence["reason"] = ("recovered task has missing, duplicate, or conflicting decoded "
                              "push_task identity")
        return evidence
    thread_match = re.search(
        rf"\[(\d+)\]\[[^]]+\]\[{re.escape(trace)}\]", pushes[0][1])
    if not thread_match:
        evidence["reason"] = "recovery push_task thread/trace binding is missing"
        return evidence
    loader_thread = thread_match.group(1)
    trace_lines = [(index, line) for index, line in enumerate(lines)
                   if f"[{trace}]" in line]
    exact_target = lambda line: (token("table_id", target_id).search(line)
                                 or token("target_object_id_", target_id).search(line)
                                 or token("target_object_id", target_id).search(line))
    target_trace_lines = [(index, line) for index, line in trace_lines if exact_target(line)]
    check = [(index, line) for index, line in target_trace_lines
             if "check_and_wait_old_complement_task" in line
             and re.search(r"(?<![A-Za-z0-9_])ret=0(?!\d)", line)
             and "is_old_task_session_exist=false" in line
             and "is_dst_checksums_all_report=true" in line
             and "need_exec_new_inner_sql=false" in line]
    executor_match = (re.search(r"\[(\d+)\]\[[^]]+\]", check[0][1])
                      if len(check) == 1 else None)
    executor_thread = executor_match.group(1) if executor_match else None
    executor_bound = [(index, line) for index, line in target_trace_lines
                      if executor_thread is not None and f"[{executor_thread}]" in line]
    exact_zero = lambda field, line: bool(re.search(
        rf"(?<![A-Za-z0-9_]){re.escape(field)}=0(?!\d)", line))
    update = [(index, line) for index, line in executor_bound
              if "update_complete_sstable_job_status" in line
              and exact_zero("ret", line) and exact_zero("ret_code", line)
              and token("target_object_id_", target_id).search(line)
              and token("snapshot_version", snapshot).search(line)
              and token("execution_id_", execution).search(line)]
    switch = [(index, line) for index, line in executor_bound
              if 'event="switch_state"' in line
              and re.search(r'payload="ret=0(?:,|\")', line)
              and token("task_id", task_id).search(line)
              and token("target_object_id", target_id).search(line)
              and token("snapshot_version", snapshot).search(line)
              and "info=VALIDATE_CHECKSUM" in line]
    source_pattern = re.compile(
        rf"\b(?:build_source_table_id_|source_table_id)={re.escape(source_id)}\b")
    target_pattern = re.compile(
        rf"\b(?:index_table_id_|target_table_id)={re.escape(target_id)}\b")
    new_reorder = [(index, line) for index, line in enumerate(lines)
                   if "use FTS aux physical direct reorder" in line
                   and source_pattern.search(line) and target_pattern.search(line)]
    new_execution = [(index, line) for index, line in target_trace_lines
                     if "need_exec_new_inner_sql=true" in line]
    execution_pattern = re.compile(r"\bexecution_id_[=:](-?\d+)(?!\d)")
    observed_execution_ids = sorted({match.group(1) for _, line in target_trace_lines
                                     for match in execution_pattern.finditer(line)}, key=int)
    execution_identity_consistent = bool(observed_execution_ids) and all(
        value == execution for value in observed_execution_ids)
    order_valid = (len(check) == len(update) == len(switch) == 1
                   and check[0][0] < update[0][0] < switch[0][0])
    selected = {"push_task": pushes, "checkpoint_check": check,
                "update_complete": update, "switch_validate": switch,
                "postcursor_reorder": new_reorder, "new_execution": new_execution}
    evidence["selected"] = {key: [hashlib.sha256(line.encode()).hexdigest()
                                   for _, line in value] for key, value in selected.items()}
    evidence["selected_line_excerpts"] = {
        key: [line[:2048] for _, line in value[:8]] for key, value in selected.items()}
    evidence["loader_thread_id"] = loader_thread
    evidence["executor_thread_id"] = executor_thread
    evidence["post_restart_bytes"] = remaining
    chain_complete = order_valid and not new_execution
    valid = chain_complete and not new_reorder
    evidence["checkpoint_chain_complete"] = chain_complete
    evidence["checkpoint_order_valid"] = order_valid
    evidence["postcursor_reorder"] = bool(new_reorder)
    evidence["new_execution"] = bool(new_execution)
    evidence["observed_execution_ids"] = observed_execution_ids
    evidence["execution_identity_consistent"] = execution_identity_consistent
    evidence["checkpoint_chain_observed"] = order_valid
    evidence["rescan_validated"] = (bool(new_reorder) and bool(new_execution)
                                    and not order_valid)
    valid = valid and execution_identity_consistent
    evidence["validated"] = valid
    evidence["reason"] = ("checkpoint resume chain validated" if valid else
                          "cursor-bound rescan validated" if evidence["rescan_validated"] else
                          "checkpoint/rescan evidence is incomplete or contradictory")
    return evidence


def validate_activation(expect_reuse: bool, before: dict[str, list[str]],
                        after: dict[str, list[str]],
                        checkpoint: dict[str, Any] | None = None) -> dict[str, Any]:
    growth = {key: bool(set(after[key]) - set(before[key])) for key in after}
    checkpoint = checkpoint or {"validated": False, "reason": "checkpoint not inspected"}
    if expect_reuse:
        if not before["source"] or not before["reorder"]:
            raise CoverageBoundary("normal-table domain source and pre-crash reorder are required")
        if checkpoint.get("decoded_identity_validated") is not True:
            raise CoverageBoundary("post-restart decoded v2 source identity is invalid: "
                                   + str(checkpoint.get("reason"))[:300])
        if (checkpoint.get("checkpoint_chain_observed")
                and (checkpoint.get("new_execution")
                     or checkpoint.get("postcursor_reorder"))):
            raise RuntimeError("rescan and checkpoint resume evidence are contradictory")
        if checkpoint.get("rescan_validated"):
            return {"mode": "rescan_resume", "rescan": True, "optimized": True,
                    "growth": growth, "checkpoint": checkpoint,
                    "contract": "decoded source and cursor-bound new execution/reorder observed"}
        if checkpoint.get("validated") is not True:
            raise CoverageBoundary("neither cursor-bound rescan nor checkpoint chain validated: "
                                   + str(checkpoint.get("reason"))[:300])
        return {"mode": "checkpoint_resume", "rescan": False, "optimized": True,
                "growth": growth, "checkpoint": checkpoint,
                "contract": "decoded domain-source checkpoint resumed without new SQL/reorder"}
    if before["reorder"] or after["reorder"]:
        raise RuntimeError("partitioned base fallback unexpectedly activated domain direct reorder")
    if checkpoint.get("decoded_identity_validated") is not True:
        raise CoverageBoundary("partitioned recovered push lacks decoded base source identity")
    return {"mode": ("checkpoint_resume" if checkpoint.get("validated") else
                     "legacy_base_fallback"),
            "rescan": None, "optimized": False, "physical_source_kind": "base",
            "growth": growth, "checkpoint": checkpoint,
            "contract": "partitioned build uses owned base source and no domain direct reorder"}


def compare_for_scenario(client: Any, db: str, table: str,
                         expect_reuse: bool, *, progress: dict[str, Any] | None = None,
                         stage: str = "comparison") -> dict[str, Any]:
    allow_boundary = not expect_reuse
    result = probe.compare_pair(
        client, db, table, allow_legacy_partition_boundary=allow_boundary)
    if progress is not None:
        progress[stage] = result
    def reject(message: str) -> None:
        if progress is not None:
            progress[stage + "_failure"] = message
            progress["failure"] = {"stage": stage, "error": message}
        raise RuntimeError(message)
    if not probe.comparison_passes_for_scope(
            result, allow_legacy_partition_boundary=allow_boundary):
        reject("aux physical tuple comparison did not pass for scenario scope")
    difference = result.get("difference", {}).get("passed")
    boundary = result.get("legacy_partition_boundary")
    if expect_reuse and difference is not True:
        reject("normal domain-reuse scenario requires a complete tuple comparison")
    if difference is None:
        if expect_reuse or not isinstance(boundary, dict) or boundary.get("validated") is not True:
            reject("unvalidated physical tuple boundary cannot satisfy recovery scope")
    elif difference is not True:
        reject("physical tuple comparison failed")
    return result


def verify_partition_routing(client: Any, table_ref: str) -> dict[str, Any]:
    cases = (("insert", 900001, "restartmutationq", [["900001"]]),
             ("update", 1, "restartupdateq", [["1"]]),
             ("delete", 2, "restartdeleteq", []))
    evidence: dict[str, Any] = {}
    for name, row_id, token, expected in cases:
        sql = (f"SELECT id FROM {table_ref} WHERE id={row_id} AND MATCH(body) "
               f"AGAINST({probe.utf8(token)} IN BOOLEAN MODE) ORDER BY id")
        explain = client.run("EXPLAIN " + sql, check=False)
        matched = client.run(sql, check=False)
        evidence[name] = {
            "id": row_id, "token": token, "expected_ids": expected,
            "explain_ok": explain.get("ok") is True,
            "match_ok": matched.get("ok") is True,
            "actual_ids": matched.get("rows"),
            "passed": (explain.get("ok") is True and matched.get("ok") is True
                       and matched.get("rows") == expected),
            **({} if explain.get("ok") is True else
               {"explain_error": explain.get("error")}),
            **({} if matched.get("ok") is True else
               {"match_error": matched.get("error")}),
        }
    return {"passed": all(item["passed"] for item in evidence.values()),
            "cases": evidence}


def wait_for_recovery(client: Any, db: str, table: str, inflight: dict[str, Any],
                      before_logs: dict[str, list[str]], base: Path,
                      timeout: int, *, progress: dict[str, Any] | None = None,
                      restart_log_cursor: dict[str, Any] | None = None) -> dict[str, Any]:
    result = progress if progress is not None else {}
    result["stage"] = "waiting_for_available"
    pair = inflight["pair"]
    deadline = time.monotonic() + timeout
    last_pair: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        try:
            current = probe.locate_aux_pair(client, db, table)
            last_pair = asdict(current)
            result["last_pair"] = last_pair
            if (current.domain_id == pair["domain_id"]
                    and current.docword_id == pair["docword_id"]
                    and current.domain_status == probe.AVAILABLE
                    and current.docword_status == probe.AVAILABLE):
                remaining_tasks = query_rows(client,
                    "SELECT COUNT(*) FROM oceanbase.__all_ddl_task_status WHERE "
                    + inflight["task_cleanup_where"], "recovered DDL task cleanup")
                result["available_task_count"] = remaining_tasks
                if remaining_tasks == [["0"]]:
                    break
        except (probe.CoverageBoundary, CoverageBoundary) as exc:
            result["last_catalog_boundary"] = str(exc)
        time.sleep(0.1)
    else:
        message = f"DDL did not recover to AVAILABLE: {last_pair}"
        result["failure"] = {"stage": result["stage"], "error": message}
        raise RuntimeError(message)
    result["stage"] = "comparison"
    comparison = compare_for_scenario(
        client, db, table, inflight["expected_reuse"], progress=result,
        stage="comparison")
    result["stage"] = "post_restart_dml"
    token = "restartmutationq"
    updated_body = "restartupdateq"
    table_ref = f"{probe.ident(db)}.{probe.ident(table)}"
    client.run(f"INSERT INTO {table_ref} VALUES (900001,{probe.utf8(token)})")
    client.run(f"UPDATE {table_ref} SET body={probe.utf8(updated_body)} WHERE id=1")
    client.run(f"DELETE FROM {table_ref} WHERE id=2")
    expected_matches = {token: [["900001"]], updated_body: [["1"]],
                        "restartupdateseedq": [], "restartdeleteq": []}
    matches: dict[str, Any] = {}
    for query_token, expected in expected_matches.items():
        match_result = client.run(f"SELECT id FROM {table_ref} WHERE MATCH(body) "
            f"AGAINST({probe.utf8(query_token)} IN BOOLEAN MODE) ORDER BY id", check=False)
        matches[query_token] = {"ok": match_result.get("ok") is True,
                                "expected": expected, "actual": match_result.get("rows")}
        result["matches"] = matches
    base_rows = client.run(
        f"SELECT id,HEX(CAST(body AS BINARY)) FROM {table_ref} "
        "WHERE id IN (1,2,900001) ORDER BY id", check=False)
    expected_base = [["1", probe.sql_hex(updated_body)], ["900001", probe.sql_hex(token)]]
    mutation_ok = (all(item["ok"] and item["actual"] == item["expected"]
                       for item in matches.values())
                   and base_rows.get("ok") is True and base_rows.get("rows") == expected_base)
    result["matches"] = matches
    result["base_rows"] = base_rows
    result["mutation_oracle_passed"] = mutation_ok
    if not mutation_ok:
        result["failure"] = {"stage": result["stage"],
                             "error": "post-restart MATCH/DML oracle failed"}
        raise RuntimeError("post-restart MATCH/DML oracle failed")
    partition_routing = None
    if not inflight["expected_reuse"]:
        partition_routing = verify_partition_routing(client, table_ref)
        result["partition_routing_oracle"] = partition_routing
        if not partition_routing["passed"]:
            result["failure"] = {"stage": result["stage"],
                                 "error": "partitioned routing oracle failed"}
            raise RuntimeError("partitioned primary-key MATCH/EXPLAIN routing oracle failed")
    result["stage"] = "post_dml_comparison"
    after_dml = compare_for_scenario(
        client, db, table, inflight["expected_reuse"], progress=result,
        stage="post_dml")
    result["stage"] = "cleanup"
    task_count = query_rows(client,
        "SELECT COUNT(*) FROM oceanbase.__all_ddl_task_status WHERE "
        + inflight["task_cleanup_where"], "DDL task cleanup")
    result["task_count"] = task_count
    saved_snapshot_scns = sorted({str(int(row[1])) for row in inflight["acquired_snapshots"]})
    saved_tablets = sorted({str(int(row[3])) for row in inflight["acquired_snapshots"]})
    snapshot_count = query_rows(client,
        "SELECT COUNT(*) FROM oceanbase.__all_acquired_snapshot WHERE snapshot_type=1 "
        f"AND snapshot_scn IN ({','.join(saved_snapshot_scns)}) "
        f"AND tablet_id IN ({','.join(saved_tablets)})", "snapshot cleanup")
    result["task_count"] = task_count
    result["snapshot_count"] = snapshot_count
    if task_count != [["0"]] or snapshot_count != [["0"]]:
        result["failure"] = {"stage": result["stage"],
                             "error": "DDL task or snapshot cleanup failed"}
        raise RuntimeError("recovered DDL task or acquired snapshot was not cleaned")
    result["stage"] = "activation"
    after_logs = activation_lines(base, pair["domain_id"], pair["docword_id"])
    result["activation_after"] = {key: len(value) for key, value in after_logs.items()}
    checkpoint = (checkpoint_resume_evidence(base, restart_log_cursor, inflight)
                  if restart_log_cursor is not None else
                  {"validated": False, "reason": "restart log cursor was not captured"})
    result["checkpoint_resume"] = checkpoint
    activation = validate_activation(
        inflight["expected_reuse"], before_logs, after_logs, checkpoint)
    result["activation"] = activation
    boundaries = [item.get("legacy_partition_boundary") for item in
                  (comparison, after_dml) if item.get("difference", {}).get("passed") is None]
    result.update({"comparison": comparison, "post_dml": after_dml,
            "physical_tuple_boundary": {"present": bool(boundaries),
                                         "validated": bool(boundaries)
                                         and all(item.get("validated") is True
                                                 for item in boundaries),
                                         "stages": boundaries},
            "matches": matches, "base_rows": base_rows.get("rows"),
            "partition_routing_oracle": partition_routing,
            "task_count": task_count, "snapshot_count": snapshot_count,
            "activation_before": {key: len(value) for key, value in before_logs.items()},
            "activation_after": {key: len(value) for key, value in after_logs.items()},
            "activation": activation, "stage": "complete"})
    return result


def run_scenario(args: argparse.Namespace, client: Any, base: Path, binary: Path,
                 binary_pin: BinaryPin, db: str, table: str, partitioned: bool,
                 expect_reuse: bool, *, out: dict[str, Any] | None = None) -> dict[str, Any]:
    result = out if out is not None else {}
    result.update(status="FAIL", table=table, partitioned=partitioned,
                  expected_reuse=expect_reuse,
                  physical_source="domain" if expect_reuse else "base",
                  optimized=expect_reuse, stage="create_table")
    ddl = None
    try:
        create_recovery_table(client, db, table, partitioned)
        ddl = client.start(f"CREATE FULLTEXT INDEX fti ON {probe.ident(db)}.{probe.ident(table)}"
                           "(body) WITH PARSER ik PARSER_PROPERTIES=(ik_mode=\"smart\")")
    except Exception as exc:
        result.update(status=("COVERAGE_BOUNDARY" if isinstance(
                          exc, (CoverageBoundary, probe.CoverageBoundary)) else "FAIL"),
                      failed_stage=result.get("stage"), error_type=type(exc).__name__,
                      error=str(exc)[:800])
        raise
    result["stage"] = "wait_for_inflight"
    try:
        inflight = wait_for_inflight(client, db, table, ddl, args.timeout, expect_reuse)
        result["inflight"] = inflight
        pair = inflight["pair"]
        def reprove() -> ProcessProof:
            assert_copy_window(client, inflight)
            return inspect_owned_process(base, binary, args.port, binary_pin=binary_pin)
        result["stage"] = "pre_kill_identity"
        first = reprove()
        result["pre_kill_process"] = asdict(first)
        result["stage"] = "kill"
        killed = kill_owned_process(first,
            reprove)
        result["killed_process"] = asdict(killed)
        # Inspect the stopped process's immutable logs outside the kill window.
        result["stage"] = "read_pre_crash_activation"
        before_logs = activation_lines(base, pair["domain_id"], pair["docword_id"])
        result["activation_before"] = {key: len(value) for key, value in before_logs.items()}
        result["stage"] = "capture_restart_log_cursor"
        restart_log_cursor = capture_recovery_log_cursor(base)
        result["restart_log_cursor"] = restart_log_cursor
        result["stage"] = "restart"
        restarted = restart_same_instance(args, base, binary, killed, binary_pin)
        result["restarted_process"] = asdict(restarted)
        result["stage"] = "recovery"
        recovered_progress: dict[str, Any] = {}
        result["recovered"] = recovered_progress
        recovered = wait_for_recovery(client, db, table, inflight, before_logs,
                                      base, args.timeout, progress=recovered_progress,
                                      restart_log_cursor=restart_log_cursor)
        scenario_status = ("SCOPED_PASS" if
                           recovered["physical_tuple_boundary"]["present"] else "PASS")
        result.update({"status": scenario_status,
                "physical_tuple_status": ("COVERAGE_BOUNDARY" if
                    recovered["physical_tuple_boundary"]["present"] else "PASS"),
                "physical_tuple_boundary": recovered["physical_tuple_boundary"],
                "killed_process": asdict(killed), "restarted_process": asdict(restarted),
                "recovered": recovered, "stage": "complete"})
        return result
    except Exception as exc:
        result.update(status=("COVERAGE_BOUNDARY" if isinstance(
                          exc, (CoverageBoundary, probe.CoverageBoundary)) else "FAIL"),
                      failed_stage=result.get("stage"), error_type=type(exc).__name__,
                      error=str(exc)[:800])
        if isinstance(result.get("recovered"), dict):
            result["recovered"]["failure"] = {
                "stage": result["recovered"].get("stage"),
                "error_type": type(exc).__name__, "error": str(exc)[:800]}
        raise
    finally:
        if ddl is not None and ddl.poll() is None:
            result["ddl_process_cleanup"] = probe.reap_owned_process(ddl)
            if not result["ddl_process_cleanup"].get("reaped"):
                prior_status = result["status"]
                result.update(status="FAIL", prior_status=prior_status,
                              process_cleanup_failed=True)
                if prior_status in {"PASS", "SCOPED_PASS"}:
                    result["failed_stage"] = "ddl_process_cleanup"
                    raise RuntimeError("owned DDL client cleanup failed")


def normalized_error_code(result: dict[str, Any]) -> int | None:
    error = result.get("error")
    value = error.get("code") if isinstance(error, dict) else None
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def owned_processlist_sessions(rows: list[list[str]], db: str, table: str,
                               operation: str) -> list[dict[str, Any]]:
    if operation not in {"create", "drop"}:
        raise ValueError("unsupported processlist operation")
    ref = re.escape(f"`{db}`.`{table}`".lower())
    create_sql = re.compile(
        rf'^create fulltext index fti on {ref}\(body\) with parser ik '
        r'parser_properties=\(ik_mode="smart"\)$')
    drop_sql = re.compile(
        rf'^(?:set session recyclebin=off; )?drop table {ref}$')
    expected_sql = create_sql if operation == "create" else drop_sql
    found: list[dict[str, Any]] = []
    for row in rows:
        if len(row) != 8:
            continue
        info = row[-1] or ""
        normalized = " ".join(info.lower().split())
        if str(row[4]).lower() == "query" and expected_sql.fullmatch(normalized):
            try:
                session_id = int(row[0])
            except (TypeError, ValueError):
                continue
            if session_id > 0:
                found.append({"session_id": session_id, "db": row[3],
                              "command": row[4], "state": row[6], "sql": info})
    return found


def exact_owned_processlist(client: Any, db: str, table: str,
                            create_process: subprocess.Popen[str],
                            drop_process: subprocess.Popen[str] | None = None, *,
                            observations: dict[str, Any] | None = None) -> dict[str, Any]:
    if create_process.poll() is not None or (drop_process is not None
                                             and drop_process.poll() is not None):
        if observations is not None:
            observations["clients_running"] = False
        raise CoverageBoundary("owned CREATE/DROP client is no longer running")
    rows = query_rows(client, PROCESSLIST_PROJECTION, "projected processlist")
    creates = owned_processlist_sessions(rows, db, table, "create")
    drops = owned_processlist_sessions(rows, db, table, "drop")
    if observations is not None:
        owned_ref = f"`{db}`.`{table}`".lower()
        observations.update(
            query=PROCESSLIST_PROJECTION, clients_running=True, row_count=len(rows),
            column_counts=sorted({len(row) for row in rows}),
            matching_create_count=len(creates), matching_drop_count=len(drops),
            owned_rows=[[str(value)[:2048] for value in row]
                        for row in rows if any(owned_ref in str(value).lower()
                                               for value in row)][:8])
    if len(creates) != 1 or (drop_process is not None and len(drops) != 1):
        raise CoverageBoundary("owned CREATE/DROP server session is missing or ambiguous")
    if drop_process is None and drops:
        raise CoverageBoundary("unexpected owned DROP server session before overlap")
    if drops and creates[0]["session_id"] == drops[0]["session_id"]:
        raise CoverageBoundary("CREATE and DROP server session IDs are not distinct")
    return {"create": creates[0], "drop": drops[0] if drops else None,
            "matching_create_count": len(creates), "matching_drop_count": len(drops)}


def wait_exact_owned_processlist(client: Any, db: str, table: str,
                                 create_process: subprocess.Popen[str], timeout: int,
                                 drop_process: subprocess.Popen[str] | None = None, *,
                                 observations: dict[str, Any] | None = None) -> dict[str, Any]:
    deadline = time.monotonic() + min(timeout, 30)
    last_error = "not sampled"
    while time.monotonic() < deadline:
        try:
            return exact_owned_processlist(
                client, db, table, create_process, drop_process, observations=observations)
        except CoverageBoundary as exc:
            last_error = str(exc)
            if observations is not None:
                observations["last_error"] = last_error
            if create_process.poll() is not None or (drop_process is not None
                                                     and drop_process.poll() is not None):
                break
        time.sleep(0.02)
    raise CoverageBoundary("owned server processlist window was not observed: " + last_error)


def task_family_reproof(client: Any, inflight: dict[str, Any]) -> dict[str, Any]:
    rows = query_rows(client,
        "SELECT task_id,parent_task_id,object_id,target_object_id,snapshot_version,status,"
        "task_version,execution_id,trace_id FROM oceanbase.__all_ddl_task_status WHERE "
        + inflight["task_cleanup_where"] + " ORDER BY task_id", "DDL task family")
    child = inflight["task_metadata"][0]
    child_rows = [row for row in rows if len(row) == 9 and row[0] == child[0]]
    parent_rows = [row for row in rows if len(row) == 9 and row[0] == child[1]]
    if len(child_rows) != 1 or child_rows[0] != child or len(parent_rows) != 1:
        raise CoverageBoundary("original parent/child task family is not stably active")
    return {"rows": rows, "child_status": child_rows[0][5],
            "parent_status": parent_rows[0][5]}


def cancel_backend_evidence(text: str, inflight: dict[str, Any]) -> dict[str, Any]:
    child = inflight.get("task_metadata", [[]])[0]
    evidence: dict[str, Any] = {"validated": False}
    if len(child) != 9:
        evidence["reason"] = "cancel evidence lacks exact child metadata"
        return evidence
    child_id, parent_id, _base, _target, _snapshot, _status, version, _execution, trace = child
    if version != "2" or not trace:
        evidence["reason"] = "cancel evidence identity is not task version 2"
        return evidence
    token = lambda name, value: re.compile(
        rf"\b{re.escape(name)}[=:]{re.escape(str(value))}(?![0-9A-Za-z_])")
    trace_pattern = re.compile(
        rf"(?:\[{re.escape(trace)}\]|\btrace_id[=:]{re.escape(trace)}(?![0-9A-Za-z_-]))")
    lines = text.splitlines()
    bound = [line for line in lines if trace_pattern.search(line)]
    cancel = [line for line in bound if "finish cancel ddl task" in line
              and re.search(r"(?<![0-9A-Za-z_])ret[=:]0(?!\d)", line)]
    switches = {task_id: [line for line in bound if 'event="switch_state"' in line
                          and token("task_id", task_id).search(line)]
                for task_id in (parent_id, child_id)}
    exact_info = lambda status, line: bool(re.search(
        rf"(?<![0-9A-Za-z_])info={re.escape(status)}(?![0-9A-Za-z_])", line))
    failed = {task_id: [line for line in values if exact_info("FAIL", line)]
              for task_id, values in switches.items()}
    cancel_failure = lambda line: bool(re.search(
        r'payload="ret=(?:-4072|-5065)(?:,|\")', line))
    invalid_fail = {task_id: [line for line in values if not cancel_failure(line)]
                    for task_id, values in failed.items()}
    forbidden = {task_id: [line for line in values
                            if exact_info("SUCCESS", line)
                            or exact_info("TAKE_EFFECT", line)]
                 for task_id, values in switches.items()}
    evidence.update(
        trace_id=trace, task_version=version,
        cancel_finish_count=len(cancel),
        failed_task_ids=sorted(
            (task_id for task_id, values in failed.items() if values), key=int),
        forbidden_terminal_task_ids=sorted(
            (task_id for task_id, values in forbidden.items() if values), key=int),
        invalid_cancel_fail_task_ids=sorted(
            (task_id for task_id, values in invalid_fail.items() if values), key=int),
        selected_sha256={
            "cancel": [hashlib.sha256(line.encode()).hexdigest() for line in cancel],
            "parent_fail": [hashlib.sha256(line.encode()).hexdigest()
                            for line in failed[parent_id]],
            "child_fail": [hashlib.sha256(line.encode()).hexdigest()
                           for line in failed[child_id]],
        },
        selected_line_excerpts={
            "cancel": [line[:2048] for line in cancel],
            "parent_fail": [line[:2048] for line in failed[parent_id]],
            "child_fail": [line[:2048] for line in failed[child_id]],
        })
    evidence["validated"] = (len(cancel) >= 1 and bool(failed[parent_id])
                             and bool(failed[child_id])
                             and not any(invalid_fail.values())
                             and not any(forbidden.values()))
    evidence["reason"] = ("backend parent and child cancellation validated"
                          if evidence["validated"] else
                          "backend cancellation/FAIL evidence is incomplete or contradictory")
    return evidence


def wait_cancel_backend_evidence(base: Path, cursor: dict[str, Any],
                                 inflight: dict[str, Any], timeout: int) -> dict[str, Any]:
    deadline = time.monotonic() + min(timeout, 30)
    last: dict[str, Any] = {"validated": False, "reason": "not sampled"}
    while time.monotonic() < deadline:
        interval = read_log_after_cursor(base, cursor)
        if interval.get("validated") is not True:
            return interval
        last = cancel_backend_evidence(interval["text"], inflight)
        last["cursor"] = cursor
        last["bytes"] = interval["bytes"]
        if last.get("validated"):
            return last
        time.sleep(0.02)
    return last


def require_explicit_cancel_outcome(create: dict[str, Any],
                                    backend: dict[str, Any]) -> None:
    if create.get("ok") is not False or normalized_error_code(create) != 1317:
        raise RuntimeError("owned CREATE did not return exact query-interrupted error 1317")
    if backend.get("validated") is not True:
        raise RuntimeError("CREATE caller was interrupted without complete backend cancellation")


def all_source_family_ids(client: Any, pair: dict[str, str]) -> dict[str, Any]:
    rows = query_rows(client,
        "SELECT table_id,index_type,table_name FROM oceanbase.__all_table WHERE "
        f"table_id={int(pair['base_id'])} OR data_table_id={int(pair['base_id'])} "
        "ORDER BY table_id", "source table family")
    ids = {row[0] for row in rows if len(row) == 3}
    required = {pair["base_id"], pair["domain_id"], pair["docword_id"]}
    if not required.issubset(ids):
        raise CoverageBoundary("source table family omits known base/domain/docword IDs")
    index_types = {row[1] for row in rows if len(row) == 3}
    if not REQUIRED_FTS_FAMILY_TYPES.issubset(index_types):
        raise CoverageBoundary("source table family omits rowkey-doc/doc-rowkey/domain/docword")
    return {"rows": rows, "table_ids": sorted(ids, key=int)}


def wait_source_drop_cleanup(client: Any, inflight: dict[str, Any],
                             family: dict[str, Any], timeout: int, *,
                             progress: dict[str, Any] | None = None) -> dict[str, Any]:
    snapshot_scns = sorted({str(int(row[1])) for row in inflight["acquired_snapshots"]})
    tablets = sorted({str(int(row[3])) for row in inflight["acquired_snapshots"]})
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        schemas = query_rows(client,
            "SELECT COUNT(*) FROM oceanbase.__all_table WHERE table_id IN "
            f"({','.join(family['table_ids'])})",
            "source-drop schema cleanup")
        tasks = query_rows(client,
            "SELECT COUNT(*) FROM oceanbase.__all_ddl_task_status WHERE "
            + inflight["task_cleanup_where"], "source-drop task cleanup")
        snapshots = query_rows(client,
            "SELECT COUNT(*) FROM oceanbase.__all_acquired_snapshot WHERE snapshot_type=1 "
            f"AND snapshot_scn IN ({','.join(snapshot_scns)}) "
            f"AND tablet_id IN ({','.join(tablets)})", "source-drop snapshot cleanup")
        last = {"schema_count": schemas, "task_count": tasks, "snapshot_count": snapshots}
        if progress is not None:
            progress["cleanup_last"] = last
        if schemas == [["0"]] and tasks == [["0"]] and snapshots == [["0"]]:
            return last
        time.sleep(0.1)
    raise RuntimeError("source drop left schema/task/snapshot residue: " + json.dumps(last))


def require_source_drop_outcome(overlap: bool, drop: dict[str, Any],
                                create: dict[str, Any], *,
                                backend_cancel_validated: bool = False) -> bool:
    if not overlap:
        raise CoverageBoundary("DROP and CREATE were not concurrently active in REDEFINITION")
    if drop.get("ok") is not True:
        raise RuntimeError("owned source DROP TABLE failed: " + str(drop.get("error"))[:300])
    if create.get("ok") is True:
        return False
    if normalized_error_code(create) == 1317 and backend_cancel_validated:
        return True
    raise CoverageBoundary(
        "automatic CREATE failed without exact 1317 and same-trace backend cancellation proof")


def run_source_drop_scenario(args: argparse.Namespace, client: Any, db: str,
                             table: str, *, out: dict[str, Any] | None = None) -> dict[str, Any]:
    result = out if out is not None else {}
    result.update(status="FAIL", table=table, stage="create_table")
    ddl = None
    try:
        create_recovery_table(client, db, table, False)
        table_ref = f"{probe.ident(db)}.{probe.ident(table)}"
        ddl = client.start(f"CREATE FULLTEXT INDEX fti ON {table_ref}(body) WITH PARSER ik "
                           "PARSER_PROPERTIES=(ik_mode=\"smart\")")
    except Exception as exc:
        result.update(status=("COVERAGE_BOUNDARY" if isinstance(
                          exc, (CoverageBoundary, probe.CoverageBoundary)) else "FAIL"),
                      failed_stage=result.get("stage"), error_type=type(exc).__name__,
                      error=str(exc)[:800])
        raise
    result["stage"] = "wait_for_inflight"
    drop_process: subprocess.Popen[str] | None = None
    try:
        inflight = wait_for_inflight(client, db, table, ddl, args.timeout, True)
        result["inflight"] = inflight
        result["stage"] = "source_family"
        family = all_source_family_ids(client, inflight["pair"])
        result["source_family"] = family
        assert_copy_window(client, inflight)
        result["stage"] = "drop_overlap"
        drop_process = client.start(f"SET SESSION recyclebin=OFF; DROP TABLE {table_ref}")
        overlap = ddl.poll() is None and drop_process.poll() is None
        result["overlap_observed"] = overlap
        if overlap:
            assert_copy_window(client, inflight)
        if not overlap:
            raise CoverageBoundary("DROP and CREATE were not concurrently active in REDEFINITION")
        drop = probe.process_result(drop_process, args.timeout)
        result["drop_result"] = drop
        ddl_result = probe.process_result(ddl, args.timeout)
        result["create_ddl_result"] = ddl_result
        result["stage"] = "cleanup"
        cleanup = wait_source_drop_cleanup(
            client, inflight, family, args.timeout, progress=result)
        result["cleanup"] = cleanup
        automatic_cancel = require_source_drop_outcome(overlap, drop, ddl_result)
        result.update({"status": "SCOPED_PASS", "mode": "automatic_source_drop_observation",
                "overlap_observed": True, "inflight": inflight,
                "source_family": family, "drop_ok": True,
                "automatic_cancel_observed": automatic_cancel,
                "create_ddl_ok": ddl_result.get("ok") is True,
                "create_ddl_error_code": normalized_error_code(ddl_result),
                "create_ddl_error": ddl_result.get("error"), "cleanup": cleanup,
                "stage": "complete"})
        return result
    except Exception as exc:
        result.update(status=("COVERAGE_BOUNDARY" if isinstance(
                          exc, (CoverageBoundary, probe.CoverageBoundary)) else "FAIL"),
                      failed_stage=result.get("stage"), error_type=type(exc).__name__,
                      error=str(exc)[:800])
        raise
    finally:
        cleanup_failed = False
        if drop_process is not None and drop_process.poll() is None:
            result["drop_process_cleanup"] = probe.reap_owned_process(drop_process)
            cleanup_failed |= not result["drop_process_cleanup"].get("reaped")
        if ddl is not None and ddl.poll() is None:
            result["ddl_process_cleanup"] = probe.reap_owned_process(ddl)
            cleanup_failed |= not result["ddl_process_cleanup"].get("reaped")
        if cleanup_failed:
            prior_status = result["status"]
            result.update(status="FAIL", prior_status=prior_status,
                          process_cleanup_failed=True)
            if prior_status in {"PASS", "SCOPED_PASS"}:
                result["failed_stage"] = "client_process_cleanup"
                raise RuntimeError("owned source-drop client cleanup failed")


def run_client_cancel_source_drop_scenario(
        args: argparse.Namespace, client: Any, base: Path, db: str, table: str, *,
        out: dict[str, Any] | None = None) -> dict[str, Any]:
    result = out if out is not None else {}
    result.update(status="FAIL", mode="client_cancel_then_source_drop",
                  table=table, stage="create_table")
    ddl: subprocess.Popen[str] | None = None
    drop_process: subprocess.Popen[str] | None = None
    try:
        create_recovery_table(client, db, table, False)
        table_ref = f"{probe.ident(db)}.{probe.ident(table)}"
        ddl = client.start(f"CREATE FULLTEXT INDEX fti ON {table_ref}(body) WITH PARSER ik "
                           "PARSER_PROPERTIES=(ik_mode=\"smart\")")
        result["stage"] = "wait_for_inflight"
        inflight = wait_for_inflight(client, db, table, ddl, args.timeout, True)
        result["inflight"] = inflight
        family = all_source_family_ids(client, inflight["pair"])
        result["source_family"] = family
        assert_copy_window(client, inflight)
        result["stage"] = "create_processlist"
        observations: dict[str, Any] = {}
        result["processlist_observations"] = observations
        first = wait_exact_owned_processlist(
            client, db, table, ddl, args.timeout,
            observations=observations.setdefault("create", {}))
        result["create_processlist"] = first

        result["stage"] = "drop_overlap"
        drop_process = client.start(f"SET SESSION recyclebin=OFF; DROP TABLE {table_ref}")
        overlap = wait_exact_owned_processlist(
            client, db, table, ddl, args.timeout, drop_process,
            observations=observations.setdefault("overlap", {}))
        result["overlap_processlist"] = overlap
        assert_copy_window(client, inflight)
        family_again = all_source_family_ids(client, inflight["pair"])
        if family_again["table_ids"] != family["table_ids"]:
            raise CoverageBoundary("source family changed before client cancellation")
        result["task_family_before_cancel"] = task_family_reproof(client, inflight)
        second = exact_owned_processlist(
            client, db, table, ddl, drop_process,
            observations=observations.setdefault("final", {}))
        result["pre_kill_processlist"] = second
        if (first["create"]["session_id"] != overlap["create"]["session_id"]
                or overlap["create"]["session_id"] != second["create"]["session_id"]
                or overlap["drop"]["session_id"] != second["drop"]["session_id"]):
            raise CoverageBoundary("owned CREATE/DROP server session identity changed")

        cursor = capture_recovery_log_cursor(base)
        result["cancel_log_cursor"] = cursor
        create_session_id = second["create"]["session_id"]
        result["stage"] = "kill_query"
        kill_result = client.run(f"KILL QUERY {create_session_id}", check=False)
        result["kill_query_result"] = kill_result
        if kill_result.get("ok") is not True:
            raise RuntimeError("KILL QUERY for owned CREATE session failed")

        result["stage"] = "create_interrupted"
        create_result = probe.process_result(ddl, args.timeout)
        result["create_ddl_result"] = create_result
        target_rows = query_rows(client,
            "SELECT index_status FROM oceanbase.__all_table WHERE table_id="
            + str(int(inflight["pair"]["docword_id"])), "cancelled target status")
        result["target_status_after_cancel"] = target_rows
        if any(row and row[0] == probe.AVAILABLE for row in target_rows):
            raise RuntimeError("cancelled target became AVAILABLE")
        backend = wait_cancel_backend_evidence(base, cursor, inflight, args.timeout)
        result["backend_cancel_evidence"] = backend
        require_explicit_cancel_outcome(create_result, backend)

        result["stage"] = "drop_finish"
        drop_result = probe.process_result(drop_process, args.timeout)
        result["drop_result"] = drop_result
        if drop_result.get("ok") is not True:
            raise RuntimeError("owned source DROP TABLE failed after client cancellation")
        result["stage"] = "cleanup"
        cleanup = wait_source_drop_cleanup(
            client, inflight, family, args.timeout, progress=result)
        result["cleanup"] = cleanup
        result["stage"] = "final_cancel_reproof"
        final_interval = read_log_after_cursor(base, cursor)
        final_backend = (cancel_backend_evidence(final_interval.get("text", ""), inflight)
                         if final_interval.get("validated") is True else final_interval)
        final_backend["cursor"] = cursor
        final_backend["bytes"] = final_interval.get("bytes")
        result["final_backend_cancel_evidence"] = final_backend
        require_explicit_cancel_outcome(create_result, final_backend)
        final_target_rows = query_rows(client,
            "SELECT index_status FROM oceanbase.__all_table WHERE table_id="
            + str(int(inflight["pair"]["docword_id"])), "final cancelled target status")
        result["final_target_status"] = final_target_rows
        if any(row and row[0] == probe.AVAILABLE for row in final_target_rows):
            raise RuntimeError("cancelled target became AVAILABLE after backend cancellation")
        result.update(status="PASS", stage="complete", cleanup=cleanup,
                      explicit_cancel_validated=True)
        return result
    except Exception as exc:
        result.update(status=("COVERAGE_BOUNDARY" if isinstance(
                          exc, (CoverageBoundary, probe.CoverageBoundary)) else "FAIL"),
                      failed_stage=result.get("stage"), error_type=type(exc).__name__,
                      error=str(exc)[:800])
        raise
    finally:
        cleanup_failed = False
        for name, process in (("drop_process_cleanup", drop_process),
                              ("ddl_process_cleanup", ddl)):
            if process is not None and process.poll() is None:
                result[name] = probe.reap_owned_process(process)
                cleanup_failed |= not result[name].get("reaped")
        if cleanup_failed:
            prior_status = result["status"]
            result.update(status="FAIL", prior_status=prior_status,
                          process_cleanup_failed=True)
            if prior_status in {"PASS", "SCOPED_PASS"}:
                result["failed_stage"] = "client_process_cleanup"
                raise RuntimeError("owned explicit-cancel client cleanup failed")


def run_probe(args: argparse.Namespace) -> dict[str, Any]:
    base, binary = validate_instance_paths(args.base_dir, args.binary, args.runner_temp)
    binary_pin = pin_binary(binary)
    client = probe.Client(args.obclient, args.host, args.port, args.user, args.timeout)
    db = probe.make_database_name(os.urandom(8).hex())
    marker = os.urandom(24).hex()
    report: dict[str, Any] = {"status": "FAIL", "database": db,
                              "binary_sha256": binary_pin.sha256,
                              "binary_identity": list(binary_pin.identity)}
    owned = False
    try:
        probe.create_owned_database(client, db, marker)
        owned = True
        report["scenarios"] = []
        for table, partitioned, expect_reuse in (("recovery_normal", False, True),
                                                  ("recovery_partitioned", True, False)):
            scenario: dict[str, Any] = {}
            report["scenarios"].append(scenario)
            run_scenario(args, client, base, binary, binary_pin, db, table,
                         partitioned, expect_reuse, out=scenario)
        source_drop: dict[str, Any] = {}
        report["source_drop"] = source_drop
        run_source_drop_scenario(
            args, client, db, "recovery_source_drop", out=source_drop)
        explicit_cancel: dict[str, Any] = {}
        report["client_cancel_then_source_drop"] = explicit_cancel
        run_client_cancel_source_drop_scenario(
            args, client, base, db, "recovery_client_cancel_drop", out=explicit_cancel)
        if explicit_cancel.get("explicit_cancel_validated") is not True:
            raise RuntimeError("supported client cancellation scenario did not validate")
        scoped = (any(item["status"] == "SCOPED_PASS" for item in report["scenarios"])
                  or source_drop.get("automatic_cancel_observed") is not True)
        report["scope_summary"] = {
            "full_physical_tuple_pass": not scoped,
            "legacy_partition_boundary": any(
                item["status"] == "SCOPED_PASS" for item in report["scenarios"]),
            "automatic_source_drop_cancel_observed":
                source_drop.get("automatic_cancel_observed") is True,
            "explicit_client_cancel_backend_cleanup_validated": True,
            "public_match_dml_restart_and_cleanup_required": True,
        }
        report["status"] = "SCOPED_PASS" if scoped else "PASS"
    except CoverageBoundary as exc:
        report.update(status="COVERAGE_BOUNDARY", coverage_boundary=str(exc))
    except Exception as exc:
        report.update(status="FAIL", error_type=type(exc).__name__, error=str(exc)[:800])
    finally:
        try:
            report["cleanup"] = (probe.cleanup_owned(client, db, marker) if owned else
                                 {"dropped": False, "reason": "ownership not established"})
        except Exception as exc:
            report["cleanup"] = {"dropped": False, "error": str(exc)[:300]}
        if not report["cleanup"].get("dropped"):
            report["prior_status"] = report["status"]
            report["status"] = "FAIL"
        children = report.get("scenarios", []) + [report.get("source_drop", {}),
            report.get("client_cancel_then_source_drop", {})]
        if any(item.get("process_cleanup_failed") for item in children):
            report.setdefault("prior_status", report["status"])
            report["status"] = "FAIL"
    return report


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--obclient", required=True, type=Path)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--sdb", required=True, type=Path)
    parser.add_argument("--base-dir", required=True, type=Path)
    parser.add_argument("--runner-temp", type=Path,
                        default=Path(os.environ.get("RUNNER_TEMP", "")))
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--host", default="127.0.0.1",
                        choices=("127.0.0.1", "localhost", "::1"))
    parser.add_argument("--user", default="root")
    parser.add_argument("--timeout", default=180, type=int)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    if not os.environ.get("RUNNER_TEMP") and str(args.runner_temp) in {"", "."}:
        parser.error("RUNNER_TEMP or --runner-temp is required")
    for name in ("obclient", "binary", "sdb"):
        if not getattr(args, name).is_file():
            parser.error(f"--{name.replace('_', '-')} must be a file")
    return args


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)
    report = run_probe(args)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"status": report["status"], "output": str(args.output)}))
    return {"PASS": 0, "SCOPED_PASS": 0,
            "FAIL": 2, "COVERAGE_BOUNDARY": 3}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
