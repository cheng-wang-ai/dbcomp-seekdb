#!/usr/bin/env python3
"""Black-box regressions for the exact distance ORDER BY LIMIT fast path.

The tests use the normal JSONL process interface only.  Expected values are
derived from the SQL-visible rows and independent distance arithmetic, not from
the database's cache/heap implementation.

The fast path applies only to exact mode, one ASC selected L2_DISTANCE output,
and LIMIT.  DESC, multi-column ordering, ann and other shapes must use the
general fallback and remain semantically identical.
"""

import argparse
import json
import math
import sys

from run_tests import Runner


def rows(*values):
    return [list(value) for value in values]


def d10():
    return math.sqrt(20.0)


def create_vector_table(session):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
               "tag VARCHAR(8), v VECTOR(3));")
    session.ok(
        "INSERT INTO t VALUES "
        "(-9223372036854775808,'keep','min','[0,0,0]'),"
        "(-5,'keep','n5','[1,0,0]'),"
        "(0,'keep','z0','[1,0,0]'),"
        "(7,'keep','seven','[-1,0,0]'),"
        "(2,'keep','two','[3,4,0]'),"
        "(9223372036854775807,'other','max','[0,0,0]');",
        affected=6)


def test_exact_topk_ties_signed_pk_multiple_distances(session, runner):
    create_vector_table(session)
    proj = ("SELECT id, category, L2_DISTANCE(v,'[0,0,0]') AS d0, "
            "L2_DISTANCE(v,'[1,0,0]') AS d1 FROM t")
    # Ties at d0=1 must use signed primary-key ascending order:
    # -5, 0, 7 (the minimum PK has distance 0).
    top4 = proj + " WHERE category='keep' ORDER BY d0 LIMIT 4;"
    expected4 = rows(
        (-9223372036854775808, "keep", 0.0, 1.0),
        (-5, "keep", 1.0, 0.0),
        (0, "keep", 1.0, 0.0),
        (7, "keep", 1.0, 2.0))
    session.select(top4, expected_columns=["id", "category", "d0", "d1"],
                   expected_rows=expected4)
    session.select(top4, mode="ann",
                   expected_columns=["id", "category", "d0", "d1"],
                   expected_rows=expected4)
    # A second distance expression as the ordering key.
    d1_top3 = proj + " WHERE category='keep' ORDER BY d1 LIMIT 3;"
    session.select(d1_top3,
                   expected_columns=["id", "category", "d0", "d1"],
                   expected_rows=rows(
                       (-5, "keep", 1.0, 0.0),
                       (0, "keep", 1.0, 0.0),
                       (-9223372036854775808, "keep", 0.0, 1.0)))
    session.select(d1_top3, mode="ann",
                   expected_columns=["id", "category", "d0", "d1"],
                   expected_rows=rows(
                       (-5, "keep", 1.0, 0.0),
                       (0, "keep", 1.0, 0.0),
                       (-9223372036854775808, "keep", 0.0, 1.0)))
    # Unfiltered TopK includes the signed maximum PK in a distance tie with the
    # signed minimum PK; smaller PK wins.
    unfiltered2 = proj + " ORDER BY d0 LIMIT 2;"
    session.select(unfiltered2,
                   expected_columns=["id", "category", "d0", "d1"],
                   expected_rows=rows(
                       (-9223372036854775808, "keep", 0.0, 1.0),
                       (9223372036854775807, "other", 0.0, 1.0)))
    # Small and large limits.
    session.select(proj + " WHERE category='keep' ORDER BY d0 LIMIT 1;",
                   expected_columns=["id", "category", "d0", "d1"],
                   expected_rows=rows((-9223372036854775808, "keep", 0.0, 1.0)))
    session.select(proj + " WHERE category='keep' ORDER BY d0 LIMIT 100;",
                   expected_columns=["id", "category", "d0", "d1"],
                   expected_rows=rows(
                       (-9223372036854775808, "keep", 0.0, 1.0),
                       (-5, "keep", 1.0, 0.0),
                       (0, "keep", 1.0, 0.0),
                       (7, "keep", 1.0, 2.0),
                       (2, "keep", 5.0, d10())))
    session.select(proj + " WHERE category='keep' ORDER BY d0 LIMIT 0;",
                   expected_columns=["id", "category", "d0", "d1"],
                   expected_rows=[])
    # General-fallback branches: DESC and multi-column ordering.
    session.select(proj + " WHERE category='keep' ORDER BY d0 DESC LIMIT 3;",
                   expected_columns=["id", "category", "d0", "d1"],
                   expected_rows=rows(
                       (2, "keep", 5.0, d10()),
                       (-5, "keep", 1.0, 0.0),
                       (0, "keep", 1.0, 0.0)))
    session.select(proj + " WHERE category='keep' "
                   "ORDER BY d0 ASC, id DESC LIMIT 3;",
                   expected_columns=["id", "category", "d0", "d1"],
                   expected_rows=rows(
                       (-9223372036854775808, "keep", 0.0, 1.0),
                       (7, "keep", 1.0, 2.0),
                       (0, "keep", 1.0, 0.0)))
    session.select(proj + " WHERE category='keep' ORDER BY d0;",
                   expected_columns=["id", "category", "d0", "d1"],
                   expected_rows=rows(
                       (-9223372036854775808, "keep", 0.0, 1.0),
                       (-5, "keep", 1.0, 0.0),
                       (0, "keep", 1.0, 0.0),
                       (7, "keep", 1.0, 2.0),
                       (2, "keep", 5.0, d10())))
    session.select("SELECT id FROM t ORDER BY id DESC LIMIT 2;",
                   expected_columns=["id"],
                   expected_rows=rows(
                       (9223372036854775807,), (7,)))
    session.select(
        "SELECT id, L2_DISTANCE(v,'[0,0,0]') AS d0, "
        "L2_DISTANCE(v,'[1,0,0]') AS d1 FROM t "
        "WHERE category='keep' ORDER BY d0 LIMIT 2;",
        expected_columns=["id", "d0", "d1"],
        expected_rows=rows(
            (-9223372036854775808, 0.0, 1.0),
            (-5, 1.0, 0.0)))
    # The explicit primary-key ASC key is redundant with the implicit PK
    # tie-break and is accepted by the fast path (selected id).
    two_key = proj + " WHERE category='keep' ORDER BY d0 ASC, id ASC LIMIT 4;"
    session.select(two_key, expected_columns=["id", "category", "d0", "d1"],
                   expected_rows=expected4)
    session.select(two_key, mode="ann",
                   expected_columns=["id", "category", "d0", "d1"],
                   expected_rows=expected4)
    # PK projected under an alias and used as the redundant second key.
    session.select(
        "SELECT id AS k, tag, category, "
        "L2_DISTANCE(v,'[0,0,0]') AS d0, L2_DISTANCE(v,'[1,0,0]') AS d1 "
        "FROM t WHERE category='keep' ORDER BY d0 ASC, k ASC LIMIT 4;",
        expected_columns=["k", "tag", "category", "d0", "d1"],
        expected_rows=rows(
            (-9223372036854775808, "min", "keep", 0.0, 1.0),
            (-5, "n5", "keep", 1.0, 0.0),
            (0, "z0", "keep", 1.0, 0.0),
            (7, "seven", "keep", 1.0, 2.0)))
    # Hidden PK as the redundant second key (id is not projected).
    session.select(
        "SELECT tag, L2_DISTANCE(v,'[0,0,0]') AS d0 FROM t "
        "WHERE category='keep' ORDER BY d0 ASC, id ASC LIMIT 4;",
        expected_columns=["tag", "d0"],
        expected_rows=rows(("min", 0.0), ("n5", 1.0),
                           ("z0", 1.0), ("seven", 1.0)))
    # An unrelated secondary key is not the redundant PK key and uses the
    # general fallback.
    session.select(
        "SELECT id, category, L2_DISTANCE(v,'[0,0,0]') AS d0 FROM t "
        "ORDER BY d0 ASC, category ASC LIMIT 3;",
        expected_columns=["id", "category", "d0"],
        expected_rows=rows(
            (-9223372036854775808, "keep", 0.0),
            (9223372036854775807, "other", 0.0),
            (-5, "keep", 1.0)))
    # A projected vector and distance are copied only for rows entering the
    # fast-path result.
    session.select(
        "SELECT id, v, L2_DISTANCE(v,'[0,0,0]') AS d0 FROM t "
        "WHERE category='keep' ORDER BY d0 LIMIT 2;",
        expected_columns=["id", "v", "d0"],
        expected_rows=rows(
            (-9223372036854775808, [0.0, 0.0, 0.0], 0.0),
            (-5, [1.0, 0.0, 0.0], 1.0)))
    session.select("SELECT id, v FROM t WHERE category='keep' "
                   "ORDER BY id ASC LIMIT 2;",
                   expected_columns=["id", "v"],
                   expected_rows=rows(
                       (-9223372036854775808, [0.0, 0.0, 0.0]),
                       (-5, [1.0, 0.0, 0.0])))


def top_sql():
    return ("SELECT id, L2_DISTANCE(v,'[0,0,0]') AS d0, "
            "L2_DISTANCE(v,'[1,0,0]') AS d1 "
            "FROM t WHERE category='keep' ORDER BY d0 LIMIT 4;")


def test_exact_topk_overlay_rollback_recovery(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
               "v VECTOR(3));")
    session.ok("INSERT INTO t VALUES "
               "(1,'keep','[0,0,0]'),(2,'keep','[1,0,0]'),"
               "(3,'keep','[1,0,0]'),(4,'other','[2,0,0]');", affected=4)
    original = rows(
        (1, 0.0, 1.0), (2, 1.0, 0.0), (3, 1.0, 0.0))
    for _ in range(8):
        session.select(top_sql(), expected_columns=["id", "d0", "d1"],
                       expected_rows=original)
        session.select(top_sql(), mode="ann",
                       expected_columns=["id", "d0", "d1"],
                       expected_rows=original)
    session.ok("BEGIN;")
    session.ok("UPDATE t SET v='[0,0,0]' WHERE id=2;", affected=1)
    session.ok("DELETE FROM t WHERE id=3;", affected=1)
    session.ok("INSERT INTO t VALUES (5,'keep','[1,0,0]');", affected=1)
    session.ok("DELETE FROM t WHERE id=4;", affected=1)
    session.ok("INSERT INTO t VALUES (4,'other','[2,0,0]');", affected=1)
    session.ok("DELETE FROM t WHERE id=3;", affected=0)
    overlay = rows((1, 0.0, 1.0), (2, 0.0, 1.0), (5, 1.0, 0.0))
    session.select(top_sql(), expected_columns=["id", "d0", "d1"],
                   expected_rows=overlay)
    session.select(top_sql(), mode="ann", expected_columns=["id", "d0", "d1"],
                   expected_rows=overlay)
    session.ok("ROLLBACK;")
    for _ in range(4):
        session.select(top_sql(), expected_columns=["id", "d0", "d1"],
                       expected_rows=original)
    session.ok("BEGIN;")
    session.ok("UPDATE t SET v='[0,0,0]' WHERE id=2;", affected=1)
    session.ok("DELETE FROM t WHERE id=3;", affected=1)
    session.ok("INSERT INTO t VALUES (5,'keep','[1,0,0]');", affected=1)
    session.ok("DELETE FROM t WHERE id=3;", affected=0)
    session.ok("INSERT INTO t VALUES (3,'keep','[2,0,0]');", affected=1)
    session.ok("DELETE FROM t WHERE id=4;", affected=1)
    session.ok("INSERT INTO t VALUES (4,'other','[2,0,0]');", affected=1)
    session.ok("COMMIT;")
    committed = rows((1, 0.0, 1.0), (2, 0.0, 1.0),
                     (5, 1.0, 0.0), (3, 2.0, 1.0))
    session.select(top_sql(), expected_columns=["id", "d0", "d1"],
                   expected_rows=committed)
    session.select(top_sql(), mode="ann", expected_columns=["id", "d0", "d1"],
                   expected_rows=committed)
    session.kill()
    session.start()
    session.select(top_sql(), expected_columns=["id", "d0", "d1"],
                   expected_rows=committed)
    session.select(top_sql(), mode="ann", expected_columns=["id", "d0", "d1"],
                   expected_rows=committed)


def _payload(row_id, tag="payload"):
    marker = f"{tag}-{row_id:08d}:"
    return marker + "x" * (90000 - len(marker))


def test_exact_topk_eviction_slow(session, runner):
    create_vector_table(session)
    proj = ("SELECT id, L2_DISTANCE(v,'[0,0,0]') AS d0, "
            "L2_DISTANCE(v,'[1,0,0]') AS d1 FROM t "
            "WHERE category='keep' ORDER BY d0 LIMIT 4;")
    expected = rows(
        (-9223372036854775808, 0.0, 1.0),
        (-5, 1.0, 0.0),
        (0, 1.0, 0.0),
        (7, 1.0, 2.0))
    session.select(proj, expected_columns=["id", "d0", "d1"],
                   expected_rows=expected)
    # Fill the 32 MiB cache with ~36 MB of unrelated live rows, evicting the
    # vector table entries before another exact TopK scan.
    session.ok("CREATE TABLE payloads (id BIGINT PRIMARY KEY, "
               "payload VARCHAR(100000));")
    for start in range(1, 401, 10):
        values = []
        for row_id in range(start, min(start + 10, 401)):
            values.append(f"({row_id},'{_payload(row_id)}')")
        session.ok("INSERT INTO payloads VALUES " + ",".join(values) + ";",
                   affected=len(values))
    ids = rows(*[(row_id,) for row_id in range(1, 401)])
    session.select("SELECT id FROM payloads ORDER BY id;",
                   expected_columns=["id"], expected_rows=ids)
    # The cache's 32 MiB bound cannot hold all 36 MB of payloads plus the
    # vector rows; this exercises miss/decode fallback in the borrowed scan.
    session.select(proj, expected_columns=["id", "d0", "d1"],
                   expected_rows=expected)
    session.ok("UPDATE t SET v='[0,0,0]' WHERE id=0;", affected=1)
    session.ok("DELETE FROM t WHERE id=-5;", affected=1)
    session.ok("INSERT INTO t VALUES (-5,'keep','n5b','[3,0,0]');", affected=1)
    # d0 order: min 0, id0 0, id7 1, id-5 3.
    changed = rows(
        (-9223372036854775808, 0.0, 1.0),
        (0, 0.0, 1.0),
        (7, 1.0, 2.0),
        (-5, 3.0, 2.0))
    session.select(proj, expected_columns=["id", "d0", "d1"],
                   expected_rows=changed)
    session.kill()
    session.start()
    session.select(proj, expected_columns=["id", "d0", "d1"],
                   expected_rows=changed)


SLOW_TESTS = [test_exact_topk_eviction_slow]
TESTS = [
    test_exact_topk_ties_signed_pk_multiple_distances,
    test_exact_topk_overlay_rollback_recovery,
]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default="build/minivectordb")
    parser.add_argument("--work-dir", default=".validation/topk-v3-tests")
    parser.add_argument("--filter", default=None)
    parser.add_argument("--include-slow", action="store_true",
                        help="include the >32 MiB cache-eviction TopK test")
    args = parser.parse_args(argv)
    runner = Runner(args.binary, args.work_dir)
    if not runner.binary.exists():
        print(f"binary not found: {runner.binary}", file=sys.stderr)
        return 2
    selected = list(TESTS)
    if args.include_slow:
        selected += SLOW_TESTS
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
        "slow_included": args.include_slow,
    }
    (runner.work_root / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    print(f"summary: {runner.work_root / 'summary.json'}", flush=True)
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
