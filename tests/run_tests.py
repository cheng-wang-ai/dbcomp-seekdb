#!/usr/bin/env python3
"""Independent black-box tests for MiniVectorDB's JSONL process interface.

These tests do not read or modify the frozen upstream mysqltest/protocol_check
inputs.  Every test starts a real database process in a fresh directory under
the requested work directory and communicates only through stdin/stdout.
"""

import argparse
import json
import math
import os
import pathlib
import selectors
import shutil
import signal
import subprocess
import sys
import time
import traceback

READY = {"type": "ready"}


class TestFailure(AssertionError):
    pass


def check(condition, message):
    if not condition:
        raise TestFailure(message)


class Session:
    def __init__(self, binary, data_dir, log_path, extra_env=None):
        self.binary = str(binary)
        self.data_dir = pathlib.Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = pathlib.Path(log_path)
        self.extra_env = dict(extra_env or {})
        self.proc = None
        self.selector = None
        self.buffer = b""
        self.sequence = 0
        self.stderr_file = None

    def start(self):
        check(self.proc is None, "session already started")
        self.stderr_file = open(self.log_path, "ab", buffering=0)
        child_env = dict(os.environ)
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
        check(message == READY, f"expected active ready handshake, got {message!r}")

    def _read_json_line(self, timeout):
        deadline = time.monotonic() + timeout
        while b"\n" not in self.buffer:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TestFailure("timed out waiting for JSONL response")
            if not self.selector.select(remaining):
                raise TestFailure("timed out waiting for JSONL response")
            chunk = os.read(self.proc.stdout.fileno(), 65536)
            if not chunk:
                raise TestFailure("database exited before sending a response")
            self.buffer += chunk
        line, self.buffer = self.buffer.split(b"\n", 1)
        try:
            return json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise TestFailure(f"invalid JSON response {line[:200]!r}: {exc}") from exc

    def _write_request(self, request):
        data = (json.dumps(request, ensure_ascii=False, allow_nan=False) + "\n").encode()
        try:
            self.proc.stdin.write(data)
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise TestFailure(f"database stopped accepting requests: {exc}") from exc

    def request(self, sql=None, mode="exact", op="execute", ident=None, raw_id=None):
        self.sequence += 1
        request = {"id": self.sequence if ident is None and raw_id is None else (
            ident if raw_id is None else raw_id), "op": op}
        if sql is not None:
            request.update(sql=sql, search_mode=mode)
        self._write_request(request)
        response = self._read_json_line(10.0)
        check(isinstance(response, dict), f"response is not an object: {response!r}")
        check("id" in response, f"response has no id: {response!r}")
        if raw_id is not None:
            check(response["id"] == raw_id and type(response["id"]) is type(raw_id),
                  f"response id type/value mismatch: {response['id']!r} vs {raw_id!r}")
        else:
            check(response["id"] == request["id"] and
                  type(response["id"]) is type(request["id"]),
                  f"response id type/value mismatch: {response['id']!r} vs {request['id']!r}")
        check(type(response.get("ok")) is bool,
              f"response ok is not a JSON boolean: {response!r}")
        return response

    def ok(self, sql, mode="exact", affected=None):
        response = self.request(sql, mode)
        check(response["ok"] is True, f"statement failed unexpectedly: {response!r}")
        if affected is not None:
            check(response.get("affected_rows") == affected,
                  f"affected_rows {response.get('affected_rows')!r} != {affected!r}: {response!r}")
        return response

    def error(self, sql, mode="exact", expected_code=None):
        response = self.request(sql, mode)
        check(response["ok"] is False, f"statement should have failed: {response!r}")
        error = response.get("error")
        check(isinstance(error, dict), f"missing error object: {response!r}")
        code = error.get("code")
        check(isinstance(code, str) and code, f"missing non-empty error.code: {response!r}")
        if expected_code is not None:
            check(code == expected_code,
                  f"error.code {code!r} != {expected_code!r}: {response!r}")
        return response

    def select(self, sql, mode="exact", expected_columns=None, expected_rows=None):
        response = self.ok(sql, mode)
        check("columns" in response and isinstance(response["columns"], list),
              f"missing columns: {response!r}")
        check("rows" in response and isinstance(response["rows"], list),
              f"missing rows: {response!r}")
        if expected_columns is not None:
            check(response["columns"] == expected_columns,
                  f"columns {response['columns']!r} != {expected_columns!r}")
        if expected_rows is not None:
            check(rows_equal(response["rows"], expected_rows),
                  f"rows {response['rows']!r} != {expected_rows!r}")
        return response

    def shutdown(self):
        check(self.proc is not None, "session is not running")
        response = self.request(op="shutdown")
        check(response.get("ok") is True, f"shutdown failed: {response!r}")
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        try:
            returncode = self.proc.wait(timeout=10.0)
        except subprocess.TimeoutExpired as exc:
            raise TestFailure("database did not exit after shutdown") from exc
        extra = self.buffer
        while self.selector.select(0.1):
            chunk = os.read(self.proc.stdout.fileno(), 65536)
            if not chunk:
                break
            extra += chunk
        check(extra == b"", f"extra stdout after shutdown: {extra[:200]!r}")
        check(returncode == 0, f"database exited with code {returncode} after shutdown")
        self.selector.close()
        self.selector = None
        self.proc.stdout.close()
        self.stderr_file.close()
        self.stderr_file = None
        self.proc = None

    def kill(self):
        check(self.proc is not None, "session is not running")
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.proc.wait(timeout=10.0)
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        self.proc.stdout.close()
        self.stderr_file.close()
        self.selector.close()
        self.selector = None
        self.stderr_file = None
        self.proc = None

    def close(self):
        if self.proc is not None:
            self.kill()


def rows_equal(actual, expected):
    if len(actual) != len(expected):
        return False
    for a, b in zip(actual, expected):
        if len(a) != len(b):
            return False
        for x, y in zip(a, b):
            if isinstance(y, float):
                if not (type(x) in (int, float) and math.isfinite(x) and
                        math.isclose(x, y, abs_tol=1e-5, rel_tol=1e-5)):
                    return False
            elif type(x) is not type(y) or x != y:
                return False
    return True


class Runner:
    def __init__(self, binary, work_root):
        self.binary = pathlib.Path(binary).resolve()
        self.work_root = pathlib.Path(work_root).resolve()
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.results = []

    def ensure_fault_so(self):
        source = pathlib.Path(__file__).with_name("fault_inject.c")
        fault_dir = self.work_root / "_fault"
        fault_dir.mkdir(parents=True, exist_ok=True)
        library = fault_dir / "fault_inject.so"
        if (library.exists() and source.exists() and
                library.stat().st_mtime >= source.stat().st_mtime):
            return library
        compiler = shutil.which("cc") or shutil.which("gcc")
        if not compiler:
            raise TestFailure("no C compiler available for fault-injection shim")
        result = subprocess.run(
            [compiler, "-shared", "-fPIC", "-O2", "-o", str(library),
             str(source), "-ldl"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            timeout=30)
        if result.returncode != 0:
            raise TestFailure(
                "failed to build fault-injection shim: " +
                (result.stderr or result.stdout)[-1000:])
        return library

    def session(self, test_name, tag="", extra_env=None):
        stem = test_name + (("-" + tag) if tag else "")
        base = self.work_root / test_name / (tag or "db")
        if base.exists():
            shutil.rmtree(base)
        base.mkdir(parents=True, exist_ok=True)
        log = self.work_root / test_name / (tag or "db") / "stderr.log"
        session = Session(self.binary, base, log, extra_env=extra_env)
        session.start()
        return session

    def run(self, name, func):
        start = time.monotonic()
        session = None
        try:
            extra_env = None
            if getattr(func, "fault_injection", False):
                library = self.ensure_fault_so()
                base = self.work_root / name
                extra_env = {
                    "LD_PRELOAD": str(library),
                    "MVDB_FSYNC_TRIGGER": str(base / "fsync.trigger"),
                    "MVDB_FTRUNCATE_TRIGGER": str(base / "ftruncate.trigger"),
                }
            session = self.session(name, extra_env=extra_env)
            func(session, self)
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
        duration = time.monotonic() - start
        self.results.append({
            "name": name,
            "status": status,
            "message": message,
            "duration_ms": round(duration * 1000),
        })
        print(f"{name}: {status}" + (f" ({message})" if message else ""), flush=True)
        return status == "PASS"


def make_table(session):
    session.ok("CREATE TABLE docs (id BIGINT PRIMARY KEY, category VARCHAR(8), "
               "content VARCHAR(16), embedding VECTOR(2));")


def insert_base(session):
    session.ok("INSERT INTO docs VALUES "
               "(3,'乙','三','[0,2]'),(1,'甲','一','[0,0]'),(2,'甲','二','[1,0]');",
               affected=3)


def test_protocol_ids(session, runner):
    session.ok("CREATE TABLE docs (id BIGINT PRIMARY KEY, content VARCHAR(16));")
    session.ok("INSERT INTO docs VALUES (1, '你好');")
    response = session.request("SELECT id, content FROM docs ORDER BY id;", ident=42)
    check(response["id"] == 42 and type(response["id"]) is int, response)
    response = session.request("SELECT id FROM docs ORDER BY id;", raw_id="string-id")
    check(response["id"] == "string-id" and type(response["id"]) is str, response)
    response = session.request("SELECT id FROM docs ORDER BY id;", raw_id=12.5)
    check(response["id"] == 12.5 and type(response["id"]) is float, response)
    response = session.request("SELECT id FROM docs ORDER BY id;", raw_id=True)
    check(response["id"] is True and type(response["id"]) is bool, response)
    session.select("SELECT id FROM docs WHERE id = 999;",
                   expected_columns=["id"], expected_rows=[])
    session.error("ALTER TABLE docs ADD extra BIGINT;", expected_code="unsupported_sql")
    session.ok("INSERT INTO docs VALUES (2, 'still alive');", affected=1)
    session.select("SELECT id FROM docs ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[1], [2]])


def test_bigint_boundaries(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, value BIGINT);")
    session.ok("INSERT INTO t VALUES (-9223372036854775808, 9223372036854775807),"
               "(9223372036854775807, -9223372036854775808);", affected=2)
    session.select("SELECT id, value FROM t ORDER BY id;",
                   expected_columns=["id", "value"],
                   expected_rows=[[-9223372036854775808, 9223372036854775807],
                                  [9223372036854775807, -9223372036854775808]])
    session.error("INSERT INTO t VALUES (9223372036854775808, 0);")
    session.error("INSERT INTO t VALUES (0, -9223372036854775809);")
    session.error("UPDATE t SET value = 9223372036854775808 WHERE id = 0;")
    session.select("SELECT id FROM t ORDER BY id;",
                   expected_columns=["id"],
                   expected_rows=[[-9223372036854775808], [9223372036854775807]])
    session.ok("UPDATE t SET value = -9223372036854775808 WHERE id = -9223372036854775808;",
               affected=1)
    session.select("SELECT value FROM t WHERE id = -9223372036854775808;",
                   expected_columns=["value"],
                   expected_rows=[[-9223372036854775808]])
    session.ok("INSERT INTO t VALUES (0, 9007199254740993);", affected=1)
    session.select("SELECT value FROM t WHERE id = 0;",
                   expected_columns=["value"], expected_rows=[[9007199254740993]])


def test_unicode(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(3));")
    session.ok("INSERT INTO t VALUES (1,'a'),(2,'z'),(3,'é'),(4,'中'),(5,'😀好中');",
               affected=5)
    session.error("INSERT INTO t VALUES (6,'abcd');", expected_code="value_too_long")
    session.select("SELECT s FROM t WHERE id = 5;",
                   expected_columns=["s"], expected_rows=[["😀好中"]])
    session.select("SELECT id, s FROM t ORDER BY s;",
                   expected_columns=["id", "s"],
                   expected_rows=[[1, "a"], [2, "z"], [3, "é"], [4, "中"], [5, "😀好中"]])
    session.select("SELECT id FROM t WHERE s > 'z' ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[3], [4], [5]])
    session.select("SELECT id FROM t WHERE s = '😀好中';",
                   expected_columns=["id"], expected_rows=[[5]])
    session.ok("UPDATE t SET s = '中文' WHERE id = 4;", affected=1)
    session.select("SELECT s FROM t WHERE id = 4;",
                   expected_columns=["s"], expected_rows=[["中文"]])


def test_vectors(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, v VECTOR(2));")
    session.ok("INSERT INTO t VALUES (1,'[16777217,0]');", affected=1)
    response = session.select("SELECT v FROM t WHERE id = 1;")
    session.select("SELECT id, L2_DISTANCE(v, '[16777216,0]') AS d FROM t WHERE id = 1;",
                   expected_columns=["id", "d"], expected_rows=[[1, 0.0]])
    check(math.isfinite(response["rows"][0][0][0]), response)
    check(response["rows"][0][0][0] == 16777216.0, response)
    for bad in ["[NaN,0]", "[Infinity,0]", "[-inf,0]", "[1e39,0]", "[0]",
                "[1,2,3]", "[]", "not a vector"]:
        session.error(f"INSERT INTO t VALUES (2,'{bad}');")
    session.select("SELECT id FROM t ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[1]])
    session.error("SELECT L2_DISTANCE(v, '[NaN,0]') FROM t;")
    session.error("SELECT L2_DISTANCE(v, '[1]') FROM t;")
    session.ok("INSERT INTO t VALUES (2,'[3.4e38,-3.4e38]');", affected=1)
    response = session.select(
        "SELECT id, L2_DISTANCE(v, '[-3.4e38,3.4e38]') AS d FROM t WHERE id = 2;")
    distance = response["rows"][0][1]
    check(isinstance(distance, (int, float)) and math.isfinite(distance) and distance > 0,
          f"non-finite or invalid distance: {response}")
    session.ok("UPDATE t SET v = '[1.25,-2.5]' WHERE id = 2;", affected=1)
    session.select("SELECT id, L2_DISTANCE(v, '[0,0]') AS d FROM t WHERE id = 2;",
                   expected_columns=["id", "d"], expected_rows=[[2, math.sqrt(1.25**2 + 2.5**2)]])
    session.select("SELECT v FROM t WHERE id = 2;",
                   expected_columns=["v"])


def test_insert_column_lists(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(4), n BIGINT, v VECTOR(2));")
    session.ok("INSERT INTO t (v, s, id, n) VALUES "
               "('[0,0]','aa',1,10),('[1,1]','bb',2,20);", affected=2)
    session.select("SELECT * FROM t ORDER BY id;",
                   expected_columns=["id", "s", "n", "v"],
                   expected_rows=[[1, "aa", 10, [0.0, 0.0]],
                                  [2, "bb", 20, [1.0, 1.0]]])
    session.error("INSERT INTO t (id, s, n) VALUES (3,'cc',30);",
                  expected_code="missing_column")
    session.error("INSERT INTO t (id, id, s, n, v) VALUES (3,4,'cc',30,'[0,0]');",
                  expected_code="duplicate_column")
    session.error("INSERT INTO t (id, s, n, v) VALUES (3,'cc',30);")
    session.error("INSERT INTO t (id, s, n, v) VALUES (3,'cc',30,'[0,0]',99);")
    session.error("INSERT INTO t VALUES (3,'cc',30,'[0,0]'),(3,'dup',40,'[0,0]');",
                  expected_code="duplicate_key")
    session.select("SELECT id FROM t ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[1], [2]])
    session.ok("INSERT INTO t (id, s, n, v) VALUES (3,'cc',30,'[0,0]');", affected=1)
    session.select("SELECT id FROM t ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[1], [2], [3]])


def test_insert_batch_atomic(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, v VARCHAR(8), vec VECTOR(2));")
    session.ok("INSERT INTO t VALUES (1,'one','[0,0]');", affected=1)
    session.error("INSERT INTO t VALUES (2,'two','[0,0]'),(1,'dup','[0,0]');",
                  expected_code="duplicate_key")
    session.select("SELECT id FROM t ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[1]])
    session.error("INSERT INTO t VALUES (2,'two','[0,0]'),(3,'bad','[0]');",
                  expected_code="dimension_mismatch")
    session.select("SELECT id FROM t ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[1]])
    session.ok("INSERT INTO t VALUES (2,'two','[0,0]'),(3,'three','[1,1]');", affected=2)
    session.select("SELECT id FROM t ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[1], [2], [3]])


def test_update_atomic(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, n BIGINT, s VARCHAR(3), v VECTOR(2));")
    session.ok("INSERT INTO t VALUES (1,10,'aa','[0,0]'),(2,20,'bb','[1,0]'),(3,30,'cc','[0,1]');",
               affected=3)
    original = [[1, 10, "aa"], [2, 20, "bb"], [3, 30, "cc"]]
    session.error("UPDATE t SET id = 9 WHERE id = 1;", expected_code="unsupported_primary_key_update")
    session.error("UPDATE t SET n = 9223372036854775808 WHERE id >= 1;")
    session.error("UPDATE t SET s = 'toolong' WHERE id >= 1;", expected_code="value_too_long")
    session.error("UPDATE t SET v = '[1]' WHERE id >= 1;", expected_code="dimension_mismatch")
    session.select("SELECT id, n, s FROM t ORDER BY id;",
                   expected_columns=["id", "n", "s"], expected_rows=original)
    session.error("UPDATE t SET n = n WHERE id = 1;")
    session.select("SELECT id, n, s FROM t ORDER BY id;",
                   expected_columns=["id", "n", "s"], expected_rows=original)
    session.ok("UPDATE t SET n = -5, s = '好', v = '[3,4]' WHERE id >= 2;", affected=2)
    session.select("SELECT id, n, s FROM t ORDER BY id;",
                   expected_columns=["id", "n", "s"],
                   expected_rows=[[1, 10, "aa"], [2, -5, "好"], [3, -5, "好"]])
    session.select("SELECT id, L2_DISTANCE(v, '[0,0]') AS d FROM t WHERE id = 2;",
                   expected_columns=["id", "d"], expected_rows=[[2, 5.0]])


def test_tx_failure_continue(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(8), v VECTOR(2));")
    session.ok("INSERT INTO t VALUES (1,'one','[0,0]');", affected=1)
    session.ok("BEGIN;")
    session.ok("UPDATE t SET s = 'kept' WHERE id = 1;", affected=1)
    session.error("INSERT INTO t VALUES (2,'two','[0,0]'),(1,'dup','[0,0]');",
                  expected_code="duplicate_key")
    session.select("SELECT id, s FROM t ORDER BY id;",
                   expected_columns=["id", "s"], expected_rows=[[1, "kept"]])
    session.ok("COMMIT;")
    session.select("SELECT id, s FROM t ORDER BY id;",
                   expected_columns=["id", "s"], expected_rows=[[1, "kept"]])
    session.kill()
    session.start()
    session.select("SELECT id, s FROM t ORDER BY id;",
                   expected_columns=["id", "s"], expected_rows=[[1, "kept"]])
    session.ok("BEGIN;")
    session.ok("INSERT INTO t VALUES (2,'two','[1,1]');", affected=1)
    session.error("UPDATE t SET v = '[1]' WHERE id = 2;", expected_code="dimension_mismatch")
    session.ok("INSERT INTO t VALUES (3,'three','[2,2]');", affected=1)
    session.select("SELECT id FROM t ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[1], [2], [3]])
    session.ok("ROLLBACK;")
    session.select("SELECT id FROM t ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[1]])
    session.ok("BEGIN;")
    session.ok("INSERT INTO t VALUES (4,'four','[3,3]');", affected=1)
    session.ok("COMMIT;")
    session.kill()
    session.start()
    session.select("SELECT id FROM t ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[1], [4]])


def test_crash_recovery(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(16));")
    session.ok("INSERT INTO t VALUES (1,'committed');", affected=1)
    session.ok("BEGIN;")
    session.ok("INSERT INTO t VALUES (2,'uncommitted');", affected=1)
    session.select("SELECT id FROM t ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[1], [2]])
    session.kill()
    session.start()
    session.select("SELECT id, s FROM t ORDER BY id;",
                   expected_columns=["id", "s"], expected_rows=[[1, "committed"]])
    session.ok("BEGIN;")
    session.ok("UPDATE t SET s = 'committed-two' WHERE id = 1;", affected=1)
    session.ok("INSERT INTO t VALUES (3,'committed-three');", affected=1)
    session.ok("COMMIT;")
    session.kill()
    session.start()
    session.select("SELECT id, s FROM t ORDER BY id;",
                   expected_columns=["id", "s"],
                   expected_rows=[[1, "committed-two"], [3, "committed-three"]])
    session.ok("BEGIN;")
    session.ok("DELETE FROM t WHERE id = 1;", affected=1)
    session.kill()
    session.start()
    session.select("SELECT id FROM t ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[1], [3]])


def test_torn_tail(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(8));")
    session.ok("INSERT INTO t VALUES (1,'one');", affected=1)
    session.shutdown()
    log = session.data_dir / "minivectordb.log"
    size_before = log.stat().st_size
    with open(log, "ab") as handle:
        handle.write(b"\x00\xffpartial record without a commit marker")
    check(log.stat().st_size > size_before, "failed to append torn tail")
    session.start()
    session.select("SELECT id, s FROM t ORDER BY id;",
                   expected_columns=["id", "s"], expected_rows=[[1, "one"]])
    check(log.stat().st_size == size_before,
          f"recovery did not truncate torn tail: {log.stat().st_size} != {size_before}")
    session.shutdown()
    with open(log, "ab") as handle:
        handle.write(b"MVL1partial")
    session.start()
    session.select("SELECT id FROM t ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[1]])
    session.shutdown()
    # Removing even one byte of the last commit record makes that transaction
    # unconfirmed.  The table definition (an earlier commit) must survive.
    with open(log, "r+b") as handle:
        handle.truncate(log.stat().st_size - 1)
    session.start()
    response = session.select("SELECT id FROM t ORDER BY id;",
                              expected_columns=["id"], expected_rows=[])
    check(response["rows"] == [], response)
    session.shutdown()
    session.start()
    session.select("SELECT id FROM t ORDER BY id;",
                   expected_columns=["id"], expected_rows=[])


def test_query_ordering(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, a BIGINT, b VARCHAR(4));")
    session.ok("INSERT INTO t VALUES "
               "(5,1,'d'),(1,2,'c'),(4,1,'c'),(2,2,'a'),(3,1,'a');", affected=5)
    session.select("SELECT id FROM t ORDER BY a, b;",
                   expected_columns=["id"], expected_rows=[[3], [4], [5], [2], [1]])
    session.select("SELECT id FROM t ORDER BY a DESC LIMIT 3;",
                   expected_columns=["id"], expected_rows=[[1], [2], [3]])
    session.select("SELECT id, a AS x FROM t ORDER BY x DESC, id ASC LIMIT 2;",
                   expected_columns=["id", "x"], expected_rows=[[1, 2], [2, 2]])
    session.select("SELECT * FROM t WHERE id >= 2 AND a = 1 ORDER BY id DESC;",
                   expected_columns=["id", "a", "b"],
                   expected_rows=[[5, 1, "d"], [4, 1, "c"], [3, 1, "a"]])
    response = session.ok("SELECT id FROM t LIMIT 2;")
    check(len(response["rows"]) == 2, response)
    session.select("SELECT id FROM t LIMIT 0;",
                   expected_columns=["id"], expected_rows=[])
    session.select("SELECT id FROM t WHERE 2 <= id AND id < 4 ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[2], [3]])


def test_vector_index_and_tx(session, runner):
    make_table(session)
    insert_base(session)
    session.ok("CREATE VECTOR INDEX docs_vec ON docs(embedding);")
    session.error("CREATE VECTOR INDEX docs_vec ON docs(embedding);",
                  expected_code="index_exists")
    session.error("CREATE VECTOR INDEX bad ON docs(category);")
    session.select("SELECT id, L2_DISTANCE(embedding, '[0,0]') AS distance "
                   "FROM docs WHERE category = '甲' ORDER BY distance LIMIT 1;",
                   expected_columns=["id", "distance"], expected_rows=[[1, 0.0]])
    session.select("SELECT id, L2_DISTANCE(embedding, '[0,0]') AS distance "
                   "FROM docs WHERE category = '甲' ORDER BY distance LIMIT 9;",
                   expected_columns=["id", "distance"], expected_rows=[[1, 0.0], [2, 1.0]])
    session.select("SELECT id, L2_DISTANCE(embedding, '[0,0]') AS distance "
                   "FROM docs WHERE category = 'absent' ORDER BY distance LIMIT 9;",
                   expected_columns=["id", "distance"], expected_rows=[])
    session.select("SELECT id, L2_DISTANCE(embedding, '[0,0]') AS distance "
                   "FROM docs WHERE category = '乙' ORDER BY distance LIMIT 1;",
                   expected_columns=["id", "distance"], expected_rows=[[3, 2.0]])
    # Read-your-writes and rollback under an existing vector index.
    session.ok("BEGIN;")
    session.ok("UPDATE docs SET embedding = '[9,9]' WHERE id = 1;", affected=1)
    session.ok("DELETE FROM docs WHERE id = 2;", affected=1)
    session.ok("INSERT INTO docs VALUES (10,'甲','十','[0,0]');", affected=1)
    session.select("SELECT id FROM docs ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[1], [3], [10]])
    session.select("SELECT id, L2_DISTANCE(embedding, '[0,0]') AS distance "
                   "FROM docs ORDER BY distance LIMIT 2;",
                   expected_columns=["id", "distance"], expected_rows=[[10, 0.0], [3, 2.0]])
    session.ok("ROLLBACK;")
    session.select("SELECT id FROM docs ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[1], [2], [3]])
    session.select("SELECT id, L2_DISTANCE(embedding, '[0,0]') AS distance "
                   "FROM docs ORDER BY distance LIMIT 3;",
                   expected_columns=["id", "distance"],
                   expected_rows=[[1, 0.0], [2, 1.0], [3, 2.0]])
    session.ok("BEGIN;")
    session.ok("UPDATE docs SET embedding = '[3,4]' WHERE id = 1;", affected=1)
    session.ok("DELETE FROM docs WHERE id = 2;", affected=1)
    session.ok("INSERT INTO docs VALUES (4,'甲','四','[0,0]');", affected=1)
    session.ok("COMMIT;")
    expected = [[4, 0.0], [3, 2.0], [1, 5.0]]
    session.select("SELECT id, L2_DISTANCE(embedding, '[0,0]') AS distance "
                   "FROM docs ORDER BY distance LIMIT 10;",
                   expected_columns=["id", "distance"], expected_rows=expected)
    session.select("SELECT id, L2_DISTANCE(embedding, '[0,0]') AS distance "
                   "FROM docs ORDER BY distance LIMIT 10;", mode="ann",
                   expected_columns=["id", "distance"], expected_rows=expected)
    session.kill()
    session.start()
    session.select("SELECT id, L2_DISTANCE(embedding, '[0,0]') AS distance "
                   "FROM docs ORDER BY distance LIMIT 10;",
                   expected_columns=["id", "distance"], expected_rows=expected)
    session.select("SELECT id, L2_DISTANCE(embedding, '[0,0]') AS distance "
                   "FROM docs ORDER BY distance LIMIT 10;", mode="ann",
                   expected_columns=["id", "distance"], expected_rows=expected)


def test_unsupported_and_qualifiers(session, runner):
    session.ok("CREATE TABLE docs (id BIGINT PRIMARY KEY, content VARCHAR(16));")
    session.ok("INSERT INTO docs VALUES (1,'original');", affected=1)
    session.error("ALTER TABLE docs ADD extra BIGINT;", expected_code="unsupported_sql")
    session.error("DELETE FROM docs WHERE other.id = 1;", expected_code="unsupported_sql")
    session.select("SELECT id, content FROM docs;",
                   expected_columns=["id", "content"], expected_rows=[[1, "original"]])
    session.error("UPDATE docs SET content = 'x' WHERE other.id = 1;",
                  expected_code="unsupported_sql")
    session.error("SELECT other.id FROM docs;", expected_code="unsupported_sql")
    session.error("SELECT docs.* FROM docs;", expected_code="unsupported_sql")
    session.error("UPDATE docs SET id = 2 WHERE id = 1;",
                  expected_code="unsupported_primary_key_update")
    session.error("CREATE TABLE bad (id BIGINT PRIMARY KEY,);")
    session.error("SELECT * FROM bad;", expected_code="table_not_found")
    session.error("CREATE TABLE bad2 (id BIGINT PRIMARY KEY, x BIGINT,,);")
    session.error("INSERT INTO docs VALUES (2, NULL);", expected_code="unsupported_sql")
    session.error("SELECT COUNT(*) FROM docs;", expected_code="unsupported_sql")
    session.error("SELECT id FROM docs JOIN other ON docs.id = other.id;",
                  expected_code="unsupported_sql")
    session.error("SELECT id FROM (SELECT id FROM docs) x;")
    session.error("SELECT id FROM docs ORDER BY other.id;", expected_code="unsupported_sql")
    session.error("SELECT id FROM docs; SELECT id FROM docs;", expected_code="unsupported_sql")
    session.error("CREATE VECTOR INDEX idx ON docs(content);")
    session.select("SELECT id, content FROM docs;",
                   expected_columns=["id", "content"], expected_rows=[[1, "original"]])
    session.ok("INSERT INTO docs VALUES (2,'still works');", affected=1)
    session.select("SELECT id FROM docs ORDER BY id;",
                   expected_columns=["id"], expected_rows=[[1], [2]])


def test_shutdown_rollback(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(8));")
    session.ok("INSERT INTO t VALUES (1,'one'),(2,'two');", affected=2)
    session.ok("BEGIN;")
    session.ok("DELETE FROM t WHERE id >= 1;", affected=2)
    session.shutdown()
    session.start()
    session.select("SELECT id, s FROM t ORDER BY id;",
                   expected_columns=["id", "s"], expected_rows=[[1, "one"], [2, "two"]])


def test_multitable_transaction(session, runner):
    session.ok("CREATE TABLE a (id BIGINT PRIMARY KEY, s VARCHAR(8));")
    session.ok("CREATE TABLE b (id BIGINT PRIMARY KEY, n BIGINT);")
    session.ok("BEGIN;")
    session.ok("INSERT INTO a VALUES (1,'a');", affected=1)
    session.ok("INSERT INTO b VALUES (1,10);", affected=1)
    session.select("SELECT id FROM a;", expected_columns=["id"], expected_rows=[[1]])
    session.select("SELECT id FROM b;", expected_columns=["id"], expected_rows=[[1]])
    session.ok("COMMIT;")
    session.kill()
    session.start()
    session.select("SELECT id FROM a;", expected_columns=["id"], expected_rows=[[1]])
    session.select("SELECT id FROM b;", expected_columns=["id"], expected_rows=[[1]])
    session.ok("BEGIN;")
    session.ok("DELETE FROM a;", affected=1)
    session.ok("UPDATE b SET n = 20 WHERE id = 1;", affected=1)
    session.ok("ROLLBACK;")
    session.select("SELECT id FROM a;", expected_columns=["id"], expected_rows=[[1]])
    session.select("SELECT n FROM b WHERE id = 1;",
                   expected_columns=["n"], expected_rows=[[10]])


def test_larger_table_scan(session, runner):
    dim = 32
    rows = 1500
    session.ok(f"CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), v VECTOR({dim}));")
    values = []
    expected_source = []
    for i in range(1, rows + 1):
        components = [float((i * (j + 3)) % 5) for j in range(dim)]
        category = "keep" if i % 2 == 0 else "skip"
        vector_text = "[" + ",".join(str(int(x)) for x in components) + "]"
        values.append(f"({i},'{category}','{vector_text}')")
        if category == "keep":
            distance = math.sqrt(sum(x * x for x in components))
            expected_source.append((distance, i))
    session.ok("INSERT INTO t VALUES " + ",".join(values) + ";", affected=rows)
    expected_source.sort(key=lambda item: (item[0], item[1]))
    expected = [[pk, dist] for dist, pk in expected_source[:10]]
    sql = ("SELECT id, L2_DISTANCE(v, '[0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,"
           "0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0]') AS d "
           "FROM t WHERE category = 'keep' ORDER BY d LIMIT 10;")
    session.select(sql, expected_columns=["id", "d"], expected_rows=expected)
    session.select(sql, mode="ann", expected_columns=["id", "d"], expected_rows=expected)
    response = session.ok("SELECT id FROM t WHERE category = 'skip' LIMIT 7;")
    check(len(response["rows"]) == 7, response)
    session.kill()
    session.start()
    session.select(sql, expected_columns=["id", "d"], expected_rows=expected)
    session.select(sql, mode="ann", expected_columns=["id", "d"], expected_rows=expected)
    session.select("SELECT id FROM t ORDER BY id LIMIT 1;",
                   expected_columns=["id"], expected_rows=[[1]])


def test_crash_during_commit(session, runner):
    dim = 16
    bulk = 20000
    session.ok(f"CREATE TABLE t (id BIGINT PRIMARY KEY, v VECTOR({dim}));")
    session.ok("INSERT INTO t VALUES (1,'[1,1,1,1,1,1,1,1,1,1,1,1,1,1,1,1]');", affected=1)
    values = []
    for i in range(1000, 1000 + bulk):
        vector_text = "[" + ",".join(str((i + j) % 7) for j in range(dim)) + "]"
        values.append(f"({i},'{vector_text}')")
    sql = "INSERT INTO t VALUES " + ",".join(values) + ";"
    session.sequence += 1
    session._write_request({
        "id": session.sequence,
        "op": "execute",
        "sql": sql,
        "search_mode": "exact",
    })
    time.sleep(0.02)
    session.kill()
    session.start()
    response = session.ok("SELECT id FROM t WHERE id >= 1000;")
    count = len(response["rows"])
    check(count in (0, bulk), f"partial bulk transaction survived recovery: {count}")
    baseline = session.select("SELECT id FROM t WHERE id = 1;",
                              expected_columns=["id"], expected_rows=[[1]])
    check(baseline["rows"] == [[1]], baseline)
    if count:
        ids = [row[0] for row in response["rows"]]
        check(len(set(ids)) == bulk, "duplicate ids after recovery")
        check(min(ids) == 1000 and max(ids) == 1000 + bulk - 1,
              "bulk committed with missing boundary ids")
    session.ok("INSERT INTO t VALUES (999999,'[0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0]');",
               affected=1)
    session.select("SELECT id FROM t WHERE id = 999999;",
                   expected_columns=["id"], expected_rows=[[999999]])
    session.kill()
    session.start()
    session.select("SELECT id FROM t WHERE id = 999999;",
                   expected_columns=["id"], expected_rows=[[999999]])


def test_table_column_bound(session, runner):
    max_columns = 4096
    columns = ["id BIGINT PRIMARY KEY"]
    columns.extend(f"c{i} BIGINT" for i in range(max_columns - 1))
    session.ok("CREATE TABLE big (" + ",".join(columns) + ");")
    session.select("SELECT id FROM big;", expected_columns=["id"], expected_rows=[])
    session.shutdown()
    session.start()
    session.select("SELECT id FROM big;", expected_columns=["id"], expected_rows=[])
    too_many = ["id BIGINT PRIMARY KEY"]
    too_many.extend(f"d{i} BIGINT" for i in range(max_columns))
    session.error("CREATE TABLE too_big (" + ",".join(too_many) + ");")
    session.error("SELECT id FROM too_big;", expected_code="table_not_found")
    session.shutdown()
    session.start()
    session.select("SELECT id FROM big;", expected_columns=["id"], expected_rows=[])
    session.error("SELECT id FROM too_big;", expected_code="table_not_found")


def test_wal_cleanup_fault(session, runner):
    session.ok("CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(8));")
    session.ok("INSERT INTO t VALUES (1,'base');", affected=1)
    base = session.data_dir.parent
    fsync_trigger = base / "fsync.trigger"
    ftruncate_trigger = base / "ftruncate.trigger"
    fsync_trigger.write_text("armed\n")
    ftruncate_trigger.write_text("armed\n")
    response = session.error("INSERT INTO t VALUES (2,'a'),(3,'b');")
    check(response["error"]["code"] == "storage_error", response)
    # A failed cleanup must poison the handle: the next statement must not
    # write against an unremoved WAL tail.
    response = session.error("SELECT id FROM t ORDER BY id;")
    check(response["error"]["code"] == "storage_error", response)
    session.kill()
    fsync_trigger.unlink(missing_ok=True)
    ftruncate_trigger.unlink(missing_ok=True)
    # Restart without the fault shim.  The previously confirmed row must
    # survive; a failed, unconfirmed autocommit transaction may be complete or
    # absent, but the two rows from that transaction must never be partial.
    session.extra_env = {}
    session.start()
    rows = session.ok("SELECT id FROM t ORDER BY id;")["rows"]
    ids = [row[0] for row in rows]
    check(1 in ids, rows)
    check((2 in ids) == (3 in ids), f"partial failed transaction visible: {rows}")
    session.ok("INSERT INTO t VALUES (4,'after');", affected=1)
    session.select("SELECT id FROM t WHERE id = 4;",
                   expected_columns=["id"], expected_rows=[[4]])
    session.kill()
    session.start()
    session.select("SELECT id FROM t WHERE id = 4;",
                   expected_columns=["id"], expected_rows=[[4]])


test_wal_cleanup_fault.fault_injection = True


TESTS = [
    test_protocol_ids,
    test_bigint_boundaries,
    test_unicode,
    test_vectors,
    test_insert_column_lists,
    test_insert_batch_atomic,
    test_update_atomic,
    test_tx_failure_continue,
    test_crash_recovery,
    test_torn_tail,
    test_query_ordering,
    test_vector_index_and_tx,
    test_unsupported_and_qualifiers,
    test_shutdown_rollback,
    test_multitable_transaction,
    test_larger_table_scan,
    test_crash_during_commit,
    test_table_column_bound,
    test_wal_cleanup_fault,
]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default="build/minivectordb")
    parser.add_argument("--work-dir", default=".validation/tests")
    parser.add_argument("--filter", default=None)
    args = parser.parse_args(argv)
    runner = Runner(args.binary, args.work_dir)
    if not runner.binary.exists():
        print(f"binary not found: {runner.binary}", file=sys.stderr)
        return 2
    selected = TESTS
    if args.filter:
        selected = [test for test in TESTS if args.filter in test.__name__]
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
    }
    (runner.work_root / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    print(f"summary: {runner.work_root / 'summary.json'}", flush=True)
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
