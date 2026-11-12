#!/usr/bin/env python3
"""Stage1 focused regressions: batched WAL/INSERT, memory coexistence,
scalar equality postings, and the compatible vector parser/alias labels.

These tests use the bounded JSONL process interface plus optional test-only
compiled shims/counters under .validation.  They are not frozen upstream
tests and do not make timing, cgroup or ANN claims.
"""

import argparse
import json
import os
import math
import pathlib
import re
import shutil
import struct
import subprocess
import sys
import traceback
from fractions import Fraction

from run_tests import Session, TestFailure, check, rows_equal


def expected_rows(*rows):
    return [list(row) for row in rows]


def compile_shim(work_root, source, name):
    target_dir = work_root / "_shims"
    target_dir.mkdir(parents=True, exist_ok=True)
    source_path = pathlib.Path(__file__).with_name(source)
    library = target_dir / name
    if (library.exists() and source_path.exists() and
            library.stat().st_mtime >= source_path.stat().st_mtime):
        return library
    compiler = shutil.which("cc") or shutil.which("gcc")
    if not compiler:
        raise TestFailure("no C compiler available for test shims")
    result = subprocess.run(
        [compiler, "-shared", "-fPIC", "-O2", "-o", str(library),
         str(source_path), "-ldl"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        timeout=60)
    if result.returncode != 0:
        raise TestFailure("failed to build test shim: " +
                          (result.stderr or result.stdout)[-1000:])
    return library


class Stage1Runner:
    def __init__(self, binary, work_root, counter_helper, v5_reference,
                 v5_dynamic):
        self.binary = pathlib.Path(binary).resolve()
        self.work_root = pathlib.Path(work_root).resolve()
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.counter_helper = (pathlib.Path(counter_helper).resolve()
                               if counter_helper else None)
        self.v5_reference = (pathlib.Path(v5_reference).resolve()
                             if v5_reference else None)
        self.v5_dynamic = (pathlib.Path(v5_dynamic).resolve()
                           if v5_dynamic else None)
        self.results = []

    def _fault_env(self, base):
        library = compile_shim(self.work_root, "fault_inject.c",
                               "fault_inject.so")
        return {
            "LD_PRELOAD": str(library),
            "MVDB_FSYNC_TRIGGER": str(base / "fsync.trigger"),
            "MVDB_FDATASYNC_TRIGGER": str(base / "fdatasync.trigger"),
            "MVDB_FTRUNCATE_TRIGGER": str(base / "ftruncate.trigger"),
            "MVDB_PWRITE_TRIGGER": str(base / "pwrite.trigger"),
            "MVDB_PWRITE_ALLOW_BYTES": "16",
        }

    def _io_env(self, base):
        library = compile_shim(self.work_root, "stage1_io_shim.c",
                               "stage1_io_shim.so")
        return {
            "LD_PRELOAD": str(library),
            "MVDB_IO_COUNT_FILE": str(base / "io-count.json"),
        }

    def run(self, name, func):
        start = __import__("time").monotonic()
        base = self.work_root / name / "db"
        if base.exists():
            shutil.rmtree(base)
        base.mkdir(parents=True, exist_ok=True)
        log = self.work_root / name / "stderr.log"
        env = None
        if getattr(func, "fault_injection", False):
            env = self._fault_env(base.parent)
        elif getattr(func, "io_shim", False):
            env = self._io_env(base.parent)
        session = None
        try:
            session = Session(self.binary, base, log, extra_env=env)
            session.start()
            func(session, self)
            if session.proc is not None:
                session.shutdown()
            status = "PASS"
            message = ""
        except Exception as exc:
            status = "FAIL"
            message = f"{type(exc).__name__}: {exc}"
            traceback.print_exc()
            if session is not None:
                try:
                    session.close()
                except Exception:
                    pass
        duration = __import__("time").monotonic() - start
        self.results.append({
            "name": name,
            "status": status,
            "message": message,
            "duration_ms": round(duration * 1000),
        })
        print(f"{name}: {status}" + (f" ({message})" if message else ""),
              flush=True)
        return status == "PASS"

    def run_helper(self, name, sql_lines, setup_lines=None,
                   data_dir_name=None):
        if self.counter_helper is None or not self.counter_helper.exists():
            raise TestFailure("test-only counter helper is missing: "
                              f"{self.counter_helper}")
        data_dir = self.work_root / (data_dir_name or name) / "db"
        if setup_lines is not None:
            if data_dir.exists():
                shutil.rmtree(data_dir)
            data_dir.mkdir(parents=True, exist_ok=True)
            self._invoke_helper(data_dir, setup_lines)
        elif not data_dir.exists():
            data_dir.mkdir(parents=True, exist_ok=True)
        return self._invoke_helper(data_dir, sql_lines)

    def _invoke_helper(self, data_dir, sql_lines):
        result = subprocess.run(
            [str(self.counter_helper), str(data_dir)],
            input="\n".join(sql_lines) + "\n",
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            timeout=180)
        if result.returncode != 0:
            raise TestFailure("counter helper failed: " +
                              (result.stderr or result.stdout)[-1000:])
        steps = []
        final = None
        for line in result.stdout.splitlines():
            if line.startswith("STEP "):
                steps.append(parse_counter_line(line))
            elif line.startswith("CANDIDATES="):
                final = parse_counter_fields(line)
        if final is None:
            raise TestFailure("counter helper produced no final counters: "
                              + result.stdout[-1000:])
        return {"steps": steps, "final": final, "stdout": result.stdout}

    def new_session(self, name, extra_env=None):
        base = self.work_root / name / "db"
        if base.exists():
            shutil.rmtree(base)
        base.mkdir(parents=True, exist_ok=True)
        log = self.work_root / name / "stderr.log"
        session = Session(self.binary, base, log, extra_env=extra_env)
        session.start()
        return session


def parse_counter_fields(line):
    fields = {}
    for token in line.split():
        if "=" in token:
            key, value = token.split("=", 1)
            try:
                fields[key] = int(value)
            except ValueError:
                fields[key] = value
    return fields


def parse_counter_line(line):
    # STEP 3 CANDIDATES=... FULL=...
    parts = line.split()
    fields = {"step": int(parts[1])}
    fields.update(parse_counter_fields(line))
    return fields


def latest_step(result, number):
    for step in result["steps"]:
        if step["step"] == number:
            return step
    raise TestFailure(f"helper step {number} missing: {result['stdout']}")


def make_docs(session, dimension=2):
    session.ok(
        "CREATE TABLE docs (id BIGINT PRIMARY KEY, category VARCHAR(16), "
        f"grp BIGINT, content VARCHAR(64), embedding VECTOR({dimension}));")


def test_duplicate_batch_and_failed_tx_continuation(session, runner):
    make_docs(session)
    session.ok("INSERT INTO docs VALUES "
               "(1,'a',1,'one','[0,0]'),"
               "(2,'b',2,'two','[1,0]');", affected=2)
    # Duplicate keys within one batch fail before any row is staged.
    session.error("INSERT INTO docs VALUES "
                  "(5,'x',5,'five','[0,0]'),"
                  "(4,'y',4,'four','[0,0]'),"
                  "(5,'z',5,'five-again','[0,0]');",
                  expected_code="duplicate_key")
    session.select("SELECT id FROM docs ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[1], [2]])
    # One existing key plus one new key: the new key must not appear.
    session.error("INSERT INTO docs VALUES "
                  "(3,'c',3,'three','[0,0]'),"
                  "(1,'dup',9,'dup','[0,0]');",
                  expected_code="duplicate_key")
    # A later type/vector error must also leave the batch untouched.
    session.error("INSERT INTO docs VALUES "
                  "(3,'c',3,'three','[0,0]'),"
                  "(4,'d',4,'bad','[broken]');",
                  expected_code="invalid_vector")
    session.select("SELECT id FROM docs ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[1], [2]])

    # A failed statement inside an explicit transaction preserves prior
    # transaction changes and allows continuation.
    session.ok("BEGIN;")
    session.ok("UPDATE docs SET content='tx-prior' WHERE id=2;", affected=1)
    session.error("INSERT INTO docs VALUES "
                  "(10,'x',1,'ten','[0,0]'),"
                  "(10,'y',2,'ten-again','[0,0]');",
                  expected_code="duplicate_key")
    session.select("SELECT id, content FROM docs ORDER BY id;",
                   expected_columns=["id", "content"],
                   expected_rows=[[1, "one"], [2, "tx-prior"]])
    session.ok("INSERT INTO docs VALUES (3,'c',3,'three','[0,0]');",
               affected=1)
    session.ok("COMMIT;")
    session.select("SELECT id, content FROM docs ORDER BY id;",
                   expected_columns=["id", "content"],
                   expected_rows=[[1, "one"], [2, "tx-prior"],
                                  [3, "three"]])
    session.kill()
    session.start()
    session.select("SELECT id, content FROM docs ORDER BY id;",
                   expected_columns=["id", "content"],
                   expected_rows=[[1, "one"], [2, "tx-prior"],
                                  [3, "three"]])

    # Out-of-order single-statement batch: sorted WAL order, exact PK order.
    session.ok("CREATE TABLE batch (id BIGINT PRIMARY KEY, "
               "category VARCHAR(16), grp BIGINT, content VARCHAR(64), "
               "embedding VECTOR(2));")
    values = ",".join(
        f"({i},'b{i % 3}',{i % 7},'c{i}','[{i % 5},0]')"
        for i in range(100, 0, -1))
    session.ok("INSERT INTO batch VALUES " + values + ";", affected=100)
    response = session.select("SELECT id FROM batch ORDER BY id;",
                              expected_columns=["id"])
    check([row[0] for row in response["rows"]] == list(range(1, 101)),
          response)


def test_explicit_tx_tombstone_reinsert(session, runner):
    make_docs(session)
    session.ok("INSERT INTO docs VALUES "
               "(1,'a',1,'one','[0,0]'),"
               "(2,'b',2,'two','[1,0]');", affected=2)
    session.ok("BEGIN;")
    session.ok("DELETE FROM docs WHERE id=1;", affected=1)
    session.ok("INSERT INTO docs VALUES (1,'new',9,'new-one','[9,9]');",
               affected=1)
    session.select("SELECT id, content FROM docs ORDER BY id;",
                   expected_columns=["id", "content"],
                   expected_rows=[[1, "new-one"], [2, "two"]])
    session.ok("COMMIT;")
    session.select("SELECT id, content FROM docs ORDER BY id;",
                   expected_columns=["id", "content"],
                   expected_rows=[[1, "new-one"], [2, "two"]])
    # Delete followed by rollback must restore the original row.
    session.ok("BEGIN;")
    session.ok("DELETE FROM docs WHERE id=2;", affected=1)
    session.ok("ROLLBACK;")
    session.select("SELECT id, content FROM docs WHERE id=2;",
                   expected_columns=["id", "content"],
                   expected_rows=[[2, "two"]])
    # Insert then delete in one transaction leaves no row.
    session.ok("BEGIN;")
    session.ok("INSERT INTO docs VALUES (3,'c',3,'three','[3,3]');",
               affected=1)
    session.ok("DELETE FROM docs WHERE id=3;", affected=1)
    session.ok("COMMIT;")
    session.select("SELECT id FROM docs WHERE id=3;",
                   expected_columns=["id"], expected_rows=[])
    session.kill()
    session.start()
    session.select("SELECT id, content FROM docs ORDER BY id;",
                   expected_columns=["id", "content"],
                   expected_rows=[[1, "new-one"], [2, "two"]])


def test_wal_large_transaction_sigkill(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(8192), "
               "v VECTOR(4));")
    payload = "x" * 4096
    rows = ",".join(f"({i},'{payload}','[{i},0,0,0]')"
                    for i in range(1, 301))
    session.ok("BEGIN;")
    session.ok("INSERT INTO t VALUES " + rows + ";", affected=300)
    session.ok("COMMIT;")
    session.kill()
    session.start()
    response = session.select("SELECT id FROM t ORDER BY id;",
                              expected_columns=["id"])
    check(len(response["rows"]) == 300, response)
    check(response["rows"][0] == [1] and response["rows"][-1] == [300],
          response)
    # Uncommitted transaction is absent in whole after SIGKILL.
    session.ok("BEGIN;")
    session.ok("INSERT INTO t VALUES (400,'y','[1,1,1,1]');", affected=1)
    session.kill()
    session.start()
    session.select("SELECT id FROM t WHERE id=400;",
                   expected_columns=["id"], expected_rows=[])
    # Repeated recovery retains the committed transaction.
    session.shutdown()
    session.start()
    response = session.select("SELECT id FROM t ORDER BY id;",
                              expected_columns=["id"])
    check(len(response["rows"]) == 300, response)


def test_oversized_single_wal_record(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(2000000));")
    payload = "z" * 1500000
    session.ok("BEGIN;")
    session.ok(f"INSERT INTO t VALUES (1,'{payload}');", affected=1)
    session.ok("COMMIT;")
    session.kill()
    session.start()
    session.select("SELECT id FROM t;", expected_columns=["id"],
                   expected_rows=[[1]])


def test_fdatasync_and_partial_pwrite_faults(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(8));")
    session.ok("INSERT INTO t VALUES (1,'base');", affected=1)
    base = session.data_dir.parent
    fdatasync_trigger = base / "fdatasync.trigger"
    pwrite_trigger = base / "pwrite.trigger"
    ftruncate_trigger = base / "ftruncate.trigger"

    # Real fdatasync failure at the commit point; cleanup must succeed and the
    # handle must stay usable with no partial row.
    fdatasync_trigger.write_text("armed\n")
    response = session.error("INSERT INTO t VALUES (2,'a'),(3,'b');")
    check(response["error"]["code"] == "storage_error", response)
    session.select("SELECT id FROM t ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[1]])
    session.ok("INSERT INTO t VALUES (4,'c');", affected=1)

    # A partial pwrite followed by EIO must also roll the tail back cleanly.
    pwrite_trigger.write_text("armed\n")
    response = session.error("INSERT INTO t VALUES (5,'d'),(6,'e');")
    check(response["error"]["code"] == "storage_error", response)
    session.select("SELECT id FROM t ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[1], [4]])
    session.ok("INSERT INTO t VALUES (7,'f');", affected=1)

    # Cleanup failure (ftruncate armed as well) must poison the handle.
    fdatasync_trigger.write_text("armed\n")
    ftruncate_trigger.write_text("armed\n")
    response = session.error("INSERT INTO t VALUES (8,'g'),(9,'h');")
    check(response["error"]["code"] == "storage_error", response)
    response = session.error("SELECT id FROM t ORDER BY id;")
    check(response["error"]["code"] == "storage_error", response)
    session.kill()
    for path in (fdatasync_trigger, pwrite_trigger, ftruncate_trigger):
        path.unlink(missing_ok=True)
    session.extra_env = {}
    session.start()
    response = session.select("SELECT id FROM t ORDER BY id;",
                              expected_columns=["id"])
    ids = [row[0] for row in response["rows"]]
    check(1 in ids and 4 in ids and 7 in ids, response)
    check((8 in ids) == (9 in ids), f"partial failed transaction: {response}")


test_fdatasync_and_partial_pwrite_faults.fault_injection = True


def test_cleanup_failure_partial_pwrite_poisons(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(8));")
    session.ok("INSERT INTO t VALUES (1,'base');", affected=1)
    base = session.data_dir.parent
    pwrite_trigger = base / "pwrite.trigger"
    ftruncate_trigger = base / "ftruncate.trigger"
    pwrite_trigger.write_text("armed\n")
    ftruncate_trigger.write_text("armed\n")
    response = session.error("INSERT INTO t VALUES (2,'a'),(3,'b');")
    check(response["error"]["code"] == "storage_error", response)
    response = session.error("SELECT id FROM t ORDER BY id;")
    check(response["error"]["code"] == "storage_error", response)
    session.kill()
    pwrite_trigger.unlink(missing_ok=True)
    ftruncate_trigger.unlink(missing_ok=True)
    session.extra_env = {}
    session.start()
    response = session.select("SELECT id FROM t ORDER BY id;",
                              expected_columns=["id"])
    ids = [row[0] for row in response["rows"]]
    check(1 in ids, response)
    check((2 in ids) == (3 in ids), f"partial failed transaction: {response}")


test_cleanup_failure_partial_pwrite_poisons.fault_injection = True


def test_cleanup_fsync_failure_poisons(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(8));")
    session.ok("INSERT INTO t VALUES (1,'base');", affected=1)
    base = session.data_dir.parent
    fdatasync_trigger = base / "fdatasync.trigger"
    fsync_trigger = base / "fsync.trigger"
    fdatasync_trigger.write_text("armed\n")
    fsync_trigger.write_text("armed\n")
    response = session.error("INSERT INTO t VALUES (2,'a'),(3,'b');")
    check(response["error"]["code"] == "storage_error", response)
    response = session.error("SELECT id FROM t ORDER BY id;")
    check(response["error"]["code"] == "storage_error", response)
    session.kill()
    fdatasync_trigger.unlink(missing_ok=True)
    fsync_trigger.unlink(missing_ok=True)
    session.extra_env = {}
    session.start()
    response = session.select("SELECT id FROM t ORDER BY id;",
                              expected_columns=["id"])
    ids = [row[0] for row in response["rows"]]
    check(1 in ids, response)
    check((2 in ids) == (3 in ids), f"partial failed transaction: {response}")


test_cleanup_fsync_failure_poisons.fault_injection = True


def _postings_setup():
    sql = [
        "CREATE TABLE p (id BIGINT PRIMARY KEY, category VARCHAR(16), "
        "grp BIGINT, content VARCHAR(16), v VECTOR(2));"
    ]
    rows = []
    for i in range(1, 201):
        category = "keep" if i <= 100 else "skip"
        content = "甲" if i % 2 == 0 else "乙"
        rows.append(f"({i},'{category}',{i % 7},'{content}','[{i % 5},0]')")
    sql.append("INSERT INTO p VALUES " + ",".join(rows) + ";")
    return sql


def test_postings_candidate_pruning(session, runner):
    setup = _postings_setup()
    result = runner.run_helper("postings-prune", [
        "SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM p "
        "WHERE category='keep' ORDER BY d LIMIT 5;",
        "SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM p "
        "WHERE category='absent' ORDER BY d LIMIT 5;",
        "SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM p "
        "WHERE category='keep' AND grp=3 ORDER BY d LIMIT 5;",
        "SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM p "
        "WHERE id>50 ORDER BY d LIMIT 5;",
        "SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM p "
        "WHERE content='甲' ORDER BY d LIMIT 5;",
        "SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM p "
        "WHERE category='keep' AND category='skip' ORDER BY d LIMIT 5;",
    ], setup_lines=setup)
    first = latest_step(result, 1)
    check(first["CANDIDATES"] == 100,
          f"category bucket candidates {first}")
    check(first["limit"] == 32 * 1024 * 1024,
          f"fixed row-cache cap not applied: {first}")
    check(first["valid"] == 1 and first["compact"] <= 16 * 1024 * 1024,
          f"compact accounting: {first}")
    absent = latest_step(result, 2)
    check(absent["CANDIDATES"] == first["CANDIDATES"],
          f"absent lookup scanned rows: {absent}")
    check(absent["ABSENT"] >= 1, absent)
    multi = latest_step(result, 3)
    expected_multi = sum(1 for i in range(1, 201) if i % 7 == 3)
    check(multi["CANDIDATES"] - absent["CANDIDATES"] == expected_multi,
          f"chosen shortest bucket mismatch: {multi} expected {expected_multi}")
    range_step = latest_step(result, 4)
    check(range_step["FULL"] - multi["FULL"] == 200,
          f"range condition unexpectedly used a posting: {range_step}")
    unicode_step = latest_step(result, 5)
    check(unicode_step["CANDIDATES"] - range_step["CANDIDATES"] == 100,
          f"Unicode equality bucket mismatch: {unicode_step}")
    contradictory = latest_step(result, 6)
    check(contradictory["CANDIDATES"] - unicode_step["CANDIDATES"] == 100,
          f"contradictory EQ candidates: {contradictory}")


def test_postings_exact_ties_signed_pk(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, cat VARCHAR(8), "
               "v VECTOR(2));")
    session.ok("INSERT INTO t VALUES "
               "(-5,'a','[0,0]'),(-1,'a','[1,0]'),(2,'a','[-1,0]'),"
               "(3,'a','[0,0]'),(7,'b','[0,0]'),(9,'a','[0,0]');",
               affected=6)
    session.select("SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM t "
                   "WHERE cat='a' ORDER BY d, id LIMIT 4;",
                   expected_columns=["id", "d"],
                   expected_rows=[[-5, 0.0], [3, 0.0], [9, 0.0], [-1, 1.0]])
    session.select("SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM t "
                   "WHERE cat='a' AND id > -4 ORDER BY d LIMIT 3;",
                   expected_columns=["id", "d"],
                   expected_rows=[[3, 0.0], [9, 0.0], [-1, 1.0]])
    session.select("SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM t "
                   "WHERE cat='a' ORDER BY d DESC, id LIMIT 2;",
                   expected_columns=["id", "d"],
                   expected_rows=[[-1, 1.0], [2, 1.0]])


def test_postings_mutation_tx_recovery(session, runner):
    setup = _postings_setup()
    # Warm the compact view and verify a mutation invalidates/rebuilds it.
    result = runner.run_helper("postings-warm", [
        "SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM p "
        "WHERE category='keep' ORDER BY d LIMIT 3;",
        "UPDATE p SET category='moved' WHERE id=1;",
        # A successful write resets the stability counters.  The first seven
        # exact TopK queries stay on the row lane; query eight rebuilds compact.
        *["SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM p "
          "WHERE category='keep' ORDER BY d, id LIMIT 3;"] * 8,
        "SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM p "
        "WHERE category='moved' ORDER BY d, id LIMIT 3;",
    ], setup_lines=setup)
    first = latest_step(result, 1)
    updated = latest_step(result, 10)
    moved = latest_step(result, 11)
    check(first["valid"] == 1 and first["equality"] == 1, first)
    check(updated["valid"] == 1, updated)
    check(moved["CANDIDATES"] - updated["CANDIDATES"] == 1,
          f"rebuilt equality bucket did not contain moved row: {moved}")
    # Explicit transaction bypasses compact; committed rows rebuild it.
    result = runner.run_helper("postings-tx", [
        "BEGIN;",
        "UPDATE p SET category='tx' WHERE id=2;",
        "SELECT id FROM p WHERE category='tx';",
        "COMMIT;",
        "SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM p "
        "WHERE category='tx' ORDER BY d LIMIT 3;",
    ], data_dir_name="postings-warm")
    step = latest_step(result, 5)
    check(step["valid"] == 1 and step["CANDIDATES"] <= 2, step)
    # Recovery rebuilds the same posting answer.
    result = runner.run_helper("postings-recovery", [
        "SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM p "
        "WHERE category='tx' ORDER BY d LIMIT 3;",
    ], data_dir_name="postings-warm")
    step = latest_step(result, 1)
    check(step["valid"] == 1 and step["CANDIDATES"] <= 2, step)


def test_postings_extension_and_budget_lifetime(session, runner):
    setup = [
        "CREATE TABLE e (id BIGINT PRIMARY KEY, a VARCHAR(8), b BIGINT, "
        "unused VARCHAR(64), v VECTOR(2));",
        "INSERT INTO e VALUES " + ",".join(
            f"({i},'{'x' if i % 2 else 'y'}',{i % 5},'{'u' * 32}',"
            f"'[{i % 3},0]')" for i in range(1, 101)) + ";",
    ]
    result = runner.run_helper("postings-extend", [
        "SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM e "
        "WHERE a='x' ORDER BY d LIMIT 3;",
        "SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM e "
        "WHERE b=2 ORDER BY d LIMIT 3;",
        "SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM e "
        "WHERE a='x' AND b=2 ORDER BY d LIMIT 3;",
    ], setup_lines=setup)
    first = latest_step(result, 1)
    second = latest_step(result, 2)
    both = latest_step(result, 3)
    check(first["scalars"] == 1 and first["equality"] == 1, first)
    check(second["scalars"] == 2 and second["equality"] == 2, second)
    check(both["CANDIDATES"] - second["CANDIDATES"] == 20,
          f"extension bucket candidates: {both}")
    check(both["compact"] <= 16 * 1024 * 1024, both)


def test_row_cache_compact_coexistence(session, runner):
    payload = "q" * 8192
    setup = [
        "CREATE TABLE r (id BIGINT PRIMARY KEY, category VARCHAR(8), "
        "content VARCHAR(8192), v VECTOR(2));",
        "INSERT INTO r VALUES " + ",".join(
            f"({i},'keep','{payload}','[{i},0]')" for i in range(1, 301)) + ";",
    ]
    result = runner.run_helper("row-cache-coexist", [
        "SELECT id, content FROM r;",
        "#state",
        "SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM r "
        "WHERE category='keep' ORDER BY d LIMIT 5;",
        "#state",
        "SELECT id FROM r WHERE id=1;",
        "#state",
    ], setup_lines=setup)
    state_lines = [line for line in result["stdout"].splitlines()
                   if line.startswith("STATE ")]
    check(len(state_lines) >= 2, result["stdout"])
    state_before = parse_counter_fields(state_lines[0])
    # The row cache keeps the same fixed 32 MiB bound with and without compact.
    check(state_before["limit"] == 32 * 1024 * 1024, state_before)
    check(state_before["row_cache"] > 2 * 1024 * 1024, state_before)
    compact_step = latest_step(result, 2)
    check(compact_step["limit"] == 32 * 1024 * 1024, compact_step)
    check(compact_step["valid"] == 1, compact_step)
    check(compact_step["row_cache"] <= 32 * 1024 * 1024, compact_step)
    check(compact_step["compact"] <= 16 * 1024 * 1024, compact_step)
    # Compacting must reuse the warm immutable-offset rows, not trim or clear
    # them: the row-cache byte/entry totals survive the build unchanged.
    check(compact_step["row_cache"] == state_before["row_cache"], compact_step)
    check(compact_step["cache_entries"] == state_before["cache_entries"],
          compact_step)
    after_read = latest_step(result, 3)
    check(after_read["valid"] == 1, after_read)
    check(after_read["compact"] == compact_step["compact"], after_read)
    check(after_read["row_cache"] == compact_step["row_cache"], after_read)
    check(after_read["cache_hits"] > compact_step["cache_hits"],
          f"point read did not hit the retained row cache: {after_read}")


def _run_reference(binary, data_dir, requests):
    if not binary.exists():
        raise TestFailure(f"v5 reference binary missing: {binary}")
    if data_dir.exists():
        shutil.rmtree(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen(
        [str(binary), "--data-dir", str(data_dir)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        bufsize=1)
    try:
        ready = json.loads(process.stdout.readline())
        check(ready == {"type": "ready"}, ready)
        responses = []
        for request in requests:
            process.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
            process.stdin.flush()
            responses.append(json.loads(process.stdout.readline()))
        process.stdin.write(json.dumps({"id": 999999, "op": "shutdown"}) + "\n")
        process.stdin.flush()
        json.loads(process.stdout.readline())
        process.wait(timeout=20)
        return responses
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def _fraction_decimal(value):
    sign = "-" if value < 0 else ""
    value = abs(value)
    numerator = value.numerator
    denominator = value.denominator
    exponent = denominator.bit_length() - 1
    if denominator != (1 << exponent):
        raise ValueError("expected a power-of-two denominator")
    scaled = numerator * (5 ** exponent)
    digits = str(scaled)
    if exponent:
        digits = digits.rjust(exponent + 1, "0")
        text = digits[:-exponent] + "." + digits[-exponent:]
    else:
        text = digits
    return sign + text


def _float32_value(bits):
    return struct.unpack("<f", struct.pack("<I", bits))[0]


def _float32_bits(value):
    return struct.unpack("<I", struct.pack("<f", float(value)))[0]


def _exact_parser_cases():
    cases = []
    # Exact binary64 midpoints around binary32 rounding boundaries, both
    # signs.  Fraction.from_float is exact; the decimal text is the exact
    # finite expansion of that rational.
    for n in range(1, 25):
        a = _float32_value(_float32_bits(float(n)))
        next_bits = _float32_bits(a) + 1
        b = _float32_value(next_bits)
        midpoint = (Fraction.from_float(a) + Fraction.from_float(b)) / 2
        delta = Fraction(1, 1 << 50)
        for sign in (1, -1):
            cases.append("[" + _fraction_decimal(sign * midpoint) + "]")
            cases.append("[" + _fraction_decimal(sign * (midpoint + delta)) + "]")
            cases.append("[" + _fraction_decimal(sign * (midpoint - delta)) + "]")
    # The m = 1 + 2^-24 discriminator and nearby binary64/binary32 ties.
    m = Fraction(1) + Fraction(1, 1 << 24)
    next32 = Fraction(1) + Fraction(1, 1 << 23)
    next_double = Fraction.from_float(math.nextafter(float(m), math.inf))
    for sign in (1, -1):
        cases.append("[" + _fraction_decimal(sign * m) + "]")
        cases.append("[" + _fraction_decimal(sign * (m + next32) / 2) + "]")
        cases.append("[" + _fraction_decimal(sign * (m + next_double) / 2) + "]")
    # Normal/subnormal/float32 boundary values and exact neighbours.
    boundary_bits = [
        0x00000001,  # smallest positive subnormal
        0x007FFFFF,  # largest positive subnormal
        0x00800000,  # smallest positive normal
        0x7F7FFFFF,  # FLT_MAX
    ]
    for bits in boundary_bits:
        value = Fraction.from_float(_float32_value(bits))
        for sign in (1, -1):
            cases.append("[" + _fraction_decimal(sign * value) + "]")
    # Underflow/overflow-adjacent exact decimals.
    cases.extend([
        "[7.006492321624085e-46]", "[1.401298464324817e-45]",
        "[1.1754942106924411e-38]", "[1.1754943508222875e-38]",
        "[3.4028234663852886e38]", "[3.4028235e38]",
        "[3.4028236e38]", "[-3.4028235e38]", "[-3.4028236e38]",
        "[+0]", "[-0]", "[+0.0]", "[-0.0]", "[1e+0]", "[-1e+0]",
        "[1e+38]", "[-1e+38]", "[1e-45]", "[7e-46]",
    ])
    return cases


def _parser_corpus():
    literals = [
        "[0]", "[-0]", "[+0]", "[0.0]", "[-0.0]", "[+0.0]",
        "[.5]", "[-.5]", "[+.5]", "[1.]", "[-1.]", "[+1.]",
        "[001.50]", "[1e0]", "[1E0]", "[1e+0]", "[1e-0]", "[1e+3]",
        "[1e003]", "[ 1 ]", "[1,2]", "[1,]", "[,1]", "[]", "[ ]",
        "[1 2]", "[1x]", "[0x1p3]", "[nan]", "[NaN]", "[+inf]",
        "[-Infinity]", "[1e999]", "[1e-999]",
        "[3.4028234663852886e38]", "[3.4028235e38]",
        "[1.17549435e-38]", "[1e-45]", "[7e-46]",
        "[1.0000000596046448]", "[1.0000001192092896]",
        "[16777217]", "[16777216.99999999]",
        "[0.000000000000000000000000000000000000000000001]",
    ]
    for n in range(1, 25):
        a = struct.unpack("f", struct.pack("f", float(n)))[0]
        b = a * (1.0 + 2.0 ** -23)
        middle = (a + b) / 2.0
        literals.append(f"[{middle:.30g}]")
        literals.append(f"[{middle + 1e-12:.30g}]")
        literals.append(f"[{middle - 1e-12:.30g}]")
    literals.extend(_exact_parser_cases())
    return literals


def test_parser_bit_compatibility_vs_v5(session, runner):
    reference = runner.v5_reference
    if reference is None or not reference.exists():
        raise TestFailure("v5 reference binary missing for parser proof")
    literals = _parser_corpus()
    old_requests = []
    new_requests = []
    for index, literal in enumerate(literals, 1):
        escaped = literal.replace("'", "''")
        for requests in (old_requests, new_requests):
            if index == 1:
                requests.append({
                    "id": 0, "op": "execute", "search_mode": "exact",
                    "sql": "CREATE TABLE t (id BIGINT PRIMARY KEY, "
                           "v VECTOR(1));"})
            requests.append({
                "id": index, "op": "execute", "search_mode": "exact",
                "sql": f"INSERT INTO t VALUES ({index}, '{escaped}');"})
    old_requests.append({
        "id": 900, "op": "execute", "search_mode": "exact",
        "sql": "SELECT id, v FROM t ORDER BY id;"})
    new_requests.append({
        "id": 900, "op": "execute", "search_mode": "exact",
        "sql": "SELECT id, v FROM t ORDER BY id;"})
    old = _run_reference(reference, runner.work_root / "parser-old",
                         old_requests)
    new = _run_reference(runner.binary, runner.work_root / "parser-new",
                         new_requests)
    check(len(old) == len(new), (len(old), len(new)))
    for index, (a, b) in enumerate(zip(old, new), 1):
        label = literals[index - 1] if index <= len(literals) else "SELECT"
        check(a.get("ok") == b.get("ok"),
              f"parser acceptance mismatch at {label}: {a} {b}")
        if not a.get("ok"):
            check(a["error"]["code"] == b["error"]["code"],
                  f"parser error mismatch at {label}: {a} {b}")
    check(old[-1] == new[-1],
          f"parser raw rows mismatch: {old[-1]} != {new[-1]}")
    old_rows = {row[0]: row[1][0] for row in old[-1]["rows"]}
    new_rows = {row[0]: row[1][0] for row in new[-1]["rows"]}
    check(set(old_rows) == set(new_rows),
          f"parser accepted-id mismatch: {set(old_rows) ^ set(new_rows)}")
    for ident in old_rows:
        old_bits = _float32_bits(old_rows[ident])
        new_bits = _float32_bits(new_rows[ident])
        check(old_bits == new_bits,
              f"parser float32 bit mismatch at id {ident}: "
              f"{old_bits:#010x} != {new_bits:#010x}")

    # Query literals use the same parser and must match the v5 bits too.
    query_literals = literals[:70]
    old_q = [{"id": 0, "op": "execute", "search_mode": "exact",
              "sql": "CREATE TABLE q (id BIGINT PRIMARY KEY, v VECTOR(1));"},
             {"id": 1, "op": "execute", "search_mode": "exact",
              "sql": "INSERT INTO q VALUES (1, '[0]');"}]
    new_q = list(old_q)
    for index, literal in enumerate(query_literals, 2):
        escaped = literal.replace("'", "''")
        sql = (f"SELECT L2_DISTANCE(v, '{escaped}') AS d FROM q "
               "WHERE id=1;")
        old_q.append({"id": index, "op": "execute", "search_mode": "exact",
                      "sql": sql})
        new_q.append({"id": index, "op": "execute", "search_mode": "exact",
                      "sql": sql})
    old_responses = _run_reference(reference,
                                   runner.work_root / "parser-q-old", old_q)
    new_responses = _run_reference(runner.binary,
                                   runner.work_root / "parser-q-new", new_q)
    check(len(old_responses) == len(new_responses),
          "query parser response count mismatch")
    for old_response, new_response in zip(old_responses, new_responses):
        check(old_response.get("ok") == new_response.get("ok"),
              f"query parser acceptance mismatch: {old_response} {new_response}")
        if old_response.get("ok"):
            check(old_response.get("columns") == new_response.get("columns") and
                  old_response.get("rows") == new_response.get("rows"),
                  f"query parser rows mismatch: {old_response} {new_response}")
        else:
            check(old_response["error"]["code"] == new_response["error"]["code"],
                  f"query parser error mismatch: {old_response} {new_response}")


def test_alias_labels_and_order_resolution(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, v VECTOR(2));")
    session.ok("INSERT INTO t VALUES (1,'[0,0]'),(2,'[1,0]');", affected=2)
    session.select("SELECT id, L2_DISTANCE(v,'[0, 0]') FROM t ORDER BY id;",
                   expected_columns=["id", "L2_DISTANCE(v, '[0, 0]')"],
                   expected_rows=[[1, 0.0], [2, 1.0]])
    session.select("SELECT id, L2_DISTANCE(v,'[0,0]') AS d FROM t "
                   "ORDER BY d, id LIMIT 1;",
                   expected_columns=["id", "d"], expected_rows=[[1, 0.0]])
    session.select("SELECT L2_DISTANCE(v,'[0,0]') AS D FROM t "
                   "ORDER BY d;",
                   expected_columns=["D"], expected_rows=[[0.0], [1.0]])
    session.select("SELECT id AS x, L2_DISTANCE(v,'[0,0]') AS dist "
                   "FROM t ORDER BY x;",
                   expected_columns=["x", "dist"],
                   expected_rows=[[1, 0.0], [2, 1.0]])
    session.select("SELECT L2_DISTANCE(v,'[0,0]'), id FROM t "
                   "ORDER BY id DESC;",
                   expected_columns=["L2_DISTANCE(v, '[0,0]')", "id"],
                   expected_rows=[[1.0, 2], [0.0, 1]])


def test_wal_buffer_capacity_bounds(session, runner):
    if session.proc is not None:
        session.shutdown()
    limit = 1024 * 1024
    setup = ["CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(16));"]
    sqls = []
    for batch in range(10):
        rows = ",".join(
            f"({batch * 100 + i},'x{batch * 100 + i}')"
            for i in range(1, 101))
        sqls.append("INSERT INTO t VALUES " + rows + ";")
    small = runner.run_helper("walcap-small", sqls, setup_lines=setup)
    small_cap = small["final"]["walcap_max"]
    check(small_cap <= limit,
          f"small multi-batch WAL capacity {small_cap} exceeds {limit}")
    check(small_cap < limit, f"small batch unexpectedly needed full cap: {small_cap}")

    setup = ["CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(8192), "
             "v VECTOR(4));"]
    payload = "x" * 4096
    rows = ",".join(f"({i},'{payload}','[{i},0,0,0]')"
                    for i in range(1, 301))
    crossing = runner.run_helper("walcap-crossing", [
        "BEGIN;",
        "INSERT INTO t VALUES " + rows + ";",
        "COMMIT;",
        "SELECT id FROM t WHERE id=300;",
    ], setup_lines=setup)
    crossing_cap = crossing["final"]["walcap_max"]
    check(crossing_cap == limit,
          f"buffer-crossing WAL capacity {crossing_cap} != {limit}")

    setup = ["CREATE TABLE t (id BIGINT PRIMARY KEY, "
             "s VARCHAR(2000000));"]
    large_record = runner.run_helper("walcap-large", [
        "BEGIN;",
        "INSERT INTO t VALUES (1,'" + ("z" * 1500000) + "');",
        "COMMIT;",
        "SELECT id FROM t;",
    ], setup_lines=setup)
    large_cap = large_record["final"]["walcap_max"]
    check(large_cap == limit,
          f"large-record WAL capacity {large_cap} != {limit}")


def _near_budget_equality_case():
    rows = 10000
    dim = 382
    def category(i):
        return "c" + f"{i:031d}"
    vector = "[1" + ",0" * (dim - 1) + "]"
    setup = [
        f"CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(40), "
        f"v VECTOR({dim}));",
        "INSERT INTO t VALUES " + ",".join(
            f"({i},'{category(i)}','{vector}')"
            for i in range(1, rows + 1)) + ";",
    ]
    query = (f"SELECT id, L2_DISTANCE(v,'[{','.join(['0'] * dim)}]') AS d "
             f"FROM t WHERE category='{category(rows)}' ORDER BY d LIMIT 5;")
    return rows, setup, query


def test_equality_near_budget_construction_fallback(session, runner):
    if session.proc is not None:
        session.shutdown()
    rows, setup, query = _near_budget_equality_case()
    result = runner.run_helper("near-equality-budget", [query, "#state"],
                               setup_lines=setup)
    final = result["final"]
    check(final["eq_rejects"] >= 1,
          f"near-budget equality preflight was not exercised: {final}")
    check(final["eq_reject_need"] > final["eq_reject_budget"],
          f"sidecar need did not exceed remaining allowance: {final}")
    check(final["eq_order"] <= final["eq_reject_budget"],
          f"order allocation did not fit before sidecar rejection: {final}")
    check(final["valid"] == 0 and final["compact"] == 0,
          f"near-budget index failure did not clear atomically: {final}")
    data_dir = runner.work_root / "near-equality-budget" / "db"
    session = Session(runner.binary, data_dir,
                      runner.work_root / "near-equality-budget" / "query.log")
    try:
        session.start()
        response = session.ok(query)
        check(rows_equal(response["rows"], [[rows, 1.0]]), response)
    finally:
        if session.proc is not None:
            session.close()


def _near_cap_extension_case():
    rows = 60
    dim = 64970
    scalar_columns = 501
    columns = ", ".join(f"c{j} BIGINT" for j in range(1, scalar_columns + 1))
    vector = "[1" + ",0" * (dim - 1) + "]"
    setup = [
        f"CREATE TABLE t (id BIGINT PRIMARY KEY, {columns}, v VECTOR({dim}));",
        "INSERT INTO t VALUES " + ",".join(
            f"({i}, " + ", ".join(str(j * 1000 + i)
                                  for j in range(1, scalar_columns + 1)) +
            f", '{vector}')" for i in range(1, rows + 1)) + ";",
    ]
    zero = ",".join(["0"] * dim)
    first_conditions = " AND ".join(
        f"c{j}={j * 1000 + 1}" for j in range(1, 501))
    first = (f"SELECT id, L2_DISTANCE(v,'[{zero}]') AS d FROM t "
             f"WHERE {first_conditions} ORDER BY d LIMIT 5;")
    second = (f"SELECT id, L2_DISTANCE(v,'[{zero}]') AS d FROM t "
              f"WHERE c501={501000 + 1} ORDER BY d LIMIT 5;")
    return rows, setup, first, second


def test_extension_metadata_peak_fallback(session, runner):
    if session.proc is not None:
        session.shutdown()
    rows, setup, first, second = _near_cap_extension_case()
    result = runner.run_helper("near-extension-budget",
                               [first, "#state", second, "#state"],
                               setup_lines=setup)
    before = latest_step(result, 1)
    after = latest_step(result, 2)
    check(before["valid"] == 1 and before["scalars"] == 500,
          f"initial near-cap compact view missing: {before}")
    check(before["compact"] <= 16 * 1024 * 1024,
          f"initial compact view over budget: {before}")
    check(before["compact"] > 15 * 1024 * 1024,
          f"initial compact view is not near cap: {before}")
    check(after["ext_peak_rejects"] >= 1,
          f"extension peak admission was not exercised: {after}")
    check(after["ext_peak_need"] > after["ext_peak_budget"],
          f"extension predicted old+new peak did not exceed budget: {after}")
    check(after["valid"] == 1 and after["scalars"] == 500,
          f"failed extension did not preserve the old valid view: {after}")

    data_dir = runner.work_root / "near-extension-budget" / "db"
    session = Session(runner.binary, data_dir,
                      runner.work_root / "near-extension-budget" / "query.log")
    try:
        session.start()
        for sql in (first, second):
            response = session.ok(sql)
            check(rows_equal(response["rows"], [[1, 1.0]]), response)
    finally:
        if session.proc is not None:
            session.close()


def _write_requests(session, sqls, start_id=1):
    for index, sql in enumerate(sqls, start_id):
        response = session.request(sql)
        check(response["ok"] is True, response)


def _measured_io_session(runner, setup_session, name, sqls):
    (runner.work_root / name).mkdir(parents=True, exist_ok=True)
    env = runner._io_env(setup_session.data_dir.parent)
    session = Session(runner.binary, setup_session.data_dir,
                      runner.work_root / name / "stderr.log",
                      extra_env=env)
    session.start()
    try:
        _write_requests(session, sqls)
        session.shutdown()
    finally:
        if session.proc is not None:
            session.close()
    return json.loads((setup_session.data_dir.parent / "io-count.json").read_text())


def test_wal_logical_io_batches(session, runner):
    # The runner-provided session is deliberately unused; each measured
    # process opens a database prepared by a separate, unshimmed process so
    # only the INSERT commits are counted.
    if session.proc is not None:
        session.shutdown()
    rows = ",".join(f"({i},'x{i}')" for i in range(1, 101))
    setup = runner.new_session("wal-io-one-setup")
    setup.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(16));")
    setup.shutdown()
    one = _measured_io_session(runner, setup, "wal-io-one",
                               ["INSERT INTO t VALUES " + rows + ";"])
    check(one["pwrite"] == 1, f"one 100-row batch used {one}")
    check(one["fdatasync"] == 1, f"one commit did not use fdatasync: {one}")

    setup = runner.new_session("wal-io-many-setup")
    setup.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(16));")
    setup.shutdown()
    batches = []
    for batch in range(100):
        values = ",".join(
            f"({batch * 100 + i},'x{batch * 100 + i}')"
            for i in range(1, 101))
        batches.append("INSERT INTO t VALUES " + values + ";")
    many = _measured_io_session(runner, setup, "wal-io-many", batches)
    check(many["pwrite"] == 100, f"100 batching transactions used {many}")
    check(many["fdatasync"] == 100,
          f"100 batching commits did not use fdatasync: {many}")


test_wal_logical_io_batches.io_shim = True


TESTS = [
    test_duplicate_batch_and_failed_tx_continuation,
    test_explicit_tx_tombstone_reinsert,
    test_wal_large_transaction_sigkill,
    test_oversized_single_wal_record,
    test_fdatasync_and_partial_pwrite_faults,
    test_cleanup_failure_partial_pwrite_poisons,
    test_cleanup_fsync_failure_poisons,
    test_postings_candidate_pruning,
    test_postings_exact_ties_signed_pk,
    test_postings_mutation_tx_recovery,
    test_postings_extension_and_budget_lifetime,
    test_row_cache_compact_coexistence,
    test_wal_buffer_capacity_bounds,
    test_equality_near_budget_construction_fallback,
    test_extension_metadata_peak_fallback,
    test_parser_bit_compatibility_vs_v5,
    test_alias_labels_and_order_resolution,
    test_wal_logical_io_batches,
]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default="build/minivectordb")
    parser.add_argument("--work-dir", default=".validation/stage1-tests")
    parser.add_argument("--counter-helper",
                        default=".validation/stage1-counter-build/"
                                "stage1_counter_helper")
    parser.add_argument("--v5-reference",
                        default=".validation/kernel-next-baseline-v5/"
                                "minivectordb-docker-v5")
    parser.add_argument("--v5-dynamic", default=None)
    parser.add_argument("--filter", default=None)
    parser.add_argument("--skip-shims", action="store_true",
                        help="skip LD_PRELOAD fault and logical-I/O tests")
    args = parser.parse_args(argv)
    runner = Stage1Runner(args.binary, args.work_dir, args.counter_helper,
                          args.v5_reference, args.v5_dynamic)
    if not runner.binary.exists():
        print(f"binary not found: {runner.binary}", file=sys.stderr)
        return 2
    selected = list(TESTS)
    if args.filter:
        selected = [test for test in selected if args.filter in test.__name__]
        if not selected:
            print(f"no tests matched {args.filter!r}", file=sys.stderr)
            return 2
    if args.skip_shims or "asan" in str(runner.binary).lower():
        selected = [test for test in selected
                    if not getattr(test, "fault_injection", False)
                    and not getattr(test, "io_shim", False)]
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
