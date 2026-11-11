#!/usr/bin/env python3
"""Focused Stage2 ANN regressions.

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
    check(state["queries"] >= 2, f"filtered ANN queries did not run: {state}")
    check(state["candidates"] > state["reranks"],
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
    check(recall >= 0.985,
          f"capped clustered ANN recall below 0.985: {recall}")
    state = result["state"]
    check(state["queries"] == 1, f"clustered ANN did not succeed: {state}")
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
        # A positive cap stop must show at least the initial 12 probes.
        check(12 <= state["nprobe_last"] <= 16,
              f"proactive cap used an out-of-range probe count: {state}")
    else:
        # No proactive cap: geometric radius exclusions completed the sweep.
        check(state["skipped"] > 0,
              f"completed clustered sweep recorded no exclusions: {state}")
        check(state["nprobe_last"] + state["skipped"] == 64,
              f"clustered sweep did not account for all 64 clusters: {state}")
    check(state["shortlist"] == 256 and state["reranks"] == 256,
          f"clustered shortlist/rerank counters are unexpected: {state}")
    check(state["candidates"] < 2048,
          f"clustered probe visited every row: {state}")
    check(state["reranks"] < state["candidates"],
          f"exact rerank did not shrink the candidate set: {state}")
    check(state["quality_ppm"] < 650000,
          f"clustered quality unexpectedly high: {state}")

    # Uniform high-dimensional data plus a dominant far duplicate cluster
    # (max cluster fraction >25%) deterministically disables quality-qualified
    # pruning.  The full-coverage route must traverse raw row indices
    # contiguously instead of ranking centroids and re-gathering through
    # posting order, while still applying the scalar predicate and exact rerank.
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
          "unfiltered contiguous ANN output differs from exact")
    check(ue_filtered["rows"] == ua_filtered["rows"],
          "filtered contiguous ANN output differs from exact")
    ust = uresult["state"]
    check(ust["allow_pruning"] == 0,
          f"uniform fixture unexpectedly enabled cluster pruning: {ust}")
    check(ust["ivf_mode"] == 1 and ust["flat_builds"] == 1 and
          ust["cluster_builds"] == 0 and ust["builds"] == 1,
          f"dense fixture did not publish/reuse FlatOnly: {ust}")
    check(ust["ivf_row_count"] == 1200 and ust["ivf_clusters"] == 0 and
          ust["ivf_postings"] == 0,
          f"FlatOnly retained N-sized cluster arrays: {ust}")
    check(ust["queries"] == 2, f"uniform ANN did not succeed twice: {ust}")
    check(ust["contiguous_queries"] == 2 and
          ust["contiguous_rows"] == 2400,
          f"full-coverage route did not use contiguous traversal: {ust}")
    check(ust["eq_bucket_queries"] == 0 and ust["eq_bucket_rows"] == 0,
          f"range-only full coverage used equality posting traversal: {ust}")
    check(ust["nprobe_last"] == 0 and ust["probes"] == 0 and
          ust["clusters"] == 0 and ust["skipped"] == 0,
          f"full-coverage route still did cluster work: {ust}")
    check(ust["candidates"] == 2400,
          f"full-coverage route did not visit every predicate row: {ust}")
    check(ust["reranks"] >= 512 and ust["reranks"] < 2400,
          f"uniform shortlist/rerank bound unexpected: {ust}")


def test_clustered_positive_proactive_cap(runner, base):
    """A full-shortlist clustered query must prove a real proactive cap stop.

    Sixty-four clusters are separated by 10 units on the first coordinate;
    each has 16 points with unique positive offsets 1e-4..1.6e-3 and zeros
    elsewhere.  The 256-entry shortlist fills after exactly 16 cluster probes
    of 16 rows each, before any radius exclusion can occur, so the product's
    proactive cap must stop the sweep.  Expected rows/distances come from the
    exact query and full exact reference; this is route proof, not a
    performance or independent-recall certificate.
    """
    dim = 8
    rows = []
    for cluster in range(64):
        for offset in range(16):
            value = 10.0 * cluster + (offset + 1) * 1e-4
            rows.append((cluster * 16 + offset,
                         [value] + [0.0] * (dim - 1)))
    lines = ["E CREATE TABLE t (id BIGINT PRIMARY KEY, v VECTOR(8));"]
    for start in range(0, len(rows), 64):
        values = ["(%d,'%s')" % (row_id, vector_text(vector))
                  for row_id, vector in rows[start:start + 64]]
        lines.append("E INSERT INTO t VALUES " + ",".join(values) + ";")
    query = [0.0] * dim
    qtext = vector_text(query)
    sql = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
           f"ORDER BY d LIMIT 10;")
    all_sql = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
               f"ORDER BY d LIMIT 1024;")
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
    check(len(all_step["rows"]) == 1024,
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
    check(recall >= 0.985,
          f"positive-cap ANN recall below 0.985: {recall}")
    state = result["state"]
    check(state["ivf_mode"] == 2 and state["ivf_clusters"] == 64 and
          state["ivf_row_count"] == 1024 and
          state["cluster_builds"] == 1 and state["flat_builds"] == 0 and
          state["allow_pruning"] == 1,
          f"positive-cap fixture did not build Clustered: {state}")
    check(state["queries"] == 1 and state["fallbacks"] == 0,
          f"positive-cap query did not complete via ANN: {state}")
    check(state["proactive_truncations"] >= 1,
          f"positive-cap route did not record proactive truncation: {state}")
    check(state["nprobe_last"] == 16 and state["skipped"] == 0,
          f"positive-cap route did not stop after 16 clean probes: {state}")
    check(state["candidates"] == 256 and state["candidates"] < 1024,
          f"positive-cap route did not visit exactly the capped rows: {state}")
    check(state["shortlist"] == 256 and state["reranks"] == 256,
          f"positive-cap shortlist/rerank counters are unexpected: {state}")
    check(state["probes"] == 1 and state["clusters"] == 64,
          f"positive-cap route counters are inconsistent: {state}")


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
    check(state["allow_pruning"] == 0 and state["ivf_mode"] == 1 and
          state["flat_builds"] == 1 and state["cluster_builds"] == 0,
          f"fixture did not publish FlatOnly: {state}")
    check(state["queries"] == 1,
          f"equality-bucket ANN did not complete: {state}")
    check(state["eq_bucket_queries"] == 1 and
          state["eq_bucket_rows"] == 2000,
          f"selected equality bucket was not traversed exactly: {state}")
    check(state["contiguous_queries"] == 0 and
          state["contiguous_rows"] == 0,
          f"equality bucket incorrectly used full contiguous rows: {state}")
    check(state["nprobe_last"] == 0 and state["probes"] == 0 and
          state["clusters"] == 0 and state["skipped"] == 0,
          f"equality-bucket full coverage did cluster work: {state}")
    check(state["candidates"] == 2000,
          f"ANN row visits are not the selected bucket cardinality: {state}")
    check(state["reranks"] >= 256 and state["reranks"] < 2000,
          f"equality-bucket shortlist/rerank bound unexpected: {state}")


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
    cases = [
        ("id < 0", 0, 0),
        ("id = 777", 1, 1),
        ("id >= 100 AND id < 105", 5, 5),
        ("id < 200", 10, 200),
    ]
    lines = ["E CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
             "grp BIGINT, v VECTOR(8));",
             "E INSERT INTO t VALUES " + ",".join(values) + ";",
             "E CREATE VECTOR INDEX t_v ON t(v);"]
    for where, expected_rows, _ in cases:
        sql = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
               f"WHERE category='keep' AND {where} ORDER BY d LIMIT 10;")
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
    expected_counts = [case[1] for case in cases] + [0]
    for pair in range(0, len(query_steps), 2):
        exact_step = query_steps[pair]
        ann_step = query_steps[pair + 1]
        check(exact_step["rows"] == ann_step["rows"],
              f"underfull complete rows differ at pair {pair // 2}")
        check(len(ann_step["rows"]) == expected_counts[pair // 2],
              f"underfull row count differs at pair {pair // 2}: "
              f"{ann_step['rows']}")
    state = result["state"]
    check(state["ivf_mode"] == 1 and state["flat_builds"] == 1,
          f"underfull fixture did not publish FlatOnly: {state}")
    check(state["queries"] == 5 and state["fallbacks"] == 0 and
          state["complete_underfulls"] == 5 and
          state["incomplete_underfulls"] == 0,
          f"complete underfull scans fell back instead of reranking: {state}")
    check(state["eq_bucket_queries"] == 4 and
          state["eq_bucket_rows"] == 6400 and
          state["contiguous_queries"] == 1 and
          state["contiguous_rows"] == 2000 and
          state["candidates"] == 8400,
          f"underfull scans did not visit the selected raw/EQ rows: {state}")
    check(state["reranks"] == 206,
          f"underfull exact-rerank counts are not 0+1+5+200+0: {state}")
    check(state["nprobe_last"] == 0 and state["probes"] == 0 and
          state["clusters"] == 0,
          f"flat underfull scans did cluster work: {state}")


def test_clustered_truncated_underfull_fallback(runner, base):
    _, data = clustered_dataset(2048, 8, 16, 1313, spread=0.3)
    values = ["(%d,'%s',%d,'%s')" % (
        row["id"], row["category"], row["grp"],
        vector_text(row["vector"])) for row in data]
    query = [0.0] * 8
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
    check(state["ivf_mode"] == 2 and state["cluster_builds"] == 1,
          f"clustered fixture did not publish Clustered: {state}")
    check(state["queries"] == 0 and state["fallbacks"] == 1,
          f"truncated underfull query did not safely fall back: {state}")
    check(state["proactive_truncations"] == 1 and
          state["incomplete_underfulls"] == 1 and
          state["complete_underfulls"] == 0,
          f"truncation/underfull counters are not honest: {state}")
    check(12 <= state["nprobe_last"] <= 16,
          f"truncated query did not honor the bounded probe cap: {state}")
    check(state["candidates"] < 2048,
          f"truncated query visited every row: {state}")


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
    lines = [
        "E CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
        "grp BIGINT, v VECTOR(32));",
        "E INSERT INTO t VALUES " + ",".join(values) + ";",
        "E CREATE VECTOR INDEX t_v ON t(v);",
        "E " + sql, "A " + sql, "#state",
        "E " + sql_filtered, "A " + sql_filtered, "#state",
        "A " + sql_filtered, "#state",
        "E INSERT INTO t VALUES (1200,'keep',0,'" + inserted + "');",
        "E " + sql, "A " + sql, "#state",
        "E CREATE VECTOR INDEX t_v2 ON t(v);",
        "E " + sql, "A " + sql, "#state",
    ]
    first = runner.helper(base, lines)
    steps = first["steps"]
    states = first["states"]
    check(first["errors"] == [], f"flat lifecycle helper errors: {first}")
    check(len(steps) == 14 and
          [step["step"] for step in steps] == list(range(1, 15)),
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
    check(steps[9]["rows"] == steps[10]["rows"],
          "post-insert FlatOnly exact/ANN rows differ")
    check(steps[12]["rows"] == steps[13]["rows"],
          "post-index FlatOnly exact/ANN rows differ")

    s0, s1, s2, s3, s4 = states[:5]
    for label, state in (("initial", s0), ("extension", s1),
                         ("reuse", s2), ("insert", s3), ("catalog", s4)):
        check(state["ivf_valid"] == 1 and state["ivf_mode"] == 1 and
              state["compact_valid"] == 1 and state["ann_negative"] == 0 and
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
    check(s0["queries"] == 1 and s0["contiguous_queries"] == 1 and
          s0["contiguous_rows"] == 1200 and s0["candidates"] == 1200 and
          s0["shortlist"] == 256 and s0["reranks"] == 256,
          f"FlatOnly first-query counters are unexpected: {s0}")
    check(s0["ivf_row_count"] == 1200 and s0["ivf_clusters"] == 0 and
          s0["ivf_postings"] == 0 and s0["ivf_bytes"] > 0 and
          s0["allow_pruning"] == 0 and s0["max_radius_ppm"] == 0,
          f"FlatOnly first build has stale/foreign state: {s0}")
    check(s0["index_epoch"] == 1 and s0["compact_epoch"] > 0 and
          s0["compact_valid"] == 1 and s0["ann_negative"] == 0 and
          s0["build_rejects"] == 0,
          f"FlatOnly first build epoch/catalog state is unexpected: {s0}")

    check(s1["ivf_mode"] == 1 and s1["builds"] == 2 and
          s1["flat_builds"] == 2 and s1["cluster_builds"] == 0 and
          s1["build_attempts"] == 2 and
          s1["compact_epoch"] > s0["compact_epoch"] and
          s1["index_epoch"] == s0["index_epoch"],
          f"scalar extension did not rebuild FlatOnly once: {s1}")
    check(s1["queries"] == 2 and s1["contiguous_queries"] == 2 and
          s1["contiguous_rows"] == 2400 and s1["candidates"] == 2400 and
          s1["shortlist"] == 512 and s1["reranks"] == 512 and
          s1["ivf_row_count"] == 1200,
          f"FlatOnly extension-query counters are unexpected: {s1}")

    # Repeating the same filtered ANN query must reuse the positive FlatOnly
    # memo: no build attempt, no compact/catalog epoch advance, one more query.
    check(s2["ivf_mode"] == 1 and s2["builds"] == s1["builds"] and
          s2["flat_builds"] == s1["flat_builds"] and
          s2["build_attempts"] == s1["build_attempts"] and
          s2["compact_epoch"] == s1["compact_epoch"] and
          s2["index_epoch"] == s1["index_epoch"],
          f"identical ANN query retrained or changed epochs: {s2}")
    check(s2["queries"] == 3 and s2["contiguous_queries"] == 3 and
          s2["candidates"] == s1["candidates"] + 1200 and
          s2["contiguous_rows"] == s2["candidates"] and
          s2["shortlist"] == s1["shortlist"] + 256 and
          s2["reranks"] == s1["reranks"] + 256,
          f"FlatOnly positive-memo reuse counters are unexpected: {s2}")

    check(s3["ivf_mode"] == 1 and s3["builds"] == s2["builds"] + 1 and
          s3["flat_builds"] == s2["flat_builds"] + 1 and
          s3["cluster_builds"] == 0 and
          s3["compact_epoch"] > s2["compact_epoch"] and
          s3["index_epoch"] == s2["index_epoch"] and
          s3["ivf_row_count"] == 1201,
          f"row mutation did not rebuild FlatOnly exactly once: {s3}")
    check(s3["queries"] == 4 and s3["contiguous_queries"] == 4 and
          s3["candidates"] == s2["candidates"] + 1201 and
          s3["contiguous_rows"] == s3["candidates"] and
          s3["shortlist"] == s2["shortlist"] + 256 and
          s3["reranks"] == s2["reranks"] + 256,
          f"post-insert FlatOnly counters are unexpected: {s3}")

    # CREATE INDEX is durable DDL: append_transaction invalidates the current
    # compact/IVF view and commit_index advances index_epoch.  The next ANN
    # query must observe the new epoch and build exactly one fresh FlatOnly.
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
    check(s4["queries"] == 5 and s4["contiguous_queries"] == 5 and
          s4["candidates"] == s3["candidates"] + 1201 and
          s4["contiguous_rows"] == s4["candidates"] and
          s4["shortlist"] == s3["shortlist"] + 256 and
          s4["reranks"] == s3["reranks"] + 256,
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
          rs["queries"] == 1 and rs["contiguous_queries"] == 1 and
          rs["candidates"] == 1201 and rs["shortlist"] == 256 and
          rs["reranks"] == 256 and rs["allow_pruning"] == 0 and
          rs["ivf_clusters"] == 0 and rs["ivf_postings"] == 0 and
          rs["compact_valid"] == 1 and rs["ann_negative"] == 0,
          f"reopen did not rebuild FlatOnly lazily/cleanly: {rs}")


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
        check(group["mean_recall"] >= 0.985,
              f"local recall below 0.985 for {group}")
        check(group["min_recall"] >= 0.90,
              f"single local recall outlier for {group}")
    nofilter = [g for g in groups if "nofilter" in g["name"]]
    filtered = [g for g in groups if "filter" in g["name"]]
    for label, selected in (("nofilter", nofilter), ("filtered", filtered)):
        average = sum(g["mean_recall"] for g in selected) / len(selected)
        check(average >= 0.985,
              f"aggregate {label} recall below 0.985: {average}")
    evidence = {
        "local_only": True,
        "independent_root_oracle_unrun": True,
        "groups": groups,
        "uniform_rows": 1200,
        "uniform_dim": 128,
        "clustered_rows": 2048,
        "clustered_dim": 8,
        "k": 10,
        "required_mean_recall": 0.985,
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
             "A " + sql, "#state",
             # Scalar cache extension after an IVF build must discard/rebuild.
             "A SELECT id, L2_DISTANCE(v,'" + vector_text(query) +
             "') AS d FROM t WHERE grp >= 0 ORDER BY d LIMIT 9;",
             "#state",
             "E INSERT INTO t VALUES (99991,'keep',1,'" +
             vector_text([0.01] * 8) + "');",
             "A " + sql, "#state",
             "E UPDATE t SET v='" + vector_text([0.02] * 8) +
             "' WHERE id=99991;",
             "A " + sql, "#state",
             "E DELETE FROM t WHERE id=99991;",
             "A " + sql, "#state",
             "E BEGIN;",
             "E UPDATE t SET v='" + vector_text([0.03] * 8) +
             "' WHERE id=0;",
             "A SELECT id, L2_DISTANCE(v,'" + vector_text(query) +
             "') AS d FROM t WHERE id=0;",
             "E ROLLBACK;",
             "A " + sql, "#state",
             "E BEGIN;",
             "E INSERT INTO t VALUES (99992,'keep',2,'" +
             vector_text([0.04] * 8) + "');",
             "E COMMIT;",
             "A " + sql,
             "A SELECT id, L2_DISTANCE(v,'" + vector_text(query) +
             "') AS d FROM t WHERE id=99992;",
             "#state"]
    first = runner.helper(base, lines)
    states = first["states"]
    check(states[0]["builds"] == 1 and states[0]["queries"] == 1,
          f"initial IVF build missing: {states[0]}")
    check(states[1]["builds"] >= 2 and states[1]["ivf_valid"] == 1,
          f"scalar extension did not discard/rebuild IVF: {states[1]}")
    check(states[-1]["builds"] > states[1]["builds"],
          f"row mutations did not invalidate/rebuild: {states[-1]}")
    check(states[-1]["ivf_valid"] == 1,
          f"IVF not valid after mutations: {states[-1]}")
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
    rows = 3900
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
        "A " + query,
        "#state",
    ])
    result = runner.helper(base, lines, timeout=600)
    # Both ANN attempts must
    # return the exact ordered result while the compact view stays valid.
    ann_steps = [step for step in result["steps"] if step["mode"] == "A"]
    exact_steps = [step for step in result["steps"] if step["mode"] == "E"
                   and len(step["rows"]) == 5]
    check(len(exact_steps) == 1 and len(ann_steps) == 2,
          f"unexpected budget test layout: {result['stdout'][-2000:]}")
    check(exact_steps[0]["rows"] == ann_steps[0]["rows"],
          "budget fallback did not match exact result")
    check(ann_steps[1]["rows"] == exact_steps[0]["rows"],
          "memo/retry fallback changed result after row mutation")
    state = result["state"]
    check(state["ivf_valid"] == 0 and state["ivf_mode"] == 0 and
          state["flat_builds"] == 0 and state["cluster_builds"] == 0,
          f"IVF was published over budget: {state}")
    check(state["compact_valid"] == 1,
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
    256 distinct shortlist distances near 1.55; all remaining filler points
    are beyond 1.95, so the approximate rejection guard has a real gap rather
    than a tie cloud.  The final cluster is a radius-0.5 ring centered two
    units from the query.  Its 1.5 winner must be probed: using radius squared
    would form the false lower bound 2-0.25=1.75 and prune it above the ~1.553
    cutoff.  This is an end-to-end ANN pruning regression, not standalone
    Python geometry.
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
    check(state["queries"] == 1 and state["contiguous_queries"] == 0 and
          state["fallbacks"] == 0,
          f"capped low-scale query did not complete via clustered ANN: {state}")
    # The bounded probe cap intentionally makes the top-k approximate.  The
    # stored radius unit is asserted directly above; the returned rows and
    # distances are still checked against the full exact map.  The old
    # all-64-probe route assertion is obsolete under the documented cap.
    check(12 <= state["nprobe_last"] <= 16 and
          state["proactive_truncations"] >= 1,
          f"radius fixture did not exercise the bounded probe cap: {state}")
    check(state["candidates"] < len(rows),
          f"radius fixture unexpectedly scanned every row: {state}")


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
    test_flat_underfull_complete,
    test_clustered_truncated_underfull_fallback,
    test_clustered_large_eq_reuses_postings,
    test_selective_eq_avoids_ivf_build,
    test_flat_lifecycle_and_reuse,
    test_exact_simd_screen_counters,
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
