#!/usr/bin/env python3
"""Local, non-official paired timing for MiniVectorDB vector TopK.

Historical diagnostic entry point. For complete cgroup-based local measurement
use tests/local_performance.py; see docs/LOCAL_PERFORMANCE.md.

This script is deliberately stdlib-only.  It loads the same deterministic
10,000 x 128-dimensional float32 data set into three fresh data directories,
runs A1 (baseline), B (candidate), A2 (baseline) sequentially, and records both
raw request timings and process-level diagnostics.  It validates every formal
TopK response, compares A1/B/A2 results, and independently recomputes a small
subset with a Python float32 brute-force reference.

It is not a judge and does not measure cgroup v2 memory.peak/io.stat.  Process
VmHWM//proc IO shown in the report are diagnostics only, not official E,
memory, I/O, rank, or score.  This script is intended for a supervisor-run
resource window; do not run it while the host gate forbids database processes.
"""

import argparse
import hashlib
import json
import math
import os
import pathlib
import random
import selectors
import shutil
import signal
import statistics
import struct
import subprocess
import sys
import time

DEFAULT_ROWS = 10000
DEFAULT_DIM = 128
DEFAULT_QUERIES = 1000
DEFAULT_K = 10
DEFAULT_BATCH = 100
DEFAULT_SEED = 20260214
DEFAULT_WARMUP = 20
DEFAULT_CROSS_CHECKS = 5
DEFAULT_DRIFT = 0.05


class BenchFailure(RuntimeError):
    pass


def fail(message):
    raise BenchFailure(message)


def f32(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def number_text(value):
    # Nine significant decimal digits round-trip every binary32 value used
    # here.  The database parses this text and stores it as float32.
    return format(value, ".9g")


def vector_literal(values):
    return "[" + ",".join(number_text(value) for value in values) + "]"


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def sha256_texts(parts):
    digest = hashlib.sha256()
    for part in parts:
        data = part.encode("utf-8")
        digest.update(struct.pack("<Q", len(data)))
        digest.update(data)
    return digest.hexdigest()


def git_source_info():
    repo = pathlib.Path(__file__).resolve().parent.parent
    info = {"repo": str(repo), "head": "unavailable", "dirty_status": []}
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            timeout=10)
        if result.returncode == 0:
            info["head"] = result.stdout.strip()
        result = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain", "--",
             "src", "Makefile", "Dockerfile"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            timeout=10)
        if result.returncode == 0:
            info["dirty_status"] = result.stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        pass
    return info


class Session:
    def __init__(self, binary, data_dir, stderr_path, startup_timeout,
                 request_timeout):
        self.binary = str(binary)
        self.data_dir = pathlib.Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.stderr_path = pathlib.Path(stderr_path)
        self.startup_timeout = startup_timeout
        self.request_timeout = request_timeout
        self.proc = None
        self.selector = None
        self.buffer = b""
        self.sequence = 0
        self.stderr_file = None

    def start(self):
        if self.proc is not None:
            fail("session already started")
        self.stderr_file = open(self.stderr_path, "ab", buffering=0)
        self.proc = subprocess.Popen(
            [self.binary, "--data-dir", str(self.data_dir)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.stderr_file,
            start_new_session=True,
        )
        os.set_blocking(self.proc.stdout.fileno(), False)
        self.selector = selectors.DefaultSelector()
        self.selector.register(self.proc.stdout, selectors.EVENT_READ)
        self.buffer = b""
        message = self._read_json(self.startup_timeout)
        if message != {"type": "ready"}:
            fail(f"expected ready handshake, got {message!r}")

    def _read_json(self, timeout):
        deadline = time.monotonic() + timeout
        while b"\n" not in self.buffer:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                fail("timed out waiting for JSONL response")
            if not self.selector.select(remaining):
                fail("timed out waiting for JSONL response")
            chunk = os.read(self.proc.stdout.fileno(), 65536)
            if not chunk:
                fail("database exited before a response")
            self.buffer += chunk
        line, self.buffer = self.buffer.split(b"\n", 1)

        def reject_constant(value):
            raise ValueError(f"non-finite JSON number: {value}")

        try:
            return json.loads(line.decode("utf-8"),
                              parse_constant=reject_constant)
        except (UnicodeDecodeError, ValueError) as exc:
            fail(f"invalid JSON response {line[:240]!r}: {exc}")

    def request(self, sql, mode="exact"):
        self.sequence += 1
        request = {
            "id": self.sequence,
            "op": "execute",
            "sql": sql,
            "search_mode": mode,
        }
        data = (json.dumps(request, ensure_ascii=False, allow_nan=False) +
                "\n").encode("utf-8")
        try:
            self.proc.stdin.write(data)
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            fail(f"database stopped accepting requests: {exc}")
        response = self._read_json(self.request_timeout)
        if not isinstance(response, dict):
            fail(f"response is not an object: {response!r}")
        if response.get("id") != self.sequence or type(response.get("id")) is not int:
            fail(f"response id mismatch: {response!r}")
        if type(response.get("ok")) is not bool:
            fail(f"response missing boolean ok: {response!r}")
        if response["ok"] is not True:
            error = response.get("error", {})
            fail(f"SQL failed [{error.get('code')}]: {error.get('message')}")
        return response

    def diagnostics(self):
        if self.proc is None:
            return {}
        result = {
            "scope": "process-only diagnostic, not cgroup memory.peak/io.stat",
            "pid": self.proc.pid,
            "vm_hwm_kb": None,
            "vm_rss_kb": None,
            "io_read_bytes": None,
            "io_write_bytes": None,
        }
        try:
            status = pathlib.Path(f"/proc/{self.proc.pid}/status").read_text()
            for line in status.splitlines():
                if line.startswith("VmHWM:"):
                    result["vm_hwm_kb"] = int(line.split()[1])
                elif line.startswith("VmRSS:"):
                    result["vm_rss_kb"] = int(line.split()[1])
        except (OSError, ValueError, IndexError):
            pass
        try:
            io = pathlib.Path(f"/proc/{self.proc.pid}/io").read_text()
            for line in io.splitlines():
                if line.startswith("read_bytes:"):
                    result["io_read_bytes"] = int(line.split()[1])
                elif line.startswith("write_bytes:"):
                    result["io_write_bytes"] = int(line.split()[1])
        except (OSError, ValueError, IndexError):
            pass
        try:
            total = 0
            for root, _dirs, files in os.walk(self.data_dir):
                for name in files:
                    total += (pathlib.Path(root) / name).stat().st_size
            result["data_dir_bytes"] = total
        except OSError:
            result["data_dir_bytes"] = None
        return result

    def close(self):
        if self.proc is None:
            if self.stderr_file is not None:
                self.stderr_file.close()
                self.stderr_file = None
            return
        if self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        for stream in (self.proc.stdin, self.proc.stdout):
            try:
                stream.close()
            except Exception:
                pass
        if self.selector is not None:
            self.selector.close()
            self.selector = None
        if self.stderr_file is not None:
            self.stderr_file.close()
            self.stderr_file = None
        self.proc = None

    def stop(self):
        if self.proc is None:
            fail("database is not running")
        # Send the protocol shutdown explicitly, then verify exit and stdout.
        self.sequence += 1
        request = {"id": self.sequence, "op": "shutdown"}
        data = (json.dumps(request, ensure_ascii=False, allow_nan=False) +
                "\n").encode("utf-8")
        try:
            self.proc.stdin.write(data)
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            fail(f"database stopped before shutdown: {exc}")
        response = self._read_json(self.request_timeout)
        if response.get("id") != self.sequence or response.get("ok") is not True:
            fail(f"shutdown acknowledgement mismatch: {response!r}")
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            returncode = self.proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            fail("database did not exit after shutdown")
        extra = self.buffer
        while self.selector.select(0.1):
            chunk = os.read(self.proc.stdout.fileno(), 65536)
            if not chunk:
                break
            extra += chunk
        if extra:
            fail(f"extra stdout after shutdown: {extra[:240]!r}")
        if returncode != 0:
            fail(f"database exited with {returncode} after shutdown")
        self.selector.close()
        self.selector = None
        self.proc.stdout.close()
        self.stderr_file.close()
        self.stderr_file = None
        self.proc = None


class Workload:
    def __init__(self, rows, dim, queries, k, batch, seed, mode):
        self.rows = rows
        self.dim = dim
        self.k = k
        self.batch = batch
        self.seed = seed
        self.mode = mode
        self.row_map = {}
        rng = random.Random(seed)
        for row_id in range(1, rows + 1):
            vector = [f32(rng.uniform(-1.0, 1.0)) for _ in range(dim)]
            category = "keep" if row_id % 2 == 0 else "other"
            self.row_map[row_id] = {"category": category, "vector": vector}
        self.create_sql = (
            f"CREATE TABLE docs (id BIGINT PRIMARY KEY, category VARCHAR(8), "
            f"embedding VECTOR({dim}));")
        self.index_sql = "CREATE VECTOR INDEX docs_vec ON docs(embedding);"
        self.batches = []
        self.batch_sizes = []
        for start in range(1, rows + 1, batch):
            end = min(start + batch, rows + 1)
            values = []
            for row_id in range(start, end):
                row = self.row_map[row_id]
                values.append(
                    "(%d,'%s','%s')" %
                    (row_id, row["category"], vector_literal(row["vector"])))
            self.batches.append("INSERT INTO docs VALUES " + ",".join(values) + ";")
            self.batch_sizes.append(end - start)
        self.queries = []
        for query_index in range(queries):
            query_vector = [f32(rng.uniform(-1.0, 1.0)) for _ in range(dim)]
            filtered = (query_index % 2 == 0)
            where = " WHERE category = 'keep'" if filtered else ""
            sql = (
                "SELECT id, L2_DISTANCE(embedding, '%s') AS distance "
                "FROM docs%s ORDER BY distance LIMIT %d;" %
                (vector_literal(query_vector), where, k))
            self.queries.append({
                "index": query_index,
                "filtered": filtered,
                "vector": query_vector,
                "sql": sql,
                "mode": mode,
            })
        self.data_digest = self._digest_data()
        self.load_digest = sha256_texts(
            [self.create_sql, self.index_sql] + self.batches)
        self.query_digest = sha256_texts(
            [query["sql"] + "\n" + query["mode"] for query in self.queries])

    def _digest_data(self):
        digest = hashlib.sha256()
        for row_id in range(1, self.rows + 1):
            row = self.row_map[row_id]
            digest.update(struct.pack("<q", row_id))
            digest.update(row["category"].encode("ascii"))
            digest.update(struct.pack("<I", self.dim))
            for value in row["vector"]:
                digest.update(struct.pack("<f", value))
        return digest.hexdigest()


def result_distance(row, query_vector):
    total = 0.0
    for left, right in zip(row["vector"], query_vector):
        difference = float(left) - float(right)
        total += difference * difference
    return math.sqrt(total)


def validate_query(spec, response, workload):
    columns = response.get("columns")
    if columns != ["id", "distance"]:
        fail(f"query {spec['index']}: columns {columns!r} != ['id','distance']")
    rows = response.get("rows")
    if not isinstance(rows, list):
        fail(f"query {spec['index']}: missing rows")
    if len(rows) != workload.k:
        fail(f"query {spec['index']}: got {len(rows)} rows, expected {workload.k}")
    seen = set()
    parsed = []
    previous_distance = None
    previous_id = None
    for row in rows:
        if not isinstance(row, list) or len(row) != 2:
            fail(f"query {spec['index']}: malformed row {row!r}")
        row_id, distance = row
        if type(row_id) is not int:
            fail(f"query {spec['index']}: non-integer id {row_id!r}")
        if row_id not in workload.row_map:
            fail(f"query {spec['index']}: invalid id {row_id}")
        if row_id in seen:
            fail(f"query {spec['index']}: duplicate id {row_id}")
        seen.add(row_id)
        if type(distance) not in (int, float) or not math.isfinite(distance):
            fail(f"query {spec['index']}: non-finite distance {distance!r}")
        distance = float(distance)
        source = workload.row_map[row_id]
        if spec["filtered"] and source["category"] != "keep":
            fail(f"query {spec['index']}: filtered row {row_id} has wrong category")
        expected = result_distance(source, spec["vector"])
        if not math.isclose(distance, expected, abs_tol=1e-5, rel_tol=1e-5):
            fail(f"query {spec['index']}: distance {distance} != {expected} "
                 f"for id {row_id}")
        if previous_distance is not None:
            if distance < previous_distance:
                fail(f"query {spec['index']}: distances not ascending")
            if distance == previous_distance and row_id <= previous_id:
                fail(f"query {spec['index']}: distance tie not PK ascending")
        previous_distance = distance
        previous_id = row_id
        parsed.append((row_id, distance))
    return parsed


def compare_results(label_a, results_a, label_b, results_b):
    if len(results_a) != len(results_b):
        return {"equal": False, "reason": "different query counts"}
    mismatches = []
    for left, right in zip(results_a, results_b):
        if left["ids"] != right["ids"]:
            mismatches.append({
                "query": left["index"],
                "reason": "id list differs",
                "a": left["ids"],
                "b": right["ids"],
            })
            continue
        for left_d, right_d in zip(left["distances"], right["distances"]):
            if not math.isclose(float(left_d), float(right_d),
                                abs_tol=1e-6, rel_tol=1e-6):
                mismatches.append({
                    "query": left["index"],
                    "reason": "distance differs",
                    "a": left_d,
                    "b": right_d,
                })
                break
        if len(mismatches) >= 10:
            break
    return {
        "equal": not mismatches,
        "mismatch_count_first_page": len(mismatches),
        "mismatches": mismatches,
        "a": label_a,
        "b": label_b,
    }


def cross_check(workload, reference_results, count):
    if count <= 0:
        return {"checked": 0, "ok": True}
    candidates = [0, 1] if len(workload.queries) >= 2 else [0]
    for index in (len(workload.queries) // 4,
                  len(workload.queries) // 2,
                  (3 * len(workload.queries)) // 4,
                  len(workload.queries) - 1):
        if 0 <= index < len(workload.queries) and index not in candidates:
            candidates.append(index)
    candidates = candidates[:count]
    checks = []
    for index in candidates:
        spec = workload.queries[index]
        ranked = []
        for row_id, row in workload.row_map.items():
            if spec["filtered"] and row["category"] != "keep":
                continue
            ranked.append((result_distance(row, spec["vector"]), row_id))
        ranked.sort(key=lambda item: (item[0], item[1]))
        expected = [row_id for _distance, row_id in ranked[:workload.k]]
        actual = reference_results[index]["ids"]
        checks.append({
            "query": index,
            "filtered": spec["filtered"],
            "expected_ids": expected,
            "actual_ids": actual,
            "ok": expected == actual,
        })
    return {
        "checked": len(checks),
        "ok": all(check["ok"] for check in checks),
        "checks": checks,
    }


def timing_stats(durations_ms):
    ordered = sorted(durations_ms)
    if not ordered:
        return {"count": 0}
    p95_index = min(len(ordered) - 1, int(0.95 * (len(ordered) - 1)))
    return {
        "count": len(ordered),
        "mean_ms": statistics.fmean(ordered),
        "median_ms": statistics.median(ordered),
        "p95_ms": ordered[p95_index],
        "min_ms": ordered[0],
        "max_ms": ordered[-1],
        "total_s": sum(ordered) / 1000.0,
    }


def run_one(label, binary, workload, work_dir, search_mode, warmup_queries,
            startup_timeout, request_timeout):
    run_dir = pathlib.Path(work_dir) / label
    data_dir = run_dir / "data"
    stderr_path = run_dir / "stderr.log"
    run_dir.mkdir(parents=True, exist_ok=False)
    session = Session(binary, data_dir, stderr_path, startup_timeout,
                      request_timeout)
    try:
        session.start()
        create_start = time.perf_counter()
        session.request(workload.create_sql, mode=search_mode)
        create_s = time.perf_counter() - create_start

        load_batch_ms = []
        load_start = time.perf_counter()
        for sql, expected_count in zip(workload.batches, workload.batch_sizes):
            batch_start = time.perf_counter()
            response = session.request(sql, mode=search_mode)
            load_batch_ms.append((time.perf_counter() - batch_start) * 1000.0)
            if response.get("affected_rows") != expected_count:
                fail(f"{label}: batch affected_rows {response.get('affected_rows')} "
                     f"!= {expected_count}")
        load_s = time.perf_counter() - load_start

        prepare_start = time.perf_counter()
        session.request(workload.index_sql, mode=search_mode)
        prepare_s = time.perf_counter() - prepare_start

        warmup_count = min(warmup_queries, len(workload.queries))
        warmup_start = time.perf_counter()
        for spec in workload.queries[:warmup_count]:
            session.request(spec["sql"], mode=search_mode)
        warmup_s = time.perf_counter() - warmup_start

        raw = []
        durations_ms = []
        loop_start = time.perf_counter()
        for spec in workload.queries:
            request_start = time.perf_counter()
            response = session.request(spec["sql"], mode=search_mode)
            request_end = time.perf_counter()
            durations_ms.append((request_end - request_start) * 1000.0)
            raw.append((spec, response))
        loop_wall_s = time.perf_counter() - loop_start

        diagnostics = session.diagnostics()
        results = []
        for spec, response in raw:
            parsed = validate_query(spec, response, workload)
            results.append({
                "index": spec["index"],
                "filtered": spec["filtered"],
                "ids": [row_id for row_id, _distance in parsed],
                "distances": [distance for _row_id, distance in parsed],
                "duration_ms": durations_ms[spec["index"]],
            })

        session.stop()
        return {
            "label": label,
            "binary": str(binary),
            "stderr_log": str(stderr_path),
            "data_dir": str(data_dir),
            "create_s": create_s,
            "load_s": load_s,
            "load_batches": len(workload.batches),
            "load_batch_ms": load_batch_ms,
            "prepare_s": prepare_s,
            "warmup_queries": warmup_count,
            "warmup_s": warmup_s,
            "query_loop_wall_s": loop_wall_s,
            "query_timing": timing_stats(durations_ms),
            "query_durations_ms": durations_ms,
            "results": results,
            "diagnostics": diagnostics,
        }
    except Exception:
        session.close()
        raise


def write_jsonl(path, values):
    with open(path, "w", encoding="utf-8") as handle:
        for value in values:
            handle.write(json.dumps(value, ensure_ascii=False,
                                    allow_nan=False) + "\n")


def analysis(report, runs, workload, drift_threshold):
    a1 = runs["A1"]
    b = runs["B"]
    a2 = runs["A2"]
    a1_total = a1["query_timing"]["total_s"]
    b_total = b["query_timing"]["total_s"]
    a2_total = a2["query_timing"]["total_s"]
    drift = abs(a2_total - a1_total) / max(a1_total, 1e-9)
    equality_a1_b = compare_results("A1", a1["results"], "B", b["results"])
    equality_a2_b = compare_results("A2", a2["results"], "B", b["results"])
    equality_a1_a2 = compare_results("A1", a1["results"], "A2", a2["results"])
    checks = cross_check(workload, a1["results"],
                         report["config"]["cross_check_queries"])
    gain_a1 = 1.0 - (b_total / a1_total) if a1_total > 0 else None
    gain_a2 = 1.0 - (b_total / a2_total) if a2_total > 0 else None
    speedup_a1 = a1_total / b_total if b_total > 0 else None
    speedup_a2 = a2_total / b_total if b_total > 0 else None
    reasons = []
    if drift > drift_threshold:
        reasons.append(
            f"A1/A2 query-time drift {drift:.4%} exceeds "
            f"{drift_threshold:.2%}")
    if not equality_a1_b["equal"]:
        reasons.append("A1 and B results differ")
    if not equality_a2_b["equal"]:
        reasons.append("A2 and B results differ")
    if not equality_a1_a2["equal"]:
        reasons.append("A1 and A2 results differ")
    if not checks["ok"]:
        reasons.append("independent Python TopK cross-check differs")
    return {
        "scope": "local paired timing and process diagnostics only; "
                 "not official E/rank/score and not cgroup memory.peak/io.stat",
        "usable_for_local_comparison": not reasons,
        "reasons": reasons,
        "a1_a2_drift": {
            "a1_query_total_s": a1_total,
            "a2_query_total_s": a2_total,
            "absolute_s": abs(a2_total - a1_total),
            "relative": drift,
            "threshold": drift_threshold,
            "within_threshold": drift <= drift_threshold,
        },
        "candidate_vs_a1": {
            "query_total_s": b_total,
            "absolute_gain_s": a1_total - b_total,
            "relative_gain": gain_a1,
            "speedup": speedup_a1,
            "median_query_gain": (
                1.0 - b["query_timing"]["median_ms"] /
                a1["query_timing"]["median_ms"]
                if a1["query_timing"]["median_ms"] > 0 else None),
        },
        "candidate_vs_a2": {
            "query_total_s": b_total,
            "absolute_gain_s": a2_total - b_total,
            "relative_gain": gain_a2,
            "speedup": speedup_a2,
            "median_query_gain": (
                1.0 - b["query_timing"]["median_ms"] /
                a2["query_timing"]["median_ms"]
                if a2["query_timing"]["median_ms"] > 0 else None),
        },
        "result_equality": {
            "A1_vs_B": equality_a1_b,
            "A2_vs_B": equality_a2_b,
            "A1_vs_A2": equality_a1_a2,
        },
        "python_cross_check": checks,
    }


def default_work_dir(repo):
    base = repo / ".validation" / (
        "benchmark-vector-" + time.strftime("%Y%m%d-%H%M%S", time.gmtime()))
    candidate = base
    suffix = 0
    while candidate.exists():
        suffix += 1
        candidate = pathlib.Path(str(base) + f"-{suffix}")
    return candidate


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument("baseline", type=pathlib.Path)
    parser.add_argument("candidate", type=pathlib.Path)
    parser.add_argument("--rows", type=int, default=DEFAULT_ROWS, help="number of rows")
    parser.add_argument("--dim", type=int, default=DEFAULT_DIM, help="vector dimension")
    parser.add_argument("--queries", type=int, default=DEFAULT_QUERIES, help="formal TopK queries")
    parser.add_argument("--k", type=int, default=DEFAULT_K, help="TopK")
    parser.add_argument("--batch", type=int, default=DEFAULT_BATCH, help="rows per autocommit INSERT")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="deterministic data/query seed")
    parser.add_argument("--warmup-queries", type=int, default=DEFAULT_WARMUP, help="unmeasured warmup queries")
    parser.add_argument("--cross-check-queries", type=int,
                        default=DEFAULT_CROSS_CHECKS, help="Python brute-force checks")
    parser.add_argument("--drift-threshold", type=float, default=DEFAULT_DRIFT, help="A1/A2 drift limit")
    parser.add_argument("--startup-timeout", type=float, default=120.0, help="ready timeout seconds")
    parser.add_argument("--request-timeout", type=float, default=60.0, help="per-request timeout seconds")
    parser.add_argument("--search-mode", choices=("exact", "ann"),
                        default="exact")
    parser.add_argument("--work-dir", type=pathlib.Path, default=None)
    parser.add_argument("--smoke", action="store_true",
                        help="use a small plumbing run unless explicitly overridden")
    parser.add_argument("--clean-data", action="store_true",
                        help="remove per-run data directories after the report")
    args = parser.parse_args(argv)

    if args.smoke:
        if args.rows == DEFAULT_ROWS:
            args.rows = 600
        if args.dim == DEFAULT_DIM:
            args.dim = 32
        if args.queries == DEFAULT_QUERIES:
            args.queries = 40
        if args.batch == DEFAULT_BATCH:
            args.batch = 50
        if args.warmup_queries == DEFAULT_WARMUP:
            args.warmup_queries = 4
        if args.cross_check_queries == DEFAULT_CROSS_CHECKS:
            args.cross_check_queries = 3
    if args.rows <= 0 or args.dim <= 0 or args.queries <= 0 or args.k <= 0:
        parser.error("rows, dim, queries and k must be positive")
    if args.batch <= 0:
        parser.error("batch must be positive")
    if args.rows < args.k or args.queries < 1:
        parser.error("the workload must have at least k rows and one query")
    if (args.rows + 1) // 2 < args.k:
        parser.error("the keep-category side must contain at least k rows")
    if args.warmup_queries < 0 or args.cross_check_queries < 0:
        parser.error("warmup/cross-check counts must be non-negative")
    if not (0.0 <= args.drift_threshold < 1.0):
        parser.error("drift threshold must be in [0, 1)")
    baseline = args.baseline.resolve()
    candidate = args.candidate.resolve()
    if not baseline.is_file():
        parser.error(f"baseline binary not found: {baseline}")
    if not candidate.is_file():
        parser.error(f"candidate binary not found: {candidate}")
    repo = pathlib.Path(__file__).resolve().parent.parent
    work_dir = (args.work_dir.resolve() if args.work_dir is not None
                else default_work_dir(repo))
    work_dir.mkdir(parents=True, exist_ok=False)

    config = {
        "rows": args.rows,
        "dim": args.dim,
        "queries": args.queries,
        "k": args.k,
        "batch": args.batch,
        "seed": args.seed,
        "warmup_queries": args.warmup_queries,
        "cross_check_queries": args.cross_check_queries,
        "drift_threshold": args.drift_threshold,
        "search_mode": args.search_mode,
        "smoke": args.smoke,
        "batch_semantics": "one autocommit multi-row INSERT per batch",
    }
    report = {
        "scope": "local non-official paired timing and process diagnostics only",
        "warning": "Not cgroup memory.peak/io.stat, not official E, rank or score.",
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "config": config,
        "source": git_source_info(),
        "binaries": {
            "baseline": str(baseline),
            "candidate": str(candidate),
            "baseline_sha256": sha256_file(baseline),
            "candidate_sha256": sha256_file(candidate),
        },
        "work_dir": str(work_dir),
    }
    try:
        print("generating deterministic workload", flush=True)
        workload = Workload(args.rows, args.dim, args.queries, args.k,
                            args.batch, args.seed, args.search_mode)
        report["workload"] = {
            "data_sha256": workload.data_digest,
            "load_requests_sha256": workload.load_digest,
            "query_requests_sha256": workload.query_digest,
            "create_sql": workload.create_sql,
            "index_sql": workload.index_sql,
            "batch_count": len(workload.batches),
            "batch_sizes": workload.batch_sizes,
        }
        write_jsonl(work_dir / "queries.jsonl", workload.queries)
        write_jsonl(
            work_dir / "load_requests.jsonl",
            [{"batch": index, "expected_rows": count, "sql": sql}
             for index, (sql, count) in enumerate(
                 zip(workload.batches, workload.batch_sizes))])
        runs = {}
        for label, binary in (("A1", baseline), ("B", candidate),
                              ("A2", baseline)):
            print(f"running {label}: {binary}", flush=True)
            runs[label] = run_one(
                label, binary, workload, work_dir, args.search_mode,
                args.warmup_queries, args.startup_timeout,
                args.request_timeout)
            write_jsonl(
                work_dir / f"queries-{label}.jsonl",
                [dict(result, query=workload.queries[result["index"]])
                 for result in runs[label]["results"]])
            print(
                f"{label}: query_total={runs[label]['query_timing']['total_s']:.6f}s "
                f"median={runs[label]['query_timing']['median_ms']:.3f}ms",
                flush=True)
        report["runs"] = runs
        report["analysis"] = analysis(report, runs, workload,
                                      args.drift_threshold)
        report["status"] = (
            "LOCAL_MEASUREMENT_VALID" if
            report["analysis"]["usable_for_local_comparison"] else "UNUSABLE")
        report["performance_claim"] = (
            "none; only raw local paired timings are reported")
        (work_dir / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(f"report: {work_dir / 'report.json'}", flush=True)
        print(
            "A1/A2 drift=%.4f%%; candidate gain vs A1=%.4f%%, vs A2=%.4f%%; "
            "measurement_valid=%s" % (
                report["analysis"]["a1_a2_drift"]["relative"] * 100.0,
                (report["analysis"]["candidate_vs_a1"]["relative_gain"] or 0.0) * 100.0,
                (report["analysis"]["candidate_vs_a2"]["relative_gain"] or 0.0) * 100.0,
                report["analysis"]["usable_for_local_comparison"]),
            flush=True)
        if args.clean_data:
            for label in ("A1", "B", "A2"):
                shutil.rmtree(runs[label]["data_dir"], ignore_errors=True)
        return 0 if report["analysis"]["usable_for_local_comparison"] else 1
    except Exception as exc:
        report["status"] = "FAILED"
        report["error"] = f"{type(exc).__name__}: {exc}"
        (work_dir / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(f"FAILED: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
