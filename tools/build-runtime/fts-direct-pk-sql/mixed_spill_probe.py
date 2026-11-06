#!/usr/bin/env python3
"""Bounded QA probe for forced spill in mixed native/sequence FTS MATCH."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from decimal import Decimal
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import time
from typing import Any, BinaryIO, Callable, Iterable, Sequence


HERE = Path(__file__).resolve().parent
SOURCE_PIN_RE = re.compile(r"[0-9a-f]{40}")
TRACE_RE = re.compile(r"Y[0-9A-F]+(?:-[0-9A-Fa-f]+){3}")
TRACE_TAG = "mixed_spill_trace_v1"
TABLE, INDEX_A, INDEX_B = "functional_signed", "fta", "ftb"
ROWSETS, MAX_TARGET_ROWS = 4, 999
MAX_LOG_FILES, MAX_LOG_BYTES, MAX_CALLS = 8, 32 * 1024 * 1024, 80
INSTANCE_MARKER = "seekdb-instance-v1"


def _load_sibling(name: str, path: Path) -> Any:
    existing = sys.modules.get(name)
    if getattr(existing, "__file__", None) is not None \
            and Path(existing.__file__).resolve() == path:
        return existing
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import sibling helper: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


base = _load_sibling("direct_pk_correctness_probe", HERE / "direct_pk_correctness_probe.py")
functional = _load_sibling(
    "functional_match_calibration_probe", HERE / "functional_match_calibration_probe.py")
catalog = _load_sibling("multi_fts_family_catalog", HERE / "multi_fts_family_catalog.py")


class SpillBoundary(base.CoverageBoundary):
    """An actual runtime capability needed by the gate is unavailable."""


@dataclass(frozen=True)
class EventState:
    number: int
    name: str
    frequency: int
    error_code: int
    occur: int
    match: int


@dataclass(frozen=True)
class LogEntry:
    path: Path
    dev: int
    inode: int
    size: int
    stream: BinaryIO


@dataclass(frozen=True)
class RuntimeQualification:
    source_sha: str
    binary_path: str
    binary_sha256: str
    binary_identity: tuple[int, int, int, int, int]
    pid: int
    process_start_ticks: int
    base_dir: str


class BoundedRunner:
    """Bound existing Client calls by a shared deadline and call count."""

    def __init__(self, client: Any, seconds: float, *, max_calls: int,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if not 0 < seconds <= 3600 or max_calls < 1:
            raise ValueError("invalid runner bounds")
        self.client, self.clock = client, clock
        self.deadline, self.max_calls = clock() + seconds, max_calls
        self.calls = self.dispatched = 0

    def _remaining(self) -> float:
        remaining = self.deadline - self.clock()
        if remaining <= 0:
            raise base.ProbeFailure("spill probe deadline exhausted")
        if self.calls >= self.max_calls:
            raise base.ProbeFailure("spill probe SQL call bound exceeded")
        self.calls += 1
        return remaining

    def run(self, sql: str) -> list[list[str]]:
        remaining = self._remaining()
        self.dispatched += 1
        if not isinstance(self.client, base.Client):
            return self.client.run(sql)
        try:
            result = subprocess.run(
                self.client.command + ["-e", sql], text=True, capture_output=True,
                timeout=min(float(self.client.timeout), remaining), check=False)
        except subprocess.TimeoutExpired as exc:
            raise base.ProbeFailure("bounded SQL timed out") from exc
        if result.returncode:
            raise base.ProbeFailure(f"SQL failed: {base.safe_error(result.stderr)}")
        return base.parse_rows(result.stdout)

    def session_execute(self, sql: str) -> list[list[str]]:
        remaining = self._remaining()
        self.dispatched += 1
        if not isinstance(self.client, base.Client):
            with self.client.session() as session:
                return session.execute(sql)
        timeout = max(1, min(int(math.ceil(remaining)), self.client.timeout, 600))
        with base.Session(self.client.command, timeout) as session:
            return session.execute(sql)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _regular(path: Path) -> os.stat_result:
    info = path.stat(follow_symlinks=False)
    if path.is_symlink() or not stat.S_ISREG(info.st_mode):
        raise SpillBoundary(f"required path is not a regular non-symlink: {path}")
    return info


def qualify_runtime(base_dir: Path, binary: Path, runner_temp: Path,
                    source_root: Path, source_sha: str, port: int) -> RuntimeQualification:
    """Prove checkout, instance marker, owned PID, executable and ELF bytes."""
    if SOURCE_PIN_RE.fullmatch(source_sha) is None:
        raise ValueError("source SHA must be forty lowercase hexadecimal characters")
    expected_base = (runner_temp.resolve() / "seekdb-direct-runtime" / "fts-instance").resolve()
    base_path, binary_path = base_dir.resolve(strict=True), binary.resolve(strict=True)
    if base_path != expected_base:
        raise SpillBoundary("base-dir is not the exact RUNNER_TEMP FTS instance")
    binary_info = _regular(binary_path)
    with binary_path.open("rb") as stream:
        magic = stream.read(4)
    if not os.access(binary_path, os.X_OK) or magic != b"\x7fELF":
        raise SpillBoundary("pinned seekdb binary is not an executable ELF")
    marker = base_path / ".sdb-instance"
    _regular(marker)
    if marker.read_text(encoding="utf-8").splitlines() != [INSTANCE_MARKER, str(binary_path)]:
        raise SpillBoundary("instance marker does not pin the requested binary")
    try:
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=source_root.resolve(strict=True),
            text=True, capture_output=True, timeout=10, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise SpillBoundary("source checkout pin is unreadable") from exc
    if head != source_sha:
        raise SpillBoundary("source checkout HEAD differs from required source SHA")
    pid_file = base_path / "run" / "seekdb.pid"
    _regular(pid_file)
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        proc = Path("/proc") / str(pid)
        executable, cwd = (proc / "exe").resolve(strict=True), (proc / "cwd").resolve(strict=True)
        command = tuple(value.decode("utf-8", "strict") for value in
                        (proc / "cmdline").read_bytes().split(b"\0") if value)
        tail = (proc / "stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
        start_ticks, uid = int(tail[19]), proc.stat().st_uid
    except (OSError, UnicodeDecodeError, ValueError, IndexError) as exc:
        raise SpillBoundary("cannot prove isolated seekdb process identity") from exc
    if (pid <= 1 or uid != os.getuid() or executable != binary_path or cwd != base_path
            or f"--base-dir={base_path}" not in command or f"--port={port}" not in command
            or start_ticks <= 0):
        raise SpillBoundary("seekdb process does not match owned instance identity")
    digest = _sha256(binary_path)
    after = binary_path.stat(follow_symlinks=False)
    identity = (binary_info.st_dev, binary_info.st_ino, binary_info.st_size,
                binary_info.st_mtime_ns, binary_info.st_ctime_ns)
    if identity != (after.st_dev, after.st_ino, after.st_size,
                    after.st_mtime_ns, after.st_ctime_ns):
        raise SpillBoundary("seekdb ELF changed while hashing")
    return RuntimeQualification(source_sha, str(binary_path), digest, identity,
                                pid, start_ticks, str(base_path))


def verify_engine_revision(runner: BoundedRunner, source_sha: str) -> str:
    rows = runner.run("SELECT @@version_comment")
    if len(rows) != 1 or len(rows[0]) != 1:
        raise SpillBoundary("engine build version is unreadable")
    version = rows[0][0]
    if source_sha not in version:
        raise SpillBoundary("running ELF build version does not contain required source SHA")
    return version


def verify_synchronous_logging(runner: BoundedRunner) -> str:
    rows = runner.run(
        "SELECT name,value FROM oceanbase.__all_virtual_sys_parameter_stat "
        "WHERE name='enable_async_syslog'")
    if len(rows) != 1 or len(rows[0]) != 2 or rows[0][0] != "enable_async_syslog":
        raise SpillBoundary("enable_async_syslog local state is unreadable")
    value = rows[0][1]
    if value.upper() not in {"FALSE", "OFF", "0"}:
        raise SpillBoundary("isolated runner does not have synchronous observer logging")
    return value


def verify_qualified_process(qualification: RuntimeQualification) -> None:
    """Ensure the process and pinned ELF did not change during the probe."""
    try:
        binary = Path(qualification.binary_path)
        info = binary.stat(follow_symlinks=False)
        proc = Path("/proc") / str(qualification.pid)
        executable = (proc / "exe").resolve(strict=True)
        cwd = (proc / "cwd").resolve(strict=True)
        tail = (proc / "stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
        start_ticks = int(tail[19])
    except (OSError, ValueError, IndexError) as exc:
        raise base.ProbeFailure("qualified seekdb process became unreadable") from exc
    identity = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    if (executable != binary or cwd != Path(qualification.base_dir)
            or start_ticks != qualification.process_start_ticks
            or identity != qualification.binary_identity
            or _sha256(binary) != qualification.binary_sha256):
        raise base.ProbeFailure("qualified seekdb process or ELF changed during probe")


def fixture_sql(db: str) -> tuple[list[str], dict[int, Any]]:
    state = functional.fixture(functional.SIGNED)
    table = f"{base.ident(db)}.{base.ident(TABLE)}"
    return [
        f"CREATE TABLE {table}(id BIGINT NOT NULL,a TEXT NOT NULL,b TEXT NOT NULL,PRIMARY KEY(id))",
        f"CREATE FULLTEXT INDEX {base.ident(INDEX_A)} ON {table}(a) WITH PARSER beng",
        f"ALTER TABLE {table} ADD FULLTEXT INDEX {base.ident(INDEX_B)}(b) WITH PARSER beng",
        functional.insert_sql(db, functional.SIGNED, state),
    ], state


def target_sql(db: str) -> str:
    return (
        f"SELECT /*+ INDEX({TABLE} {INDEX_A}) OPT_PARAM('ROWSETS_MAX_ROWS',{ROWSETS}) */ "
        f"CAST(id AS CHAR),CAST(SCORE() AS CHAR) FROM {base.ident(db)}.{base.ident(TABLE)} "
        f"WHERE MATCH(a^1,b^1, '{functional.TOKEN_A} {functional.TOKEN_B}', "
        "'operator=or;type=best_fields;boost=1')"
    )


def _operators(rows: Sequence[Sequence[str]]) -> list[str]:
    operators = []
    for row in rows:
        if len(row) != 1 or not row[0].startswith("|"):
            continue
        cells = [cell.strip() for cell in row[0].split("|")[1:-1]]
        if len(cells) == 5 and re.fullmatch(r"[0-9]+", cells[0]):
            operators.append(cells[1].lstrip(" └├─│"))
    return operators


def _selected_details(rows: Sequence[Sequence[str]], operator_id: str) -> str:
    lines = [row[0] for row in rows if len(row) == 1]
    starts = [i for i, line in enumerate(lines)
              if re.match(rf"^\s*{re.escape(operator_id)}\s+-\s+", line)]
    if len(starts) != 1:
        raise SpillBoundary("selected FTS operator details are unavailable or ambiguous")
    details = []
    for line in lines[starts[0]:]:
        if details and re.match(r"^\s*[0-9]+\s+-\s+", line):
            break
        details.append(line)
    return " ".join(" ".join(details).split())


def validate_mixed_plan(rows: list[list[str]]) -> dict[str, Any]:
    operators = _operators(rows)
    if any("SORT" in operator.upper() for operator in operators):
        raise SpillBoundary("target plan contains a visible outer SORT")
    selected = functional.parse_selected_plan(
        rows, TABLE, INDEX_A, "a", ("a", "b"), False,
        "es", es_score_type="best_fields")
    details = _selected_details(rows, selected["operator_id"])
    rowsets = re.findall(r"\browset\s*=\s*([0-9]+)\b", details, re.I)
    if rowsets != [str(ROWSETS)]:
        raise SpillBoundary("selected FTS operator does not prove effective ROWSETS_MAX_ROWS=4")
    selected.update(visible_operators=operators, no_visible_outer_sort=True,
                    effective_rowsets=ROWSETS)
    return selected


def _parse_scores(rows: list[list[str]], expected: list[int]) -> dict[int, Decimal]:
    try:
        ordered = sorted(rows, key=lambda row: base.parse_decimal_id(row[0]))
    except (IndexError, TypeError) as exc:
        raise base.ProbeFailure("score query returned malformed rows") from exc
    parsed = functional.parse_score_rows(ordered, expected, 1)
    return {key: values[0] for key, values in parsed.items()}


def expected_es_scores(state: dict[int, Any], a_rows: list[list[str]],
                       b_rows: list[list[str]]) -> dict[int, Decimal]:
    tokens = {functional.TOKEN_A, functional.TOKEN_B}
    a_ids = functional.expected_ids(state, "a", tokens)
    b_ids = functional.expected_ids(state, "b", tokens)
    scores_a, scores_b = _parse_scores(a_rows, a_ids), _parse_scores(b_rows, b_ids)
    expected = {key: max(value for value in (scores_a.get(key), scores_b.get(key))
                         if value is not None)
                for key in sorted(set(a_ids) | set(b_ids))}
    if len(expected) <= ROWSETS or len(expected) > MAX_TARGET_ROWS:
        raise SpillBoundary("fixture result does not exceed ROWSETS within transport bound")
    return expected


def ranked(scores: dict[int, Decimal]) -> list[tuple[int, Decimal, int]]:
    return [(key, score, rank) for rank, (key, score) in enumerate(
        sorted(scores.items(), key=lambda item: (-item[1], item[0])), 1)]


def parse_tagged_result(rows: list[list[str]], expected: dict[int, Decimal]) -> dict[str, Any]:
    if not rows or len(rows[-1]) != 2 or rows[-1][0] != TRACE_TAG:
        raise base.ProbeFailure("target result lacks the final tagged trace row")
    trace = rows[-1][1]
    if TRACE_RE.fullmatch(trace) is None:
        raise base.ProbeFailure("tagged last_trace_id is malformed")
    target_rows = rows[:-1]
    if len(target_rows) > MAX_TARGET_ROWS:
        raise base.ProbeFailure("target result exceeds persistent transport bound")
    actual = _parse_scores(target_rows, sorted(expected))
    if actual != expected:
        raise base.ProbeFailure("mixed ES scores differ from single-family references")
    return {"trace_id": trace, "row_count": len(actual),
            "scores": {str(key): str(value) for key, value in sorted(actual.items())},
            "ranked": [[str(key), str(score), rank]
                       for key, score, rank in ranked(actual)]}


def execute_tagged(runner: BoundedRunner, sql: str,
                   expected: dict[int, Decimal],
                   evidence: dict[str, Any] | None = None) -> dict[str, Any]:
    if re.search(r"\b(ORDER\s+BY|DISTINCT|GROUP\s+BY|WINDOW|LIMIT)\b", sql, re.I):
        raise ValueError("spill target SQL contains a prohibited visible operator clause")
    combined = sql.rstrip().rstrip(";") + f";\nSELECT '{TRACE_TAG}',last_trace_id()"
    rows = runner.session_execute(combined)
    if evidence is not None:
        evidence.update(combined_sql=combined, raw_rows=rows)
    result = parse_tagged_result(rows, expected)
    result.update(combined_sql=combined, raw_rows=rows)
    return result


def read_syslog_level(runner: BoundedRunner) -> str:
    rows = runner.run(
        "SELECT name,value FROM oceanbase.__all_virtual_sys_parameter_stat "
        "WHERE name='syslog_level'")
    allowed = {"DEBUG", "TRACE", "WDIAG", "EDIAG", "INFO", "WARN", "ERROR"}
    if len(rows) != 1 or len(rows[0]) != 2 or rows[0][0] != "syslog_level" \
            or rows[0][1].upper() not in allowed:
        raise SpillBoundary("syslog_level local state is unreadable or unsupported")
    return rows[0][1].upper()


def read_event(runner: BoundedRunner) -> EventState:
    rows = runner.run(
        "SELECT CAST(tp_no AS CHAR),tp_name,CAST(tp_frequency AS CHAR),"
        "CAST(tp_error_code AS CHAR),CAST(tp_occur AS CHAR),CAST(tp_match AS CHAR) "
        "FROM oceanbase.__all_virtual_tracepoint_info WHERE tp_no=246")
    if len(rows) != 1 or len(rows[0]) != 6:
        raise SpillBoundary("event 246 local state is unavailable or ambiguous")
    try:
        values = [base.parse_decimal_id(value) for value in (rows[0][0], *rows[0][2:])]
    except Exception as exc:
        raise base.ProbeFailure("event 246 returned malformed mutable fields") from exc
    state = EventState(values[0], rows[0][1], *values[1:])
    if state.number != 246 or state.name != "EN_SORT_IMPL_FORCE_DO_DUMP" \
            or state.error_code > 0 or min(state.frequency, state.occur, state.match) < 0:
        raise base.ProbeFailure("event 246 identity or mutable state is contradictory")
    return state


def set_syslog(runner: BoundedRunner, level: str) -> str:
    rows = runner.run(f"ALTER SYSTEM SET syslog_level='{level}'")
    actual = read_syslog_level(runner)
    if rows or actual != level:
        raise base.ProbeFailure("syslog_level mutation did not verify")
    return actual


def _event_sql(state: EventState) -> str:
    parts = ["ALTER SYSTEM SET_TP tp_no=246", f"error_code={abs(state.error_code)}",
             f"frequency={state.frequency}", f"match={state.match}"]
    if state.occur > 0:
        parts.append(f"occur={state.occur}")
    return ",".join(parts)


def set_event(runner: BoundedRunner, desired: EventState) -> EventState:
    rows = runner.run(_event_sql(desired))
    actual = read_event(runner)
    if rows or actual != desired:
        raise base.ProbeFailure("event 246 mutation did not verify exactly")
    return actual


def event_off() -> EventState:
    return EventState(246, "EN_SORT_IMPL_FORCE_DO_DUMP", 0, 0, 0, 0)


def event_injected() -> EventState:
    return EventState(246, "EN_SORT_IMPL_FORCE_DO_DUMP", 1, -1, 0, 0)


class LogWindow:
    """Bounded inode-aware interval over this instance's main observer logs."""

    def __init__(self, base_dir: Path, max_bytes: int = MAX_LOG_BYTES) -> None:
        self.log_dir = base_dir.resolve(strict=True) / "log"
        self.max_bytes = max_bytes
        self.entries: dict[tuple[int, int], LogEntry] = {}

    @staticmethod
    def _candidates(log_dir: Path) -> list[Path]:
        paths = []
        for path in log_dir.glob("seekdb.log*"):
            if ".wf" in path.name or path.is_symlink():
                continue
            info = path.stat(follow_symlinks=False)
            if stat.S_ISREG(info.st_mode):
                if path.suffix in {".zst", ".gz", ".xz"}:
                    raise SpillBoundary("compressed main-log rotation is unreadable")
                paths.append(path.resolve(strict=True))
        return sorted(paths)

    def open(self) -> "LogWindow":
        candidates = self._candidates(self.log_dir)
        if not candidates:
            raise SpillBoundary("observer main-log inventory is empty")
        try:
            for path in candidates:
                stream = path.open("rb")
                info = os.fstat(stream.fileno())
                identity = (info.st_dev, info.st_ino)
                if identity in self.entries:
                    stream.close()
                else:
                    self.entries[identity] = LogEntry(path, *identity, info.st_size, stream)
                    if len(self.entries) > MAX_LOG_FILES:
                        raise SpillBoundary("observer main-log inode inventory is unbounded")
        except Exception:
            self.close()
            raise
        return self

    def read(self) -> list[str]:
        pieces: list[bytes] = []
        total = 0
        seen = set(self.entries)
        for identity, entry in self.entries.items():
            info = os.fstat(entry.stream.fileno())
            if (info.st_dev, info.st_ino) != identity or info.st_size < entry.size:
                raise SpillBoundary("observer main log was truncated or replaced")
            size = info.st_size - entry.size
            total += size
            if total > self.max_bytes:
                raise SpillBoundary("observer log interval exceeds bounded read")
            entry.stream.seek(entry.size)
            pieces.append(entry.stream.read(size))
        for path in self._candidates(self.log_dir):
            info = path.stat(follow_symlinks=False)
            identity = (info.st_dev, info.st_ino)
            if identity in seen:
                continue
            seen.add(identity)
            if len(seen) > MAX_LOG_FILES:
                raise SpillBoundary("observer main-log inode union is unbounded")
            total += info.st_size
            if total > self.max_bytes:
                raise SpillBoundary("rotated observer log interval exceeds bounded read")
            pieces.append(path.read_bytes())
        return [line for piece in pieces
                for line in piece.decode("utf-8", errors="replace").splitlines()]

    def close(self) -> None:
        for entry in self.entries.values():
            entry.stream.close()
        self.entries.clear()

    def __enter__(self) -> "LogWindow":
        return self.open()

    def __exit__(self, *_: object) -> None:
        self.close()


def find_dump(lines: Sequence[str], trace_id: str) -> dict[str, Any]:
    valid = []
    trace_token = re.compile(
        rf"(?<![0-9A-Za-z_-]){re.escape(trace_id)}(?![0-9A-Za-z_-])")
    for line in lines:
        if trace_token.search(line) is None or "dump sort file" not in line:
            continue
        row_match = re.search(r"\brows\s*[=:]\s*([0-9]+)", line)
        size_match = re.search(r"\bfile_size\s*[=:]\s*([0-9]+)", line)
        if row_match and int(row_match.group(1)) > 0:
            valid.append({"line_sha256": hashlib.sha256(line.encode()).hexdigest(),
                          "rows": int(row_match.group(1)),
                          "file_size": int(size_match.group(1)) if size_match else None,
                          "excerpt": line[:1000]})
    if not valid:
        raise SpillBoundary("exact target trace has no successful positive-row dump record")
    return {"trace_id": trace_id, "matching_dump_count": len(valid), "records": valid}


def verify_catalog(runner: BoundedRunner, db: str,
                   evidence: dict[str, Any]) -> dict[str, Any]:
    # A readable but malformed/wrong-family snapshot remains a hard failure in
    # the existing resolver.  Only an unreadable catalog query is a boundary.
    evidence.update(status="RUNNING", queries=[])

    class RecordingReader:
        failure: Exception | None = None

        def run(self, sql: str) -> list[list[str]]:
            record: dict[str, Any] = {"sql": sql}
            evidence["queries"].append(record)
            try:
                rows = runner.run(sql)
                record["rows"] = rows
                return rows
            except Exception as exc:
                self.failure = exc
                record.update(error_type=type(exc).__name__, error=str(exc)[:1000])
                raise

    reader = RecordingReader()
    try:
        snapshot = catalog.read_multi_fts_catalog(reader, db, TABLE)
    except base.CoverageBoundary as exc:
        if reader.failure is None:
            raise SpillBoundary("catalog reader capability is unavailable") from exc
        if re.search(r"permission|denied|unknown table|doesn't exist|not supported|unsupported",
                     str(reader.failure), re.I):
            raise SpillBoundary(f"catalog capability is unavailable: {reader.failure}") from exc
        raise reader.failure
    evidence["snapshot"] = asdict(snapshot)
    resolution = catalog.resolve_multi_fts_families(
        snapshot.base_row, snapshot.base_columns, snapshot.all_aux,
        snapshot.show_index_rows,
        (catalog.ExpectedFamily(INDEX_A, "native_signed", ("a",)),
         catalog.ExpectedFamily(INDEX_B, "sequence", ("b",))))
    if [family.kind for family in resolution.families] != ["native_signed", "sequence"] \
            or len(resolution.mapping_table_ids) != 2:
        raise base.ProbeFailure("catalog did not positively resolve the NS fixture")
    evidence.update(status="PASS", resolution=asdict(resolution))
    return evidence


def restore_mutations(client: Any, event_original: EventState | None,
                      syslog_original: str | None, timeout: float,
                      clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    errors = []
    observed: dict[str, Any] = {}
    runner = BoundedRunner(client, timeout, max_calls=8, clock=clock)
    if event_original is not None:
        try:
            observed["event"] = asdict(set_event(runner, event_original))
        except Exception as exc:
            errors.append(f"event:{type(exc).__name__}:{str(exc)[:500]}")
    if syslog_original is not None:
        try:
            observed["syslog_level"] = set_syslog(runner, syslog_original)
        except Exception as exc:
            errors.append(f"syslog:{type(exc).__name__}:{str(exc)[:500]}")
    return {"attempted": event_original is not None or syslog_original is not None,
            "passed": not errors, "errors": errors, "observed": observed}


def run_probe(client: Any, base_dir: Path, qualification: RuntimeQualification,
              *, token: str | None = None, overall_timeout: float = 600,
              restore_timeout: float = 30, cleanup_timeout: float = 30,
              clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    db = base.database_name(token or secrets.token_hex(8))
    report: dict[str, Any] = {
        "status": "FAIL", "database": db, "qualification": asdict(qualification),
        "live_sql_executed": False, "spill_executed": False, "stages": [],
        "restoration": {"attempted": False, "attempts": [],
                        "final_restored": True, "final_state": {}},
        "cleanup": None,
    }
    main = BoundedRunner(client, overall_timeout, max_calls=MAX_CALLS, clock=clock)
    owned = False
    syslog_original: str | None = None
    event_original: EventState | None = None
    mutation_attempted = False
    try:
        verify_qualified_process(qualification)
        report["qualification"]["engine_version"] = verify_engine_revision(
            main, qualification.source_sha)
        report["qualification"]["enable_async_syslog"] = verify_synchronous_logging(main)
        main.run(f"CREATE DATABASE {base.ident(db)}")
        owned = True
        report["live_sql_executed"] = True
        statements, state = fixture_sql(db)
        for statement in statements[:-1]:
            main.run(statement)
            report["stages"].append({"sql": statement, "status": "complete"})
        if main.session_execute(statements[-1]):
            raise base.ProbeFailure("fixture INSERT unexpectedly returned rows")
        report["catalog"] = {}
        verify_catalog(main, db, report["catalog"])

        refs = {}
        report["references"] = refs
        for field, index in (("a", INDEX_A), ("b", INDEX_B)):
            sql = functional.es_sql(db, TABLE, (field,), index, "best_fields")
            raw_plan = main.run("EXPLAIN " + sql)
            refs[field] = {"sql": sql, "explain": {"raw_rows": raw_plan}}
            selected_ref = functional.parse_selected_plan(
                raw_plan, TABLE, index, field, (field,), False,
                "es", es_score_type="best_fields")
            if selected_ref["name"] != f"{TABLE}({index})":
                raise base.ProbeFailure("single-family ES reference selected a different index")
            refs[field]["explain"]["selected"] = selected_ref
            refs[field]["rows"] = main.run(sql)
        expected = expected_es_scores(state, refs["a"]["rows"], refs["b"]["rows"])

        sql = target_sql(db)
        before_raw = main.run("EXPLAIN " + sql)
        report["target"] = {"sql": sql, "sql_sha256": hashlib.sha256(sql.encode()).hexdigest(),
                            "explain_before": {"raw_rows": before_raw}}
        before = validate_mixed_plan(before_raw)
        report["target"]["explain_before"]["selected"] = before

        syslog_original, event_original = read_syslog_level(main), read_event(main)
        mutation_attempted = True
        set_syslog(main, "TRACE")
        set_event(main, event_off())
        report["baseline"] = {}
        baseline = execute_tagged(main, sql, expected, report["baseline"])
        report["baseline"] = baseline
        set_event(main, event_injected())
        report["injected"] = {}
        with LogWindow(base_dir) as window:
            injected = execute_tagged(main, sql, expected, report["injected"])
            log_lines = window.read()
        report["spill_executed"] = True
        report["baseline"], report["injected"] = baseline, injected
        if baseline["scores"] != injected["scores"] or baseline["ranked"] != injected["ranked"]:
            raise base.ProbeFailure("injected result differs from event-off result")
        encoded_log = "\n".join(log_lines).encode()
        report["log_interval"] = {
            "line_count": len(log_lines), "sha256": hashlib.sha256(encoded_log).hexdigest(),
            "target_trace_lines": [line[:1000] for line in log_lines
                                   if injected["trace_id"] in line][:100],
        }
        report["dump"] = find_dump(log_lines, injected["trace_id"])

        # Restore observer-global state before issuing EXPLAIN or any other SQL.
        initial_restore = restore_mutations(
            client, event_original, syslog_original, restore_timeout, clock)
        report["restoration"]["attempted"] = True
        report["restoration"]["attempts"].append(
            {"phase": "initial", **initial_restore})
        report["restoration"]["final_restored"] = initial_restore["passed"]
        report["restoration"]["final_state"] = initial_restore["observed"]
        if not initial_restore["passed"]:
            raise base.ProbeFailure("observer-global spill controls did not restore")
        mutation_attempted = False

        after_raw = main.run("EXPLAIN " + sql)
        report["target"]["explain_after"] = {"raw_rows": after_raw}
        after = validate_mixed_plan(after_raw)
        report["target"]["explain_after"]["selected"] = after
        if before["fingerprint"] != after["fingerprint"]:
            raise base.ProbeFailure("target plan changed around spill execution")
        verify_qualified_process(qualification)
        report["status"] = "SCOPED_PASS"
    except base.CoverageBoundary as exc:
        report.update(status="COVERAGE_BOUNDARY", error_type=type(exc).__name__,
                      error=str(exc)[:4000])
    except Exception as exc:
        report.update(status="FAIL", error_type=type(exc).__name__, error=str(exc)[:4000])
    finally:
        if mutation_attempted:
            final_restore = restore_mutations(
                client, event_original, syslog_original, restore_timeout, clock)
            report["restoration"]["attempted"] = True
            phase = "retry" if report["restoration"]["attempts"] else "initial"
            report["restoration"]["attempts"].append(
                {"phase": phase, **final_restore})
            report["restoration"]["final_restored"] = final_restore["passed"]
            report["restoration"]["final_state"] = final_restore["observed"]
        if any(not attempt["passed"] for attempt in report["restoration"]["attempts"]):
            report.setdefault("prior_status", report["status"])
            report["status"] = "FAIL"
        if owned:
            try:
                verify_qualified_process(qualification)
                cleanup = BoundedRunner(client, cleanup_timeout, max_calls=1, clock=clock)
                cleanup.run(f"DROP DATABASE {base.ident(db)}")
                report["cleanup"] = {"attempted": True, "passed": True,
                                     "exact_owned_database": db}
            except Exception as exc:
                report["cleanup"] = {"attempted": True, "passed": False,
                                     "exact_owned_database": db,
                                     "error_type": type(exc).__name__, "error": str(exc)[:500]}
                report.setdefault("prior_status", report["status"])
                report["status"] = "FAIL"
        else:
            report["cleanup"] = {"attempted": False,
                                 "passed": True if main.dispatched == 0 else None,
                                 "reason": "database ownership was not established"}
        report["main_sql_calls"] = main.calls
    return report


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--obclient", required=True, type=Path)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--base-dir", required=True, type=Path)
    parser.add_argument("--runner-temp", required=True, type=Path)
    parser.add_argument("--source-root", required=True, type=Path)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--host", default="127.0.0.1",
                        choices=("127.0.0.1", "localhost", "::1"))
    parser.add_argument("--user", default="root")
    parser.add_argument("--timeout", default=120, type=int)
    parser.add_argument("--overall-timeout", default=600, type=float)
    parser.add_argument("--output", required=True, type=Path)
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        qualification = qualify_runtime(args.base_dir, args.binary, args.runner_temp,
                                        args.source_root, args.source_sha, args.port)
        client = base.Client(args.obclient, args.host, args.port, args.user, args.timeout)
        report = run_probe(client, args.base_dir, qualification,
                           overall_timeout=args.overall_timeout)
    except base.CoverageBoundary as exc:
        report = {"status": "COVERAGE_BOUNDARY", "live_sql_executed": False,
                  "qualification": {"source_sha": args.source_sha},
                  "error_type": type(exc).__name__, "error": str(exc)[:4000]}
    except Exception as exc:
        report = {"status": "FAIL", "live_sql_executed": False,
                  "qualification": {"source_sha": args.source_sha},
                  "error_type": type(exc).__name__, "error": str(exc)[:4000]}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_name(args.output.name + f".tmp.{os.getpid()}")
    temporary.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    temporary.replace(args.output)
    print(json.dumps({"status": report["status"], "output": str(args.output)}))
    return {"SCOPED_PASS": 0, "COVERAGE_BOUNDARY": 3, "FAIL": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
