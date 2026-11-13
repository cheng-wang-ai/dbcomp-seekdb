#!/usr/bin/env python3
"""Stage8 bounded cache/churn regressions (source-only test driver).

These tests exercise the per-table data epoch, delayed compact/IVF activation,
borrowed hot-row compact builds, the bounded failed-shape ring, known
over-budget columns and IVF-preserving extension admissions.  Every fixture
here is intentionally small so the same state paths run under ASAN.

The actual binary is used for independent exact-vs-ANN truth when
``--actual-bounded`` is supplied; counter/state proofs use the test-only
helpers.  Nothing in this file runs during source editing.
"""

import argparse
import itertools
import json
import pathlib
import re
import shutil
import subprocess
import sys
import traceback

from run_tests import Session, TestFailure, check


def vector_text(values):
    return "[" + ",".join(repr(float(value)) for value in values) + "]"


def parse_fields(line):
    fields = {}
    for token in line.split():
        if "=" in token:
            name, value = token.split("=", 1)
            try:
                fields[name] = int(value)
            except ValueError:
                fields[name] = value
    return fields


def parse_helper(stdout):
    steps = []
    states = []
    tstates = []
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
        elif line.startswith("TSTATE "):
            fields = parse_fields(line)
            tstates.append(fields)
        elif line.startswith("STATE "):
            states.append(parse_fields(line))
        elif line.startswith("ERROR "):
            errors.append(parse_fields(line))
    return {
        "steps": steps,
        "states": states,
        "tstates": tstates,
        "state": states[-1] if states else {},
        "errors": errors,
        "stdout": stdout,
    }


def parse_stage1_helper(stdout):
    steps = []
    states = []
    tstates = []
    errors = []
    final = None
    for line in stdout.splitlines():
        if line.startswith("STEP "):
            # The Stage1 helper runs raw SQL and prints its own counter line,
            # not the ANN helper's "STEP n MODE E ROWS n" record.
            match = re.match(
                r"STEP (\d+) CANDIDATES=(\d+) FULL=(\d+) "
                r"LOOKUPS=(\d+) ABSENT=(\d+)( [a-z_]+=\S+)*$", line)
            check(match is not None,
                  f"malformed stage1 helper step: {line!r}")
            steps.append({
                "step": int(match.group(1)),
                "candidates": int(match.group(2)),
                "full": int(match.group(3)),
                "lookups": int(match.group(4)),
                "absent": int(match.group(5)),
            })
        elif line.startswith("TSTATE "):
            tstates.append(parse_fields(line))
        elif line.startswith("STATE "):
            states.append(parse_fields(line))
        elif line.startswith("ERROR "):
            errors.append(parse_fields(line))
        elif line.startswith("CANDIDATES="):
            final = parse_fields(line)
    check(final is not None and
          all(key in final for key in
              ("CANDIDATES", "FULL", "LOOKUPS", "ABSENT")),
          f"malformed stage1 final counters: {stdout[-1000:]}")
    return {
        "steps": steps,
        "states": states,
        "tstates": tstates,
        "state": states[-1] if states else {},
        "final": final,
        "errors": errors,
        "stdout": stdout,
    }


def step_by_number(result, number):
    for step in result["steps"]:
        if step["step"] == number:
            return step
    raise TestFailure(f"helper step {number} missing: {result['stdout']}")


class Stage8Runner:
    def __init__(self, binary, work_root, ann_helper, stage1_helper,
                 actual_bounded, asan_small):
        self.binary = pathlib.Path(binary).resolve()
        self.work_root = pathlib.Path(work_root).resolve()
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.ann_helper = pathlib.Path(ann_helper).resolve()
        self.stage1_helper = pathlib.Path(stage1_helper).resolve()
        self.actual_bounded = actual_bounded
        self.asan_small = asan_small
        self.results = []

    def run(self, name, func):
        base = self.work_root / name
        if base.exists():
            shutil.rmtree(base)
        base.mkdir(parents=True, exist_ok=True)
        try:
            func(self, base)
            status = "PASS"
            message = ""
        except Exception as exc:  # noqa: BLE001 - preserve the real failure
            status = "FAIL"
            message = f"{type(exc).__name__}: {exc}"
            traceback.print_exc()
        self.results.append({
            "name": name,
            "status": status,
            "message": message,
        })
        print(f"{name}: {status}" + (f" ({message})" if message else ""),
              flush=True)
        return status == "PASS"

    def _helper_path(self, kind):
        helper = self.ann_helper if kind == "ann" else self.stage1_helper
        if not helper.exists():
            raise TestFailure(f"test helper missing: {helper}")
        return helper

    def helper(self, base, lines, kind="ann", name="db", reuse=False,
               timeout=300):
        data_dir = base / name
        if data_dir.exists() and not reuse:
            shutil.rmtree(data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        input_lines = list(lines)
        if kind == "stage1":
            # Stage1 consumes raw SQL (no mode prefix) while accepting the
            # #state/#table/#budget/#readrow hooks verbatim.  Stripping only
            # the exact "E " prefix keeps exact routing; ANN or any other
            # mode prefix is unsupported by this helper.
            translated = []
            for line in input_lines:
                if line.startswith("E "):
                    translated.append(line[2:])
                elif line.startswith("#"):
                    translated.append(line)
                else:
                    check(re.match(r"[A-Za-z] ", line) is None,
                          "stage1 helper cannot execute mode-prefixed SQL: "
                          f"{line!r}")
                    translated.append(line)
            input_lines = translated
        result = subprocess.run(
            [str(self._helper_path(kind)), str(data_dir)],
            input="\n".join(input_lines) + "\n",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
        )
        if result.returncode != 0:
            raise TestFailure("helper failed: " +
                              (result.stderr or result.stdout)[-2000:])
        parsed = (parse_stage1_helper(result.stdout) if kind == "stage1"
                  else parse_helper(result.stdout))
        parsed["stderr"] = result.stderr
        return parsed

    def session(self, base, name="db"):
        data_dir = base / name
        data_dir.mkdir(parents=True, exist_ok=True)
        session = Session(self.binary, data_dir, base / f"{name}.log")
        session.start()
        return session


def dataset_values(rows, dim=8):
    values = []
    for row_id in range(rows):
        vector = [((row_id * 7 + axis * 13) % 31) / 7.0
                  for axis in range(dim)]
        values.append("(%d,'%s',%d,'%s')" % (
            row_id, "keep" if row_id % 2 == 0 else "other",
            row_id % 7, vector_text(vector)))
    return values


def create_table_sql(table, dim=8, extra=""):
    return (f"E CREATE TABLE {table} (id BIGINT PRIMARY KEY, "
            f"category VARCHAR(8), grp BIGINT, v VECTOR({dim}){extra});")


def topk_sql(table, query, limit, where=None, dim=8):
    text = vector_text(query if query is not None else [0.0] * dim)
    sql = (f"SELECT id, L2_DISTANCE(v,'{text}') AS d FROM {table}")
    if where:
        sql += " WHERE " + where
    sql += f" ORDER BY d, id LIMIT {limit};"
    return sql


def test_row_cache_borrow_and_cold_compact(runner, base):
    payload = "q" * 8192
    values = [f"({i},'keep','{payload}','[{i},0]')" for i in range(1, 301)]
    cold_values = values[:120]
    lines = [
        "E CREATE TABLE r (id BIGINT PRIMARY KEY, category VARCHAR(8), "
        "content VARCHAR(8192), v VECTOR(2));",
        "E INSERT INTO r VALUES " + ",".join(values) + ";",
        "#state",
        "E SELECT id FROM r;",
        "#state",
        "E SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM r "
        "WHERE category='keep' ORDER BY d, id LIMIT 5;",
        "#state",
        "E SELECT id FROM r WHERE id=1;",
        "#state",
        "E CREATE TABLE cold (id BIGINT PRIMARY KEY, category VARCHAR(8), "
        "content VARCHAR(8192), v VECTOR(2));",
        "E INSERT INTO cold VALUES " + ",".join(cold_values) + ";",
        "#state",
        "E SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM cold "
        "ORDER BY d, id LIMIT 3;",
        "#state",
        "E SELECT id FROM r WHERE id=2;",
        "#state",
    ]
    result = runner.helper(base, lines, kind="stage1")
    check(result["errors"] == [], result["stdout"])
    states = result["states"]
    check(len(states) >= 7, f"row-cache state layout: {states}")
    inserted, scanned, built, point, cold_insert, cold_build, post_cold_r = states[:7]
    check(inserted["cache_entries"] == 0,
          f"initial INSERT seeded the row cache: {inserted}")
    check(scanned["cache_entries"] == 300 and scanned["cache_hits"] == 0,
          f"full scan did not populate the cache: {scanned}")
    check(built["limit"] == 32 * 1024 * 1024 and built["valid"] == 1,
          f"compact build did not coexist at the fixed cap: {built}")
    check(built["compact"] <= 16 * 1024 * 1024, built)
    check(built["row_cache"] == scanned["row_cache"] and
          built["cache_entries"] == scanned["cache_entries"],
          f"warm rows were trimmed by compact build: {built}")
    check(built["cache_hits"] >= scanned["cache_hits"] + 300,
          f"compact build did not borrow hot rows: {built}")
    check(point["cache_hits"] > built["cache_hits"],
          f"point read missed the retained row: {point}")
    check(cold_insert["cache_entries"] == built["cache_entries"],
          f"cold INSERT changed the retained row cache: {cold_insert}")
    check(cold_build["valid"] == 1, cold_build)
    # Non-evicting seeding populates cold rows that fit within the 32 MiB cap
    # without evicting r's retained rows.
    check(cold_build["cache_entries"] == cold_insert["cache_entries"] + 120,
          f"cold compact construction did not non-evictingly seed rows: {cold_build}")
    check(cold_build["cache_misses"] >= cold_insert["cache_misses"] + 120,
          f"cold compact construction was not a cache-miss read: {cold_build}")
    check(post_cold_r["cache_hits"] == cold_build["cache_hits"] + 1,
          f"cold build evicted r's retained hot rows: {post_cold_r}")


def test_churn_gate_and_table_switch(runner, base):
    dim = 8
    query = [0.0] * dim
    sql_t = topk_sql("t", query, 5)
    sql_u = topk_sql("u", query, 5)
    sql_c = topk_sql("c", query, 5)
    far = vector_text([1000.0] * dim)
    lines = [
        create_table_sql("t"),
        "E INSERT INTO t VALUES " + ",".join(dataset_values(1200, dim)) + ";",
        "E CREATE VECTOR INDEX t_v ON t(v);",
        create_table_sql("u"),
        "E INSERT INTO u VALUES " + ",".join(dataset_values(1100, dim)) + ";",
        "E CREATE VECTOR INDEX u_v ON u(v);",
        create_table_sql("c"),
        "E INSERT INTO c VALUES " + ",".join(dataset_values(1100, dim)) + ";",
        "E CREATE VECTOR INDEX c_v ON c(v);",
        # First-ever exact/ANN: immediate compact and IVF, no churn delay.
        "E " + sql_t,
        "A " + sql_t,
        "#state",
    ]
    # Count the genuine setup commits before any churn-window mutations: the
    # setup above performs exactly one bulk INSERT transaction per table.
    setup_commits = {
        name: sum(1 for line in lines
                  if line.startswith("E INSERT INTO " + name + " "))
        for name in ("t", "u", "c")
    }
    check(setup_commits == {"t": 1, "u": 1, "c": 1},
          f"unexpected per-table setup writes: {setup_commits}")
    table_marks = []

    def mark_table(name):
        lines.append("#table " + name)
        table_marks.append(name)

    mark_table("t")
    # Switching to u publishes a different table's view.
    lines.extend(["A " + sql_u, "#state"])
    mark_table("u")
    mark_table("c")
    mark_table("t")
    # A had already published compact, but the global cache now holds u.
    # The successful t write must still activate t's churn.
    lines.extend([
        f"E INSERT INTO t VALUES (700000,'keep',1,'{far}');",
        "#state",
    ])
    mark_table("t")
    state_indexes = {}
    state_indexes["after_switch"] = 1
    state_indexes["after_write"] = 2

    def append_ann_window(count):
        lines.extend(["A " + sql_t] * count)

    def query_step_count():
        return sum(1 for entry in lines if entry.startswith(("E ", "A ")))

    append_ann_window(7)
    mark_table("t")
    lines.append("#state")
    state_indexes["after_q7"] = len([x for x in lines if x == "#state"]) - 1
    append_ann_window(1)
    lines.append("#state")
    state_indexes["after_q8"] = len([x for x in lines if x == "#state"]) - 1
    mark_table("t")
    # A write to an unrelated table must not reset t's cooling counters.
    lines.append(
        f"E INSERT INTO u VALUES (800001,'keep',1,'{far}');")
    mark_table("t")
    append_ann_window(55)
    lines.append("#state")
    state_indexes["after_q63"] = len([x for x in lines if x == "#state"]) - 1
    mark_table("t")
    append_ann_window(1)
    lines.append("#state")
    state_indexes["after_q64"] = len([x for x in lines if x == "#state"]) - 1
    mark_table("t")
    first_window_end = query_step_count()
    # A repeated successful write while the view is cooling resets both
    # counters again.
    lines.extend([
        f"E INSERT INTO t VALUES (700001,'keep',1,'{far}');",
        "#state",
    ])
    state_indexes["after_repeat_write"] = (
        len([x for x in lines if x == "#state"]) - 1)
    mark_table("t")
    append_ann_window(8)
    mark_table("t")
    lines.append("#state")
    state_indexes["after_repeat_q8"] = (
        len([x for x in lines if x == "#state"]) - 1)
    append_ann_window(56)
    lines.append("#state")
    state_indexes["after_repeat_q64"] = (
        len([x for x in lines if x == "#state"]) - 1)
    mark_table("t")
    # Each individual UPDATE/DELETE success resets again.
    lines.extend([
        "E UPDATE t SET grp=2 WHERE id=700000;",
        "#state",
        "A " + sql_t,
    ])
    mark_table("t")
    lines.extend([
        "E DELETE FROM t WHERE id=700000;",
        "#state",
        "A " + sql_t,
    ])
    mark_table("t")
    # A multi-table durable COMMIT advances each touched table exactly once.
    lines.extend([
        "E BEGIN;",
        "E INSERT INTO t VALUES (700002,'keep',2,'" + far + "');",
        "E INSERT INTO t VALUES (700003,'keep',3,'" + far + "');",
        "E INSERT INTO u VALUES (800000,'keep',2,'" + far + "');",
        "E COMMIT;",
        "#state",
    ])
    mark_table("t")
    mark_table("u")
    # No-op/failed/rollback/DDL/table-switch must not advance data epochs or
    # reset the still-cooling counters.
    lines.extend([
        "E UPDATE t SET grp=4 WHERE id=-999;",
        "E INSERT INTO t VALUES (700002,'keep',2,'" + far + "');",
        "E BEGIN;",
        "E UPDATE t SET grp=5 WHERE id=700002;",
        "E ROLLBACK;",
        "E CREATE VECTOR INDEX t_v2 ON t(v);",
        "E SELECT id FROM u WHERE id=0;",
        "#state",
    ])
    mark_table("t")
    mark_table("u")
    # Never-built control: a write before any publication leaves it first-use.
    lines.extend([
        f"E INSERT INTO c VALUES (900000,'keep',1,'{far}');",
        "#state",
    ])
    mark_table("c")
    lines.append("E " + sql_c)
    lines.append("A " + sql_c)
    lines.append("#state")
    mark_table("c")
    result = runner.helper(base, lines)
    check(len(result["errors"]) == 1,
          "the duplicate-write control did not fail once: " +
          result["stdout"][-2000:])
    states = result["states"]
    tstates = result["tstates"]
    check(len(tstates) == len(table_marks), result["stdout"][-2000:])
    by_mark = {}
    for name, state in zip(table_marks, tstates):
        by_mark.setdefault(name, []).append(state)

    # The initial bulk INSERT is a successful write, so each genuine TSTATE
    # is already at its counted setup epoch even before churn starts.
    t_first = by_mark["t"][0]
    check(t_first["ever_published"] == 1 and t_first["churn"] == 0,
          f"first-ever t was not immediately published: {t_first}")
    check(t_first["data_epoch"] == setup_commits["t"],
          f"initial t epoch is not the setup commit count: {t_first}")
    t_after_switch = by_mark["t"][1]
    check(t_after_switch["churn"] == 0 and
          t_after_switch["ever_published"] == 1,
          f"table switch incorrectly cancelled t's publication history: "
          f"{t_after_switch}")
    t_after_write = by_mark["t"][2]
    check(t_after_write["churn"] == 1 and
          t_after_write["data_epoch"] == t_first["data_epoch"] + 1 and
          t_after_write["churn_epoch"] == t_after_write["data_epoch"] and
          t_after_write["topk"] == 0 and t_after_write["ann"] == 0,
          f"published-but-not-resident table did not enter churn: "
          f"{t_after_write}")
    t_q7 = by_mark["t"][3]
    check(t_q7["topk"] == 7 and t_q7["ann"] == 7,
          f"q1..7 counters are unexpected: {t_q7}")
    t_q8 = by_mark["t"][4]
    check(t_q8["topk"] == 8 and t_q8["ann"] == 8,
          f"q8 counters are unexpected: {t_q8}")
    t_after_unrelated = by_mark["t"][5]
    check(t_after_unrelated["topk"] == 8 and
          t_after_unrelated["ann"] == 8 and
          t_after_unrelated["data_epoch"] == t_after_write["data_epoch"],
          f"unrelated-table write reset t's counters: {t_after_unrelated}")
    t_q63 = by_mark["t"][6]
    check(t_q63["topk"] == 63 and t_q63["ann"] == 63,
          f"q63 counters are unexpected: {t_q63}")
    t_q64 = by_mark["t"][7]
    check(t_q64["topk"] == 64 and t_q64["ann"] == 64,
          f"q64 counters are unexpected: {t_q64}")
    t_repeat = by_mark["t"][8]
    check(t_repeat["data_epoch"] == t_q64["data_epoch"] + 1 and
          t_repeat["churn_epoch"] == t_repeat["data_epoch"] and
          t_repeat["topk"] == 0 and t_repeat["ann"] == 0,
          f"repeated write did not advance/reset t exactly once: {t_repeat}")

    baseline = states[0]
    after_switch = states[state_indexes["after_switch"]]
    after_write = states[state_indexes["after_write"]]
    after_q7 = states[state_indexes["after_q7"]]
    after_q8 = states[state_indexes["after_q8"]]
    after_q63 = states[state_indexes["after_q63"]]
    after_q64 = states[state_indexes["after_q64"]]
    check(baseline["compact_valid"] == 1 and baseline["ivf_valid"] == 1,
          f"first-ever t compact/IVF was not immediate: {baseline}")
    check(baseline["compact_build_successes"] == 1 and
          baseline["builds"] == 1,
          f"first-ever table was delayed: {baseline}")
    check(after_switch["compact_build_successes"] == 2 and
          after_switch["resident_tables"] == 1 and
          after_switch["stashed_bytes"] > 0,
          f"u first-use did not publish immediately while stashing t: {after_switch}")
    # Only t's stashed resident was invalidated; u remains the valid active view.
    check(after_write["resident_tables"] == 0 and
          after_write["stashed_bytes"] == 0 and
          after_write["compact_valid"] == 1, after_write)
    check(after_q7["compact_build_successes"] ==
          after_switch["compact_build_successes"],
          f"q1..7 built compact early: {after_q7}")
    check(after_q8["compact_build_successes"] ==
          after_q7["compact_build_successes"] + 1,
          f"q8 (8N row work) did not build compact exactly once: {after_q8}")
    check(after_q8["compact_topk"] > after_q7["compact_topk"],
          f"q8 did not serve the compact exact lane: {after_q8}")
    check(after_q8["builds"] == after_switch["builds"],
          f"q8 built IVF too early: {after_q8}")
    check(after_q63["builds"] == after_switch["builds"] and
          after_q63["ivf_valid"] == 0,
          f"ANN q1..63 built/reused IVF too early: {after_q63}")
    check(after_q63["ann_delayed"] >= 56,
          f"ANN q1..63 bypass count is incomplete: {after_q63}")
    check(after_q64["builds"] == after_q63["builds"] + 1 and
          after_q64["ivf_valid"] == 1,
          f"ANN q64 (64N row work) did not build IVF exactly once: {after_q64}")

    repeat = states[state_indexes["after_repeat_write"]]
    repeat_q8 = states[state_indexes["after_repeat_q8"]]
    repeat_q64 = states[state_indexes["after_repeat_q64"]]
    check(repeat["compact_valid"] == 0, repeat)
    check(repeat_q8["builds"] == after_q64["builds"],
          f"repeated cooling write did not reset the ANN counter: {repeat_q8}")
    check(repeat_q64["builds"] == after_q64["builds"] + 1,
          f"repeated write did not rebuild IVF once at q64 (64N): {repeat_q64}")

    t_upd = by_mark["t"][11]
    t_del = by_mark["t"][12]
    t_commit = by_mark["t"][13]
    u_first = by_mark["u"][0]
    u_commit = by_mark["u"][1] if len(by_mark["u"]) > 1 else {}
    check(u_first["data_epoch"] == setup_commits["u"],
          f"initial u epoch is not the setup commit count: {u_first}")
    check(t_upd["topk"] == 1 and t_upd["ann"] == 1 and
          t_upd["data_epoch"] == t_q64["data_epoch"] + 2 and
          t_upd["churn_epoch"] == t_upd["data_epoch"],
          f"UPDATE did not reset counters/epoch: {t_upd}")
    check(t_del["topk"] == 1 and t_del["ann"] == 1 and
          t_del["data_epoch"] == t_upd["data_epoch"] + 1 and
          t_del["churn_epoch"] == t_del["data_epoch"],
          f"DELETE did not reset counters/epoch: {t_del}")
    check(t_commit["data_epoch"] == t_del["data_epoch"] + 1 and
          t_commit["topk"] == 0 and t_commit["ann"] == 0 and
          t_commit["churn_epoch"] == t_commit["data_epoch"],
          f"multi-table COMMIT did not advance t once: {t_commit}")
    # u starts at the setup epoch, then takes one unrelated INSERT and one
    # multi-table COMMIT (which advances each touched table exactly once).
    check(u_commit.get("data_epoch") == u_first["data_epoch"] + 2 and
          u_commit.get("churn_epoch") == u_commit.get("data_epoch") and
          u_commit.get("churn") == 1,
          f"multi-table COMMIT did not advance the other touched table: "
          f"{u_commit}")

    t_after_noops = by_mark["t"][14]
    check(t_after_noops["data_epoch"] == t_commit["data_epoch"] and
          t_after_noops["topk"] == 0 and t_after_noops["ann"] == 0,
          f"no-op/failed/rollback/DDL/table-switch changed churn state: "
          f"{t_after_noops}")
    check(t_after_noops["churn"] == 1, t_after_noops)

    c_before = by_mark["c"][0]
    c_after_write = by_mark["c"][1]
    c_after_query = by_mark["c"][2]
    check(c_before["ever_published"] == 0 and c_before["churn"] == 0 and
          c_before["data_epoch"] == setup_commits["c"],
          c_before)
    check(c_after_write["data_epoch"] == c_before["data_epoch"] + 1 and
          c_after_write["ever_published"] == 0 and
          c_after_write["churn"] == 0,
          f"never-built table entered churn on write: {c_after_write}")
    check(c_after_query["ever_published"] == 1 and
          c_after_query["data_epoch"] == c_after_write["data_epoch"],
          c_after_query)

    # Every threshold-window answer must equal the independent exact reference
    # captured before the first mutation (the inserted vectors are far away).
    truth = step_by_number(result, 10)
    check(truth["mode"] == "E", truth)
    for step_number in range(13, first_window_end + 1):
        step = step_by_number(result, step_number)
        if step["mode"] == "A":
            check(step["rows"] == truth["rows"],
                  f"churn window step {step_number} changed exact truth")


def test_negative_ring_known_columns_and_epochs(runner, base):
    rows = 200
    dim = 8
    columns = ", ".join(f"c{i} VARCHAR(64)" for i in range(1, 11))
    values = []
    for row_id in range(rows):
        cells = ",".join("'v'" for _ in range(10))
        values.append(f"({row_id},{cells},'{vector_text([0.0] * dim)}')")
    lines = [
        "#budget 40960",
        f"E CREATE TABLE n (id BIGINT PRIMARY KEY, {columns}, v VECTOR({dim}));",
        "E INSERT INTO n VALUES " + ",".join(values) + ";",
    ]
    shapes = list(itertools.combinations(range(1, 11), 4))[:33]

    def shape_sql(shape):
        where = " AND ".join(f"c{i}='v'" for i in shape)
        return ("E SELECT id, L2_DISTANCE(v,'[0,0,0,0,0,0,0,0]') AS d "
                f"FROM n WHERE {where} ORDER BY d, id LIMIT 1;")

    state_positions = {}
    table_positions = {}

    def run_shape(shape, label):
        lines.append(shape_sql(shape))
        lines.append("#state")
        state_positions[label] = len([x for x in lines if x == "#state"]) - 1

    def mark_table(label):
        lines.append("#table n")
        table_positions[label] = len(
            [x for x in lines if x == "#table n"]) - 1

    run_shape(shapes[0], "a1")
    run_shape(shapes[1], "b1")
    run_shape(shapes[0], "a_hit")
    for index, shape in enumerate(shapes[2:32], 2):
        run_shape(shape, f"fill{index}")
    run_shape(shapes[32], "evict")
    run_shape(shapes[0], "a_after_evict")
    # A successful data write changes the table data epoch; old failed-shape
    # entries must not satisfy the new generation.  Snapshot the genuine
    # pre-write epoch first: setup is exactly one bulk INSERT commit.
    setup_commits = sum(
        1 for line in lines if line.startswith("E INSERT INTO n "))
    check(setup_commits == 1,
          f"n setup must be one bulk INSERT transaction: {setup_commits}")
    mark_table("prewrite")
    far = vector_text([1000.0] * dim)
    lines.extend([
        f"E INSERT INTO n VALUES (9999,"
        + ",".join("'v'" for _ in range(10)) + f",'{far}');",
        "#state",
    ])
    mark_table("postwrite")
    state_positions["mutated"] = (
        len([x for x in lines if x == "#state"]) - 1)
    run_shape(shapes[0], "a_new_epoch")
    mark_table("postquery")
    # A feasible narrow shape must still build after the failed unions.
    lines.extend([
        "E SELECT id, L2_DISTANCE(v,'[0,0,0,0,0,0,0,0]') AS d FROM n "
        "WHERE c1='v' ORDER BY d, id LIMIT 1;",
        "#state",
    ])
    state_positions["narrow"] = (
        len([x for x in lines if x == "#state"]) - 1)

    # Two independently impossible wide columns: each own cost alone exceeds
    # the whole lowered budget.  Their union is irrelevant; no aggregate
    # failure may poison a narrow feasible shape.
    big1 = "a" * 800
    big2 = "b" * 800
    big_values = []
    for row_id in range(rows):
        big_values.append(
            f"({row_id},{row_id % 7},{row_id % 5},'{big1}{row_id:04d}',"
            f"'{big2}{row_id:04d}','[0,0,0,0]')")
    lines.extend([
        f"E CREATE TABLE k (id BIGINT PRIMARY KEY, grp BIGINT, tag BIGINT, "
        f"big1 VARCHAR(4096), big2 VARCHAR(4096), v VECTOR(4));",
        "E INSERT INTO k VALUES " + ",".join(big_values) + ";",
        "#state",
    ])
    state_positions["known_start"] = (
        len([x for x in lines if x == "#state"]) - 1)
    known_queries = [
        f"E SELECT id, L2_DISTANCE(v,'[0,0,0,0]') AS d FROM k "
        f"WHERE big1='{big1}0000' ORDER BY d, id LIMIT 1;",
        f"E SELECT id, L2_DISTANCE(v,'[0,0,0,0]') AS d FROM k "
        f"WHERE big2='{big2}0000' ORDER BY d, id LIMIT 1;",
        f"E SELECT id, L2_DISTANCE(v,'[0,0,0,0]') AS d FROM k "
        f"WHERE big1='{big1}0000' AND grp=1 ORDER BY d, id LIMIT 1;",
        f"E SELECT id, L2_DISTANCE(v,'[0,0,0,0]') AS d FROM k "
        f"WHERE big2='{big2}0000' AND grp=2 ORDER BY d, id LIMIT 1;",
        f"E SELECT id, L2_DISTANCE(v,'[0,0,0,0]') AS d FROM k "
        f"WHERE big1='{big1}0000' AND tag=3 ORDER BY d, id LIMIT 1;",
    ]
    lines.extend(known_queries)
    lines.extend([
        "E SELECT id, L2_DISTANCE(v,'[0,0,0,0]') AS d FROM k "
        "WHERE grp=1 ORDER BY d, id LIMIT 1;",
        "#state",
    ])
    state_positions["known_end"] = (
        len([x for x in lines if x == "#state"]) - 1)
    result = runner.helper(base, lines)
    check(result["errors"] == [], result["stdout"][-3000:])
    states = result["states"]
    nstates = result["tstates"]
    check(len(nstates) == 3, f"per-table state layout: {nstates}")
    check(all(entry["name"] == "n" for entry in nstates),
          f"per-table snapshot names are ambiguous: {nstates}")
    check(sorted(table_positions.values()) == [0, 1, 2],
          f"per-table snapshot positions are ambiguous: {table_positions}")
    prewrite = nstates[table_positions["prewrite"]]
    postwrite = nstates[table_positions["postwrite"]]
    postquery = nstates[table_positions["postquery"]]

    def state(label):
        return states[state_positions[label]]

    a1 = state("a1")
    b1 = state("b1")
    a_hit = state("a_hit")
    evict = state("evict")
    after_evict = state("a_after_evict")
    new_epoch = state("a_new_epoch")
    narrow = state("narrow")
    known_start = state("known_start")
    known_end = state("known_end")

    check(a1["neg_slots"] == 1 and a1["compact_build_attempts"] == 1, a1)
    check(b1["neg_slots"] == 2 and b1["compact_build_attempts"] == 2, b1)
    check(a_hit["neg_hits"] == a1["neg_hits"] + 1 and
          a_hit["compact_build_attempts"] == b1["compact_build_attempts"],
          f"repeated alternate failed shape was not memoized: {a_hit}")
    check(evict["neg_slots"] == 32 and evict["neg_evictions"] >= 1,
          f"33rd shape did not deterministically evict in 32-slot ring: {evict}")
    check(after_evict["compact_build_attempts"] >
          evict["compact_build_attempts"],
          f"evicted shape unexpectedly hit the ring: {after_evict}")
    check(prewrite["data_epoch"] == setup_commits,
          f"initial bulk INSERT epoch is not the setup commit count: "
          f"{prewrite}")
    check(postwrite["data_epoch"] == prewrite["data_epoch"] + 1,
          f"mutation did not advance the per-table data epoch by one: "
          f"{nstates}")
    check(postquery["data_epoch"] == postwrite["data_epoch"],
          f"failed shape query changed the per-table data epoch: {postquery}")
    check(new_epoch["compact_build_attempts"] >
          after_evict["compact_build_attempts"],
          f"mutation did not invalidate the old failed-shape epoch: "
          f"{new_epoch}")
    check(narrow["compact_valid"] == 1 and
          narrow["compact_build_successes"] >= 1,
          f"failed unions masked a feasible narrow build: {narrow}")
    check(known_start["known_cols"] == 0, known_start)
    check(known_end["known_cols"] == 2,
          f"independently impossible columns were not memoized: {known_end}")
    check(known_end["known_marks"] == 2, known_end)
    check(known_end["known_hits"] >= 3,
          f"alternating impossible columns did not hit the known memo: "
          f"{known_end}")
    check(known_end["compact_valid"] == 1,
          f"known-column rejection discarded the feasible narrow view: "
          f"{known_end}")
    check(known_end["compact_build_attempts"] ==
          known_start["compact_build_attempts"] + 3,
          f"alternating known-column queries repeated row/build work: "
          f"{known_end}")


def test_ivf_peak_rejection_and_feasible_extension(runner, base):
    dim = 2
    rows = 1100
    values = [f"({i},{i % 7},0,'{vector_text([float(i % 11), 0.0])}')"
              for i in range(rows)]
    setup = [
        "E CREATE TABLE v (id BIGINT PRIMARY KEY, grp BIGINT, "
        f"ext BIGINT, w VECTOR({dim}));",
        "E INSERT INTO v VALUES " + ",".join(values) + ";",
        "E CREATE VECTOR INDEX v_w ON v(w);",
    ]
    sql_ann = ("A SELECT id, L2_DISTANCE(w,'[0,0]') AS d FROM v "
               "ORDER BY d, id LIMIT 3;")
    first = runner.helper(base, setup + [sql_ann, "#state"])
    check(first["errors"] == [], first["stdout"][-2000:])
    built = first["state"]
    check(built["ivf_valid"] == 1 and built["compact_valid"] == 1, built)
    compact_bytes = built["compact"]
    ivf_bytes = built["ivf_bytes"]
    check(ivf_bytes > 0 and compact_bytes > ivf_bytes, built)
    # Conservative estimate of the BigInt-extension metadata base admitted by
    # compact_extend.  The headroom is one conservative accounting unit below
    # that base, while the tiny FlatOnly IVF charge still makes the same base
    # fit after release: this is exactly the would-fit-only-after-IVF case.
    base_estimate = 1024 + 96 + rows * (32 + 8)
    headroom = base_estimate - 1024
    budget = compact_bytes + headroom
    check(headroom > 0 and headroom < base_estimate,
          f"fixture cannot prove pre-mutation peak rejection: "
          f"headroom={headroom} base={base_estimate}")
    check(base_estimate <= ivf_bytes + headroom,
          f"fixture would not fit even after IVF release: "
          f"base={base_estimate} ivf={ivf_bytes} headroom={headroom}")
    extension_sql = ("E SELECT id, L2_DISTANCE(w,'[0,0]') AS d FROM v "
                     "WHERE grp=1 ORDER BY d, id LIMIT 3;")
    second = runner.helper(
        base,
        [f"#budget {budget}", sql_ann, "#state", extension_sql, "#state",
         sql_ann, "#state"],
        reuse=True)
    check(second["errors"] == [], second["stdout"][-2000:])
    before_ext, after_ext, reuse_ext = second["states"][:3]
    check(before_ext["ivf_valid"] == 1 and before_ext["compact_valid"] == 1,
          before_ext)
    check(after_ext["ivf_peak_rejects"] ==
          before_ext["ivf_peak_rejects"] + 1,
          f"would-fit-only-after-IVF-release was not rejected: {after_ext}")
    check(after_ext["ivf_valid"] == 1 and after_ext["compact_valid"] == 1 and
          after_ext["compact"] == before_ext["compact"] and
          after_ext["compact_scalars"] == before_ext["compact_scalars"],
          f"rejected extension destroyed the original view/IVF: {after_ext}")
    check(reuse_ext["ivf_valid"] == 1 and
          reuse_ext["builds"] == before_ext["builds"] and
          reuse_ext["compact"] == before_ext["compact"],
          f"unfiltered ANN did not reuse the preserved IVF: {reuse_ext}")

    # A budget with room for the live IVF and the addition must succeed and
    # keep the IVF; a subsequent explicitly failed partial install must clear
    # the stale certificate.
    feasible = runner.helper(
        base,
        setup + [sql_ann, "#state",
                 "E SELECT id, L2_DISTANCE(w,'[0,0]') AS d FROM v "
                 "WHERE grp=2 ORDER BY d, id LIMIT 3;", "#state"],
        name="feasible")
    check(feasible["errors"] == [], feasible["stdout"][-2000:])
    f_before, f_after = feasible["states"][:2]
    check(f_after["ivf_valid"] == 1 and
          f_after["compact_scalars"] > f_before["compact_scalars"] and
          f_after["builds"] == f_before["builds"],
          f"feasible extension did not retain IVF: {f_after}")
    partial = runner.helper(
        base,
        [sql_ann, "#state", "#fail-next-extension-install",
         "E SELECT id, L2_DISTANCE(w,'[0,0]') AS d FROM v "
         "WHERE ext=2 ORDER BY d, id LIMIT 3;", "#state"],
        kind="ann", name="feasible", reuse=True)
    check(partial["errors"] == [], partial["stdout"][-2000:])
    partial_state = partial["state"]
    check(partial_state["compact_valid"] == 0 and
          partial_state["eq_validated"] == 0 and
          partial_state["extension_post_install_failures"] >= 1,
          f"partial destination install left a certified view: "
          f"{partial_state}")


def test_actual_binary_threshold_truth(runner, base):
    if not runner.actual_bounded:
        return
    dim = 8
    query = [0.0] * dim
    sql = topk_sql("t", query, 5)
    rows = 1100
    session = runner.session(base, "actual")
    try:
        session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), "
                   "grp BIGINT, v VECTOR(8));")
        dataset = []
        for row_id in range(rows):
            vector = [((row_id * 7 + axis * 13) % 31) / 7.0
                      for axis in range(dim)]
            dataset.append("(%d,'%s',%d,'%s')" % (
                row_id, "keep" if row_id % 2 == 0 else "other",
                row_id % 7, vector_text(vector)))
        session.ok("INSERT INTO t VALUES " + ",".join(dataset) + ";",
                   affected=rows)
        session.ok("CREATE VECTOR INDEX t_v ON t(v);")
        exact = session.select(sql, mode="exact")
        check(len(exact["rows"]) == 5, exact)
        far = vector_text([1000.0] * dim)
        session.ok(f"INSERT INTO t VALUES (99999,'keep',1,'{far}');",
                   affected=1)
        for _ in range(7):
            step = session.select(sql, mode="ann")
            check(step["rows"] == exact["rows"],
                  "pre-build ANN window changed exact truth")
        for _ in range(57):
            step = session.select(sql, mode="ann")
            check(step["rows"] == exact["rows"],
                  "compact-exact ANN window changed exact truth")
        session.ok("UPDATE t SET grp=2 WHERE id=99999;", affected=1)
        for _ in range(64):
            step = session.select(sql, mode="ann")
            check(step["rows"] == exact["rows"],
                  "post-update ANN window changed exact truth")
        session.ok("DELETE FROM t WHERE id=99999;", affected=1)
        for _ in range(64):
            step = session.select(sql, mode="ann")
            check(step["rows"] == exact["rows"],
                  "post-delete ANN window changed exact truth")
    finally:
        if session.proc is not None:
            session.shutdown()


def test_stage9_resident_stash_restore_and_lru_eviction(runner, base):
    dim = 8
    rows = 1100
    sql_a = topk_sql("ra", [0.0] * dim, 5)
    sql_b = topk_sql("rb", [0.0] * dim, 5)
    sql_c = topk_sql("rc", [0.0] * dim, 5)
    values = dataset_values(rows, dim)
    lines = [
        create_table_sql("ra", dim),
        "E INSERT INTO ra VALUES " + ",".join(values) + ";",
        "E CREATE VECTOR INDEX ra_v ON ra(v);",
        create_table_sql("rb", dim),
        "E INSERT INTO rb VALUES " + ",".join(values) + ";",
        "E CREATE VECTOR INDEX rb_v ON rb(v);",
        create_table_sql("rc", dim),
        "E INSERT INTO rc VALUES " + ",".join(values) + ";",
        "E CREATE VECTOR INDEX rc_v ON rc(v);",
        "A " + sql_a, "#state",
        "A " + sql_b, "#state",
        "A " + sql_a, "#state",
        "A " + sql_b, "#state",
    ]
    res = runner.helper(base, lines)
    check(res["errors"] == [], res["stdout"][-2000:])
    s_a, s_b, s_restore_a, s_restore_b = res["states"][:4]
    check(s_a["compact_valid"] == 1 and s_a["ivf_valid"] == 1 and
          s_a["resident_tables"] == 0, s_a)
    check(s_b["compact_valid"] == 1 and s_b["ivf_valid"] == 1 and
          s_b["resident_tables"] == 1 and s_b["stashed_bytes"] > 0 and
          s_b["compact"] + s_b["stashed_bytes"] <= 16 * 1024 * 1024,
          f"table switch did not stash ra within budget: {s_b}")
    check(s_restore_a["compact_build_attempts"] == s_b["compact_build_attempts"] and
          s_restore_a["builds"] == s_b["builds"] and
          s_restore_a["ivf_valid"] == 1 and
          s_restore_a["resident_tables"] == 1,
          f"switching back to ra rebuilt instead of restoring resident: {s_restore_a}")
    check(s_restore_b["compact_build_attempts"] == s_restore_a["compact_build_attempts"] and
          s_restore_b["builds"] == s_restore_a["builds"] and
          s_restore_b["ivf_valid"] == 1 and
          s_restore_b["resident_tables"] == 1,
          f"switching back to rb rebuilt instead of restoring resident: {s_restore_b}")

    # Lower budget so only ~1 table view fits: activating rb evicts ra (LRU),
    # and subsequent ra query skips immediate rebuild until 8N exact rows.
    single_cap = s_a["compact"] + 4096
    evict_res = runner.helper(
        base,
        [f"#budget {single_cap}",
         "A " + sql_a, "#state",
         "A " + sql_b, "#state",
         "A " + sql_a, "#state"],
        reuse=True)
    check(evict_res["errors"] == [], evict_res["stdout"][-2000:])
    e_a, e_b, e_ra_miss = evict_res["states"][:3]
    check(e_b["compact"] + e_b["stashed_bytes"] <= single_cap and
          e_b["resident_tables"] == 0,
          f"LRU eviction failed to keep active + stashed within cap: {e_b}")
    check(e_ra_miss["compact_build_attempts"] == e_b["compact_build_attempts"],
          f"evicted table rebuilt without waiting 8N exact rows: {e_ra_miss}")


def test_stage9_narrow_wide_pread_and_postscan_backoff(runner, base):
    # Verify 256B prefix single pread for narrow rows and 2 bounded preads
    # for wide rows, plus worst-case equality preflight and epoch-resilient
    # post-scan backoff.
    wide_text = "w" * 512
    lines = [
        "E CREATE TABLE io_t (id BIGINT PRIMARY KEY, small VARCHAR(16), "
        "wide VARCHAR(1024), v VECTOR(4));",
        f"E INSERT INTO io_t VALUES (1,'a','b','[1,0,0,0]'),"
        f"(2,'c','{wide_text}','[2,0,0,0]');",
        "#state",
        "#readrow io_t 1",
        "#state",
        "#readrow io_t 2",
        "#state",
    ]
    res = runner.helper(base, lines, kind="stage1")
    check(res["errors"] == [], res["stdout"][-2000:])
    s_init, s_narrow, s_wide = res["states"][:3]
    check(s_narrow["preads"] == s_init["preads"] + 1,
          f"narrow row required more than one 256B pread: {s_init} -> {s_narrow}")
    check(s_wide["preads"] == s_narrow["preads"] + 2,
          f"wide row did not complete in two bounded preads: {s_narrow} -> {s_wide}")

    # Post-scan failure + epoch-resilient backoff: trigger a post-scan
    # aggregate failure inside compact_build on VARCHAR, then mutate the table
    # and assert backoff_slots persists and prevents re-scanning on retry.
    rows = 200
    med = "x" * 220
    vals = [f"({i},'{med}{i:04d}','[0,0,0,0]')" for i in range(rows)]
    # Compact base is small (< 40 KiB) while aggregate VARCHAR strings push
    # own_costs over budget at scan time (budget=65536).
    bsql = ("E SELECT id, L2_DISTANCE(v,'[0,0,0,0]') AS d FROM bt "
            "WHERE txt='none' ORDER BY d, id LIMIT 1;")
    bres = runner.helper(
        base,
        ["#budget 65536",
         "E CREATE TABLE bt (id BIGINT PRIMARY KEY, txt VARCHAR(512), v VECTOR(4));",
         "E INSERT INTO bt VALUES " + ",".join(vals) + ";",
         bsql, "#state",
         f"E INSERT INTO bt VALUES (999,'{med}0999','[1,0,0,0]');",
         bsql, "#state"],
        kind="stage1", name="backoff")
    check(bres["errors"] == [], bres["stdout"][-2000:])
    b_first, b_after_mut = bres["states"][:2]
    check(b_first["compact_build_attempts"] >= 1 or b_first["neg_slots"] >= 1, b_first)
    check(b_after_mut["compact_build_attempts"] == b_first["compact_build_attempts"],
          f"failed shape repeated build scan after DML: {b_first} -> {b_after_mut}")


TESTS = [
    test_row_cache_borrow_and_cold_compact,
    test_churn_gate_and_table_switch,
    test_negative_ring_known_columns_and_epochs,
    test_ivf_peak_rejection_and_feasible_extension,
    test_actual_binary_threshold_truth,
    test_stage9_resident_stash_restore_and_lru_eviction,
    test_stage9_narrow_wide_pread_and_postscan_backoff,
]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default="build/minivectordb")
    parser.add_argument("--work-dir", default=".validation/stage8-tests")
    parser.add_argument("--ann-counter-helper",
                        default=".validation/stage2-counter-build/"
                                "ann_counter_helper")
    parser.add_argument("--stage1-counter-helper",
                        default=".validation/stage1-counter-build/"
                                "stage1_counter_helper")
    parser.add_argument("--asan-small", action="store_true",
                        help="use only the small bounded fixtures")
    parser.add_argument("--actual-bounded", action="store_true",
                        help="also drive the actual binary truth sequences")
    parser.add_argument("--filter", default=None)
    args = parser.parse_args(argv)
    runner = Stage8Runner(args.binary, args.work_dir, args.ann_counter_helper,
                          args.stage1_counter_helper, args.actual_bounded,
                          args.asan_small)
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
        "actual_bounded": args.actual_bounded,
        "asan_small": args.asan_small,
        "tests": runner.results,
    }
    (runner.work_root / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    print(f"summary: {runner.work_root / 'summary.json'}", flush=True)
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
