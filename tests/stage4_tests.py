#!/usr/bin/env python3
"""Focused Stage4 source regressions for ORDER aliases and FlatOnly fallback.

These checks use the public JSONL process interface only.  Expected distances
and tie order are derived independently from the inserted vectors and integer
primary keys; no counter helper is required.  They are functional checks, not
benchmark, sanitizer, Docker or independent-oracle evidence.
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


class Stage4Runner:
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

    def session(self, base, name="db", log_name=None):
        data_dir = base / name
        data_dir.mkdir(parents=True, exist_ok=True)
        log_path = base / (log_name or f"{name}.log")
        session = CleanSession(self.binary, data_dir, log_path)
        session.start()
        return session


def vector_text(values):
    return "[" + ",".join(repr(float(value)) for value in values) + "]"


def f32(value):
    return struct.unpack("<f", struct.pack("<f", float(value)))[0]


def l2(values, query):
    return math.sqrt(sum((f32(a) - f32(b)) ** 2
                         for a, b in zip(values, query)))


def assert_close_rows(actual, expected, label):
    check(len(actual) == len(expected),
          f"{label}: row count differs: {len(actual)} vs {len(expected)}")
    for index, (row, (expected_id, expected_distance)) in enumerate(
            zip(actual, expected)):
        check(row[0] == expected_id,
              f"{label}: id differs at row {index}: {row} vs {expected}")
        check(math.isclose(row[1], expected_distance, rel_tol=1e-12,
                           abs_tol=1e-12),
              f"{label}: distance differs at row {index}: {row} vs "
              f"{expected}")


def test_order_alias_casefold_and_duplicate_precedence(runner, base):
    ids = [
        -9223372036854775808, -9223372036854775807, -5, -1, 0, 1, 2, 3, 4,
        5, 6, 7,
    ]
    vectors = [
        [1.0, 1.0, 1.0, 1.0],
        [1.0, 1.0, 1.0, 1.0],
        [1.0, 1.0, 1.0, 1.0],
        [0.0, 0.0, 0.0, 0.0],
        [0.0, 0.0, 0.0, 0.0],
        [2.0, 0.0, 0.0, 0.0],
        [0.0, 3.0, 0.0, 0.0],
        [0.0, 0.0, 4.0, 0.0],
        [0.0, 0.0, 0.0, 5.0],
        [-2.0, -3.0, -4.0, -5.0],
        [1.5, -1.5, 2.5, -2.5],
        [-0.5, 0.5, -0.5, 0.5],
    ]
    rows = list(zip(ids, vectors))
    session = runner.session(base)
    try:
        session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(8), "
                   "v VECTOR(4));")
        values = ["(%d,'x','%s')" % (row_id, vector_text(vector))
                  for row_id, vector in rows]
        session.ok("INSERT INTO t VALUES " + ",".join(values) + ";",
                   affected=len(values))

        q1 = [0.25, 0.5, -0.75, 1.0]
        q2 = [100.0, 0.0, 0.0, 0.0]
        qtext1 = vector_text(q1)
        qtext2 = vector_text(q2)
        expected_q1 = sorted(
            ((l2(vector, q1), row_id) for row_id, vector in rows),
            key=lambda item: (item[0], item[1]))
        expected_q2 = sorted(
            ((l2(vector, q2), row_id) for row_id, vector in rows),
            key=lambda item: (item[0], item[1]))

        alias = ("MixedCase_Long_Distance_Alias_0123456789_"
                 "ABCDEFGHIJKLMNOPQRSTUVWXYZ")
        sql = (f"SELECT id, L2_DISTANCE(v,'{qtext1}') AS {alias} "
               f"FROM t ORDER BY {alias.swapcase()} LIMIT 7;")
        response = session.ok(sql, "exact")
        check(response["columns"] == ["id", alias],
              f"mixed-case/long alias changed output names: "
              f"{response['columns']}")
        assert_close_rows(response["rows"],
                          [(row_id, distance)
                           for distance, row_id in expected_q1[:7]],
                          "mixed-case/long alias")

        duplicate = "DupOrderAlias"
        duplicate_sql = (
            f"SELECT id, L2_DISTANCE(v,'{qtext1}') AS {duplicate}, "
            f"L2_DISTANCE(v,'{qtext2}') AS {duplicate} FROM t "
            f"ORDER BY {duplicate.swapcase()} LIMIT 5;")
        duplicate_response = session.ok(duplicate_sql, "exact")
        check(duplicate_response["columns"] == ["id", duplicate, duplicate],
              f"duplicate alias columns changed: "
              f"{duplicate_response['columns']}")
        expected_ids = [row_id for _, row_id in expected_q1[:5]]
        q2_ids = [row_id for _, row_id in expected_q2[:5]]
        check([row[0] for row in duplicate_response["rows"]] == expected_ids,
              f"duplicate alias did not use first-output precedence: "
              f"{duplicate_response['rows']} vs {expected_ids}")
        check(expected_ids != q2_ids,
              "duplicate-alias fixture does not distinguish the two queries")
        truth = {row_id: (l2(vector, q1), l2(vector, q2))
                 for row_id, vector in rows}
        for row in duplicate_response["rows"]:
            expected = truth[row[0]]
            check(math.isclose(row[1], expected[0], rel_tol=1e-12,
                               abs_tol=1e-12),
                  f"duplicate alias first output distance changed: {row}")
            check(math.isclose(row[2], expected[1], rel_tol=1e-12,
                               abs_tol=1e-12),
                  f"duplicate alias second output distance changed: {row}")

        schema_sql = (f"SELECT id AS key, L2_DISTANCE(v,'{qtext1}') AS d "
                      f"FROM t ORDER BY id LIMIT 5;")
        schema_response = session.ok(schema_sql, "exact")
        check(schema_response["columns"] == ["key", "d"],
              f"schema fallback changed output names: "
              f"{schema_response['columns']}")
        check([row[0] for row in schema_response["rows"]] == sorted(ids)[:5],
              f"schema ORDER BY fallback changed signed-PK order: "
              f"{schema_response['rows']}")
    finally:
        session.shutdown()


def test_flatonly_signed_pk_fallback_mutation_reopen(runner, base):
    row_count = 1600
    dimension = 4
    extreme_ids = [
        -9223372036854775808, -9223372036854775807, -5, -1, 0, 1, 2, 3,
        4, 5, 6, 7,
    ]
    all_ids = extreme_ids + list(
        range(100, 100 + row_count - len(extreme_ids)))
    zero = vector_text([0.0] * dimension)
    values = ["(%d,'keep',%d,'%s')" % (row_id, row_id % 7, zero)
              for row_id in all_ids]
    sql = (f"SELECT id, L2_DISTANCE(v,'{zero}') AS d FROM t "
           f"ORDER BY d LIMIT 10;")
    filtered_sql = (f"SELECT id, L2_DISTANCE(v,'{zero}') AS d FROM t "
                    f"WHERE category='keep' ORDER BY d LIMIT 10;")
    new_id = extreme_ids[0] + 2

    session = runner.session(base)
    try:
        session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, "
                   "category VARCHAR(8), grp BIGINT, v VECTOR(4));")
        for start in range(0, len(values), 64):
            batch = values[start:start + 64]
            session.ok("INSERT INTO t VALUES " + ",".join(batch) + ";",
                       affected=len(batch))
        session.ok("CREATE VECTOR INDEX t_v ON t(v);")

        exact = session.ok(sql, "exact")
        ann = session.ok(sql, "ann")
        check(exact["rows"] == ann["rows"],
              "FlatOnly direct fallback differs from exact")
        check([row[0] for row in ann["rows"]] == sorted(all_ids)[:10],
              f"FlatOnly direct fallback changed signed-PK ties: {ann['rows']}")

        exact_filtered = session.ok(filtered_sql, "exact")
        ann_filtered = session.ok(filtered_sql, "ann")
        check(exact_filtered["rows"] == ann_filtered["rows"],
              "FlatOnly equality cutoff-tie fallback differs from exact")
        check([row[0] for row in ann_filtered["rows"]] ==
              sorted(all_ids)[:10],
              f"FlatOnly equality tie order changed: {ann_filtered['rows']}")

        session.ok(f"INSERT INTO t VALUES ({new_id},'keep',0,'{zero}');",
                   affected=1)
        after_insert = session.ok(sql, "ann")
        check([row[0] for row in after_insert["rows"]] ==
              sorted(all_ids + [new_id])[:10],
              f"post-insert FlatOnly output missed the new signed PK: "
              f"{after_insert['rows']}")
    finally:
        session.shutdown()

    reopened = runner.session(base, log_name="db-reopen.log")
    try:
        exact = reopened.ok(sql, "exact")
        ann = reopened.ok(sql, "ann")
        check(exact["rows"] == ann["rows"],
              "reopened FlatOnly direct fallback differs from exact")
        check([row[0] for row in ann["rows"]] ==
              sorted(all_ids + [new_id])[:10],
              f"reopened FlatOnly output lost committed ties: {ann['rows']}")
        check(reopened.ok(f"SELECT id FROM t WHERE id={new_id};",
                          "exact")["rows"] == [[new_id]],
              "committed row missing after FlatOnly reopen")
    finally:
        reopened.shutdown()


TESTS = [
    test_order_alias_casefold_and_duplicate_precedence,
    test_flatonly_signed_pk_fallback_mutation_reopen,
]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default="build/minivectordb")
    parser.add_argument("--work-dir", default=".validation/stage4-tests")
    parser.add_argument("--filter", default=None)
    args = parser.parse_args(argv)
    runner = Stage4Runner(args.binary, args.work_dir)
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
