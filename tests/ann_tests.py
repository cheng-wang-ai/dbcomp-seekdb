#!/usr/bin/env python3
"""Focused ANN and Stage5 compact-view regressions.

These tests use the production SQL semantics through either the normal JSONL
process interface or a test-only compiled counter helper.  Expected answers are
derived from the database's exact query results and independent Python
arithmetic; no fixture answers are hardcoded.  They are functional checks, not
benchmark, cgroup, independent-oracle or Docker evidence.
"""

import argparse
import json
import math
import os
import pathlib
import random
import re
import selectors
import shutil
import struct
import subprocess
import sys
import time
import traceback

from run_tests import READY, Session, TestFailure, check


def clean_env():
    """Controlled child environment: no wholesale host/provider copying."""
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    }
    for key in ("ASAN_OPTIONS", "UBSAN_OPTIONS"):
        value = os.environ.get(key)
        if value:
            env[key] = value
    return env


class CleanSession(Session):
    """Session launcher with the controlled environment used by this suite."""

    def start(self):
        check(self.proc is None, "session already started")
        self.stderr_file = open(self.log_path, "ab", buffering=0)
        child_env = clean_env()
        child_env.update(self.extra_env)
        self.proc = subprocess.Popen(
            [self.binary, "--data-dir", str(self.data_dir)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.stderr_file,
            start_new_session=True,
            env=child_env,
        )
        os.set_blocking(self.proc.stdout.fileno(), False)
        self.selector = selectors.DefaultSelector()
        self.selector.register(self.proc.stdout, selectors.EVENT_READ)
        self.buffer = b""
        message = self._read_json_line(10.0)
        check(message == READY,
              f"expected active ready handshake, got {message!r}")


def parse_fields(line):
    fields = {}
    for token in line.split():
        if "=" in token:
            key, value = token.split("=", 1)
            try:
                fields[key] = int(value)
            except ValueError:
                fields[key] = value
    return fields


def parse_helper(stdout):
    steps = []
    states = []
    errors = []
    current = None
    for line in stdout.splitlines():
        if line.startswith("STEP "):
            match = re.match(r"STEP (\d+) MODE ([EA]) ROWS (\d+)$", line)
            check(match is not None, f"malformed helper step: {line!r}")
            current = {
                "step": int(match.group(1)),
                "mode": match.group(2),
                "rows": [],
            }
            steps.append(current)
        elif line.startswith("ROW "):
            check(current is not None, "helper ROW outside a step")
            current["rows"].append(json.loads(line[4:]))
        elif line == "END":
            current = None
        elif line.startswith("STATE "):
            states.append(parse_fields(line))
        elif line.startswith("ERROR "):
            fields = parse_fields(line)
            errors.append(fields)
    return {
        "steps": steps,
        "states": states,
        "state": states[-1] if states else {},
        "errors": errors,
        "stdout": stdout,
    }


class AnnRunner:
    def __init__(self, binary, work_root, counter_helper, nosimd_helper):
        self.binary = pathlib.Path(binary).resolve()
        self.work_root = pathlib.Path(work_root).resolve()
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.counter_helper = pathlib.Path(counter_helper).resolve()
        self.nosimd_helper = pathlib.Path(nosimd_helper).resolve()
        self.results = []

    def run(self, name, func):
        started = time.monotonic()
        base = self.work_root / name
        if base.exists():
            shutil.rmtree(base)
        base.mkdir(parents=True, exist_ok=True)
        try:
            func(self, base)
            status = "PASS"
            message = ""
        except Exception as exc:  # noqa: BLE001 - report the actual failure
            status = "FAIL"
            message = f"{type(exc).__name__}: {exc}"
            traceback.print_exc()
        duration = time.monotonic() - started
        self.results.append({
            "name": name,
            "status": status,
            "message": message,
            "duration_s": round(duration, 3),
        })
        print(f"{name}: {status}" +
              (f" ({message})" if message else ""), flush=True)
        return status == "PASS"

    def session(self, base, name="db"):
        data_dir = base / name
        data_dir.mkdir(parents=True, exist_ok=True)
        session = CleanSession(self.binary, data_dir, base / f"{name}.log")
        session.start()
        return session

    def helper(self, base, lines, name="db", nosimd=False, reuse=False,
               timeout=300):
        helper = self.nosimd_helper if nosimd else self.counter_helper
        if not helper.exists():
            raise TestFailure(f"test helper missing: {helper}")
        data_dir = base / name
        if data_dir.exists() and not reuse:
            shutil.rmtree(data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(
            [str(helper), str(data_dir)],
            input="\n".join(lines) + "\n",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
            env=clean_env(),
        )
        if result.returncode != 0:
            raise TestFailure("helper failed: " +
                              (result.stderr or result.stdout)[-2000:])
        parsed = parse_helper(result.stdout)
        parsed["stderr"] = result.stderr
        return parsed


def vector_text(values):
    return "[" + ",".join(repr(float(value)) for value in values) + "]"


def f32(value):
    return struct.unpack("<f", struct.pack("<f", float(value)))[0]


def l2_f32(values, query):
    return math.sqrt(sum((f32(a) - f32(b)) ** 2
                         for a, b in zip(values, query)))


def l2_sequential_f32(values, query):
    """Sequential binary64 truth, independent of Python's sum() strategy."""
    total = 0.0
    for a, b in zip(values, query):
        difference = f32(a) - f32(b)
        total += difference * difference
    return math.sqrt(total)


def clustered_dataset(rows, dim, clusters, seed, spread=0.25, scale=25.0):
    rng = random.Random(seed)
    centers = []
    for cluster in range(clusters):
        base = [0.0] * dim
        base[0] = scale * math.cos(2.0 * math.pi * cluster / clusters)
        base[1 % dim] += scale * math.sin(2.0 * math.pi * cluster / clusters)
        base[2 % dim] += 3.0 * (cluster % 5)
        centers.append(base)
    data = []
    for row_id in range(rows):
        cluster = row_id % clusters
        vector = [centers[cluster][i] + rng.gauss(0.0, spread)
                  for i in range(dim)]
        data.append({
            "id": row_id - 50 if row_id < 100 else row_id,
            "category": "keep" if row_id % 2 == 0 else "other",
            "grp": row_id % 7,
            "vector": vector,
            "center": cluster,
        })
    return centers, data


def uniform_dataset(rows, dim, seed, category_mod=2, grp_mod=7):
    rng = random.Random(seed)
    data = []
    for row_id in range(rows):
        data.append({
            "id": row_id,
            "category": "keep" if row_id % category_mod == 0 else "other",
            "grp": row_id % grp_mod,
            "vector": [rng.gauss(0.0, 1.0) for _ in range(dim)],
        })
    return data


def insert_dataset(session, table, data, batch=64):
    for start in range(0, len(data), batch):
        values = []
        for row in data[start:start + batch]:
            values.append(
                "(%d,'%s',%d,'%s')" % (
                    row["id"], row["category"], row["grp"],
                    vector_text(row["vector"])))
        session.ok(f"INSERT INTO {table} VALUES " + ",".join(values) + ";",
                   affected=len(values))


def create_dataset_table(session, table, dim, index=True):
    session.ok(
        f"CREATE TABLE {table} (id BIGINT PRIMARY KEY, "
        f"category VARCHAR(8), grp BIGINT, v VECTOR({dim}));")
    if index:
        session.ok(f"CREATE VECTOR INDEX {table}_v ON {table}(v);")


def topk_sql(table, query, k, where=None, mode_name="d"):
    text = vector_text(query)
    sql = (f"SELECT id, L2_DISTANCE(v,'{text}') AS {mode_name} "
           f"FROM {table}")
    if where:
        sql += " WHERE " + where
    sql += f" ORDER BY {mode_name} LIMIT {k};"
    return sql


def compare_rows(exact_response, ann_response):
    check(exact_response["columns"] == ann_response["columns"],
          "ANN changed projected columns")
    exact_rows = exact_response["rows"]
    ann_rows = ann_response["rows"]
    check(len(exact_rows) == len(ann_rows),
          f"row count differs: {len(exact_rows)} vs {len(ann_rows)}")
    exact_by_id = {}
    for row in exact_rows:
        exact_by_id[row[0]] = row[1]
        check(math.isfinite(row[1]), f"exact distance not finite: {row!r}")
    for row in ann_rows:
        check(row[0] in exact_by_id,
              f"ANN returned an id absent from exact reference: {row!r}")
        check(math.isfinite(row[1]), f"ANN distance not finite: {row!r}")
        check(math.isclose(row[1], exact_by_id[row[0]], rel_tol=1e-12,
                           abs_tol=1e-12),
              f"ANN distance differs from exact: {row!r} vs "
              f"{exact_by_id[row[0]]!r}")
    return exact_rows, ann_rows


def test_ann_routing_noindex_smalln_tx(runner, base):
    _, data = clustered_dataset(1200, 8, 16, 101, spread=0.35)
    lines = ["E CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
             "grp BIGINT, v VECTOR(8));"]
    for start in range(0, len(data), 64):
        values = ["(%d,'%s',%d,'%s')" % (
            row["id"], row["category"], row["grp"],
            vector_text(row["vector"])) for row in data[start:start + 64]]
        lines.append("E INSERT INTO t VALUES " + ",".join(values) + ";")
    query = [0.1] * 8
    sql = topk_sql("t", query, 10)
    lines.extend([
        "E " + sql,
        "#state",
        "A " + sql,
        "#state",
        "E CREATE VECTOR INDEX t_v ON t(v);",
        "A " + sql,
        "#state",
        "E BEGIN;",
        "E DELETE FROM t WHERE id=-50;",
        "A " + sql,
        "#state",
        "E ROLLBACK;",
        "A " + sql,
        "#state",
        "E SELECT id FROM t LIMIT 100;",
        "#state",
    ])
    result = runner.helper(base, lines)
    states = result["states"]
    check(len(states) >= 6, result["stdout"])
    no_index = states[1]
    with_index = states[2]
    in_tx = states[3]
    after_rollback = states[4]
    check(no_index["queries"] == 0 and no_index["builds"] == 0,
          f"ANN built without a vector index: {no_index}")
    check(with_index["queries"] == 1 and with_index["builds"] == 1,
          f"eligible ANN query did not build/use IVF: {with_index}")
    check(with_index["ivf_valid"] == 1 and with_index["ivf_clusters"] == 64,
          f"IVF metadata invalid: {with_index}")
    check(in_tx["queries"] == with_index["queries"],
          f"explicit transaction entered ANN: {in_tx}")
    ann_steps = [step for step in result["steps"] if step["mode"] == "A"]
    tx_rows = ann_steps[2]["rows"]
    check(all(row[0] != -50 for row in tx_rows),
          f"transaction overlay not visible in ann mode: {tx_rows}")
    check(after_rollback["queries"] > in_tx["queries"],
          f"ANN did not resume after rollback: {after_rollback}")

    # Small N is never eligible even with an index.
    small_lines = [
        "E CREATE TABLE s (id BIGINT PRIMARY KEY, v VECTOR(4));",
        "E INSERT INTO s VALUES " + ",".join(
            f"({i},'[{i},0,0,0]')" for i in range(100)) + ";",
        "E CREATE VECTOR INDEX s_v ON s(v);",
        "#state",
        "A SELECT id, L2_DISTANCE(v,'[0,0,0,0]') AS d "
        "FROM s ORDER BY d LIMIT 5;",
        "#state",
    ]
    small = runner.helper(base, small_lines, name="small")
    check(small["states"][-1]["builds"] == 0 and
          small["states"][-1]["queries"] == 0,
          f"small-N ANN was attempted: {small['states'][-1]}")


def test_filters_posting_aliases_and_pk(runner, base):
    _, data = clustered_dataset(2400, 8, 24, 202, spread=0.45)
    for index, row in enumerate(data):
        # A dominant far duplicate cluster forces FlatOnly, so conjunction and
        # range filters exercise the exact-result full-coverage lane rather
        # than the separate capped clustered-ANN lane.
        if index < 700:
            row["vector"] = [100.0] + [0.0] * 7
        # 75% keep -> the equality posting bucket exceeds the 1500 exact-path
        # threshold, so the conjunction can enter the ANN branch.
        row["category"] = "keep" if row["id"] % 4 != 0 else "other"
    values = ["(%d,'%s',%d,'%s')" % (
        row["id"], row["category"], row["grp"],
        vector_text(row["vector"])) for row in data]
    lines = ["E CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
             "grp BIGINT, v VECTOR(8));",
             "E INSERT INTO t VALUES " + ",".join(values) + ";",
             "E CREATE VECTOR INDEX t_v ON t(v);"]
    query = [0.2] * 8
    qtext = vector_text(query)
    # The category bucket is >1500, so this conjunction enters ANN while all
    # remaining predicates and PK restrictions must still be evaluated.
    queries = [
        (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
         f"WHERE category='keep' AND grp >= 2 AND id < 2300 "
         f"ORDER BY d LIMIT 10;", None),
        (f"SELECT id AS k, L2_DISTANCE(v,'{qtext}') AS d FROM t "
         f"WHERE grp=3 AND id >= -40 AND id <= 2200 "
         f"ORDER BY d LIMIT 7;", None),
        (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
         f"WHERE grp >= 0 ORDER BY d LIMIT 3;", None),
        # A bucket <=1500 must use the existing exact posting path.
        (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
         f"WHERE category='other' ORDER BY d LIMIT 9;", None),
        # Empty equality bucket returns empty without scanning.
        (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
         f"WHERE category='absent' ORDER BY d LIMIT 9;", 0),
    ]
    for sql, _ in queries:
        lines.append("E " + sql)
        lines.append("A " + sql)
    lines.append("#state")
    result = runner.helper(base, lines)
    query_steps = [step for step in result["steps"] if step["step"] > 3]
    pairs = []
    for index in range(0, len(query_steps), 2):
        first, second = query_steps[index], query_steps[index + 1]
        check(first["mode"] == "E" and second["mode"] == "A",
              f"unexpected query step ordering: {first} {second}")
        pairs.append((first, second))
    check(len(pairs) == len(queries), f"unexpected helper layout: {result}")
    for (exact_step, ann_step), (sql, expected_count) in zip(pairs, queries):
        check(exact_step["rows"] == ann_step["rows"],
              f"exact/ann mismatch for {sql}: {exact_step['rows']} vs "
              f"{ann_step['rows']}")
        if expected_count is not None:
            check(len(ann_step["rows"]) == expected_count,
                  f"expected {expected_count} rows for {sql}: "
                  f"{ann_step['rows']}")
    state = result["state"]
    check(state["queries"] == 1 and state["fallbacks"] == 1,
          f"filtered routes did not report one equality-bucket ANN query and "
          f"one FlatOnly exact fallback: {state}")
    check(state["shortlist"] == 64 and state["reranks"] == 64,
          f"equality-bucket shortlist/rerank counters are unexpected: {state}")
    check(state["candidates"] == 1800 and state["candidates"] > state["reranks"],
          f"ANN did not evaluate more approximate candidates than reranks: "
          f"{state}")

    # Unsupported predicates and aliases retain the exact error/output grammar.
    # Reopen the helper's populated data directory.  A differently named
    # session would be a fresh empty database and would not test grammar on
    # the indexed table above.
    session = runner.session(base, "db")
    try:
        session.select(f"SELECT id AS k, L2_DISTANCE(v,'{qtext}') AS d "
                       f"FROM t ORDER BY d LIMIT 3;",
                       mode="ann", expected_columns=["k", "d"])
        exact_default = session.ok(
            f"SELECT L2_DISTANCE(v,'{qtext}') FROM t LIMIT 2;", "exact")
        ann_default = session.ok(
            f"SELECT L2_DISTANCE(v,'{qtext}') FROM t LIMIT 2;", "ann")
        check(exact_default["columns"] == ann_default["columns"] and
              exact_default["rows"] == ann_default["rows"],
              "default L2_DISTANCE label changed")
        session.error("SELECT id FROM t WHERE v = '[0,0,0,0,0,0,0,0]';",
                      mode="ann", expected_code="unsupported_sql")
        session.error("SELECT id FROM t WHERE other.id = 1;",
                      mode="ann", expected_code="unsupported_sql")
        session.error("TRUNCATE TABLE t;", mode="ann",
                      expected_code="unsupported_sql")
        session.error("SELECT id FROM t ORDER BY v LIMIT 1;", mode="ann",
                      expected_code="unsupported_sql")
    finally:
        session.shutdown()


def test_ivf_subset_and_quality_counters(runner, base):
    centers, data = clustered_dataset(2048, 8, 16, 303, spread=0.3)
    values = ["(%d,'%s',%d,'%s')" % (
        row["id"], row["category"], row["grp"],
        vector_text(row["vector"])) for row in data]
    query = [centers[2][i] + 0.05 for i in range(8)]
    sql = topk_sql("t", query, 10)
    all_sql = topk_sql("t", query, 2048)
    lines = ["E CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
             "grp BIGINT, v VECTOR(8));",
             "E INSERT INTO t VALUES " + ",".join(values) + ";",
             "E CREATE VECTOR INDEX t_v ON t(v);",
             "E " + sql,
             "A " + sql,
             "E " + all_sql,
             "#state"]
    result = runner.helper(base, lines)
    exact_step = result["steps"][-3]
    ann_step = result["steps"][-2]
    all_step = result["steps"][-1]
    full_distances = {row[0]: row[1] for row in all_step["rows"]}
    ordered = [(row[1], row[0]) for row in ann_step["rows"]]
    check(ordered == sorted(ordered),
          f"capped clustered ANN is not distance/PK ordered: {ann_step}")
    for row in ann_step["rows"]:
        check(row[0] in full_distances,
              f"clustered ANN returned an unknown id: {row}")
        check(math.isclose(row[1], full_distances[row[0]],
                           rel_tol=1e-12, abs_tol=1e-12),
              f"clustered ANN distance is not authoritative for {row}")
    exact_ids = [row[0] for row in exact_step["rows"]]
    ann_ids = [row[0] for row in ann_step["rows"]]
    recall = (len(set(exact_ids) & set(ann_ids)) / len(exact_ids)
              if exact_ids else 1.0)
    check(recall >= 0.99,
          f"capped clustered ANN recall below 0.99: {recall}")
    state = result["state"]
    check(state["ivf_valid"] == 1 and state["ivf_clusters"] == 64 and
          state["ivf_mode"] == 2 and state["cluster_builds"] == 1 and
          state["flat_builds"] == 0,
          f"Clustered IVF not built: {state}")
    check(state["contiguous_queries"] == 0,
          f"quality-qualified clustered route used contiguous full scan: {state}")
    check(state["probes"] == 1 and state["clusters"] == 64,
          f"clustered route counters are inconsistent: {state}")
    check(0 < state["nprobe_last"] <= 16,
          f"clustered probing exceeded the bounded cap: {state}")
    if state["proactive_truncations"] > 0:
        # A cap is not a correctness certificate for unvisited clusters.
        check(12 <= state["nprobe_last"] <= 16,
              f"proactive cap used an out-of-range probe count: {state}")
        check(state["queries"] == 0 and state["fallbacks"] == 1 and
              state["shortlist"] == 0 and state["reranks"] == 0,
              f"capped prefix must fall back before ANN reranking: {state}")
        check(ann_step["rows"] == exact_step["rows"],
              "capped clustered fallback differs from exact")
    else:
        # No proactive cap: retain the existing untruncated ANN coverage.
        # These route checks do not establish a mathematical exactness proof.
        check(state["queries"] == 1 and state["fallbacks"] == 0,
              f"untruncated clustered ANN did not succeed: {state}")
        check(state["shortlist"] == 64 and state["reranks"] == 64,
              f"untruncated shortlist/rerank counters are unexpected: {state}")
        check(state["skipped"] > 0,
              f"completed clustered sweep recorded no exclusions: {state}")
        check(state["nprobe_last"] + state["skipped"] == 64,
              f"clustered sweep did not account for all 64 clusters: {state}")
    check(state["candidates"] < 2048,
          f"clustered probe visited every row: {state}")
    check(state["reranks"] < state["candidates"],
          f"exact rerank did not shrink the candidate set: {state}")
    check(state["quality_ppm"] < 650000,
          f"clustered quality unexpectedly high: {state}")

    # Uniform high-dimensional data plus a dominant far duplicate cluster
    # (max cluster fraction >25%) deterministically publishes FlatOnly.  With
    # no selected equality span the ANN attempt must return to the outer exact
    # SIMD lower-bound scanner before allocating a query heap; it must not
    # attribute contiguous traversal or rerank counters to work it did not do.
    uniform = uniform_dataset(1200, 128, 404)
    for row in uniform[:400]:
        row["vector"] = [100.0] + [0.0] * (len(row["vector"]) - 1)
    uvalues = ["(%d,'%s',%d,'%s')" % (
        row["id"], row["category"], row["grp"],
        vector_text(row["vector"])) for row in uniform]
    uquery = [0.0] * 128
    usql = topk_sql("u", uquery, 10)
    usql_filtered = topk_sql("u", uquery, 10, "grp >= 3")
    ulines = ["E CREATE TABLE u (id BIGINT PRIMARY KEY, category VARCHAR(8), "
              "grp BIGINT, v VECTOR(128));",
              "E INSERT INTO u VALUES " + ",".join(uvalues) + ";",
              "E CREATE VECTOR INDEX u_v ON u(v);",
              "E " + usql_filtered,
              "A " + usql_filtered,
              "E " + usql,
              "A " + usql,
              "#state"]
    uresult = runner.helper(base, ulines, name="uniform")
    ue_filtered, ua_filtered = uresult["steps"][-4], uresult["steps"][-3]
    ue_unfiltered, ua_unfiltered = \
        uresult["steps"][-2], uresult["steps"][-1]
    check(ue_unfiltered["rows"] == ua_unfiltered["rows"],
          "unfiltered FlatOnly fallback output differs from exact")
    check(ue_filtered["rows"] == ua_filtered["rows"],
          "filtered FlatOnly fallback output differs from exact")
    ust = uresult["state"]
    check(ust["allow_pruning"] == 0,
          f"uniform fixture unexpectedly enabled cluster pruning: {ust}")
    check(ust["ivf_mode"] == 1 and ust["flat_builds"] == 1 and
          ust["cluster_builds"] == 0 and ust["builds"] == 1,
          f"dense fixture did not publish/reuse FlatOnly: {ust}")
    check(ust["ivf_row_count"] == 1200 and ust["ivf_clusters"] == 0 and
          ust["ivf_postings"] == 0,
          f"FlatOnly retained N-sized cluster arrays: {ust}")
    check(ust["queries"] == 0 and ust["fallbacks"] == 2,
          f"FlatOnly queries did not fall back exactly twice: {ust}")
    check(ust["contiguous_queries"] == 0 and
          ust["contiguous_rows"] == 0,
          f"FlatOnly fallback falsely attributed contiguous ANN work: {ust}")
    check(ust["eq_bucket_queries"] == 0 and ust["eq_bucket_rows"] == 0,
          f"range-only full coverage used equality posting traversal: {ust}")
    check(ust["nprobe_last"] == 0 and ust["probes"] == 0 and
          ust["clusters"] == 0 and ust["skipped"] == 0,
          f"full-coverage route still did cluster work: {ust}")
    check(ust["candidates"] == 0 and ust["shortlist"] == 0 and
          ust["reranks"] == 0,
          f"FlatOnly fallback falsely attributed candidate/rerank work: {ust}")


def test_clustered_positive_proactive_cap(runner, base):
    """The historical positive-cap fixture now requires early exact fallback.

    Its original grp < 5 predicate and full reference remain unchanged.
    Residual-only filters cannot safely use global IVF probe caps, so no ANN
    build, candidate scan or reranking may precede the exact fallback.
    """
    dim = 8
    rows = []
    for cluster in range(64):
        for offset in range(16):
            value = 10.0 * cluster + (offset + 1) * 1e-4
            rows.append((cluster * 16 + offset, offset,
                         [value] + [0.0] * (dim - 1)))
    lines = ["E CREATE TABLE t (id BIGINT PRIMARY KEY, grp BIGINT, "
             "v VECTOR(8));"]
    for start in range(0, len(rows), 64):
        values = ["(%d,%d,'%s')" % (row_id, grp, vector_text(vector))
                  for row_id, grp, vector in rows[start:start + 64]]
        lines.append("E INSERT INTO t VALUES " + ",".join(values) + ";")
    query = [0.0] * dim
    qtext = vector_text(query)
    sql = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
           f"WHERE grp < 5 ORDER BY d LIMIT 10;")
    all_sql = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
               f"WHERE grp < 5 ORDER BY d LIMIT 1024;")
    lines.extend([
        "E CREATE VECTOR INDEX t_v ON t(v);",
        "E " + sql,
        "A " + sql,
        "E " + all_sql,
        "#state",
    ])
    result = runner.helper(base, lines)
    exact_step = result["steps"][-3]
    ann_step = result["steps"][-2]
    all_step = result["steps"][-1]
    check(len(all_step["rows"]) == 320,
          f"positive-cap full reference is incomplete: "
          f"{len(all_step['rows'])}")
    full_distances = {row[0]: row[1] for row in all_step["rows"]}
    ordered = [(row[1], row[0]) for row in ann_step["rows"]]
    check(ordered == sorted(ordered),
          f"positive-cap ANN is not distance/PK ordered: {ann_step}")
    check(len(ann_step["rows"]) == 10 and
          len({row[0] for row in ann_step["rows"]}) == 10,
          f"positive-cap ANN row count/uniqueness is wrong: {ann_step}")
    for row in ann_step["rows"]:
        check(row[0] in full_distances,
              f"positive-cap ANN returned an unknown id: {row}")
        check(math.isclose(row[1], full_distances[row[0]],
                           rel_tol=1e-12, abs_tol=1e-12),
              f"positive-cap ANN distance is not authoritative: {row}")
    exact_ids = [row[0] for row in exact_step["rows"]]
    ann_ids = [row[0] for row in ann_step["rows"]]
    recall = (len(set(exact_ids) & set(ann_ids)) / len(exact_ids)
              if exact_ids else 1.0)
    check(recall >= 0.99,
          f"positive-cap ANN recall below 0.99: {recall}")
    state = result["state"]
    check(ann_step["rows"] == exact_step["rows"],
          "residual-filter fallback differs from exact")
    check(state["fallbacks"] == 1 and state["queries"] == 0,
          f"residual-filter query did not fall back exactly once: {state}")
    for counter in ("build_attempts", "builds", "ivf_valid", "cluster_builds",
                    "flat_builds", "probes", "clusters", "nprobe_last",
                    "candidates", "shortlist", "reranks", "skipped",
                    "proactive_truncations"):
        check(state[counter] == 0,
              f"early residual-filter fallback performed {counter}: {state}")


def test_full_coverage_equality_bucket_locality(runner, base):
    """Full coverage with a shortest equality bucket must not scan N rows.

    The category bucket has 2000 rows while tag has 2400; the caller selects
    category.  Remaining tag equality, BIGINT range and signed-PK condition are
    still evaluated.  Row visits must equal the selected bucket cardinality,
    not the 2400-row table, and output must match exact authoritative rows.
    """
    rows = 2400
    dim = 128
    data = uniform_dataset(rows, dim, 919)
    for index, row in enumerate(data):
        if index < 900:
            row["vector"] = [100.0] + [0.0] * (dim - 1)
        row["category"] = "keep" if index < 2000 else "other"
        row["tag"] = "x"
    values = ["(%d,'%s','%s',%d,'%s')" % (
        row["id"], row["category"], row["tag"], row["grp"],
        vector_text(row["vector"])) for row in data]
    query = [0.0] * dim
    qtext = vector_text(query)
    sql = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
           f"WHERE category='keep' AND tag='x' AND grp >= 3 "
           f"AND id >= 250 AND id < 1800 ORDER BY d LIMIT 10;")
    lines = ["E CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
             "tag VARCHAR(8), grp BIGINT, v VECTOR(128));",
             "E INSERT INTO t VALUES " + ",".join(values) + ";",
             "E CREATE VECTOR INDEX t_v ON t(v);",
             "E " + sql,
             "A " + sql,
             "#state"]
    result = runner.helper(base, lines)
    exact_step, ann_step = result["steps"][-2], result["steps"][-1]
    check(exact_step["rows"] == ann_step["rows"],
          "equality-bucket full-coverage ANN differs from exact")
    state = result["state"]
    # High-dimensional small-K EQ scans now use the screened exact lane
    # before IVF admission. Assert real visits and absence of unused training,
    # while preserving all residual-filter/output checks above.
    check(state["ivf_valid"] == 0 and state["build_attempts"] == 0 and
          state["builds"] == 0 and state["queries"] == 0,
          f"screened equality scan unnecessarily used IVF: {state}")
    check(state["exact_candidates"] == 4000 and
          state["exact_full_scan_rows"] == 0,
          f"two exact/EQ scans did not each visit the 2000-row bucket: {state}")
    for name in ("contiguous_queries", "contiguous_rows", "eq_bucket_queries",
                 "eq_bucket_rows", "nprobe_last", "probes", "clusters",
                 "skipped", "candidates", "shortlist", "reranks", "fallbacks"):
        check(state[name] == 0, f"direct EQ scan performed ANN {name}: {state}")



def test_screened_eq_dispatch_boundaries(runner, base):
    """Dimensions/LIMIT gates and existing-IVF reuse preserve exact answers."""
    for dim in (31, 32, 33, 128):
        data = uniform_dataset(2400, dim, 4200 + dim)
        for index, row in enumerate(data):
            row["category"] = "keep" if index < 2000 else "other"
        q = [f32(0.1)] * dim
        qtext = vector_text(q)
        values = ["(%d,'%s',%d,'%s')" % (
            row["id"], row["category"], row["grp"], vector_text(row["vector"]))
            for row in data]
        lines = [f"E CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), grp BIGINT, v VECTOR({dim}));",
                 "E INSERT INTO t VALUES " + ",".join(values) + ";",
                 "E CREATE VECTOR INDEX t_v ON t(v);", "#state"]
        limits = (10, 64, 65, 10)
        for limit in limits:
            lines.append(f"A SELECT id,L2_DISTANCE(v,'{qtext}') AS d FROM t WHERE category='keep' ORDER BY d LIMIT {limit};")
            lines.append("#state")
        result = runner.helper(base, lines, name=f"dim-{dim}")
        check(not result["errors"], f"dispatch helper errors: {result['errors']}")
        expected = sorted([[row["id"], l2_sequential_f32(row["vector"], q)]
                           for row in data if row["category"] == "keep"],
                          key=lambda r: (r[1], r[0]))
        actual_steps = result["steps"][3:]
        check(len(actual_steps) == len(limits), "missing dispatch results")
        for step, limit in zip(actual_steps, limits):
            actual = step["rows"]; wanted = expected[:limit]
            check([r[0] for r in actual] == [r[0] for r in wanted],
                  f"dispatch dim={dim} limit={limit} IDs differ")
            check([struct.pack('d', r[1]) for r in actual] ==
                  [struct.pack('d', r[1]) for r in wanted],
                  f"dispatch dim={dim} limit={limit} distance bits differ")
        _, first, at64, at65, reused, final = result["states"]
        check(final == reused, "final state changed without a query")
        if dim >= 32:
            for state, visits in [(first, 2000), (at64, 4000)]:
                check(state["build_attempts"] == 0 and state["ivf_valid"] == 0 and
                      state["queries"] == 0 and state["eq_bucket_rows"] == 0 and
                      state["shortlist"] == 0 and state["reranks"] == 0 and
                      state["exact_candidates"] == visits and state["exact_full_scan_rows"] == 0,
                      f"screened EQ did not bypass ANN at dim={dim}: {state}")
            check(at65["builds"] == 1 and at65["eq_bucket_rows"] == 2000,
                  f"LIMIT 65 did not retain the previous ANN route: {at65}")
            check(reused["builds"] == at65["builds"] and
                  reused["eq_bucket_rows"] == at65["eq_bucket_rows"] and
                  reused["exact_candidates"] == at65["exact_candidates"] + 2000 and
                  reused["ivf_valid"] == at65["ivf_valid"] == 1,
                  f"screened EQ mutated or used the retained IVF: {reused}")
        else:
            check(first["builds"] == 1 and first["eq_bucket_rows"] == 2000,
                  f"dimension 31 did not retain the previous ANN route: {first}")
        if dim >= 32:
            # Reopen, then exercise overlay rollback, committed invalidation
            # and crash recovery after the newly dispatched filtered query.
            session = runner.session(base, name=f"dim-{dim}")
            sql = f"SELECT id,L2_DISTANCE(v,'{qtext}') AS d FROM t WHERE category='keep' ORDER BY d LIMIT 10;"
            victim = expected[0][0]
            removed = [row for row in expected if row[0] != victim]
            def verify(wanted):
                actual = session.ok(sql, mode="ann")["rows"]
                check([row[0] for row in actual] == [row[0] for row in wanted[:10]],
                      "dispatch lifecycle IDs differ")
                check([struct.pack('d', row[1]) for row in actual] ==
                      [struct.pack('d', row[1]) for row in wanted[:10]],
                      "dispatch lifecycle distance bits differ")
            try:
                verify(expected)
                session.ok("BEGIN;")
                session.ok(f"DELETE FROM t WHERE id={victim};")
                verify(removed)
                session.ok("ROLLBACK;")
                verify(expected)
                session.ok(f"DELETE FROM t WHERE id={victim};")
                verify(removed)
                session.kill(); session.start()
                verify(removed)
            finally:
                session.shutdown()


def test_multiple_l2_outputs_distance_reuse(runner, base):
    """Reusing the primary exact distance must not leak into another output."""
    centers, data = clustered_dataset(2048, 8, 16, 1818, spread=0.22,
                                      scale=30.0)
    values = ["(%d,'%s',%d,'%s')" % (
        row["id"], row["category"], row["grp"],
        vector_text(row["vector"])) for row in data]
    q1 = [centers[3][i] + 0.02 for i in range(8)]
    q2 = [centers[11][i] - 0.015 for i in range(8)]
    sql = (f"SELECT id, L2_DISTANCE(v,'{vector_text(q1)}') AS d, "
           f"L2_DISTANCE(v,'{vector_text(q2)}') AS other FROM t "
           f"ORDER BY other LIMIT 10;")
    all_sql = (f"SELECT id, L2_DISTANCE(v,'{vector_text(q1)}') AS d, "
               f"L2_DISTANCE(v,'{vector_text(q2)}') AS other FROM t "
               f"ORDER BY other LIMIT 2048;")
    lines = ["E CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
             "grp BIGINT, v VECTOR(8));",
             "E INSERT INTO t VALUES " + ",".join(values) + ";",
             "E CREATE VECTOR INDEX t_v ON t(v);",
             "E " + sql,
             "A " + sql,
             "E " + all_sql,
             "#state"]
    result = runner.helper(base, lines)
    exact_step, ann_step, all_step = (result["steps"][-3],
                                      result["steps"][-2],
                                      result["steps"][-1])
    check(all(len(row) == 3 for row in ann_step["rows"]),
          f"multiple-L2 ANN rows are not id,d,other triples: "
          f"{ann_step['rows']}")
    check(len(all_step["rows"]) == 2048,
          f"multiple-L2 full reference is incomplete: {len(all_step['rows'])}")
    truth = {row[0]: (row[1], row[2]) for row in all_step["rows"]}
    vector_by_id = {row["id"]: row["vector"] for row in data}
    ordered = [(row[2], row[0]) for row in ann_step["rows"]]
    check(ordered == sorted(ordered),
          f"multiple-L2 ANN is not secondary-distance/PK ordered: {ann_step}")
    for row in ann_step["rows"]:
        check(row[0] in truth,
              f"multiple-L2 ANN returned an unknown id: {row}")
        check(math.isclose(row[1], truth[row[0]][0], rel_tol=1e-12,
                           abs_tol=1e-12),
              f"first distance changed for {row[0]}: {row} vs {truth[row[0]]}")
        check(math.isclose(row[2], truth[row[0]][1], rel_tol=1e-12,
                           abs_tol=1e-12),
              f"second distance reused the wrong output/query for "
              f"{row[0]}: {row} vs {truth[row[0]]}")
        # Independent float32 truth for each selected output, not just the
        # same product's full-reference query.
        expected_first = l2_f32(vector_by_id[row[0]], q1)
        expected_second = l2_f32(vector_by_id[row[0]], q2)
        check(math.isclose(row[1], expected_first, rel_tol=1e-12,
                           abs_tol=1e-12),
              f"first distance is not q1/f32 truth for {row[0]}: {row} vs "
              f"{expected_first}")
        check(math.isclose(row[2], expected_second, rel_tol=1e-12,
                           abs_tol=1e-12),
              f"second distance is not q2/f32 truth for {row[0]}: {row} vs "
              f"{expected_second}")
    check(exact_step["rows"] == ann_step["rows"],
          f"multiple-L2 exact/ANN selected rows differ: {exact_step['rows']} "
          f"vs {ann_step['rows']}")
    state = result["state"]
    check(state["queries"] == 1 and state["fallbacks"] == 0,
          f"multiple-L2 query did not complete through clustered ANN: {state}")
    check(state["ivf_mode"] == 2 and state["allow_pruning"] == 1 and
          state["cluster_builds"] == 1,
          f"multiple-L2 query did not activate clustered ANN: {state}")
    check(state["shortlist"] == 64 and state["reranks"] == 64 and
          state["reranks"] > 0,
          f"multiple-L2 shortlist/rerank counters are unexpected: {state}")
    check(state["contiguous_queries"] == 0,
          f"clustered multiple-L2 query used the contiguous lane: {state}")


def test_flat_eq_cutoff_ties_and_shortlist_shapes(runner, base):
    """FlatOnly equality spans cover cutoff ties and 64/limit*6 shapes."""
    rows = 1600
    dim = 8
    vector = vector_text([0.0] * dim)
    values = ["(%d,'keep',%d,'%s')" % (row_id, row_id % 7, vector)
              for row_id in range(rows)]
    lines = ["E CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
             "grp BIGINT, v VECTOR(8));"]
    for start in range(0, rows, 64):
        lines.append("E INSERT INTO t VALUES " +
                     ",".join(values[start:start + 64]) + ";")
    where = "category='keep' AND id >= 0 AND id < 100"
    limits = (1, 10, 63, 64, 65, 300)
    lines.append("E CREATE VECTOR INDEX t_v ON t(v);")
    setup_steps = len(lines)
    for limit in limits:
        sql = (f"SELECT id, L2_DISTANCE(v,'{vector}') AS d FROM t "
               f"WHERE {where} ORDER BY d LIMIT {limit};")
        lines.append("E " + sql)
        lines.append("A " + sql)
    lines.append("#state")
    result = runner.helper(base, lines)
    steps = [step for step in result["steps"] if step["step"] > setup_steps]
    check(len(steps) == len(limits) * 2,
          f"unexpected cutoff/shape step layout: {result['stdout'][-2000:]}")
    for index, limit in enumerate(limits):
        exact_step = steps[index * 2]
        ann_step = steps[index * 2 + 1]
        expected = list(range(min(limit, 100)))
        check([row[0] for row in ann_step["rows"]] == expected,
              f"cutoff/shape ANN id order differs at LIMIT {limit}: "
              f"{ann_step['rows']}")
        check([row[1] for row in ann_step["rows"]] ==
              [0.0] * len(expected),
              f"cutoff/shape zero distances changed at LIMIT {limit}: "
              f"{ann_step['rows']}")
        check(exact_step["rows"] == ann_step["rows"],
              f"cutoff/shape exact/ANN rows differ at LIMIT {limit}")
    state = result["state"]
    check(state["ivf_mode"] == 1 and state["flat_builds"] == 1 and
          state["cluster_builds"] == 0 and state["builds"] == 1 and
          state["build_attempts"] == 1,
          f"cutoff/shape fixture did not publish/reuse FlatOnly: {state}")
    # LIMIT 1 and 10 fill the 64-entry shortlist and hit an exact cutoff tie;
    # LIMIT 300 makes limit*6 >= row count and fall back before reranking.
    check(state["queries"] == 3 and state["fallbacks"] == 3,
          f"cutoff/shape fallback accounting is unexpected: {state}")
    check(state["eq_bucket_queries"] == 5 and
          state["eq_bucket_rows"] == 8000 and
          state["candidates"] == 8000,
          f"cutoff/shape equality traversal accounting is unexpected: {state}")
    check(state["complete_underfulls"] == 3 and
          state["incomplete_underfulls"] == 0,
          f"cutoff/shape underfull accounting is unexpected: {state}")
    # LIMIT 63/64/65 are complete underfulls over the same 100-row span.
    check(state["shortlist"] == 300 and state["reranks"] == 300,
          f"cutoff/shape shortlist/rerank counters are unexpected: {state}")
    check(state["probes"] == 0 and state["clusters"] == 0 and
          state["skipped"] == 0,
          f"cutoff/shape FlatOnly lane did cluster work: {state}")


def test_bounded_ann_heap_stack_vector_routes(runner, base):
    """The 256-entry stack shortlist and >256 vector fallback stay ordered.

    The direct helper oracle compares the shared production bounded storage
    with the former vector heap.  The SQL fixture then proves each route
    positively while matching exact scalar minima on a >1500-row FlatOnly
    equality span.
    """
    oracle = subprocess.run(
        [str(runner.counter_helper), "--heap-oracle"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=120,
        env=clean_env(),
    )
    check(oracle.returncode == 0,
          "bounded-heap oracle failed: " +
          (oracle.stderr or oracle.stdout)[-2000:])
    check("HEAP-ORACLE PASS" in oracle.stdout,
          f"bounded-heap oracle did not report PASS: {oracle.stdout!r}")

    rows = 1600
    dim = 8
    # 700 identical far vectors force the deterministic FlatOnly memo
    # (>25% dominant cluster) while the remaining rows give unique distances.
    values = []
    for row_id in range(rows):
        if row_id < 700:
            vector = [100.0] + [0.0] * (dim - 1)
        else:
            vector = [0.0] * dim
            vector[1] = float(row_id - 699)
        values.append("(%d,'keep','%s')" % (row_id, vector_text(vector)))
    lines = ["E CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
             "v VECTOR(8));"]
    for start in range(0, rows, 64):
        lines.append("E INSERT INTO t VALUES " +
                     ",".join(values[start:start + 64]) + ";")
    lines.append("E CREATE VECTOR INDEX t_v ON t(v);")
    setup_steps = len(lines)
    lines.append("#state")
    qtext = vector_text([0.0] * dim)
    limits = (10, 42, 43)
    for limit in limits:
        sql = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
               f"WHERE category='keep' ORDER BY d LIMIT {limit};")
        lines.append("E " + sql)
        lines.append("A " + sql)
        lines.append("#state")
    result = runner.helper(base, lines)
    check(result["errors"] == [],
          f"heap-route helper reported SQL errors: {result['errors']}")
    setup = [step for step in result["steps"] if step["step"] <= setup_steps]
    check(len(setup) == setup_steps and
          all(step["rows"] == [] for step in setup),
          f"heap-route setup STEP layout changed: "
          f"{result['stdout'][-2000:]}")
    query_steps = [step for step in result["steps"]
                   if step["step"] > setup_steps]
    check(len(query_steps) == len(limits) * 2,
          f"unexpected heap-route step layout: {result['stdout'][-2000:]}")
    for index, limit in enumerate(limits):
        exact_step = query_steps[index * 2]
        ann_step = query_steps[index * 2 + 1]
        check(len(ann_step["rows"]) == limit,
              f"heap-route LIMIT {limit} returned {len(ann_step['rows'])} rows")
        # The exact scalar lane is the authoritative reference; the ANN lane
        # must return the same ordered rows and independently truthful values.
        check(exact_step["rows"] == ann_step["rows"],
              f"heap-route exact/ANN rows differ at LIMIT {limit}: "
              f"{exact_step['rows']} vs {ann_step['rows']}")
        check([row[0] for row in ann_step["rows"]] ==
              sorted(row[0] for row in ann_step["rows"]),
              f"heap-route LIMIT {limit} is not PK ordered: {ann_step['rows']}")
        for row in ann_step["rows"]:
            check(row[0] >= 700 and
                  math.isclose(row[1], float(row[0] - 699),
                               rel_tol=0.0, abs_tol=1e-12),
                  f"heap-route LIMIT {limit} returned a non-minimum row: {row}")
    states = result["states"]
    check(len(states) == len(limits) + 2,
          f"heap-route states missing baseline/automatic final STATE: {states}")
    baseline, after_10, after_42, after_43, final_state = states
    check(after_10["queries"] - baseline["queries"] == 1 and
          after_10["fallbacks"] == baseline["fallbacks"] and
          after_10["heap_stack_queries"] -
          baseline["heap_stack_queries"] == 1 and
          after_10["heap_vector_queries"] ==
          baseline["heap_vector_queries"] and
          after_10["heap_replacements"] >
          baseline["heap_replacements"],
          f"LIMIT 10 did not use stack storage with replacements: {after_10}")
    check(after_42["queries"] - baseline["queries"] == 2 and
          after_42["fallbacks"] == baseline["fallbacks"] and
          after_42["heap_stack_queries"] -
          baseline["heap_stack_queries"] == 2 and
          after_42["heap_vector_queries"] ==
          baseline["heap_vector_queries"] and
          after_42["heap_replacements"] > after_10["heap_replacements"],
          f"LIMIT 42 did not use stack storage with replacements: {after_42}")
    check(after_43["queries"] - baseline["queries"] == 3 and
          after_43["fallbacks"] == baseline["fallbacks"] and
          after_43["heap_stack_queries"] -
          baseline["heap_stack_queries"] == 2 and
          after_43["heap_vector_queries"] -
          baseline["heap_vector_queries"] == 1 and
          after_43["heap_replacements"] > after_42["heap_replacements"],
          f"LIMIT 43 did not use vector storage with replacements: {after_43}")
    check(final_state == after_43,
          "automatic final STATE changed after the last query")
    check(final_state["ivf_mode"] == 1 and final_state["flat_builds"] == 1 and
          final_state["cluster_builds"] == 0 and final_state["builds"] == 1 and
          final_state["build_attempts"] == 1 and
          final_state["allow_pruning"] == 0,
          f"heap-route fixture did not publish FlatOnly: {final_state}")
    check(final_state["eq_bucket_queries"] == 3 and
          final_state["eq_bucket_rows"] == rows * 3 and
          final_state["candidates"] == rows * 3,
          f"heap-route equality traversal accounting is unexpected: "
          f"{final_state}")
    check(final_state["shortlist"] == 64 + 252 + 258 and
          final_state["reranks"] == 64 + 252 + 258,
          f"heap-route shortlist/rerank counters are unexpected: {final_state}")
    check(final_state["complete_underfulls"] == 0 and
          final_state["incomplete_underfulls"] == 0 and
          final_state["probes"] == 0 and final_state["clusters"] == 0 and
          final_state["skipped"] == 0 and
          final_state["contiguous_queries"] == 0,
          f"heap-route FlatOnly lane did cluster/underfull work: {final_state}")


def test_flat_underfull_complete(runner, base):
    rows = 2000
    dim = 8
    data = uniform_dataset(rows, dim, 1212)
    for index, row in enumerate(data):
        if index < 600:
            row["vector"] = [100.0] + [0.0] * (dim - 1)
        row["category"] = "keep" if index < 1600 else "other"
    values = ["(%d,'%s',%d,'%s')" % (
        row["id"], row["category"], row["grp"],
        vector_text(row["vector"])) for row in data]
    query = [0.0] * dim
    qtext = vector_text(query)
    limit = 10
    cases = [
        ("id < 0", 0),
        ("id >= 777 AND id < 778", 1),
        ("id >= 100 AND id < 105", 5),
        # Forty rows match, so the complete-underfull rerank guard still sees
        # all 40; LIMIT 10 means only the closest 10 are returned.
        ("id >= 100 AND id < 140", 40),
    ]
    lines = ["E CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
             "grp BIGINT, v VECTOR(8));",
             "E INSERT INTO t VALUES " + ",".join(values) + ";",
             "E CREATE VECTOR INDEX t_v ON t(v);"]
    for where, matching in cases:
        sql = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
               f"WHERE category='keep' AND {where} ORDER BY d LIMIT {limit};")
        lines.append("E " + sql)
        lines.append("A " + sql)
    raw_sql = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
               f"WHERE id < 0 ORDER BY d LIMIT 10;")
    lines.append("E " + raw_sql)
    lines.append("A " + raw_sql)
    lines.append("#state")
    result = runner.helper(base, lines)
    query_steps = [step for step in result["steps"] if step["step"] > 3]
    check(len(query_steps) == (len(cases) + 1) * 2,
          f"unexpected underfull helper layout: {result['stdout']}")
    expected_returned = [min(limit, matching) for _, matching in cases] + [0]
    for pair in range(0, len(query_steps), 2):
        exact_step = query_steps[pair]
        ann_step = query_steps[pair + 1]
        check(exact_step["rows"] == ann_step["rows"],
              f"underfull complete rows differ at pair {pair // 2}")
        check(len(ann_step["rows"]) == expected_returned[pair // 2],
              f"underfull returned row count differs at pair {pair // 2}: "
              f"{ann_step['rows']}")
    state = result["state"]
    check(state["ivf_mode"] == 1 and state["flat_builds"] == 1,
          f"underfull fixture did not publish FlatOnly: {state}")
    check(state["queries"] == 4 and state["fallbacks"] == 1 and
          state["complete_underfulls"] == 4 and
          state["incomplete_underfulls"] == 0,
          f"complete underfull scans fell back instead of reranking: {state}")
    check(state["eq_bucket_queries"] == 4 and
          state["eq_bucket_rows"] == 6400 and
          state["contiguous_queries"] == 0 and
          state["contiguous_rows"] == 0 and
          state["candidates"] == 6400,
          f"underfull scans did not visit the selected raw/EQ rows: {state}")
    expected_reranks = sum(matching for _, matching in cases)
    check(state["reranks"] == expected_reranks,
          f"underfull exact-rerank counts are not 0+1+5+40: {state}")
    check(state["nprobe_last"] == 0 and state["probes"] == 0 and
          state["clusters"] == 0,
          f"flat underfull scans did cluster work: {state}")


def test_clustered_truncated_underfull_fallback(runner, base):
    centers, data = clustered_dataset(2048, 8, 16, 1313, spread=0.3)
    values = ["(%d,'%s',%d,'%s')" % (
        row["id"], row["category"], row["grp"],
        vector_text(row["vector"])) for row in data]
    # Preserve the original five-match PK filter and exact-result oracle.
    # Residual-only filters now fall back before constructing/probing IVF.
    query = [centers[0][i] + 0.03 for i in range(8)]
    qtext = vector_text(query)
    sql = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
           f"WHERE id >= 0 AND id < 5 ORDER BY d LIMIT 10;")
    lines = ["E CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
             "grp BIGINT, v VECTOR(8));",
             "E INSERT INTO t VALUES " + ",".join(values) + ";",
             "E CREATE VECTOR INDEX t_v ON t(v);",
             "E " + sql,
             "A " + sql,
             "#state"]
    result = runner.helper(base, lines)
    exact_step, ann_step = result["steps"][-2], result["steps"][-1]
    check(exact_step["rows"] == ann_step["rows"],
          "truncated underfull fallback differs from exact")
    state = result["state"]
    check(state["queries"] == 0 and state["fallbacks"] == 1,
          f"underfull residual filter did not fall back exactly once: {state}")
    for counter in ("build_attempts", "builds", "ivf_valid", "cluster_builds",
                    "flat_builds", "probes", "clusters", "nprobe_last",
                    "candidates", "shortlist", "reranks", "skipped",
                    "proactive_truncations", "incomplete_underfulls",
                    "complete_underfulls"):
        check(state[counter] == 0,
              f"early underfull fallback performed {counter}: {state}")


def test_clustered_large_eq_reuses_postings(runner, base):
    _, data = clustered_dataset(2400, 8, 24, 1415, spread=0.45)
    for index, row in enumerate(data):
        row["category"] = "keep" if index < 1800 else "other"
    values = ["(%d,'%s',%d,'%s')" % (
        row["id"], row["category"], row["grp"],
        vector_text(row["vector"])) for row in data]
    query = [0.0] * 8
    qtext = vector_text(query)
    sql = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
           f"WHERE category='keep' ORDER BY d LIMIT 10;")
    lines = ["E CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
             "grp BIGINT, v VECTOR(8));",
             "E INSERT INTO t VALUES " + ",".join(values) + ";",
             "E CREATE VECTOR INDEX t_v ON t(v);",
             "E " + sql,
             "A " + sql,
             "#state"]
    result = runner.helper(base, lines)
    exact_step, ann_step = result["steps"][-2], result["steps"][-1]
    check(exact_step["rows"] == ann_step["rows"],
          "large-EQ postings lane differs between exact and ANN")
    state = result["state"]
    check(state["ivf_mode"] == 2 and state["cluster_builds"] == 1,
          f"large-EQ clustered fixture did not build Clustered: {state}")
    check(state["queries"] == 1 and state["fallbacks"] == 0,
          f"large-EQ postings lane did not complete: {state}")
    check(state["eq_bucket_queries"] == 1 and
          state["eq_bucket_rows"] == 1800 and
          state["contiguous_queries"] == 0 and
          state["candidates"] == 1800,
          f"large EQ did not reuse the bounded posting span: {state}")
    check(state["nprobe_last"] == 0 and state["probes"] == 0 and
          state["skipped"] == 0,
          f"large-EQ postings lane still probed clusters: {state}")


def test_selective_eq_avoids_ivf_build(runner, base):
    _, data = clustered_dataset(8000, 8, 32, 1414, spread=0.5)
    for index, row in enumerate(data):
        row["category"] = "keep" if index < 1800 else "other"
    values = ["(%d,'%s',%d,'%s')" % (
        row["id"], row["category"], row["grp"],
        vector_text(row["vector"])) for row in data]
    query = [0.0] * 8
    qtext = vector_text(query)
    sql = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
           f"WHERE category='keep' ORDER BY d LIMIT 10;")
    lines = ["E CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
             "grp BIGINT, v VECTOR(8));",
             "E INSERT INTO t VALUES " + ",".join(values) + ";",
             "E CREATE VECTOR INDEX t_v ON t(v);",
             "E " + sql,
             "A " + sql,
             "#state"]
    result = runner.helper(base, lines)
    exact_step, ann_step = result["steps"][-2], result["steps"][-1]
    check(exact_step["rows"] == ann_step["rows"],
          "selective equality exact-lane output differs between modes")
    state = result["state"]
    check(state["builds"] == 0 and state["ivf_valid"] == 0 and
          state["queries"] == 0 and state["eq_bucket_queries"] == 0,
          f"selective equality unnecessarily built an IVF index: {state}")
    check(state["compact_valid"] == 1,
          f"selective equality lost the compact posting view: {state}")
    check(len(ann_step["rows"]) == 10,
          f"selective equality returned an unexpected row count: {ann_step}")


def test_flat_lifecycle_and_reuse(runner, base):
    rows = 1200
    dim = 32
    data = uniform_dataset(rows, dim, 1515)
    for index, row in enumerate(data):
        if index < 400:
            row["vector"] = [50.0] + [0.0] * (dim - 1)
    values = ["(%d,'%s',%d,'%s')" % (
        row["id"], row["category"], row["grp"],
        vector_text(row["vector"])) for row in data]
    query = [0.0] * dim
    qtext = vector_text(query)
    sql = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
           f"ORDER BY d LIMIT 10;")
    sql_filtered = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
                    f"WHERE grp >= 3 ORDER BY d LIMIT 10;")
    inserted = vector_text([0.01] * dim)
    # A successful write resets both stability counters. Under Stage 9 row-work
    # amortization, 8N exact rows trigger compact rebuild and 64N exact rows
    # trigger IVF rebuild. Drive the full window and require every
    # intermediate answer to stay exact-equal.
    post_insert_ann = ["A " + sql] * 64
    post_index_ann = ["A " + sql] * 64
    lines = [
        "E CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
        "grp BIGINT, v VECTOR(32));",
        "E INSERT INTO t VALUES " + ",".join(values) + ";",
        "E CREATE VECTOR INDEX t_v ON t(v);",
        "E " + sql, "A " + sql, "#state",
        "E " + sql_filtered, "A " + sql_filtered, "#state",
        "A " + sql_filtered, "#state",
        "E INSERT INTO t VALUES (1200,'keep',0,'" + inserted + "');",
        *post_insert_ann, "#state",
        "E CREATE VECTOR INDEX t_v2 ON t(v);",
        "E " + sql, *post_index_ann, "#state",
    ]
    first = runner.helper(base, lines)
    steps = first["steps"]
    states = first["states"]
    check(first["errors"] == [], f"flat lifecycle helper errors: {first}")
    expected_steps = 4 + 5 + 64 + 2 + 64
    check(len(steps) == expected_steps and
          [step["step"] for step in steps] == list(range(1, expected_steps + 1)),
          f"unexpected flat lifecycle step layout: {first['stdout']}")
    # Five explicit lifecycle states plus the helper's automatic FINAL state.
    check(len(states) == 5 + 1,
          f"unexpected explicit/final state layout: {states}")
    check(states[-1] == states[-2] and first["state"] == states[-1],
          "helper FINAL state is not identical to the last explicit state")
    check(steps[3]["rows"] == steps[4]["rows"],
          "first FlatOnly exact/ANN rows differ")
    check(steps[5]["rows"] == steps[6]["rows"] == steps[7]["rows"],
          "filtered FlatOnly exact/ANN/reuse rows differ")
    post_insert_steps = steps[9:73]
    check(len(post_insert_steps) == 64 and
          all(step["rows"] == post_insert_steps[0]["rows"]
              for step in post_insert_steps),
          "post-insert threshold window changed an intermediate exact answer")
    post_index_exact = steps[74]
    post_index_steps = steps[75:139]
    check(len(post_index_steps) == 64 and
          all(step["rows"] == post_index_exact["rows"]
              for step in post_index_steps),
          "post-index FlatOnly exact/ANN rows differ")

    s0, s1, s2, s3, s4 = states[:5]
    for label, state in (("initial", s0), ("extension", s1),
                         ("reuse", s2), ("insert", s3), ("catalog", s4)):
        check(state["ivf_valid"] == 1 and state["ivf_mode"] == 1 and
              state["compact_valid"] == 1 and
              state["eq_validated"] == 1 and
              state["ann_negative"] == 0 and
              state["build_rejects"] == 0 and state["allow_pruning"] == 0 and
              state["max_radius_ppm"] == 0 and state["ivf_clusters"] == 0 and
              state["ivf_postings"] == 0 and
              state["eq_bucket_queries"] == 0 and state["probes"] == 0 and
              state["clusters"] == 0 and state["skipped"] == 0 and
              state["proactive_truncations"] == 0 and
              state["complete_underfulls"] == 0 and
              state["incomplete_underfulls"] == 0,
              f"{label} FlatOnly state unexpectedly used another lane: {state}")
    check(s0["ivf_mode"] == 1 and s0["ivf_valid"] == 1 and
          s0["builds"] == 1 and s0["flat_builds"] == 1 and
          s0["cluster_builds"] == 0 and s0["build_attempts"] == 1,
          f"FlatOnly first build missing: {s0}")
    check(s0["queries"] == 0 and s0["fallbacks"] == 1 and
          s0["contiguous_queries"] == 0 and s0["contiguous_rows"] == 0 and
          s0["candidates"] == 0 and s0["shortlist"] == 0 and
          s0["reranks"] == 0,
          f"FlatOnly direct fallback counters are unexpected: {s0}")
    check(s0["ivf_row_count"] == 1200 and s0["ivf_clusters"] == 0 and
          s0["ivf_postings"] == 0 and s0["ivf_bytes"] > 0 and
          s0["allow_pruning"] == 0 and s0["max_radius_ppm"] == 0,
          f"FlatOnly first build has stale/foreign state: {s0}")
    check(s0["index_epoch"] == 1 and s0["compact_epoch"] > 0 and
          s0["compact_valid"] == 1 and s0["ann_negative"] == 0 and
          s0["build_rejects"] == 0,
          f"FlatOnly first build epoch/catalog state is unexpected: {s0}")

    # A scalar-only extension preserves the vector rows/dimension/identity, so
    # it must keep the already-valid FlatOnly IVF and its charge.
    check(s1["ivf_mode"] == 1 and s1["builds"] == s0["builds"] and
          s1["flat_builds"] == s0["flat_builds"] and
          s1["cluster_builds"] == 0 and
          s1["build_attempts"] == s0["build_attempts"] and
          s1["compact_epoch"] > s0["compact_epoch"] and
          s1["index_epoch"] == s0["index_epoch"] and s1["ivf_valid"] == 1,
          f"scalar extension discarded the unchanged IVF: {s1}")
    check(s1["queries"] == 0 and s1["fallbacks"] == 2 and
          s1["contiguous_queries"] == 0 and s1["candidates"] == 0 and
          s1["shortlist"] == 0 and s1["reranks"] == 0 and
          s1["ivf_row_count"] == 1200,
          f"FlatOnly extension-query counters are unexpected: {s1}")

    # Repeating the same filtered ANN query must reuse the positive FlatOnly
    # memo without a build attempt or epoch change, then fall back exactly.
    check(s2["ivf_mode"] == 1 and s2["builds"] == s1["builds"] and
          s2["flat_builds"] == s1["flat_builds"] and
          s2["build_attempts"] == s1["build_attempts"] and
          s2["compact_epoch"] == s1["compact_epoch"] and
          s2["index_epoch"] == s1["index_epoch"],
          f"identical ANN query retrained or changed epochs: {s2}")
    check(s2["queries"] == 0 and s2["fallbacks"] == 3 and
          s2["contiguous_queries"] == 0 and s2["candidates"] == 0 and
          s2["shortlist"] == 0 and s2["reranks"] == 0,
          f"FlatOnly positive-memo reuse counters are unexpected: {s2}")

    check(s3["ivf_mode"] == 1 and s3["builds"] == s2["builds"] + 1 and
          s3["flat_builds"] == s2["flat_builds"] + 1 and
          s3["cluster_builds"] == 0 and
          s3["compact_epoch"] > s2["compact_epoch"] and
          s3["index_epoch"] == s2["index_epoch"] and
          s3["ivf_row_count"] == 1201,
          f"row mutation did not rebuild FlatOnly exactly once: {s3}")
    # Queries 1..7 fall back from compact_try_topk; query 8 builds compact and
    # then queries 8..63 enter ann_try_topk + exact fallback, plus query 64
    # FlatOnly exact fallback => 57 fallbacks (3 + 57 = 60).
    check(s3["queries"] == 0 and s3["fallbacks"] == 60 and
          s3["contiguous_queries"] == 0 and s3["candidates"] == 0 and
          s3["shortlist"] == 0 and s3["reranks"] == 0,
          f"post-insert FlatOnly counters are unexpected: {s3}")

    # CREATE INDEX is durable DDL: append_transaction invalidates the current
    # compact/IVF view and commit_index advances index_epoch.  Driving the
    # amortized 64N window must observe the new epoch and build FlatOnly once.
    check(s4["ivf_mode"] == 1 and s4["ivf_valid"] == 1 and
          s4["builds"] == s3["builds"] + 1 and
          s4["flat_builds"] == s3["flat_builds"] + 1 and
          s4["cluster_builds"] == 0 and
          s4["index_epoch"] == s3["index_epoch"] + 1 and
          s4["compact_epoch"] > s3["compact_epoch"] and
          s4["ivf_row_count"] == 1201 and s4["compact_valid"] == 1 and
          s4["ivf_bytes"] > 0 and s4["allow_pruning"] == 0 and
          s4["ivf_clusters"] == 0 and s4["ivf_postings"] == 0 and
          s4["ann_negative"] == 0 and s4["build_rejects"] == 0,
          f"catalog change did not invalidate/rebuild FlatOnly cleanly: {s4}")
    # Leading E + 6 A's miss compact; 7th A builds compact (1N left over);
    # 7th..62nd A's (56 queries) + 63rd rebuild FlatOnly + 64th FlatOnly = 58
    # fallbacks (60 + 58 = 118).
    check(s4["queries"] == 0 and s4["fallbacks"] == 118 and
          s4["contiguous_queries"] == 0 and s4["candidates"] == 0 and
          s4["shortlist"] == 0 and s4["reranks"] == 0,
          f"post-index FlatOnly counters are unexpected: {s4}")

    reopen = runner.helper(
        base,
        ["E " + sql, "A " + sql, "E SELECT id FROM t WHERE id=1200;",
         "#state"],
        reuse=True)
    check(reopen["errors"] == [], f"reopen helper errors: {reopen}")
    check(len(reopen["states"]) == 2 and
          reopen["states"][0] == reopen["states"][1] and
          reopen["state"] == reopen["states"][-1],
          f"reopen explicit/final state layout is unexpected: {reopen['states']}")
    check(reopen["steps"][0]["rows"] == reopen["steps"][1]["rows"],
          "reopened FlatOnly output differs from exact")
    check(reopen["steps"][2]["rows"] == [[1200]],
          "committed row missing after FlatOnly reopen")
    rs = reopen["state"]
    check(rs["ivf_mode"] == 1 and rs["ivf_valid"] == 1 and
          rs["builds"] == 1 and rs["flat_builds"] == 1 and
          rs["cluster_builds"] == 0 and rs["ivf_row_count"] == 1201 and
          rs["queries"] == 0 and rs["fallbacks"] == 1 and
          rs["contiguous_queries"] == 0 and rs["candidates"] == 0 and
          rs["shortlist"] == 0 and rs["reranks"] == 0 and
          rs["allow_pruning"] == 0 and
          rs["ivf_clusters"] == 0 and rs["ivf_postings"] == 0 and
          rs["compact_valid"] == 1 and rs["eq_validated"] == 1 and
          rs["ann_negative"] == 0,
          f"reopen did not rebuild FlatOnly lazily/cleanly: {rs}")


def test_equality_validated_publication_lifecycle(runner, base):
    """The equality sidecar flag is certified only at a complete publication.

    Cold/no-view state is false; a successful scalar build and a later scalar
    extension publish true; a row mutation invalidates the view and clears the
    flag before the next query; a fresh build and reopen republish it.  This is
    lifecycle/flag validity, not a performance claim.
    """
    rows = 1300
    dim = 8
    data = uniform_dataset(rows, dim, 1701)
    for index, row in enumerate(data):
        if index < 500:
            # >25% dominant duplicate cluster deterministically publishes
            # FlatOnly, so the unfiltered extended query falls back exactly.
            row["vector"] = [100.0] + [0.0] * (dim - 1)
    values = ["(%d,'%s',%d,'%s')" % (
        row["id"], row["category"], row["grp"],
        vector_text(row["vector"])) for row in data]
    query = [0.0] * dim
    qtext = vector_text(query)
    filtered = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
                f"WHERE category='keep' ORDER BY d LIMIT 5;")
    extended = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
                f"WHERE grp >= 3 ORDER BY d LIMIT 5;")
    inserted = vector_text([0.01] * dim)
    lines = [
        "E CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
        "grp BIGINT, v VECTOR(8));",
        "E INSERT INTO t VALUES " + ",".join(values) + ";",
        "E CREATE VECTOR INDEX t_v ON t(v);",
        "#state",
        "E " + filtered,
        "#state",
        "E " + extended,
        "A " + extended,
        "#state",
        "E INSERT INTO t VALUES (5000,'keep',3,'" + inserted + "');",
        "#state",
        # The first seven eligible TopK queries after a successful mutation
        # stay exact; query eight rebuilds the certified compact view.
        *["E " + filtered] * 8,
        "#state",
    ]
    result = runner.helper(base, lines)
    check(result["errors"] == [], f"flag lifecycle helper errors: {result}")
    states = result["states"]
    check(len(states) >= 6, f"flag lifecycle state layout: {states}")
    cold = states[0]
    built = states[1]
    extended_state = states[2]
    mutated = states[3]
    rebuilt = states[4]
    check(cold["compact_valid"] == 0 and cold["eq_validated"] == 0,
          f"cold view falsely certified equality data: {cold}")
    check(built["compact_valid"] == 1 and built["eq_validated"] == 1 and
          built["compact_equality"] > 0,
          f"build publication did not certify equality data: {built}")
    check(extended_state["compact_valid"] == 1 and
          extended_state["eq_validated"] == 1 and
          extended_state["compact_epoch"] > built["compact_epoch"],
          f"extension did not republish the certified view: {extended_state}")
    check(mutated["compact_valid"] == 0 and mutated["eq_validated"] == 0,
          f"mutation left a stale equality certificate: {mutated}")
    check(rebuilt["compact_valid"] == 1 and rebuilt["eq_validated"] == 1 and
          rebuilt["compact_epoch"] > extended_state["compact_epoch"],
          f"post-mutation rebuild did not recertify: {rebuilt}")
    exact_step, ann_step = result["steps"][4], result["steps"][5]
    check(exact_step["rows"] == ann_step["rows"],
          "flag lifecycle extended query differs between exact and ANN")

    reopen = runner.helper(
        base, ["E " + filtered, "#state"], reuse=True)
    rs = reopen["state"]
    check(rs["compact_valid"] == 1 and rs["eq_validated"] == 1 and
          rs["compact_equality"] > 0,
          f"reopen did not republish a certified equality view: {rs}")


def test_compact_extension_rejection_preserves_or_clears_view(runner, base):
    """A scalar extension rejection must never leave a stale certificate.

    The initial compact view stores two large predicate-sidecar text columns
    near the 16 MiB bound.  The first extra query requests a third large text
    sidecar; the in-memory row loop rejects it before the destination vectors
    are mutated, so the certified old view must stay byte-for-byte unchanged.
    The helper then arms a one-shot test-only failure at the first committed
    destination move of a small extension.  That exercises the existing
    post-install catch, which must clear compact_valid/eq_validated and drop
    the partially mutated view.  Exact output is compared before, between and
    after both failures and after the rebuild.
    """
    rows = 1400
    dim = 4
    text_len = 4000

    def pad(prefix, row_id):
        token = f"{prefix}{row_id:06d}"
        return token + prefix * (text_len - len(token))

    data = []
    values = []
    for row_id in range(rows):
        row = {
            "id": row_id,
            "big1": pad("a", row_id),
            "big2": pad("b", row_id),
            "big3": pad("c", row_id),
            "grp": row_id % 7,
            "vector": [0.0] * dim,
        }
        data.append(row)
        values.append("(%d,'%s','%s','%s',%d,'%s')" % (
            row["id"], row["big1"], row["big2"], row["big3"], row["grp"],
            vector_text(row["vector"])))
    qtext = vector_text([0.0] * dim)
    base_where = f"big1='{data[0]['big1']}' AND big2='{data[0]['big2']}'"
    q1 = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
          f"WHERE {base_where} ORDER BY d LIMIT 1;")
    q2 = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
          f"WHERE {base_where} AND big3='{data[0]['big3']}' "
          f"ORDER BY d LIMIT 1;")
    q3 = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
          f"WHERE {base_where} AND grp={data[0]['grp']} "
          f"ORDER BY d LIMIT 1;")
    lines = ["E CREATE TABLE t (id BIGINT PRIMARY KEY, "
             "big1 VARCHAR(4000), big2 VARCHAR(4000), big3 VARCHAR(4000), "
             "grp BIGINT, v VECTOR(4));"]
    for start in range(0, rows, 32):
        batch = values[start:start + 32]
        lines.append("E INSERT INTO t VALUES " + ",".join(batch) + ";")
    setup_steps = len(lines)
    lines.extend([
        "#state",
        "E " + q1,
        "#state",
        "E " + q2,
        "#state",
        "E " + q1,
        "#state",
        "#fail-next-extension-install",
        "E " + q3,
        "#state",
        "E " + q1,
        "#state",
    ])
    del values
    result = runner.helper(base, lines, timeout=600)
    check(result["errors"] == [],
          f"compact extension rejection helper errors: {result['errors']}")
    states = result["states"]
    check(len(states) >= 6,
          f"compact extension rejection state layout: {len(states)}")
    cold, built, rejected, old_reuse, partial, rebuilt = states[:6]
    check(cold["compact_valid"] == 0 and cold["eq_validated"] == 0,
          f"cold compact view unexpectedly certified: {cold}")
    check(built["compact_valid"] == 1 and built["eq_validated"] == 1 and
          built["compact_scalars"] == 2 and built["compact_equality"] == 2,
          f"initial two-sidecar build is incomplete: {built}")
    base_bytes = built["compact"]
    base_epoch = built["compact_epoch"]
    # q2 rejected the third large sidecar inside the in-memory row loop,
    # before any destination vector mutation.  The two-column certified view
    # must therefore remain exactly the same published shape.
    for label, state in (("pre-mutation rejection", rejected),
                         ("unchanged-view reuse", old_reuse)):
        check(state["compact_valid"] == 1 and state["eq_validated"] == 1 and
              state["compact_scalars"] == 2 and
              state["compact_equality"] == 2 and
              state["compact"] == base_bytes and
              state["compact_epoch"] == base_epoch,
              f"{label} changed the certified old view: {state}")
    check(rejected["extension_attempts"] ==
              built["extension_attempts"] + 1 and
          rejected["extension_pre_mutation_rejects"] ==
              built["extension_pre_mutation_rejects"] + 1 and
          rejected["extension_post_install_failures"] ==
              built["extension_post_install_failures"],
          f"pre-mutation extension rejection was not the activated "
          f"failure path: {rejected}")
    check(old_reuse["extension_attempts"] == rejected["extension_attempts"],
          f"unchanged-view reuse retried the rejected extension: {old_reuse}")
    # The one-shot hook fires after the first destination scalar move.  The
    # existing install catch must invalidate the whole view and its equality
    # certificate instead of publishing a shape whose bytes no longer match.
    check(partial["extension_attempts"] ==
              old_reuse["extension_attempts"] + 1 and
          partial["extension_post_install_failures"] ==
              old_reuse["extension_post_install_failures"] + 1 and
          partial["extension_pre_mutation_rejects"] ==
              old_reuse["extension_pre_mutation_rejects"],
          f"post-install extension failure was not the activated path: "
          f"{partial}")
    check(partial["compact_valid"] == 0 and partial["eq_validated"] == 0 and
          partial["compact"] == 0 and partial["compact_scalars"] == 0 and
          partial["compact_equality"] == 0 and
          partial["compact_epoch"] > base_epoch and
          partial["extension_failure_armed"] == 0,
          f"post-install failure left a partial certified view: {partial}")
    check(rebuilt["compact_valid"] == 1 and rebuilt["eq_validated"] == 1 and
          rebuilt["compact_scalars"] == 2 and
          rebuilt["compact_equality"] == 2 and
          rebuilt["compact_epoch"] > partial["compact_epoch"],
          f"post-rejection rebuild did not recertify the view: {rebuilt}")
    expected = [[data[0]["id"],
                 l2_sequential_f32(data[0]["vector"], [0.0] * dim)]]
    query_steps = [step for step in result["steps"]
                   if step["step"] > setup_steps]
    check(len(query_steps) == 5,
          f"extension rejection SELECT step layout: {len(query_steps)}")
    for step in query_steps:
        check(step["rows"] == expected,
              f"exact output parity changed in extension rejection step "
              f"{step['step']}: {step['rows']} vs {expected}")


def test_limit64_replace_worst_counter(runner, base):
    """A varied V-shaped LIMIT64 scan must actually replace the worst.

    Distances increase with the absolute distance from the middle row, so an
    ascending or descending compact encounter order both start with a
    descending-distance leg.  The fixed stack heap therefore fills with farther
    rows and replaces its worst row as closer candidates arrive.  The counter
    delta proves the replacement branch ran; the returned keys/distances are
    checked against independent float32/sequential-binary64 truth.
    """
    rows = 1024
    dim = 8
    center = rows // 2
    weights = [2.0 ** -exponent for exponent in (6, 7, 8, 9, 10, 11, 12, 13)]
    query = [0.0] * dim
    data = []
    values = []
    for row_id in range(rows):
        magnitude = float(abs(row_id - center) + 1)
        vector = [f32(magnitude * weight) for weight in weights]
        data.append({"id": row_id, "vector": vector})
        values.append("(%d,'%s')" % (row_id, vector_text(vector)))
    sql = (f"SELECT id, L2_DISTANCE(v,'{vector_text(query)}') AS d FROM t "
           f"ORDER BY d LIMIT 64;")
    lines = ["E CREATE TABLE t (id BIGINT PRIMARY KEY, v VECTOR(8));"]
    for start in range(0, rows, 64):
        batch = values[start:start + 64]
        lines.append("E INSERT INTO t VALUES " + ",".join(batch) + ";")
    setup_steps = len(lines)
    lines.extend(["#state", "E " + sql, "#state"])
    result = runner.helper(base, lines)
    check(result["errors"] == [], f"LIMIT64 counter helper errors: {result}")
    check(len(result["states"]) == 3,
          f"LIMIT64 counter state layout: {result['states']}")
    before, after = result["states"][0], result["states"][1]
    replacements = (after["winner_replacements"] -
                    before["winner_replacements"])
    check(replacements >= 1,
          f"LIMIT64 descending scan did not replace the worst stack winner: "
          f"{replacements}")
    query_steps = [step for step in result["steps"]
                   if step["step"] > setup_steps]
    check(len(query_steps) == 1,
          f"LIMIT64 counter SELECT step layout: {len(query_steps)}")
    query_step = query_steps[0]
    expected = sorted((l2_sequential_f32(row["vector"], query), row["id"])
                      for row in data)[:64]
    check(len(query_step["rows"]) == 64,
          f"LIMIT64 counter query returned "
          f"{len(query_step['rows'])} rows")
    for index, (expected_distance, expected_id) in enumerate(expected):
        row = query_step["rows"][index]
        check(row[0] == expected_id and row[1] == expected_distance,
              f"LIMIT64 counter row {index} differs from truth: "
              f"{row} vs {(expected_id, expected_distance)}")


def test_bound_predicates_selected_condition_only(runner, base):
    """Bound residual predicates must preserve duplicate/contradictory clauses.

    The shortest equality bucket is generated by one exact condition index.  A
    scan may skip only that generating Eq for its own verified rows; every
    same-column duplicate and every range/PK condition still runs in resolved
    order.  Counts are derived from the fixture and exact responses, and the
    returned row count is min(LIMIT, matched rows).
    """
    rows = 2048
    dim = 8
    data = uniform_dataset(rows, dim, 1819)
    for index, row in enumerate(data):
        if index < 600:
            # A >25% dominant duplicate cluster deterministically publishes
            # FlatOnly, so range-only routes fall back exactly instead of
            # exercising an approximate clustered subset here.
            row["vector"] = [100.0] + [0.0] * (dim - 1)
        row["category"] = ("a" if index < 1900 else
                           "b" if index < 2000 else "c")
        row["tag"] = "x" if index % 2 == 0 else "y"
    values = ["(%d,'%s','%s',%d,'%s')" % (
        row["id"], row["category"], row["tag"], row["grp"],
        vector_text(row["vector"])) for row in data]
    query = [0.0] * dim
    qtext = vector_text(query)
    cases = [
        ("category='a' AND category='b'", 10, lambda row: False),
        ("category='b' AND category='a'", 10, lambda row: False),
        ("category='b' AND category='b'", 10,
         lambda row: row["category"] == "b"),
        ("category='a' AND category='a'", 10,
         lambda row: row["category"] == "a"),
        ("category='b' AND grp=3", 20,
         lambda row: row["category"] == "b" and row["grp"] == 3),
        ("category='a' AND tag='x' AND grp>=2", 10,
         lambda row: row["category"] == "a" and row["tag"] == "x"
         and row["grp"] >= 2),
        ("category='a' AND category='a' AND grp=3 AND id>=100", 10,
         lambda row: row["category"] == "a" and row["grp"] == 3
         and row["id"] >= 100),
        ("grp=3 AND id>=1900", 10,
         lambda row: row["grp"] == 3 and row["id"] >= 1900),
        ("category='absent' AND grp>=0", 10, lambda row: False),
    ]
    lines = ["E CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
             "tag VARCHAR(8), grp BIGINT, v VECTOR(8));",
             "E INSERT INTO t VALUES " + ",".join(values) + ";",
             "E CREATE VECTOR INDEX t_v ON t(v);"]
    for where, limit, _ in cases:
        sql = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
               f"WHERE {where} ORDER BY d LIMIT {limit};")
        lines.append("E " + sql)
        lines.append("A " + sql)
    lines.append("#state")
    result = runner.helper(base, lines)
    query_steps = [step for step in result["steps"] if step["step"] > 3]
    check(len(query_steps) == len(cases) * 2,
          f"bound-predicate step layout differs: {result['stdout'][-2000:]}")
    for index, (where, limit, matcher) in enumerate(cases):
        exact_step = query_steps[index * 2]
        ann_step = query_steps[index * 2 + 1]
        check(exact_step["rows"] == ann_step["rows"],
              f"bound predicate exact/ANN rows differ for {where}: "
              f"{exact_step['rows']} vs {ann_step['rows']}")
        matched = sum(1 for row in data if matcher(row))
        check(len(ann_step["rows"]) == min(limit, matched),
              f"bound predicate returned count is not min(LIMIT,matched) "
              f"for {where}: {len(ann_step['rows'])} vs "
              f"min({limit},{matched})")
    state = result["state"]
    check(state["compact_valid"] == 1 and state["eq_validated"] == 1,
          f"bound-predicate fixture lost its certified compact view: {state}")
    check(state["queries"] >= 1,
          f"bound-predicate fixture never activated an ANN route: {state}")


def test_exact_simd_screen_counters(runner, base):
    data = uniform_dataset(1200, 32, 1616)
    extreme_ids = [
        -9223372036854775808, -9223372036854775807,
        -9223372036854775806, -5, -1, 0, 1, 2, 3, 4, 5,
        9223372036854775807,
    ]
    for index, extreme in enumerate(extreme_ids):
        data[index]["id"] = extreme
        data[index]["vector"] = [0.0] * 32
    values = ["(%d,'%s')" % (row["id"], vector_text(row["vector"]))
              for row in data]
    query = [0.0] * 32
    qtext = vector_text(query)
    sql = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
           f"ORDER BY d LIMIT 10;")
    lines = ["E CREATE TABLE t (id BIGINT PRIMARY KEY, v VECTOR(32));",
             "E INSERT INTO t VALUES " + ",".join(values) + ";",
             "E " + sql,
             "#state"]
    result = runner.helper(base, lines)
    rows = result["steps"][-1]["rows"]
    scalar = runner.helper(base, lines, name="scalar", nosimd=True)
    scalar_rows = scalar["steps"][-1]["rows"]
    check(rows == scalar_rows,
          f"exact SIMD screen rows/distances differ from scalar: "
          f"{rows} vs {scalar_rows}")
    check(len(rows) == 10, f"exact SIMD screen changed row count: {rows}")
    distances = [row[1] for row in rows]
    check(distances == sorted(distances),
          f"exact SIMD screen changed ordered output: {rows}")
    check([row[0] for row in rows] == sorted(extreme_ids)[:10],
          f"exact SIMD screen changed signed-PK tie ordering: {rows}")
    state = result["state"]
    if state.get("exact_state") == 1:
        check(state["exact_simd_rows"] > 0,
              f"exact SIMD screen never ran: {state}")
        check(state["exact_certified_skips"] > 0,
              f"exact SIMD screen certified no rows: {state}")
    else:
        check(state["exact_simd_rows"] == 0 and
              state["exact_certified_skips"] == 0,
              f"disabled exact SIMD path used speculative arithmetic: {state}")
    check(state["queries"] == 0 and state["builds"] == 0,
          f"exact query entered ANN construction: {state}")


def test_exact_screen_backoff_and_recovery(runner, base):
    """Inconclusive prefixes back off; later far rows restore certified work."""
    for dim in [32, 129]:
        data = []
        for i in range(1200):
            vector = [1.0 if i < 300 else 4.0] * dim
            data.append({'id': i - 600, 'vector': vector})
        values = ["(%d,'keep','%s')" % (row['id'], vector_text(row['vector']))
                  for row in data]
        lines = [f'E CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), v VECTOR({dim}));']
        for start in range(0, len(values), 64):
            lines.append('E INSERT INTO t VALUES ' + ','.join(values[start:start + 64]) + ';')
        lines.append('#state')
        queries = []
        for where in ['', " WHERE category='keep'", " WHERE category='keep' AND id>-500"]:
            for value in [4.0, 0.0, 4.0]:
                q = [value] * dim
                queries.append((where, q))
                lines.append(f"E SELECT id,L2_DISTANCE(v,'{vector_text(q)}') AS d FROM t{where} ORDER BY d LIMIT 10;")
                lines.append('#state')
        result = runner.helper(base / f'dim-{dim}', lines)
        scalar = runner.helper(base / f'dim-{dim}', lines, name='nosimd', nosimd=True)
        check(result['errors'] == [] and scalar['errors'] == [], 'screen backoff SQL errors')
        steps = result['steps'][-len(queries):]
        for index, ((where, query), step) in enumerate(zip(queries, steps)):
            expected = []
            for row in data:
                if 'id>-500' in where and row['id'] <= -500:
                    continue
                squared = 0.0
                for x, y in zip(row['vector'], query):
                    difference = x - y
                    squared += difference * difference
                expected.append([row['id'], math.sqrt(squared)])
            expected.sort(key=lambda row: (row[1], row[0]))
            expected = expected[:10]
            for actual in [step['rows'], scalar['steps'][-len(queries) + index]['rows']]:
                check([r[0] for r in actual] == [r[0] for r in expected], 'screen backoff changed winners')
                check([struct.pack('d', r[1]) for r in actual] == [struct.pack('d', r[1]) for r in expected], 'screen backoff changed distance bits')
        states = result['states']
        if result['state'].get('exact_state') == 1:
            deltas = [{key: states[i + 1][key] - states[i][key]
                       for key in ['exact_simd_rows', 'exact_certified_skips',
                                   'exact_screen_backoff_rows', 'exact_screen_recoveries']}
                      for i in range(len(queries))]
            for i in range(0, len(queries), 3):
                check(deltas[i] == deltas[i + 2], f'backoff state leaked across queries: {deltas}')
                check(deltas[i]['exact_screen_backoff_rows'] > 500, f'tie run did not back off: {deltas}')
                check(deltas[i + 1]['exact_screen_recoveries'] >= 1, f'far suffix did not restore screening: {deltas}')
                check(deltas[i + 1]['exact_certified_skips'] > 800, f'far suffix lost certified pruning: {deltas}')
        check(scalar['state']['exact_screen_backoff_rows'] == 0 and
              scalar['state']['exact_screen_recoveries'] == 0,
              'disabled SIMD path used screen scheduling')


def test_exact_prepared_query_stack_heap_fallback(runner, base):
    rows = 1200
    dims = (128, 129)
    datasets = {
        128: uniform_dataset(rows, 128, 0x5157),
        129: uniform_dataset(rows, 129, 0x5158),
    }
    queries = {
        128: [0.25 * ((i % 9) - 4) for i in range(128)],
        129: [-0.125 * ((i % 11) - 5) for i in range(129)],
    }
    sql = {dim: topk_sql(f"t{dim}", queries[dim], 10) for dim in dims}
    lines = []
    for dim in dims:
        table = f"t{dim}"
        values = ["(%d,'%s')" % (row["id"], vector_text(row["vector"]))
                  for row in datasets[dim]]
        lines.extend([
            f"E CREATE TABLE {table} (id BIGINT PRIMARY KEY, "
            f"v VECTOR({dim}));",
            f"E INSERT INTO {table} VALUES " + ",".join(values) + ";",
            "#state",
            "E " + sql[dim],
            "#state",
            "E BEGIN;",
            "E " + sql[dim],
            "E ROLLBACK;",
            "#state",
        ])
    # One-shot test-only heap-preparation failure for the final dim129 query.
    lines.extend(["#fail-next-exact-prep", "E " + sql[129], "#state"])
    result = runner.helper(base, lines)
    states = result["states"]
    check(len(states) == 8,
          f"helper state layout/automatic final STATE changed: "
          f"{result['stdout']}")
    # Setup SQL steps are explicit; only the five actual query steps are
    # compared.  The hook itself is not a STEP.
    check([step["step"] for step in result["steps"]] == list(range(1, 14)),
          f"helper step layout differs: {result['stdout'][-2000:]}")
    setup_steps = [step for step in result["steps"]
                   if step["step"] in (1, 2, 7, 8)]
    query_steps = [step for step in result["steps"]
                   if step["step"] in (3, 5, 9, 11, 13)]
    check(len(setup_steps) == 4 and all(step["rows"] == []
                                        for step in setup_steps),
          f"setup SQL step layout differs: {setup_steps}")
    check(len(query_steps) == 5,
          f"explicit exact query step count differs: {query_steps}")
    check(result["errors"] == [],
          f"prepared-query fallback raised SQL error: {result['errors']}")

    q128_compact = query_steps[0]["rows"]
    q128_tx = query_steps[1]["rows"]
    q129_compact = query_steps[2]["rows"]
    q129_tx = query_steps[3]["rows"]
    q129_fail = query_steps[4]["rows"]
    check(q128_compact == q128_tx,
          "dim128 compact/noncompact exact JSON differs")
    check(q129_compact == q129_tx,
          "dim129 compact/noncompact exact JSON differs")
    check(q129_fail == q129_compact,
          f"prep-failure fallback changed exact JSON: "
          f"{q129_fail} vs {q129_compact}")

    for dim, exact_rows in ((128, q128_compact), (129, q129_compact)):
        expected = sorted(
            ((l2_sequential_f32(row["vector"], queries[dim]), row["id"])
             for row in datasets[dim]),
            key=lambda item: (item[0], item[1]))[:10]
        check(len(exact_rows) == 10,
              f"dim{dim} exact query row count differs: {exact_rows}")
        check([row[0] for row in exact_rows] ==
              [pk for _, pk in expected],
              f"dim{dim} exact prepared PK order differs: {exact_rows}")
        for row, (distance, _) in zip(exact_rows, expected):
            check(math.isclose(row[1], distance, rel_tol=1e-12,
                               abs_tol=1e-12),
                  f"dim{dim} exact prepared distance differs for id "
                  f"{row[0]}: {row!r} vs {distance!r}")
        ordered = [(row[1], row[0]) for row in exact_rows]
        check(ordered == sorted(ordered),
              f"dim{dim} exact prepared rows are not ordered: {exact_rows}")

    final_state = states[-1]
    if final_state.get("exact_state") != 1:
        check(final_state["exact_prepared_stack_rows"] == 0 and
              final_state["exact_prepared_heap_rows"] == 0 and
              final_state["exact_float_query_rows"] == 0,
              f"disabled exact path computed SIMD rows: {final_state}")
        return

    def delta(before, after, key):
        return after[key] - before[key]

    # dim128 compact scan: one stack preparation, prepared rows only.
    check(delta(states[0], states[1], "exact_prep_stack_queries") == 1 and
          delta(states[0], states[1], "exact_prepared_stack_rows") > 0,
          f"dim128 compact scan did not use prepared stack: {states[1]}")
    check(delta(states[0], states[1], "exact_prep_heap_queries") == 0 and
          delta(states[0], states[1], "exact_prepared_heap_rows") == 0 and
          delta(states[0], states[1], "exact_float_query_rows") == 0 and
          delta(states[0], states[1], "exact_prep_failures") == 0,
          f"dim128 compact scan used a non-stack path: {states[1]}")
    check(states[1]["compact_valid"] == 1,
          f"dim128 compact view was not exercised: {states[1]}")
    # dim128 explicit transaction bypasses compact: noncompact prepared stack.
    check(delta(states[1], states[2], "exact_prep_stack_queries") == 1 and
          delta(states[1], states[2], "exact_prepared_stack_rows") > 0,
          f"dim128 noncompact scan did not use prepared stack: {states[2]}")
    check(delta(states[1], states[2], "exact_prep_heap_queries") == 0 and
          delta(states[1], states[2], "exact_prepared_heap_rows") == 0 and
          delta(states[1], states[2], "exact_float_query_rows") == 0,
          f"dim128 noncompact scan used a non-stack path: {states[2]}")

    # dim129 compact scan: one heap preparation, prepared rows only.
    check(delta(states[3], states[4], "exact_prep_heap_queries") == 1 and
          delta(states[3], states[4], "exact_prepared_heap_rows") > 0,
          f"dim129 compact scan did not use prepared heap: {states[4]}")
    check(delta(states[3], states[4], "exact_prep_stack_queries") == 0 and
          delta(states[3], states[4], "exact_prepared_stack_rows") == 0 and
          delta(states[3], states[4], "exact_float_query_rows") == 0 and
          delta(states[3], states[4], "exact_prep_failures") == 0,
          f"dim129 compact scan used a non-heap path: {states[4]}")
    check(states[4]["compact_valid"] == 1,
          f"dim129 compact view was not exercised: {states[4]}")
    # dim129 explicit transaction bypasses compact: noncompact prepared heap.
    check(delta(states[4], states[5], "exact_prep_heap_queries") == 1 and
          delta(states[4], states[5], "exact_prepared_heap_rows") > 0,
          f"dim129 noncompact scan did not use prepared heap: {states[5]}")
    check(delta(states[4], states[5], "exact_prep_stack_queries") == 0 and
          delta(states[4], states[5], "exact_prepared_stack_rows") == 0 and
          delta(states[4], states[5], "exact_float_query_rows") == 0,
          f"dim129 noncompact scan used a non-heap path: {states[5]}")

    # Forced heap allocation failure: no extra SQL error, no prepared rows,
    # old float-query kernel rows only, and bit-identical JSON above.
    check(delta(states[5], states[6], "exact_prep_failures") == 1,
          f"forced prep failure was not observed: {states[6]}")
    check(delta(states[5], states[6], "exact_prep_heap_queries") == 0 and
          delta(states[5], states[6], "exact_prepared_heap_rows") == 0 and
          delta(states[5], states[6], "exact_prepared_stack_rows") == 0 and
          delta(states[5], states[6], "exact_float_query_rows") > 0,
          f"prep failure did not fall back to the old kernel: {states[6]}")
    check(delta(states[5], states[6], "exact_simd_rows") > 0,
          f"prep-failure fallback never ran the old SIMD kernel: {states[6]}")


def evaluate_recall(session, table, queries, k, where, name, total_rows):
    recalls = []
    distance_checks = 0
    for query in queries:
        reference = session.ok(
            topk_sql(table, query, total_rows, where), "exact")
        reference_rows = reference["rows"]
        reference_distances = {row[0]: row[1] for row in reference_rows}
        exact = session.ok(topk_sql(table, query, k, where), "exact")
        approx = session.ok(topk_sql(table, query, k, where), "ann")
        exact_rows = exact["rows"]
        ann_rows = approx["rows"]
        check(len(exact_rows) == len(ann_rows),
              f"{name}: exact/ANN row count differs: "
              f"{len(exact_rows)} vs {len(ann_rows)}")
        ordered = [(row[1], row[0]) for row in ann_rows]
        check(ordered == sorted(ordered),
              f"{name}: ANN rows are not distance/PK ordered: {ann_rows}")
        for row in ann_rows:
            check(row[0] in reference_distances,
                  f"{name}: ANN id missing from full exact reference: {row}")
            check(math.isclose(row[1], reference_distances[row[0]],
                               rel_tol=1e-12, abs_tol=1e-12),
                  f"{name}: ANN distance is not authoritative for id "
                  f"{row[0]}: {row}")
        exact_ids = [row[0] for row in exact_rows]
        ann_ids = [row[0] for row in ann_rows]
        if exact_ids:
            recalls.append(len(set(exact_ids) & set(ann_ids)) /
                           len(exact_ids))
        distance_checks += len(ann_rows)
    mean = sum(recalls) / len(recalls) if recalls else 1.0
    return {
        "name": name,
        "queries": len(recalls),
        "mean_recall": mean,
        "min_recall": min(recalls) if recalls else 1.0,
        "distance_checks": distance_checks,
    }


def test_recall_uniform_and_clustered(runner, base):
    session = runner.session(base)
    groups = []
    try:
        dim = 128
        create_dataset_table(session, "u", dim, index=True)
        data = uniform_dataset(1200, dim, 505, category_mod=2)
        insert_dataset(session, "u", data)
        rng = random.Random(606)
        queries = [[rng.gauss(0.0, 1.0) for _ in range(dim)]
                   for _ in range(8)]
        groups.append(evaluate_recall(session, "u", queries, 10, None,
                                      "uniform_nofilter", 1200))
        groups.append(evaluate_recall(session, "u", queries, 10,
                                      "grp >= 3",
                                      "uniform_filter_range", 1200))
        groups.append(evaluate_recall(session, "u", queries[:4], 10,
                                      "category='keep'",
                                      "uniform_filter_equality", 1200))
        groups.append(evaluate_recall(session, "u", queries[4:], 10,
                                      "category='absent'",
                                      "uniform_empty_filter", 1200))

        centers, clustered = clustered_dataset(
            2048, 8, 16, 707, spread=0.3, scale=25.0)
        create_dataset_table(session, "c", 8, index=True)
        insert_dataset(session, "c", clustered)
        crng = random.Random(808)
        cqueries = []
        for _ in range(8):
            center = crng.randrange(len(centers))
            cqueries.append([centers[center][i] + crng.gauss(0.0, 0.15)
                             for i in range(8)])
        groups.append(evaluate_recall(session, "c", cqueries, 10, None,
                                      "clustered_nofilter", 2048))
        groups.append(evaluate_recall(session, "c", cqueries, 10,
                                      "grp >= 2",
                                      "clustered_filter_range", 2048))
        groups.append(evaluate_recall(session, "c", cqueries[:4], 10,
                                      "category='keep'",
                                      "clustered_filter_equality", 2048))
    finally:
        session.shutdown()

    for group in groups:
        check(group["mean_recall"] >= 0.99,
              f"local recall below 0.99 for {group}")
        check(group["min_recall"] >= 0.90,
              f"single local recall outlier for {group}")
    nofilter = [g for g in groups if "nofilter" in g["name"]]
    filtered = [g for g in groups if "filter" in g["name"]]
    for label, selected in (("nofilter", nofilter), ("filtered", filtered)):
        average = sum(g["mean_recall"] for g in selected) / len(selected)
        check(average >= 0.99,
              f"aggregate {label} recall below 0.99: {average}")
    evidence = {
        "local_only": True,
        "independent_root_oracle_unrun": True,
        "groups": groups,
        "uniform_rows": 1200,
        "uniform_dim": 128,
        "clustered_rows": 2048,
        "clustered_dim": 8,
        "k": 10,
        "required_mean_recall": 0.99,
    }
    (base / "recall.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")


def test_ties_signed_pk_duplicates_large_limit(runner, base):
    session = runner.session(base)
    try:
        session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
                   "grp BIGINT, v VECTOR(4));")
        ids = [
            -9223372036854775808, -9223372036854775807, -5, -1, 0, 1, 2,
            3, 4, 5, 9223372036854775806, 9223372036854775807,
        ]
        vectors = [[0.0, 0.0, 0.0, 0.0], [1.0, 0.0, 0.0, 0.0],
                   [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0]]
        values = []
        for index in range(1200):
            row_id = ids[index] if index < len(ids) else index
            vector = vectors[index % len(vectors)]
            values.append("(%d,'%s',%d,'%s')" % (
                row_id, "keep" if index % 2 == 0 else "other", index % 4,
                vector_text(vector)))
        session.ok("INSERT INTO t VALUES " + ",".join(values) + ";",
                   affected=len(values))
        session.ok("CREATE VECTOR INDEX t_v ON t(v);")
        query = [0.0, 0.0, 0.0, 0.0]
        qtext = vector_text(query)
        for k in (0, 1, 10, 1201, 9223372036854775807):
            sql = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
                   f"ORDER BY d LIMIT {k};")
            exact = session.ok(sql, "exact")
            approx = session.ok(sql, "ann")
            exact_rows, ann_rows = compare_rows(exact, approx)
            check(exact_rows == ann_rows,
                  f"tie/large-limit rows differ at k={k}")
        # Duplicate and near-tie vectors with signed PK extremes.
        for k in (1, 3, 12):
            sql = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
                   f"WHERE category='keep' AND grp=0 ORDER BY d LIMIT {k};")
            exact_rows, ann_rows = compare_rows(
                session.ok(sql, "exact"), session.ok(sql, "ann"))
            check(exact_rows == ann_rows,
                  f"tie filter rows differ at k={k}")
        # A near-tie threshold must preserve exact stable ordering.
        near = "SELECT id, L2_DISTANCE(v,'[0.0000001,0,0,0]') AS d FROM t " \
               "ORDER BY d LIMIT 12;"
        exact_rows, ann_rows = compare_rows(
            session.ok(near, "exact"), session.ok(near, "ann"))
        check(exact_rows == ann_rows, "near-tie ordering changed")
    finally:
        session.shutdown()


def test_lifecycle_extension_and_reopen(runner, base):
    _, data = clustered_dataset(1600, 8, 20, 909, spread=0.4)
    values = ["(%d,'%s',%d,'%s')" % (
        row["id"], row["category"], row["grp"],
        vector_text(row["vector"])) for row in data]
    query = [0.0] * 8
    sql = topk_sql("t", query, 7)
    lines = ["E CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
             "grp BIGINT, v VECTOR(8));",
             "E INSERT INTO t VALUES " + ",".join(values) + ";",
             "E CREATE VECTOR INDEX t_v ON t(v);",
             "A " + sql, "#state"]
    windows = []

    def query_step_count():
        return sum(1 for entry in lines if entry.startswith(("E ", "A ")))

    def append_truth_window():
        lines.append("E " + sql)
        truth_step = query_step_count()
        lines.extend(["A " + sql] * 64)
        windows.append((truth_step, truth_step + 1, truth_step + 64))

    filtered = ("A SELECT id, L2_DISTANCE(v,'" + vector_text(query) +
                "') AS d FROM t WHERE grp >= 0 ORDER BY d LIMIT 9;")
    lines.extend([filtered, "#state"])
    lines.extend([
        "E INSERT INTO t VALUES (99991,'keep',1,'" +
        vector_text([0.01] * 8) + "');", "#state"])
    append_truth_window()
    lines.append("#state")
    lines.extend([
        "E UPDATE t SET v='" + vector_text([0.02] * 8) +
        "' WHERE id=99991;", "#state"])
    append_truth_window()
    lines.append("#state")
    lines.extend([
        "E DELETE FROM t WHERE id=99991;", "#state"])
    append_truth_window()
    lines.append("#state")
    lines.extend([
        "E BEGIN;",
        "E UPDATE t SET v='" + vector_text([0.03] * 8) +
        "' WHERE id=0;",
        "A SELECT id, L2_DISTANCE(v,'" + vector_text(query) +
        "') AS d FROM t WHERE id=0;",
        "E ROLLBACK;",
        "E " + sql,
    ])
    rollback_truth = query_step_count()
    lines.extend(["A " + sql, "#state"])
    lines.extend([
        "E BEGIN;",
        "E INSERT INTO t VALUES (99992,'keep',2,'" +
        vector_text([0.04] * 8) + "');",
        "E COMMIT;", "#state"])
    append_truth_window()
    # Snapshot the committed threshold state before the read-only point
    # projection.  The helper's automatic FINAL state is emitted afterwards
    # and may legitimately advance row-cache read counters.
    lines.append("#state")
    lines.extend([
        "A SELECT id, L2_DISTANCE(v,'" + vector_text(query) +
        "') AS d FROM t WHERE id=99992;",
    ])
    first = runner.helper(base, lines)
    states = first["states"]
    check(len(states) == 12, f"lifecycle state layout: {states}")
    s0, s1, s2, s3, s4, s5, s6, s7, s8, s9, s10 = states[:11]
    check(s0["builds"] == 1 and s0["queries"] == 1,
          f"initial IVF build missing: {s0}")
    # Scalar-only extension preserves the unchanged vector rows and IVF.
    check(s1["builds"] == s0["builds"] and s1["ivf_valid"] == 1 and
          s1["compact_valid"] == 1 and
          s1["compact_scalars"] > s0["compact_scalars"],
          f"scalar extension did not retain the unchanged IVF: {s1}")
    for label, state in (("insert", s2), ("update", s4),
                         ("delete", s6), ("commit", s9)):
        check(state["compact_valid"] == 0,
              f"{label} did not invalidate compact before rebuild: {state}")
    check(s3["builds"] == s1["builds"] + 1 and s3["ivf_valid"] == 1,
          f"post-insert threshold did not rebuild IVF exactly once: {s3}")
    check(s5["builds"] == s3["builds"] + 1 and s5["ivf_valid"] == 1,
          f"post-update threshold did not rebuild IVF exactly once: {s5}")
    check(s7["builds"] == s5["builds"] + 1 and s7["ivf_valid"] == 1,
          f"post-delete threshold did not rebuild IVF exactly once: {s7}")
    check(s8["compact_valid"] == 1 and s8["builds"] == s7["builds"],
          f"rollback changed activation state: {s8}")
    check(s10["builds"] == s9["builds"] + 1 and s10["ivf_valid"] == 1,
          f"post-commit threshold did not rebuild IVF exactly once: {s10}")
    # The helper's automatic FINAL state is taken after the final point
    # projection.  That read-only projection may legitimately populate or
    # consult the row cache, so only its permitted hit/miss counters may move;
    # every semantic cache/IVF/build/epoch field must remain identical.
    final_state = states[-1]
    for key, value in s10.items():
        if key in ("cache_hits", "cache_misses"):
            continue
        check(final_state[key] == value,
              f"final point projection changed {key}: "
              f"{value} -> {final_state[key]}")
    check(final_state["cache_hits"] >= s10["cache_hits"] and
          final_state["cache_misses"] >= s10["cache_misses"] and
          final_state["cache_hits"] + final_state["cache_misses"] >
          s10["cache_hits"] + s10["cache_misses"],
          f"final point projection was not accounted as a cache read: "
          f"{s10} -> {final_state}")
    steps = first["steps"]
    for truth_step, ann_start, ann_end in windows:
        truth = next(step for step in steps if step["step"] == truth_step)
        check(truth["mode"] == "E", truth)
        for step_number in range(ann_start, ann_end + 1):
            ann = next(step for step in steps if step["step"] == step_number)
            check(ann["mode"] == "A" and ann["rows"] == truth["rows"],
                  f"threshold window step {step_number} changed exact truth")
    rollback_ann = next(step for step in steps
                        if step["step"] == rollback_truth + 1)
    rollback_exact = next(step for step in steps
                          if step["step"] == rollback_truth)
    check(rollback_ann["rows"] == rollback_exact["rows"],
          "rollback ANN output differs from exact")
    # Reopen the same data directory: no stale rows/index and lazy rebuild.
    reopen = runner.helper(
        base, ["E " + sql, "A " + sql,
               "E SELECT id FROM t WHERE id=99992;", "#state"],
        reuse=True)
    check(reopen["steps"][0]["rows"] == reopen["steps"][1]["rows"],
          "reopen ANN output differs from exact")
    check(reopen["state"]["ivf_valid"] == 1 and
          reopen["state"]["builds"] == 1,
          f"reopen did not rebuild IVF lazily: {reopen['state']}")
    check(reopen["steps"][2]["rows"] == [[99992]],
          f"committed row missing after reopen: {reopen['steps'][2]}")
    # Unsupported TRUNCATE retains the exact grammar and leaves rows intact.
    # Reuse the persisted helper database rather than opening an unrelated
    # empty session.
    session = runner.session(base, "db")
    try:
        session.error("TRUNCATE TABLE t;", mode="ann",
                      expected_code="unsupported_sql")
        session.select("SELECT id FROM t WHERE id=0;", mode="ann",
                       expected_columns=["id"], expected_rows=[[0]])
    finally:
        session.shutdown()


def test_budget_negative_memo_exact_fallback(runner, base):
    dim = 1024
    # Raw compact rows stay just under the 16 MiB view budget, while the
    # remaining bytes cannot admit even the bounded IVF phase-A scratch.  This
    # makes the allocation-free negative memo deterministic before and after
    # the write.
    rows = 4045
    value = 0.5
    vector = "[" + ",".join([repr(value)] * dim) + "]"
    lines = [f"E CREATE TABLE t (id BIGINT PRIMARY KEY, v VECTOR({dim}));"]
    values = [f"({i},'{vector}')" for i in range(rows)]
    for start in range(0, rows, 32):
        lines.append("E INSERT INTO t VALUES " +
                     ",".join(values[start:start + 32]) + ";")
    query = topk_sql("t", [value] * dim, 5)
    lines.extend([
        "E CREATE VECTOR INDEX t_v ON t(v);",
        "E " + query,
        "A " + query,
        "#state",
        "E INSERT INTO t VALUES (99999,'" + vector + "');",
        *["A " + query] * 64,
        "E " + query,
        "#state",
    ])
    result = runner.helper(base, lines, timeout=600)
    # The first-use ANN and the full post-write threshold window must return
    # the exact ordered result while the compact view stays valid.  Use the
    # explicit helper step layout; setup INSERT/DDL steps are not query rows.
    batch_inserts = len(range(0, rows, 32))
    setup_steps = 1 + batch_inserts + 1
    initial_exact_step = setup_steps + 1
    initial_ann_step = setup_steps + 2
    post_ann_start = setup_steps + 4
    final_exact_step = post_ann_start + 64
    steps_by_number = {step["step"]: step for step in result["steps"]}
    initial_exact = steps_by_number[initial_exact_step]
    initial_ann = steps_by_number[initial_ann_step]
    final_exact = steps_by_number[final_exact_step]
    check(initial_exact["mode"] == "E" and initial_ann["mode"] == "A" and
          final_exact["mode"] == "E",
          f"unexpected budget test layout: {result['stdout'][-2000:]}")
    check(initial_exact["rows"] == initial_ann["rows"],
          "budget fallback did not match exact result")
    for step_number in range(post_ann_start, post_ann_start + 64):
        step = steps_by_number[step_number]
        check(step["mode"] == "A" and step["rows"] == final_exact["rows"],
              "memo/retry fallback changed result after row mutation")
    state = result["state"]
    check(state["ivf_valid"] == 0 and state["ivf_mode"] == 0 and
          state["flat_builds"] == 0 and state["cluster_builds"] == 0,
          f"IVF was published over budget: {state}")
    check(state["compact_valid"] == 1 and state["eq_validated"] == 1,
          f"raw compact view was corrupted by budget failure: {state}")
    check(state["ann_negative"] == 1,
          f"allocation-free negative memo missing: {state}")
    check(state["build_rejects"] >= 2,
          f"negative memo did not retry after view change: {state}")
    check(state["ann_negative_need"] > state["ann_negative_budget"],
          f"budget preflight evidence inconsistent: {state}")


test_budget_negative_memo_exact_fallback.heavy = True


def test_radius_units_low_scale_boundary(runner, base):
    """A Euclidean radius must retain a later cluster's true winner.

    Sixty-three directionally separated filler clusters contribute exactly
    256 distinct near-point distances around 1.55; all remaining filler points
    are beyond 1.95, so the approximate rejection guard has a real gap rather
    than a tie cloud.  The final cluster is a radius-0.5 ring centered two
    units from the query.  The built IVF radius is asserted directly below:
    squared-radius storage would report about 0.25 instead of the required
    Euclidean ~0.5.

    All 64 centroid distances from the origin are weakly separated (the filler
    clusters sit near 1.8 and the ring near 2.0), so the general weak-centroid
    guard must evaluate the full existing geometric-bound/certification scan
    instead of the fixed 12/16 caps.  That path may still fall back
    conservatively when the near-cutoff gap cannot be certified, so this
    fixture requires one accounted ANN execution, not a forced successful
    capped query.
    """
    rng = random.Random(515151)
    dim = 16
    directions = []
    while len(directions) < 63:
        vector = [rng.gauss(0.0, 1.0) for _ in range(dim)]
        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0.0:
            continue
        unit = [value / norm for value in vector]
        if unit[0] < -0.25:
            continue
        if any(sum((unit[i] - old[i]) ** 2 for i in range(dim)) < 0.40
               for old in directions):
            continue
        directions.append(unit)
    rows = []
    near_rank = 0
    far_rank = 0
    for cluster, unit in enumerate(directions):
        # Four near points per cluster plus one extra in the first four gives
        # exactly 256 non-tied points below the large rejection gap.
        near_count = 5 if cluster < 4 else 4
        for offset in range(16):
            if offset < near_count:
                distance = 1.55 + near_rank * 1e-5
                near_rank += 1
            else:
                distance = 1.95 + far_rank * 1e-6
                far_rank += 1
            rows.append((cluster * 128 + offset,
                         [unit[i] * distance for i in range(dim)]))
    ring_start = 10000
    for index in range(16):
        angle = 2.0 * math.pi * index / 16.0
        rows.append((ring_start + index,
                     [-2.0 + 0.5 * math.cos(angle),
                      0.5 * math.sin(angle)] + [0.0] * (dim - 2)))
    check(len(rows) == 1024 and near_rank == 256,
          "radius fixture cardinality invariant failed")
    lines = [f"E CREATE TABLE t (id BIGINT PRIMARY KEY, v VECTOR({dim}));"]
    for start in range(0, len(rows), 64):
        values = ["(%d,'%s')" % (row_id, vector_text(vector))
                  for row_id, vector in rows[start:start + 64]]
        lines.append("E INSERT INTO t VALUES " + ",".join(values) + ";")
    query = [0.0] * dim
    sql = topk_sql("t", query, 10)
    all_sql = topk_sql("t", query, 1024)
    lines.extend([
        "E CREATE VECTOR INDEX t_v ON t(v);",
        "E " + sql,
        "A " + sql,
        "E " + all_sql,
        "#state",
    ])
    result = runner.helper(base, lines)
    exact_step = result["steps"][-3]
    ann_step = result["steps"][-2]
    all_step = result["steps"][-1]
    check(exact_step["rows"][0][0] == ring_start,
          f"fixture invariant failed: expected ring answer first: "
          f"{exact_step['rows']}")
    check(len(all_step["rows"]) == len(rows),
          f"full exact reference is incomplete: {len(all_step['rows'])}")
    full_distances = {row[0]: row[1] for row in all_step["rows"]}
    check(exact_step["rows"] == ann_step["rows"],
          "weak-boundary ANN rows differ from exact truth")
    ordered = [(row[1], row[0]) for row in ann_step["rows"]]
    check(ordered == sorted(ordered),
          f"capped clustered ANN output is not distance/PK ordered: {ann_step}")
    for row in ann_step["rows"]:
        check(row[0] in full_distances,
              f"ANN returned an unknown id in the radius fixture: {row}")
        check(math.isclose(row[1], full_distances[row[0]],
                           rel_tol=1e-12, abs_tol=1e-12),
              f"ANN distance is not authoritative for id {row[0]}: {row}")
    state = result["state"]
    check(state["allow_pruning"] == 1 and state["ivf_mode"] == 2,
          f"fixture did not enable clustered pruning: {state}")
    check(state["quality_ppm"] < 550000,
          f"fixture quality unexpectedly high: {state}")
    check(400000 <= state["max_radius_ppm"] <= 750000,
          f"IVF radius is not in the Euclidean fixture range: {state}")
    # Weak centroid separation must suppress both proactive caps.  The scan
    # accounts for every cluster either by probing it or by a certified
    # geometric skip.  A final near-cutoff certification failure is the only
    # legitimate alternative to ANN success, so exactly one of queries/fallbacks
    # is recorded; force neither.
    check((state["queries"], state["fallbacks"]) in ((1, 0), (0, 1)),
          f"weak-boundary query was not accounted exactly once: {state}")
    check(state["proactive_truncations"] == 0,
          f"weak-boundary query unexpectedly used a proactive cap: {state}")
    check(state["nprobe_last"] + state["skipped"] == 64,
          f"weak-boundary scan did not examine/certify all 64 clusters: {state}")
    check(state["contiguous_queries"] == 0,
          f"clustered weak-boundary query used contiguous full scan: {state}")


def test_simd_and_huge_finite_fallback(runner, base):
    centers, data = clustered_dataset(1200, 8, 16, 1111, spread=0.25)
    values = ["(%d,'%s',%d,'%s')" % (
        row["id"], row["category"], row["grp"],
        vector_text(row["vector"])) for row in data]
    query = [centers[0][i] + 0.03 for i in range(8)]
    sql = topk_sql("t", query, 10)
    nosimd = runner.helper(base, [
        "E CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
        "grp BIGINT, v VECTOR(8));",
        "E INSERT INTO t VALUES " + ",".join(values) + ";",
        "E CREATE VECTOR INDEX t_v ON t(v);",
        "E " + sql,
        "A " + sql,
        "#state",
    ], name="nosimd", nosimd=True)
    exact_step, ann_step = nosimd["steps"][-2], nosimd["steps"][-1]
    check(exact_step["rows"] == ann_step["rows"],
          "forced no-SIMD fallback changed output")
    check(nosimd["state"]["queries"] == 0 and
          nosimd["state"]["builds"] == 0 and
          nosimd["state"]["fallbacks"] >= 1,
          f"forced no-SIMD did not fall back exactly: {nosimd['state']}")

    huge = 1e38
    huge_rows = [f"({i},'keep',0,'" +
                 vector_text([huge] * 8) + "')" for i in range(1200)]
    hlines = ["E CREATE TABLE h (id BIGINT PRIMARY KEY, category VARCHAR(8), "
              "grp BIGINT, v VECTOR(8));"]
    for start in range(0, len(huge_rows), 64):
        hlines.append("E INSERT INTO h VALUES " +
                      ",".join(huge_rows[start:start + 64]) + ";")
    hlines.extend([
        "E CREATE VECTOR INDEX h_v ON h(v);",
        "E " + topk_sql("h", [-huge] * 8, 5),
        "A " + topk_sql("h", [-huge] * 8, 5),
        "#state",
    ])
    hresult = runner.helper(base, hlines, name="huge")
    he, ha = hresult["steps"][-2], hresult["steps"][-1]
    check(he["rows"] == ha["rows"],
          "huge finite range ANN result differs from exact")
    for row in ha["rows"]:
        check(math.isfinite(row[1]),
              f"huge finite fallback returned non-finite distance: {row}")
    check(hresult["state"]["queries"] == 0 and
          hresult["state"]["fallbacks"] >= 1,
          f"huge finite range did not fall back exactly: {hresult['state']}")


def test_exact_outputs_and_error_grammar(runner, base):
    session = runner.session(base)
    try:
        session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(16), "
                   "v VECTOR(3));")
        session.ok("INSERT INTO t VALUES "
                   "(1,'a','[0,0,0]'),(2,'b','[1,2,2]');", affected=2)
        before = session.ok("SELECT id, L2_DISTANCE(v,'[0,0,0]') AS d "
                            "FROM t ORDER BY d, id;", "exact")
        session.ok("CREATE VECTOR INDEX t_v ON t(v);")
        after = session.ok("SELECT id, L2_DISTANCE(v,'[0,0,0]') AS d "
                           "FROM t ORDER BY d, id;", "exact")
        check(before["columns"] == after["columns"] and
              before["rows"] == after["rows"],
              "exact mode output changed after index creation")
        session.error("SELECT id FROM t;", mode="bogus",
                      expected_code="invalid_search_mode")
        session.error("SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM t "
                      "ORDER BY d LIMIT 1;", mode="ann",
                      expected_code="dimension_mismatch")
        session.error("SELECT id FROM t WHERE s = 1;", mode="ann",
                      expected_code="type_mismatch")
        session.error("SELECT id FROM missing;", mode="ann",
                      expected_code="table_not_found")
        session.error("CREATE VECTOR INDEX bad ON t(s);", mode="ann",
                      expected_code="type_mismatch")
        session.error("TRUNCATE TABLE t;", mode="exact",
                      expected_code="unsupported_sql")
        # Exact output is unchanged after an ANN-mode query of the same shape.
        ann = session.ok("SELECT id, L2_DISTANCE(v,'[0,0,0]') AS d "
                         "FROM t ORDER BY d, id;", "ann")
        check(ann["rows"] == before["rows"],
              f"ANN changed exact output for small N: {ann!r}")
    finally:
        session.shutdown()


TESTS = [
    test_ann_routing_noindex_smalln_tx,
    test_filters_posting_aliases_and_pk,
    test_ivf_subset_and_quality_counters,
    test_clustered_positive_proactive_cap,
    test_full_coverage_equality_bucket_locality,
    test_screened_eq_dispatch_boundaries,
    test_multiple_l2_outputs_distance_reuse,
    test_flat_eq_cutoff_ties_and_shortlist_shapes,
    test_bounded_ann_heap_stack_vector_routes,
    test_flat_underfull_complete,
    test_clustered_truncated_underfull_fallback,
    test_clustered_large_eq_reuses_postings,
    test_selective_eq_avoids_ivf_build,
    test_flat_lifecycle_and_reuse,
    test_equality_validated_publication_lifecycle,
    test_compact_extension_rejection_preserves_or_clears_view,
    test_limit64_replace_worst_counter,
    test_bound_predicates_selected_condition_only,
    test_exact_simd_screen_counters,
    test_exact_screen_backoff_and_recovery,
    test_exact_prepared_query_stack_heap_fallback,
    test_recall_uniform_and_clustered,
    test_ties_signed_pk_duplicates_large_limit,
    test_lifecycle_extension_and_reopen,
    test_radius_units_low_scale_boundary,
    test_budget_negative_memo_exact_fallback,
    test_simd_and_huge_finite_fallback,
    test_exact_outputs_and_error_grammar,
]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default="build/minivectordb")
    parser.add_argument("--work-dir", default=".validation/stage2-ann-tests")
    parser.add_argument("--counter-helper",
                        default=".validation/stage2-ann-counter/"
                                "ann_counter_helper")
    parser.add_argument("--nosimd-helper",
                        default=".validation/stage2-ann-counter-nosimd/"
                                "ann_counter_helper")
    parser.add_argument("--filter", default=None)
    args = parser.parse_args(argv)
    runner = AnnRunner(args.binary, args.work_dir, args.counter_helper,
                       args.nosimd_helper)
    if not runner.binary.exists():
        print(f"binary not found: {runner.binary}", file=sys.stderr)
        return 2
    selected = list(TESTS)
    if args.filter:
        selected = [test for test in selected if args.filter in test.__name__]
        if not selected:
            print(f"no tests matched {args.filter!r}", file=sys.stderr)
            return 2
    if "asan" in str(runner.binary).lower():
        selected = [test for test in selected
                    if not getattr(test, "heavy", False)]
    failures = 0
    for test in selected:
        if not runner.run(test.__name__, test):
            failures += 1
    summary = {
        "passed": failures == 0,
        "binary": str(runner.binary),
        "tests": runner.results,
    }
    (runner.work_root / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    print(f"summary: {runner.work_root / 'summary.json'}", flush=True)
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
