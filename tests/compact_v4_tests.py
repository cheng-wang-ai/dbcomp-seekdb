#!/usr/bin/env python3
"""Black-box regressions for the compact exact TopK scan cache.

Expected values are computed from independently generated float32 rows and
SQL-visible mutations.  The tests do not inspect cache internals.
"""

import argparse
import json
import math
import random
import struct
import sys

from run_tests import Runner, check

INT64_MIN = -(2 ** 63)
INT64_MAX = 2 ** 63 - 1


def f32(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def vec_text(vector):
    return "[" + ",".join(format(value, ".9g") for value in vector) + "]"


def dist(a, b):
    total = 0.0
    for left, right in zip(a, b):
        difference = float(left) - float(right)
        total += difference * difference
    return math.sqrt(total)


def rows(*values):
    return [list(value) for value in values]


def sorted_rows(model, query, limit=10, where=None):
    values = []
    for row_id, row in model.items():
        if where is not None and not where(row_id, row):
            continue
        values.append((dist(row["v"], query), row_id))
    values.sort(key=lambda item: (item[0], item[1]))
    return [[row_id, distance] for distance, row_id in values[:limit]]


def create_tiny_table(session):
    ids = [INT64_MIN, INT64_MAX, -2, 0, 2, 4, 7]
    rng = random.Random(424242)
    # Exact binary fractions keep the expected JSON vector projection equal to
    # the database's shortest float32 serialization.
    vectors = {row_id: [f32(rng.randint(-16, 16) / 8.0) for _ in range(3)]
               for row_id in ids}
    tie = list(vectors[-2])
    for row_id in (-2, 0, 2, 4):
        vectors[row_id] = list(tie)
    query = list(tie)
    model = {}
    values = []
    for index, row_id in enumerate(ids):
        category = "keep" if row_id % 2 == 0 else "other"
        tag = "g%d" % index
        n = {INT64_MIN: -5, INT64_MAX: 5, -2: -2, 0: 0,
             2: 2, 4: 4, 7: 7}[row_id]
        model[row_id] = {"category": category, "tag": tag,
                         "n": n, "v": vectors[row_id]}
        values.append("(%d,'%s','%s',%d,'%s')" % (
            row_id, category, tag, n, vec_text(vectors[row_id])))
    session.ok("CREATE TABLE docs (id BIGINT PRIMARY KEY, category VARCHAR(8), "
               "tag VARCHAR(8), n BIGINT, v VECTOR(3));")
    session.ok("INSERT INTO docs VALUES " + ",".join(values) + ";",
               affected=len(ids))
    return model, query


def test_compact_exact_ann_outputs_filters(session, runner):
    model, query = create_tiny_table(session)
    qtext = vec_text(query)
    projection = ("SELECT id AS k, category, tag, n, "
                  "L2_DISTANCE(v,'%s') AS d0, "
                  "L2_DISTANCE(v,'[1,0,0]') AS d1, v FROM docs" % qtext)
    keep = sorted_rows(model, query, 10,
                       lambda _i, row: row["category"] == "keep")
    keep_rows = []
    for row_id, d0 in keep:
        row = model[row_id]
        keep_rows.append((row_id, row["category"], row["tag"], row["n"],
                          d0, dist(row["v"], [1.0, 0.0, 0.0]),
                          list(row["v"])))
    main = projection + " WHERE category='keep' ORDER BY d0, k LIMIT 10;"
    for _ in range(3):
        session.select(main, expected_columns=["k", "category", "tag", "n",
                                               "d0", "d1", "v"],
                       expected_rows=rows(*keep_rows))
        session.select(main, mode="ann",
                       expected_columns=["k", "category", "tag", "n",
                                         "d0", "d1", "v"],
                       expected_rows=rows(*keep_rows))
    # Filter literals change without rebuilding the compact data.
    other = sorted_rows(model, query, 10,
                        lambda _i, row: row["category"] == "other")
    other_rows = []
    for row_id, d0 in other:
        row = model[row_id]
        other_rows.append((row_id, row["category"], row["tag"], row["n"],
                           d0, dist(row["v"], [1.0, 0.0, 0.0]),
                           list(row["v"])))
    session.select(projection + " WHERE category='other' "
                   "ORDER BY d0, k LIMIT 10;",
                   expected_columns=["k", "category", "tag", "n",
                                     "d0", "d1", "v"],
                   expected_rows=rows(*other_rows))
    # Add a predicate column and then reuse the same compact data unfiltered.
    nonneg = sorted_rows(model, query, 10,
                          lambda _i, row: row["category"] == "keep" and
                          row["n"] >= 0)
    session.select("SELECT id, L2_DISTANCE(v,'%s') AS d FROM docs "
                   "WHERE category='keep' AND n >= 0 "
                   "ORDER BY d, id LIMIT 10;" % qtext,
                   expected_columns=["id", "d"],
                   expected_rows=[[row_id, d] for row_id, d in nonneg])
    all_rows = sorted_rows(model, query, 10)
    session.select("SELECT id, L2_DISTANCE(v,'%s') AS d FROM docs "
                   "ORDER BY d, id LIMIT 10;" % qtext,
                   expected_columns=["id", "d"],
                   expected_rows=[[row_id, d] for row_id, d in all_rows])
    # Hidden PK and alias/hidden-PK tie order.
    hidden = []
    for row_id, d0 in keep:
        hidden.append((model[row_id]["tag"], d0))
    session.select("SELECT tag, L2_DISTANCE(v,'%s') AS d0 FROM docs "
                   "WHERE category='keep' ORDER BY d0, id LIMIT 10;" % qtext,
                   expected_columns=["tag", "d0"], expected_rows=rows(*hidden))
    # Small/zero limits and general fallback ordering.
    session.select(projection + " WHERE category='keep' "
                   "ORDER BY d0, k LIMIT 0;",
                   expected_columns=["k", "category", "tag", "n",
                                     "d0", "d1", "v"], expected_rows=[])
    if keep:
        first = keep[0]
        row = model[first[0]]
        session.select(projection + " WHERE category='keep' "
                       "ORDER BY d0, k LIMIT 1;",
                       expected_columns=["k", "category", "tag", "n",
                                         "d0", "d1", "v"],
                       expected_rows=rows((first[0], row["category"],
                                           row["tag"], row["n"], first[1],
                                           dist(row["v"], [1.0, 0.0, 0.0]),
                                           list(row["v"]))))
    # DESC and multi-column ordering use the V3 general fallback.
    distinct = sorted(((dist(model[i]["v"], query), i)
                       for i in model if model[i]["category"] == "keep"),
                      key=lambda item: (-item[0], item[1]))
    desc_expected = []
    for value, row_id in distinct[:3]:
        row = model[row_id]
        desc_expected.append((row_id, row["category"], row["tag"], row["n"],
                              value, dist(row["v"], [1.0, 0.0, 0.0]),
                              list(row["v"])))
    session.select(projection + " WHERE category='keep' "
                   "ORDER BY d0 DESC LIMIT 3;",
                   expected_columns=["k", "category", "tag", "n",
                                     "d0", "d1", "v"],
                   expected_rows=rows(*desc_expected))
    multi = sorted(((dist(model[i]["v"], query), i, model[i]["category"],
                     model[i]["tag"], model[i]["n"], list(model[i]["v"]))
                    for i in model if model[i]["category"] == "keep"),
                   key=lambda item: (item[0], -item[1]))
    multi_rows = []
    for value, row_id, category, tag, n, vector in multi[:3]:
        multi_rows.append((row_id, category, tag, n, value,
                           dist(vector, [1.0, 0.0, 0.0]), vector))
    session.select(projection + " WHERE category='keep' "
                   "ORDER BY d0 ASC, k DESC LIMIT 3;",
                   expected_columns=["k", "category", "tag", "n",
                                     "d0", "d1", "v"],
                   expected_rows=rows(*multi_rows))


def ordered_query(table, query):
    return ("SELECT id, L2_DISTANCE(v,'%s') AS d FROM %s "
            "WHERE category='keep' ORDER BY d, id LIMIT 10;" %
            (vec_text(query), table))


def keep_sorted(model, query):
    return sorted_rows(model, query, 10,
                       lambda _i, row: row["category"] == "keep")


def test_compact_writes_and_sigkill(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
               "v VECTOR(3));")
    session.ok("INSERT INTO t VALUES "
               "(1,'keep','[0,0,0]'),(2,'keep','[1,0,0]'),"
               "(3,'keep','[1,0,0]'),(4,'other','[2,0,0]');", affected=4)
    model = {1: {"category": "keep", "v": [0.0, 0.0, 0.0]},
             2: {"category": "keep", "v": [1.0, 0.0, 0.0]},
             3: {"category": "keep", "v": [1.0, 0.0, 0.0]},
             4: {"category": "other", "v": [2.0, 0.0, 0.0]}}
    query = [0.0, 0.0, 0.0]
    for _ in range(3):
        session.select(ordered_query("t", query),
                       expected_columns=["id", "d"],
                       expected_rows=keep_sorted(model, query))
    session.ok("INSERT INTO t VALUES (5,'keep','[0,0,0]');", affected=1)
    model[5] = {"category": "keep", "v": [0.0, 0.0, 0.0]}
    session.select(ordered_query("t", query), expected_columns=["id", "d"],
                   expected_rows=keep_sorted(model, query))
    session.ok("UPDATE t SET v='[3,4,0]' WHERE id=1;", affected=1)
    model[1]["v"] = [3.0, 4.0, 0.0]
    session.select(ordered_query("t", query), mode="ann",
                   expected_columns=["id", "d"],
                   expected_rows=keep_sorted(model, query))
    session.ok("DELETE FROM t WHERE id=2;", affected=1)
    del model[2]
    session.select(ordered_query("t", query), expected_columns=["id", "d"],
                   expected_rows=keep_sorted(model, query))
    session.ok("INSERT INTO t VALUES (2,'keep','[1,1,0]');", affected=1)
    model[2] = {"category": "keep", "v": [1.0, 1.0, 0.0]}
    session.select(ordered_query("t", query), expected_columns=["id", "d"],
                   expected_rows=keep_sorted(model, query))
    session.kill()
    session.start()
    session.select(ordered_query("t", query), expected_columns=["id", "d"],
                   expected_rows=keep_sorted(model, query))
    session.kill()
    session.start()
    session.select(ordered_query("t", query), mode="ann",
                   expected_columns=["id", "d"],
                   expected_rows=keep_sorted(model, query))


def test_compact_transaction_bypass_and_failure(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
               "v VECTOR(3));")
    session.ok("INSERT INTO t VALUES "
               "(1,'keep','[0,0,0]'),(2,'keep','[1,0,0]'),"
               "(3,'keep','[2,0,0]');", affected=3)
    model = {1: {"category": "keep", "v": [0.0, 0.0, 0.0]},
             2: {"category": "keep", "v": [1.0, 0.0, 0.0]},
             3: {"category": "keep", "v": [2.0, 0.0, 0.0]}}
    query = [0.0, 0.0, 0.0]
    for _ in range(3):
        session.select(ordered_query("t", query), expected_columns=["id", "d"],
                       expected_rows=sorted_rows(model, query))
    session.ok("BEGIN;")
    session.ok("UPDATE t SET v='[5,0,0]' WHERE id=1;", affected=1)
    session.ok("DELETE FROM t WHERE id=2;", affected=1)
    session.ok("INSERT INTO t VALUES (5,'keep','[0,0,0]');", affected=1)
    overlay = {1: {"category": "keep", "v": [5.0, 0.0, 0.0]},
               3: {"category": "keep", "v": [2.0, 0.0, 0.0]},
               5: {"category": "keep", "v": [0.0, 0.0, 0.0]}}
    session.select(ordered_query("t", query), expected_columns=["id", "d"],
                   expected_rows=sorted_rows(overlay, query))
    session.ok("ROLLBACK;")
    session.select(ordered_query("t", query), expected_columns=["id", "d"],
                   expected_rows=sorted_rows(model, query))
    # Failed statement leaves the prior transaction update intact.
    session.ok("BEGIN;")
    session.ok("UPDATE t SET v='[7,0,0]' WHERE id=1;", affected=1)
    session.error("INSERT INTO t VALUES (4,'keep','[0,0,0]'),"
                  "(1,'dup','[0,0,0]');")
    kept = {1: {"category": "keep", "v": [7.0, 0.0, 0.0]},
            2: {"category": "keep", "v": [1.0, 0.0, 0.0]},
            3: {"category": "keep", "v": [2.0, 0.0, 0.0]}}
    session.select(ordered_query("t", query), expected_columns=["id", "d"],
                   expected_rows=sorted_rows(kept, query))
    session.ok("COMMIT;")
    model = kept
    session.select(ordered_query("t", query), expected_columns=["id", "d"],
                   expected_rows=sorted_rows(model, query))
    session.ok("BEGIN;")
    session.ok("DELETE FROM t WHERE id=1;", affected=1)
    session.ok("COMMIT;")
    del model[1]
    session.kill()
    session.start()
    session.select(ordered_query("t", query), expected_columns=["id", "d"],
                   expected_rows=sorted_rows(model, query))


def test_compact_multiple_tables(session, runner):
    for table in ("a", "b", "c"):
        session.ok("CREATE TABLE %s (id BIGINT PRIMARY KEY, "
                   "category VARCHAR(8), v VECTOR(3));" % table)
    session.ok("INSERT INTO a VALUES (1,'keep','[0,0,0]'),"
               "(2,'keep','[1,0,0]');", affected=2)
    session.ok("INSERT INTO b VALUES (1,'keep','[2,0,0]'),"
               "(2,'keep','[0,0,0]');", affected=2)
    session.ok("INSERT INTO c VALUES (1,'keep','[3,0,0]');", affected=1)
    query = [0.0, 0.0, 0.0]
    expected = {
        "a": [[1, 0.0], [2, 1.0]],
        "b": [[2, 0.0], [1, 2.0]],
        "c": [[1, 3.0]],
    }
    for _ in range(2):
        for table in ("a", "b", "c"):
            session.select(ordered_query(table, query),
                           expected_columns=["id", "d"],
                           expected_rows=expected[table])
    session.ok("CREATE TABLE d (id BIGINT PRIMARY KEY, category VARCHAR(8), "
               "v VECTOR(3));")
    session.ok("INSERT INTO d VALUES (1,'keep','[0,0,0]');", affected=1)
    expected["d"] = [[1, 0.0]]
    for table in ("a", "b", "c", "d"):
        session.select(ordered_query(table, query),
                       expected_columns=["id", "d"],
                       expected_rows=expected[table])


def test_compact_wide_payload_winner(session, runner):
    count = 300
    payload_bytes = 65536
    rng = random.Random(515151)
    query = [f32(rng.uniform(-1.0, 1.0)) for _ in range(3)]
    vectors = {1: list(query)}
    for row_id in range(2, count + 1):
        vectors[row_id] = [f32(rng.uniform(-1.0, 1.0)) for _ in range(3)]
    payloads = {row_id: (("row%08d:" % row_id) +
                         "x" * (payload_bytes - 12))
                for row_id in range(1, count + 1)}
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
               "payload VARCHAR(70000), v VECTOR(3));")
    ids = list(range(1, count + 1))
    for start in range(0, count, 10):
        values = []
        for row_id in ids[start:start + 10]:
            values.append("(%d,'keep','%s','%s')" %
                          (row_id, payloads[row_id], vec_text(vectors[row_id])))
        session.ok("INSERT INTO t VALUES " + ",".join(values) + ";",
                   affected=len(values))
    direct = ("SELECT id, L2_DISTANCE(v,'%s') AS d FROM t "
              "ORDER BY d, id LIMIT 1;" % vec_text(query))
    session.select(direct, expected_columns=["id", "d"],
                   expected_rows=[[1, 0.0]])
    # A predicate on the unused 64 KiB VARCHAR cannot fit the compact scalar
    # budget. It must fall back to V3, while the previous compact view remains
    # reusable for the subsequent unfiltered query.
    session.select("SELECT id, L2_DISTANCE(v,'%s') AS d FROM t "
                   "WHERE payload='%s' ORDER BY d, id LIMIT 1;" %
                   (vec_text(query), payloads[1]),
                   expected_columns=["id", "d"], expected_rows=[[1, 0.0]])
    session.select(direct, expected_columns=["id", "d"],
                   expected_rows=[[1, 0.0]])
    wide = ("SELECT id, L2_DISTANCE(v,'%s') AS d, payload FROM t "
            "ORDER BY d, id LIMIT 1;" % vec_text(query))
    session.select(wide, expected_columns=["id", "d", "payload"],
                   expected_rows=[[1, 0.0, payloads[1]]])
    updated = "updated-" + "y" * (payload_bytes - 8)
    session.ok("UPDATE t SET payload='%s' WHERE id=1;" % updated, affected=1)
    payloads[1] = updated
    session.select(wide, expected_columns=["id", "d", "payload"],
                   expected_rows=[[1, 0.0, payloads[1]]])
    session.kill()
    session.start()
    session.select(wide, expected_columns=["id", "d", "payload"],
                   expected_rows=[[1, 0.0, payloads[1]]])


def _large_vector(seed, row_id, dim):
    rng = random.Random(seed + row_id * 7919)
    return [f32(rng.uniform(-1.0, 1.0)) for _ in range(dim)]


def test_compact_oversized_vector_fallback(session, runner):
    count = 1100
    dim = 4096
    rng = random.Random(919191)
    query = [f32(rng.uniform(-1.0, 1.0)) for _ in range(dim)]
    candidates = []
    expected_vectors = {}
    for row_id in range(1, count + 1):
        vector = _large_vector(717171, row_id, dim)
        expected_vectors[row_id] = vector
        candidates.append((dist(vector, query), row_id))
    candidates.sort(key=lambda item: (item[0], item[1]))
    expected = [[row_id, value] for value, row_id in candidates[:10]]
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
               "v VECTOR(%d));" % dim)
    ids = list(range(1, count + 1))
    for start in range(0, count, 10):
        values = []
        for row_id in ids[start:start + 10]:
            values.append("(%d,'keep','%s')" %
                          (row_id, vec_text(expected_vectors[row_id])))
        session.ok("INSERT INTO t VALUES " + ",".join(values) + ";",
                   affected=len(values))
    sql = ("SELECT id, L2_DISTANCE(v,'%s') AS d FROM t "
           "WHERE category='keep' ORDER BY d, id LIMIT 10;" % vec_text(query))
    for _ in range(2):
        session.select(sql, expected_columns=["id", "d"],
                       expected_rows=expected)


def test_compact_large_declared_short_filter(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, "
               "filter_v VARCHAR(4096), unused_a VARCHAR(64), "
               "unused_b VARCHAR(128), v VECTOR(2));")
    model = {
        1: {"filter": "alpha", "unused_a": "ua1", "unused_b": "ub1",
            "v": [0.0, 0.0]},
        2: {"filter": "beta", "unused_a": "ua2", "unused_b": "ub2",
            "v": [2.0, 0.0]},
        3: {"filter": "gamma", "unused_a": "ua3", "unused_b": "ub3",
            "v": [3.0, 0.0]},
    }
    for row_id, row in model.items():
        session.ok("INSERT INTO t VALUES (%d,'%s','%s','%s','%s');" %
                   (row_id, row["filter"], row["unused_a"], row["unused_b"],
                    vec_text(row["v"])), affected=1)
    base = ("SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM t %s "
            "ORDER BY d, id LIMIT 10;")
    expected = [[2, 2.0]]
    session.select(base % "WHERE filter_v='beta'",
                   expected_columns=["id", "d"], expected_rows=expected)
    # Unfiltered reuse, then a newly added predicate column forces a bounded
    # extension, then the original predicate reuses the enlarged view.
    session.select(base % "", expected_columns=["id", "d"],
                   expected_rows=[[1, 0.0], [2, 2.0], [3, 3.0]])
    session.select(base % "WHERE unused_a='ua3'",
                   expected_columns=["id", "d"], expected_rows=[[3, 3.0]])
    session.select(base % "WHERE filter_v='beta'",
                   expected_columns=["id", "d"], expected_rows=expected)


def test_compact_extension_metadata_and_budget_fallback(session, runner):
    count = 140
    payload_bytes = 128 * 1024
    rng = random.Random(828282)
    query = [0.0, 0.0]
    model = {}
    payloads = {}
    columns = ["c%d" % index for index in range(6)]
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, " +
               ", ".join("%s BIGINT" % name for name in columns) +
               ", wide VARCHAR(200000), v VECTOR(2));")
    ids = list(range(1, count + 1))
    for row_id in ids:
        vector = ([0.0, 0.0] if row_id == 1 else
                  [f32(rng.uniform(-1.0, 1.0)) for _ in range(2)])
        values = {name: row_id + index
                  for index, name in enumerate(columns)}
        payload = ("wide%05d:" % row_id) + "w" * (payload_bytes - 10)
        model[row_id] = {"values": values, "wide": payload, "v": vector}
        payloads[row_id] = payload
    for start in range(0, count, 10):
        values = []
        for row_id in ids[start:start + 10]:
            row = model[row_id]
            values.append("(%d,%s,'%s','%s')" % (
                row_id,
                ",".join(str(row["values"][name]) for name in columns),
                row["wide"], vec_text(row["v"])))
        session.ok("INSERT INTO t VALUES " + ",".join(values) + ";",
                   affected=len(values))
    base = ("SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM t %s "
            "ORDER BY d, id LIMIT 10;")
    def where_for(names):
        return "WHERE " + " AND ".join(
            "%s=%d" % (name, 1 + columns.index(name)) for name in names)
    names = [columns[0]]
    for index in range(6):
        if index > 0:
            names.append(columns[index])
        session.select(base % where_for(names),
                       expected_columns=["id", "d"],
                       expected_rows=[[1, 0.0]])
    # The oversized predicate cannot fit the remaining compact budget.  The
    # old six-column view must survive and remain usable.
    session.select(base % ("WHERE wide='%s'" % payloads[1]),
                   expected_columns=["id", "d"], expected_rows=[[1, 0.0]])
    session.select(base % where_for(names),
                   expected_columns=["id", "d"], expected_rows=[[1, 0.0]])
    session.ok("UPDATE t SET v='[5,0]' WHERE id=1;", affected=1)
    model[1]["v"] = [5.0, 0.0]
    session.select(base % where_for(names),
                   expected_columns=["id", "d"], expected_rows=[[1, 5.0]])
    session.kill()
    session.start()
    session.select(base % where_for(names),
                   expected_columns=["id", "d"], expected_rows=[[1, 5.0]])


def test_compact_poison_after_warm(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
               "v VECTOR(2));")
    session.ok("INSERT INTO t VALUES (1,'keep','[0,0]');", affected=1)
    sql = "SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM t " \
          "WHERE category='keep' ORDER BY d, id LIMIT 10;"
    for _ in range(5):
        session.select(sql, expected_columns=["id", "d"],
                       expected_rows=[[1, 0.0]])
    base = session.data_dir.parent
    fsync_trigger = base / "fsync.trigger"
    ftruncate_trigger = base / "ftruncate.trigger"
    fsync_trigger.write_text("armed\n")
    ftruncate_trigger.write_text("armed\n")
    response = session.error("INSERT INTO t VALUES (2,'keep','[0,0]'),"
                             "(3,'keep','[0,0]');")
    check(response["error"]["code"] == "storage_error", response)
    response = session.error(sql)
    check(response["error"]["code"] == "storage_error", response)
    session.kill()
    fsync_trigger.unlink(missing_ok=True)
    ftruncate_trigger.unlink(missing_ok=True)
    session.extra_env = {}
    session.start()
    rows = session.ok(sql)["rows"]
    ids = [row[0] for row in rows]
    check(1 in ids, rows)
    check((2 in ids) == (3 in ids), f"partial failed transaction: {rows}")


test_compact_poison_after_warm.fault_injection = True


SLOW_TESTS = [test_compact_wide_payload_winner,
              test_compact_oversized_vector_fallback,
              test_compact_extension_metadata_and_budget_fallback]
TESTS = [
    test_compact_exact_ann_outputs_filters,
    test_compact_writes_and_sigkill,
    test_compact_transaction_bypass_and_failure,
    test_compact_multiple_tables,
    test_compact_large_declared_short_filter,
    test_compact_poison_after_warm,
]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default="build/minivectordb")
    parser.add_argument("--work-dir", default=".validation/compact-v4-tests")
    parser.add_argument("--filter", default=None)
    parser.add_argument("--include-slow", action="store_true")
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
