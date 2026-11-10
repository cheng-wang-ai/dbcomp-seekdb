#!/usr/bin/env python3
"""Targeted black-box regressions for the immutable-offset row cache.

The tests drive the normal JSONL process interface.  They do not inspect the
cache implementation and their expected values come from SQL-visible behavior,
not from a copy of the eviction algorithm.

The default suite covers cache-hit-heavy reads, update/delete/same-PK reinsert,
transaction read-your-writes, rollback/commit, SIGKILL/restart consistency and
a warm-cache WAL-cleanup poison path.  The optional slow test crosses the real
32 MiB cache bound with about 36 MB of VARCHAR payload rows to force eviction,
then verifies the disk fallback and mutation visibility.
"""

import argparse
import json
import sys

from run_tests import Runner, check


def expected_rows(*rows):
    return [list(row) for row in rows]


def test_cache_repeated_reads_and_mutations(session, runner):
    session.ok("CREATE TABLE docs (id BIGINT PRIMARY KEY, category VARCHAR(8), "
               "content VARCHAR(16), embedding VECTOR(4));")
    session.ok("INSERT INTO docs VALUES "
               "(1,'keep','a','[0,0,0,0]'),"
               "(2,'keep','b','[1,0,0,0]'),"
               "(3,'skip','c','[0,2,0,0]'),"
               "(4,'keep','d','[3,4,0,0]'),"
               "(5,'skip','e','[0,0,0,0]');", affected=5)
    plain_sql = "SELECT id, category, content FROM docs ORDER BY id;"
    plain = expected_rows(
        (1, "keep", "a"), (2, "keep", "b"), (3, "skip", "c"),
        (4, "keep", "d"), (5, "skip", "e"))
    topk_sql = ("SELECT id, L2_DISTANCE(embedding, '[0,0,0,0]') AS distance "
                "FROM docs WHERE category = 'keep' ORDER BY distance LIMIT 3;")
    topk = expected_rows((1, 0.0), (2, 1.0), (4, 5.0))
    for _ in range(24):
        session.select(plain_sql, expected_columns=["id", "category", "content"],
                       expected_rows=plain)
        session.select(topk_sql, expected_columns=["id", "distance"],
                       expected_rows=topk)
        session.select(topk_sql, mode="ann", expected_columns=["id", "distance"],
                       expected_rows=topk)
    # Updating a row must make the new immutable offset visible and must not
    # resurrect the old cached version.
    session.ok("UPDATE docs SET content = 'updated', embedding = '[0,3,0,0]' "
               "WHERE id = 4;", affected=1)
    topk = expected_rows((1, 0.0), (2, 1.0), (4, 3.0))
    for _ in range(8):
        session.select(topk_sql, expected_columns=["id", "distance"],
                       expected_rows=topk)
    # Delete removes visibility; the old cache entry must not be consulted.
    session.ok("DELETE FROM docs WHERE id = 2;", affected=1)
    topk = expected_rows((1, 0.0), (4, 3.0))
    session.select(topk_sql, expected_columns=["id", "distance"],
                   expected_rows=topk)
    # Reinsert the same PK with a new offset.  A stale old-offset cache entry
    # must never answer this read.
    session.ok("INSERT INTO docs VALUES (2,'keep','reinserted','[0,0,0,0]');",
               affected=1)
    topk = expected_rows((1, 0.0), (2, 0.0), (4, 3.0))
    session.select(topk_sql, expected_columns=["id", "distance"],
                   expected_rows=topk)
    session.select("SELECT id, content FROM docs ORDER BY id;",
                   expected_columns=["id", "content"],
                   expected_rows=expected_rows(
                       (1, "a"), (2, "reinserted"), (3, "c"),
                       (4, "updated"), (5, "e")))
    session.kill()
    session.start()
    session.select(plain_sql, expected_columns=["id", "category", "content"],
                   expected_rows=expected_rows(
                       (1, "keep", "a"), (2, "keep", "reinserted"),
                       (3, "skip", "c"), (4, "keep", "updated"),
                       (5, "skip", "e")))
    session.select(topk_sql, expected_columns=["id", "distance"],
                   expected_rows=topk)


def test_cache_transaction_visibility_and_rollback(session, runner):
    session.ok("CREATE TABLE docs (id BIGINT PRIMARY KEY, content VARCHAR(16), "
               "embedding VECTOR(3));")
    session.ok("INSERT INTO docs VALUES "
               "(1,'a','[0,0,0]'),(2,'b','[1,0,0]'),(3,'c','[2,0,0]');",
               affected=3)
    topk_sql = ("SELECT id, L2_DISTANCE(embedding, '[0,0,0]') AS distance "
                "FROM docs ORDER BY distance LIMIT 5;")
    original_topk = expected_rows((1, 0.0), (2, 1.0), (3, 2.0))
    # Warm the cache before the transaction changes any offset.
    for _ in range(12):
        session.select(topk_sql, expected_columns=["id", "distance"],
                       expected_rows=original_topk)
    session.ok("BEGIN;")
    session.ok("UPDATE docs SET content = 'tx1', embedding = '[5,0,0]' "
               "WHERE id = 1;", affected=1)
    session.ok("DELETE FROM docs WHERE id = 2;", affected=1)
    session.ok("INSERT INTO docs VALUES (4,'tx4','[0,0,0]');", affected=1)
    session.select("SELECT id, content FROM docs ORDER BY id;",
                   expected_columns=["id", "content"],
                   expected_rows=expected_rows((1, "tx1"), (3, "c"), (4, "tx4")))
    session.select(topk_sql, expected_columns=["id", "distance"],
                   expected_rows=expected_rows((4, 0.0), (3, 2.0), (1, 5.0)))
    session.ok("ROLLBACK;")
    session.select("SELECT id, content FROM docs ORDER BY id;",
                   expected_columns=["id", "content"],
                   expected_rows=expected_rows((1, "a"), (2, "b"), (3, "c")))
    for _ in range(5):
        session.select(topk_sql, expected_columns=["id", "distance"],
                       expected_rows=original_topk)
    # Commit a new set of offsets; old cached entries must be invalidated.
    session.ok("BEGIN;")
    session.ok("UPDATE docs SET content = 'committed', embedding = '[5,0,0]' "
               "WHERE id = 1;", affected=1)
    session.ok("DELETE FROM docs WHERE id = 2;", affected=1)
    session.ok("INSERT INTO docs VALUES (4,'four','[0,0,0]');", affected=1)
    session.ok("DELETE FROM docs WHERE id = 3;", affected=1)
    session.ok("INSERT INTO docs VALUES (3,'reborn','[7,0,0]');", affected=1)
    session.ok("COMMIT;")
    committed_topk = expected_rows((4, 0.0), (1, 5.0), (3, 7.0))
    committed_plain = expected_rows((1, "committed"), (3, "reborn"), (4, "four"))
    for _ in range(8):
        session.select(topk_sql, expected_columns=["id", "distance"],
                       expected_rows=committed_topk)
        session.select("SELECT id, content FROM docs ORDER BY id;",
                       expected_columns=["id", "content"],
                       expected_rows=committed_plain)
    session.kill()
    session.start()
    session.select(topk_sql, expected_columns=["id", "distance"],
                   expected_rows=committed_topk)
    session.select("SELECT id, content FROM docs ORDER BY id;",
                   expected_columns=["id", "content"],
                   expected_rows=committed_plain)


def test_cache_sigkill_committed_and_uncommitted(session, runner):
    session.ok("CREATE TABLE docs (id BIGINT PRIMARY KEY, content VARCHAR(16), "
               "embedding VECTOR(2));")
    session.ok("INSERT INTO docs VALUES (1,'a','[0,0]'),(2,'b','[1,0]');",
               affected=2)
    topk_sql = ("SELECT id, L2_DISTANCE(embedding, '[0,0]') AS distance "
                "FROM docs ORDER BY distance LIMIT 5;")
    original = expected_rows((1, 0.0), (2, 1.0))
    for _ in range(10):
        session.select(topk_sql, expected_columns=["id", "distance"],
                       expected_rows=original)
    session.ok("BEGIN;")
    session.ok("UPDATE docs SET content = 'uncommitted', embedding = '[9,0]' "
               "WHERE id = 1;", affected=1)
    session.ok("DELETE FROM docs WHERE id = 2;", affected=1)
    session.kill()
    session.start()
    session.select(topk_sql, expected_columns=["id", "distance"],
                   expected_rows=original)
    session.ok("BEGIN;")
    session.ok("UPDATE docs SET content = 'kept', embedding = '[0,5]' "
               "WHERE id = 1;", affected=1)
    session.ok("INSERT INTO docs VALUES (3,'three','[0,0]');", affected=1)
    session.ok("COMMIT;")
    session.kill()
    session.start()
    committed = expected_rows((3, 0.0), (2, 1.0), (1, 5.0))
    session.select(topk_sql, expected_columns=["id", "distance"],
                   expected_rows=committed)
    session.select("SELECT id, content FROM docs ORDER BY id;",
                   expected_columns=["id", "content"],
                   expected_rows=expected_rows((1, "kept"), (2, "b"), (3, "three")))


def test_cache_poison_after_warm(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(8));")
    session.ok("INSERT INTO t VALUES (1,'base');", affected=1)
    for _ in range(8):
        session.select("SELECT id, s FROM t ORDER BY id;",
                       expected_columns=["id", "s"],
                       expected_rows=expected_rows((1, "base")))
    base = session.data_dir.parent
    fsync_trigger = base / "fsync.trigger"
    ftruncate_trigger = base / "ftruncate.trigger"
    fsync_trigger.write_text("armed\n")
    ftruncate_trigger.write_text("armed\n")
    response = session.error("INSERT INTO t VALUES (2,'a'),(3,'b');")
    check(response["error"]["code"] == "storage_error", response)
    # After warm-cache reads, a failed WAL cleanup must still poison the
    # handle rather than serving rows and accepting more writes.
    response = session.error("SELECT id FROM t ORDER BY id;")
    check(response["error"]["code"] == "storage_error", response)
    session.kill()
    fsync_trigger.unlink(missing_ok=True)
    ftruncate_trigger.unlink(missing_ok=True)
    session.extra_env = {}
    session.start()
    rows = session.ok("SELECT id FROM t ORDER BY id;")["rows"]
    ids = [row[0] for row in rows]
    check(1 in ids, rows)
    check((2 in ids) == (3 in ids), f"partial failed transaction: {rows}")
    session.ok("INSERT INTO t VALUES (4,'after');", affected=1)
    session.select("SELECT id FROM t WHERE id = 4;",
                   expected_columns=["id"], expected_rows=expected_rows((4,)))


test_cache_poison_after_warm.fault_injection = True


def _large_payload(row_id, tag="payload"):
    marker = f"{tag}-{row_id:08d}:"
    return marker + "x" * (90000 - len(marker))


def test_cache_eviction_force_slow(session, runner):
    # About 36 MB of live VARCHAR data, deliberately above the 32 MiB cache
    # bound.  Each row is below the 1 MiB per-entry bypass bound, so scans must
    # insert and then evict entries.  A projection of id still causes read_row
    # to decode the full row, exercising the cache path.
    row_count = 400
    payloads = {}
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, payload VARCHAR(100000));")
    for start in range(1, row_count + 1, 10):
        values = []
        for row_id in range(start, min(start + 10, row_count + 1)):
            payload = _large_payload(row_id)
            payloads[row_id] = payload
            values.append(f"({row_id},'{payload}')")
        session.ok("INSERT INTO t VALUES " + ",".join(values) + ";",
                   affected=len(values))
    all_ids = expected_rows(*[(row_id,) for row_id in range(1, row_count + 1)])
    for _ in range(2):
        session.select("SELECT id FROM t ORDER BY id;",
                       expected_columns=["id"], expected_rows=all_ids)
    # The first ids were evicted by the scan; these reads exercise disk
    # fallback and must still return exact content.
    for row_id in (1, 200, 400):
        session.select("SELECT id, payload FROM t WHERE id = %d;" % row_id,
                       expected_columns=["id", "payload"],
                       expected_rows=expected_rows((row_id, payloads[row_id])))
    updated = _large_payload(1, "updated")
    payloads[1] = updated
    session.ok("UPDATE t SET payload = '%s' WHERE id = 1;" % updated,
               affected=1)
    session.select("SELECT payload FROM t WHERE id = 1;",
                   expected_columns=["payload"],
                   expected_rows=expected_rows((updated,)))
    session.ok("DELETE FROM t WHERE id = 2;", affected=1)
    payloads.pop(2)
    reinserted = _large_payload(2, "reinserted")
    payloads[2] = reinserted
    session.ok("INSERT INTO t VALUES (2,'%s');" % reinserted, affected=1)
    session.select("SELECT payload FROM t WHERE id = 2;",
                   expected_columns=["payload"],
                   expected_rows=expected_rows((reinserted,)))
    session.kill()
    session.start()
    session.select("SELECT id FROM t ORDER BY id;",
                   expected_columns=["id"], expected_rows=all_ids)
    for row_id in (1, 2, 400):
        session.select("SELECT payload FROM t WHERE id = %d;" % row_id,
                       expected_columns=["payload"],
                       expected_rows=expected_rows((payloads[row_id],)))


SLOW_TESTS = [test_cache_eviction_force_slow]
TESTS = [
    test_cache_repeated_reads_and_mutations,
    test_cache_transaction_visibility_and_rollback,
    test_cache_sigkill_committed_and_uncommitted,
    test_cache_poison_after_warm,
]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default="build/minivectordb")
    parser.add_argument("--work-dir", default=".validation/cache-tests")
    parser.add_argument("--filter", default=None)
    parser.add_argument("--include-slow", action="store_true",
                        help="include the >32 MiB forced-eviction test")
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
    if "asan" in str(runner.binary).lower():
        selected = [test for test in selected
                    if not getattr(test, "fault_injection", False)]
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
