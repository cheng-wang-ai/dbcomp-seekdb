#!/usr/bin/env python3
"""Focused Stage5 public-interface regressions.

These tests exercise the production JSONL interface only.  They cover bound
residual predicates (duplicate same-column equality, contradictions, PK/range
and Unicode non-equality), missing equality buckets, the small-LIMIT
winner-heap shape, and a varied-distance LIMIT64/65 stack-heap replacement
fixture checked against independent float32/sequential-binary64 truth.  Expected
rows are derived independently from the inserted data and from exact-mode
responses; no fixture answer is hardcoded and no performance claim is made.
"""

import argparse
import json
import math
import os
import pathlib
import selectors
import shutil
import struct
import subprocess
import sys
import time
import traceback

from run_tests import READY, Session, check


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


class Stage5Runner:
    def __init__(self, binary, work_root):
        self.binary = pathlib.Path(binary).resolve()
        self.work_root = pathlib.Path(work_root).resolve()
        self.work_root.mkdir(parents=True, exist_ok=True)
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


def vector_text(values):
    return "[" + ",".join(repr(float(value)) for value in values) + "]"


def f32(value):
    return struct.unpack("<f", struct.pack("<f", float(value)))[0]


def l2(values, query):
    return math.sqrt(sum((f32(a) - f32(b)) ** 2
                         for a, b in zip(values, query)))


def l2_sequential(values, query):
    """Independent sequential binary64 truth for the production scalar sum.

    Each difference is formed after converting both float32 operands to
    binary64, then products and additions are accumulated left-to-right without
    the compensated-summation behavior some Python versions apply to sum().
    """
    total = 0.0
    for a, b in zip(values, query):
        difference = f32(a) - f32(b)
        total += difference * difference
    return math.sqrt(total)


def expected_rows(matched, limit):
    ordered = sorted((l2(row["vector"], [0.0] * len(row["vector"])),
                      row["id"]) for row in matched)
    return [row_id for _, row_id in ordered[:min(limit, len(matched))]]


def assert_exact_ann_answer(session, sql, expected_ids, label):
    exact = session.ok(sql, "exact")
    ann = session.ok(sql, "ann")
    check(exact["columns"] == ann["columns"],
          f"{label}: ANN changed projected columns")
    check(exact["rows"] == ann["rows"],
          f"{label}: exact/ANN rows differ: {exact['rows']} vs {ann['rows']}")
    check([row[0] for row in ann["rows"]] == expected_ids,
          f"{label}: returned ids differ from independent min(LIMIT,matched) "
          f"order: {ann['rows']} vs {expected_ids}")
    for row in ann["rows"]:
        check(math.isclose(row[1], 0.0, rel_tol=0.0, abs_tol=0.0),
              f"{label}: zero distance changed: {row}")
    return exact, ann


def test_unicode_eq_ne_order_missing_bucket(runner, base):
    rows = 2048
    dim = 8
    values = []
    data = []
    for row_id in range(rows):
        if row_id < 1800:
            text = "é"
        elif row_id < 2000:
            text = "e"
        else:
            text = "中"
        vector = [0.0] * dim
        data.append({"id": row_id, "text": text, "grp": row_id % 7,
                     "vector": vector})
        values.append("(%d,'%s',%d,'%s')" % (
            row_id, text, row_id % 7, vector_text(vector)))
    session = runner.session(base)
    try:
        session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(16), "
                   "grp BIGINT, v VECTOR(8));")
        for start in range(0, rows, 64):
            batch = values[start:start + 64]
            session.ok("INSERT INTO t VALUES " + ",".join(batch) + ";",
                       affected=len(batch))
        session.ok("CREATE VECTOR INDEX t_v ON t(v);")
        qtext = vector_text([0.0] * dim)
        cases = [
            ("s='é'", lambda row: row["text"] == "é", 10),
            ("s<>'é'", lambda row: row["text"] != "é", 10),
            ("s<'é'", lambda row: row["text"] < "é", 10),
            ("s>='中'", lambda row: row["text"] >= "中", 10),
            ("s='absent'", lambda row: False, 10),
            ("s='é' AND s='e'", lambda row: False, 10),
            ("s='e' AND s='é'", lambda row: False, 10),
            ("s='é' AND grp>=3", lambda row: row["text"] == "é"
             and row["grp"] >= 3, 10),
        ]
        for where, matcher, limit in cases:
            sql = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
                   f"WHERE {where} ORDER BY d LIMIT {limit};")
            matched = [row for row in data if matcher(row)]
            expected = expected_rows(matched, limit)
            assert_exact_ann_answer(session, sql, expected, where)
    finally:
        session.shutdown()


def test_duplicate_same_column_pk_range_and_limits(runner, base):
    rows = 2048
    dim = 4
    data = []
    values = []
    extremes = [
        -9223372036854775808, -9223372036854775807, -5, -1, 0, 1, 2, 3,
    ]
    for index in range(rows):
        row_id = extremes[index] if index < len(extremes) else index
        category = "a" if index < 1900 else ("b" if index < 2000 else "c")
        grp = index % 7
        # Zero distances keep the exact output PK-ordered and make every ANN
        # shortlist hit the documented cutoff tie, which must fall back to the
        # exact scan rather than reorder or truncate rows.
        vector = [0.0] * dim
        data.append({"id": row_id, "category": category, "grp": grp,
                     "vector": vector})
        values.append("(%d,'%s',%d,'%s')" % (
            row_id, category, grp, vector_text(vector)))
    session = runner.session(base)
    try:
        session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, "
                   "category VARCHAR(8), grp BIGINT, v VECTOR(4));")
        for start in range(0, rows, 64):
            batch = values[start:start + 64]
            session.ok("INSERT INTO t VALUES " + ",".join(batch) + ";",
                       affected=len(batch))
        session.ok("CREATE VECTOR INDEX t_v ON t(v);")
        # All conditions compare against the same zero query, so the exact
        # distance/PK order is derivable from the actual inserted vectors.
        qtext = vector_text([0.0] * dim)
        cases = [
            ("category='a' AND category='b'", lambda row: False, 10),
            ("category='b' AND category='a'", lambda row: False, 10),
            ("category='a' AND category='a'", lambda row: True, 1),
            ("category='a' AND category='a'", lambda row: True, 10),
            ("category='a' AND category='a'", lambda row: True, 63),
            ("category='a' AND category='a'", lambda row: True, 64),
            ("category='a' AND category='a'", lambda row: True, 65),
            ("category='a' AND category='a'", lambda row: True, 300),
            ("category='b' AND grp=3", lambda row: row["category"] == "b"
             and row["grp"] == 3, 20),
            ("grp=3 AND id>=100", lambda row: row["grp"] == 3
             and row["id"] >= 100, 10),
            ("category='absent' AND grp>=0", lambda row: False, 10),
        ]
        for where, matcher, limit in cases:
            # category='a' AND category='a' matches only category a; the
            # generic matcher is replaced for that family below.
            if "category='a' AND category='a'" in where:
                matched = [row for row in data
                           if row["category"] == "a"]
            else:
                matched = [row for row in data if matcher(row)]
            sql = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
                   f"WHERE {where} ORDER BY d LIMIT {limit};")
            if matched:
                ordered = sorted(
                    (l2(row["vector"], [0.0] * dim), row["id"])
                    for row in matched)
                expected = [row_id for _, row_id in
                            ordered[:min(limit, len(matched))]]
            else:
                expected = []
            assert_exact_ann_answer(session, sql, expected, where)
        # Signed extremes and tied distances must stay PK-ascending in the
        # small stack-heap and larger bounded-heap paths.
        for limit in (1, 10, 63, 64, 65, 300):
            sql = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
                   f"ORDER BY d LIMIT {limit};")
            all_expected = sorted((l2(row["vector"], [0.0] * dim), row["id"])
                                  for row in data)
            expected = [row_id for _, row_id in
                        all_expected[:min(limit, len(all_expected))]]
            assert_exact_ann_answer(session, sql, expected,
                                    f"tie LIMIT {limit}")
    finally:
        session.shutdown()


def test_varied_distance_limit64_replace_worst(runner, base):
    """V-shaped LIMIT64 scan exercises stack-heap replacement.

    Distances increase with the absolute distance from the middle row, so both
    the ascending and descending primary-key orders begin with a descending-
    distance leg toward the center.  Either compact encounter direction
    therefore fills the first 64 stack winners with farther rows and replaces
    the current worst as closer rows arrive.  All 64 returned keys and distances
    are checked against an independent float32-inserted, sequential-binary64
    Python truth.  LIMIT65 is checked at the same boundary.  The existing
    LIMIT64/65 tie cases remain in the duplicate-same-column test above.
    """
    rows = 2048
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
    session = runner.session(base)
    try:
        session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, v VECTOR(8));")
        for start in range(0, rows, 64):
            batch = values[start:start + 64]
            session.ok("INSERT INTO t VALUES " + ",".join(batch) + ";",
                       affected=len(batch))
        truth = [(l2_sequential(row["vector"], query), row["id"])
                 for row in data]
        check(all(truth[index][0] > truth[index + 1][0]
                  for index in range(center)),
              "varied-distance fixture does not descend toward the center "
              "from the low-key end")
        check(all(truth[index][0] < truth[index + 1][0]
                  for index in range(center, rows - 1)),
              "varied-distance fixture does not ascend away from the center "
              "toward the high-key end")
        qtext = vector_text(query)
        for limit in (64, 65):
            sql = (f"SELECT id, L2_DISTANCE(v,'{qtext}') AS d FROM t "
                   f"ORDER BY d LIMIT {limit};")
            exact = session.ok(sql, "exact")
            ann = session.ok(sql, "ann")
            check(exact["columns"] == ann["columns"],
                  f"varied-distance LIMIT {limit} changed columns")
            check(exact["rows"] == ann["rows"],
                  f"varied-distance LIMIT {limit} exact/ANN rows differ")
            expected = sorted(truth)[:limit]
            check(len(exact["rows"]) == limit,
                  f"varied-distance LIMIT {limit} returned "
                  f"{len(exact['rows'])} rows")
            for index, (expected_distance, expected_id) in enumerate(expected):
                row = exact["rows"][index]
                check(row[0] == expected_id,
                      f"varied-distance LIMIT {limit} row {index} PK "
                      f"{row[0]} != {expected_id}")
                check(row[1] == expected_distance,
                      f"varied-distance LIMIT {limit} row {index} distance "
                      f"{row[1]!r} != sequential-binary64 truth "
                      f"{expected_distance!r}")
    finally:
        session.shutdown()


TESTS = [
    test_unicode_eq_ne_order_missing_bucket,
    test_duplicate_same_column_pk_range_and_limits,
    test_varied_distance_limit64_replace_worst,
]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default="build/minivectordb")
    parser.add_argument("--work-dir", default=".validation/stage5-tests")
    parser.add_argument("--filter", default=None)
    args = parser.parse_args(argv)
    runner = Stage5Runner(args.binary, args.work_dir)
    if not runner.binary.exists():
        print(f"binary not found: {runner.binary}", file=sys.stderr)
        return 2
    selected = list(TESTS)
    if args.filter:
        selected = [test for test in selected if args.filter in test.__name__]
        if not selected:
            print(f"no tests matched {args.filter!r}", file=sys.stderr)
            return 2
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
