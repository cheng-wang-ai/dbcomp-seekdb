#!/usr/bin/env python3
"""Stage8 bounded row I/O, sequential recovery and stdin EINTR regressions.

The functional fixtures always drive the binary passed with ``--binary``.  The
native I/O counters live only in the existing test-only counter build, so the
counter proof is explicitly labelled as instrumented evidence from
``--stage1-counter-helper``.  The stdin EINTR branch is exercised against a
specially linked executable passed with ``--eintr-binary``; an actual frozen
static production ELF has no synthetic trigger and is reported as skipped when
``--actual-bounded`` is supplied.

Nothing in this file runs while source is being edited.
"""

import argparse
import hashlib
import json
import os
import pathlib
import shutil
import struct
import subprocess
import sys
import traceback
import zlib

from run_tests import Session, TestFailure, check

MAGIC = 0x314C564D
MAX_PAYLOAD = 128 * 1024 * 1024
HEADER_SIZE = 24
HEADER_STRUCT = struct.Struct("<IIQII")
RECORD_TABLE = 1
RECORD_INDEX = 2
RECORD_ROW_PUT = 3
RECORD_ROW_DELETE = 4
RECORD_COMMIT = 5
VALID_RECORD_TYPES = {
    RECORD_TABLE, RECORD_INDEX, RECORD_ROW_PUT, RECORD_ROW_DELETE,
    RECORD_COMMIT,
}
WINDOW = 256 * 1024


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
    rowreads = []
    for line in stdout.splitlines():
        if line.startswith("STEP "):
            steps.append(parse_fields(line))
        elif line.startswith("STATE "):
            states.append(parse_fields(line))
        elif line.startswith("ROWREAD "):
            fields = parse_fields(line)
            fields["status"] = line.split()[1] if len(line.split()) > 1 else ""
            rowreads.append(fields)
    return {
        "steps": steps,
        "states": states,
        "rowreads": rowreads,
        "stdout": stdout,
    }


def read_wal(path):
    data = path.read_bytes()
    records = []
    offset = 0
    while offset + HEADER_SIZE <= len(data):
        magic, rtype, txid, payload_length, crc = HEADER_STRUCT.unpack_from(
            data, offset)
        if magic != MAGIC or rtype not in VALID_RECORD_TYPES:
            break
        if payload_length > MAX_PAYLOAD:
            break
        end = offset + HEADER_SIZE + payload_length
        if end > len(data):
            break
        records.append({
            "offset": offset,
            "type": rtype,
            "txid": txid,
            "payload_length": payload_length,
            "crc": crc,
            "payload": data[offset + HEADER_SIZE:end],
            "end": end,
        })
        offset = end
    return data, records


def table_id_for(records, name):
    for record in records:
        if record["type"] != RECORD_TABLE or len(record["payload"]) < 6:
            continue
        table_id = struct.unpack_from("<I", record["payload"], 0)[0]
        name_length = struct.unpack_from("<H", record["payload"], 4)[0]
        if len(record["payload"]) < 6 + name_length:
            continue
        raw = record["payload"][6:6 + name_length]
        try:
            stored = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if stored == name:
            return table_id
    raise TestFailure(f"table {name!r} not found in WAL")


def row_record_for(records, table_id, key):
    for record in records:
        if record["type"] != RECORD_ROW_PUT or len(record["payload"]) < 12:
            continue
        found_table, found_key = struct.unpack_from("<Iq",
                                                     record["payload"], 0)
        if found_table == table_id and found_key == key:
            return record
    raise TestFailure(f"row ({table_id},{key}) not found in WAL")


def restore_wal(path, snapshot):
    with open(path, "wb") as stream:
        stream.write(snapshot)
        stream.flush()
        os.fsync(stream.fileno())


def write_wal(path, data):
    with open(path, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def write_u32(path, position, value):
    with open(path, "r+b") as stream:
        stream.seek(position)
        stream.write(struct.pack("<I", value))
        stream.flush()
        os.fsync(stream.fileno())


def collect_state(session, tables):
    state = {}
    for table in tables:
        response = session.select(f"SELECT * FROM {table} ORDER BY id;")
        state[table] = response["rows"]
    return state


def state_digest(state):
    text = json.dumps(state, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Stage8IoRunner:
    def __init__(self, binary, work_root, stage1_helper, eintr_binary,
                 actual_bounded, asan_small):
        self.binary = pathlib.Path(binary).resolve()
        self.work_root = pathlib.Path(work_root).resolve()
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.stage1_helper = pathlib.Path(stage1_helper).resolve()
        self.eintr_binary = (pathlib.Path(eintr_binary).resolve()
                             if eintr_binary else None)
        self.actual_bounded = actual_bounded
        self.asan_small = asan_small
        self.results = []

    def run(self, name, func):
        base = self.work_root / name
        if base.exists():
            shutil.rmtree(base)
        base.mkdir(parents=True, exist_ok=True)
        try:
            outcome = func(self, base)
            if outcome == "SKIP":
                status = "SKIP"
                message = "explicitly skipped"
            else:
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
        return status in ("PASS", "SKIP")

    def _session(self, binary, base, name):
        data_dir = base / name
        data_dir.mkdir(parents=True, exist_ok=True)
        session = Session(binary, data_dir, base / f"{name}.log")
        session.start()
        return session

    def session(self, base, name="db"):
        return self._session(self.binary, base, name)

    def eintr_session(self, base, name):
        if self.eintr_binary is None:
            raise TestFailure("--eintr-binary is not configured")
        return self._session(self.eintr_binary, base, name)

    def helper(self, base, lines, name="db", reuse=False, timeout=300):
        if not self.stage1_helper.exists():
            raise TestFailure(f"test-only counter helper is missing: "
                              f"{self.stage1_helper}")
        data_dir = base / name
        if data_dir.exists() and not reuse:
            shutil.rmtree(data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(
            [str(self.stage1_helper), str(data_dir)],
            input="\n".join(lines) + "\n",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
        )
        if result.returncode != 0:
            raise TestFailure("counter helper failed: " +
                              (result.stderr or result.stdout)[-2000:])
        parsed = parse_helper(result.stdout)
        parsed["stderr"] = result.stderr
        return parsed


def test_single_read_native_counters(runner, base):
    small = "s" * 32
    large = "L" * 8192
    setup_lines = [
        "CREATE TABLE common (id BIGINT PRIMARY KEY, "
        "payload VARCHAR(4096), v VECTOR(4));",
        f"INSERT INTO common VALUES (1,'{small}','[1,2,3,4]');",
        "CREATE TABLE large (id BIGINT PRIMARY KEY, "
        "payload VARCHAR(16384), v VECTOR(4));",
        f"INSERT INTO large VALUES (1,'{large}','[5,6,7,8]');",
    ]
    query_lines = [
        # The reopened nonempty WAL performs real recovery reads on startup;
        # capture them before the first query and subtract them below.
        "#state",
        # One-row point scans so exactly the target row reaches the reader.
        "SELECT id, payload, v FROM common WHERE id=1;",
        "#state",
        "SELECT id, payload, v FROM common WHERE id=1;",
        "#state",
        "SELECT id, payload, v FROM large WHERE id=1;",
        "#state",
        "SELECT id, payload, v FROM large WHERE id=1;",
        "#state",
    ]
    # The helper opens an empty WAL before consuming SQL, so setup and queries
    # must run in separate processes over the same directory.
    runner.helper(base, setup_lines)
    result = runner.helper(base, query_lines, reuse=True)
    states = result["states"]
    check(len(states) >= 5, f"counter state layout: {result['stdout']}")
    baseline, cold_small, warm_small, cold_large, warm_large = states[:5]
    check(baseline["recfills"] >= 1,
          f"sequential recovery did not fill a bounded window: {baseline}")
    small_preads = cold_small["preads"] - baseline["preads"]
    check(small_preads == 1,
          f"cold common row used {small_preads} preads, expected exactly one")
    check(cold_small["rowdecodes"] - baseline["rowdecodes"] == 1,
          f"cold common row decode count is wrong: {cold_small}")
    check(warm_small["preads"] == cold_small["preads"] and
          warm_small["rowdecodes"] == cold_small["rowdecodes"],
          f"warm repeat still performed row I/O: {warm_small}")
    large_preads = cold_large["preads"] - warm_small["preads"]
    check(2 <= large_preads <= 4,
          f"large record did not use a bounded prefix+completion read: "
          f"{large_preads}")
    check(cold_large["rowdecodes"] - warm_small["rowdecodes"] == 1,
          f"large row decode count is wrong: {cold_large}")
    check(warm_large["preads"] == cold_large["preads"] and
          warm_large["rowdecodes"] == cold_large["rowdecodes"],
          f"warm large repeat still performed row I/O: {warm_large}")
    print("native counters: common cold=1 pread, warm=0; "
          f"large cold={large_preads} preads (instrumented helper)",
          flush=True)


def test_actual_binary_row_values(runner, base):
    session = runner.session(base, "values")
    try:
        session.ok("CREATE TABLE small (id BIGINT PRIMARY KEY, "
                   "payload VARCHAR(64), v VECTOR(4));")
        session.ok("INSERT INTO small VALUES "
                   "(1,'alpha','[1.5,-2,3.25,4]');", affected=1)
        expected_small = [[1, "alpha", [1.5, -2.0, 3.25, 4.0]]]
        session.select("SELECT id, payload, v FROM small WHERE id=1;",
                       expected_rows=expected_small)
        session.select("SELECT id, payload, v FROM small WHERE id=1;",
                       expected_rows=expected_small)
        big = "x" * 12000
        session.ok("CREATE TABLE bigrow (id BIGINT PRIMARY KEY, "
                   "payload VARCHAR(20000), v VECTOR(3));")
        session.ok(f"INSERT INTO bigrow VALUES (7,'{big}','[0.5,1.5,2.5]');",
                   affected=1)
        expected_big = [[7, big, [0.5, 1.5, 2.5]]]
        session.select("SELECT id, payload, v FROM bigrow WHERE id=7;",
                       expected_rows=expected_big)
        session.select("SELECT id, payload, v FROM bigrow WHERE id=7;",
                       expected_rows=expected_big)
    finally:
        if session.proc is not None:
            session.shutdown()


def test_corrupt_target_row_bounded_errors(runner, base):
    session = runner.session(base, "corrupt")
    try:
        session.ok("CREATE TABLE corrupt (id BIGINT PRIMARY KEY, "
                   "tag VARCHAR(64), n BIGINT);")
        session.ok("INSERT INTO corrupt VALUES (1,'original',7);",
                   affected=1)
        log_path = session.data_dir / "minivectordb.log"
        snapshot, records = read_wal(log_path)
        table_id = table_id_for(records, "corrupt")
        target = row_record_for(records, table_id, 1)
        select_sql = "SELECT id, tag, n FROM corrupt WHERE id=1;"
        expected = [[1, "original", 7]]
        check(target["payload_length"] > 0, target)

        modes = ["crc", "magic", "length", "truncated"]
        for index, mode in enumerate(modes):
            if index != 0:
                # Clear the good row cached by the previous restored read.
                session.kill()
                session.start()
            if mode == "crc":
                corrupted = bytearray(snapshot)
                position = target["end"] - 1
                corrupted[position] ^= 0x01
                write_wal(log_path, corrupted)
            elif mode == "magic":
                corrupted = bytearray(snapshot)
                corrupted[target["offset"]] ^= 0x01
                write_wal(log_path, corrupted)
            elif mode == "length":
                write_u32(log_path, target["offset"] + 16,
                          target["payload_length"] + 1)
            elif mode == "truncated":
                cut = target["offset"] + HEADER_SIZE + \
                    target["payload_length"] // 2
                with open(log_path, "r+b") as stream:
                    stream.truncate(cut)
                    stream.flush()
                    os.fsync(stream.fileno())
            response = session.error(select_sql,
                                     expected_code="storage_error")
            check(response["error"]["code"] == "storage_error", response)
            restore_wal(log_path, snapshot)
            session.select(select_sql, expected_rows=expected)
        # The restored file must still be the exact original byte stream.
        check(log_path.read_bytes() == snapshot,
              "restored WAL differs from the original snapshot")
    finally:
        if session.proc is not None:
            session.shutdown()


def test_two_neighbor_crc_scope(runner, base):
    lines = [
        "CREATE TABLE nb (id BIGINT PRIMARY KEY, payload VARCHAR(64));",
        "INSERT INTO nb VALUES (1,'aaaa'),(2,'bbbb');",
        "#state",
        "#readrow nb 1",
        "#readrow nb 2",
        "#state",
    ]
    result = runner.helper(base, lines)
    check(len(result["states"]) >= 2, result["stdout"])
    check(len(result["rowreads"]) == 2, result["stdout"])
    first, second = result["rowreads"]
    check(first["status"] == "ok" and first["pk"] == 1,
          f"target row failed a CRC scoped to its own payload: {first}")
    check(second["status"] == "ok" and second["pk"] == 2,
          f"neighbour row failed a CRC scoped to its own payload: {second}")
    before, after = result["states"][:2]
    check(after["rowdecodes"] - before["rowdecodes"] == 2,
          f"direct row accessor did not decode both rows: {after}")
    check(after["preads"] - before["preads"] >= 2,
          f"direct row accessor did not issue one bounded read per row: "
          f"{after}")
    print("native counters: two adjacent rows decoded independently; prefix "
          "over-read was not checksummed (instrumented helper)", flush=True)


def _append_torn_tail(path, last_commit_end):
    txid = 0xFFFFFFF0
    payload = b"\x00\x00\x00\x01" + b"\x00" * 12
    complete = HEADER_STRUCT.pack(MAGIC, RECORD_ROW_PUT, txid, len(payload),
                                  zlib.crc32(payload) & 0xFFFFFFFF)
    # A valid, uncommitted record plus a truncated header/payload pair.  Pass
    # one must ignore both and truncate back to the durable commit boundary.
    torn = HEADER_STRUCT.pack(MAGIC, RECORD_ROW_PUT, txid + 1, 100000, 0)
    with open(path, "ab") as stream:
        stream.write(complete)
        stream.write(payload)
        stream.write(torn)
        stream.write(b"torn")
        stream.flush()
        os.fsync(stream.fileno())
    check(path.stat().st_size > last_commit_end, "torn tail was not appended")


def test_bounded_sequential_recovery(runner, base):
    row_count = 300 if runner.asan_small else 1000
    b_count = max(20, row_count // 2)
    dim = 4
    session = runner.session(base, "recover")
    tables = ["a", "b", "big", "align"]
    try:
        session.ok("CREATE TABLE a (id BIGINT PRIMARY KEY, tag VARCHAR(16), "
                   "n BIGINT, v VECTOR(4));")
        session.ok("CREATE TABLE b (id BIGINT PRIMARY KEY, tag VARCHAR(16), "
                   "n BIGINT);")
        session.ok("CREATE TABLE big (id BIGINT PRIMARY KEY, "
                   "payload VARCHAR(400000), v VECTOR(2));")
        session.ok("CREATE TABLE align (id BIGINT PRIMARY KEY, "
                   "payload VARCHAR(1048576));")
        batch = 100
        for start in range(0, row_count, batch):
            values = []
            for row_id in range(start, min(start + batch, row_count)):
                vector = "[" + ",".join(
                    repr(((row_id * 7 + axis * 13) % 31) / 7.0)
                    for axis in range(dim)) + "]"
                values.append(
                    f"({row_id},'t{row_id % 5}',{row_id % 17},'{vector}')")
            session.ok("INSERT INTO a VALUES " + ",".join(values) + ";",
                       affected=len(values))
        for start in range(0, b_count, batch):
            values = [f"({row_id},'b{row_id % 3}',{row_id % 11})"
                      for row_id in range(start, min(start + batch, b_count))]
            session.ok("INSERT INTO b VALUES " + ",".join(values) + ";",
                       affected=len(values))
        big_payload = "Z" * (300 * 1024)
        session.ok(f"INSERT INTO big VALUES "
                   f"(500000,'{big_payload}','[1.25,-2.5]');", affected=1)
        session.ok("BEGIN;")
        session.ok(f"INSERT INTO a VALUES "
                   f"({row_count + 1},'commit',1,'[0,0,0,0]'),"
                   f"({row_count + 2},'commit',2,'[1,1,1,1]');", affected=2)
        session.ok(f"INSERT INTO b VALUES "
                   f"({b_count + 1},'commit',3),({b_count + 2},'commit',4);",
                   affected=2)
        session.ok("UPDATE a SET n=12345 WHERE id=0;", affected=1)
        session.ok("COMMIT;")
        session.ok("BEGIN;")
        session.ok(f"INSERT INTO a VALUES "
                   f"({row_count + 900},'rollback',9,'[9,9,9,9]');",
                   affected=1)
        session.ok(f"INSERT INTO b VALUES "
                   f"({b_count + 900},'rollback',9);", affected=1)
        session.ok("DELETE FROM a WHERE id=1;", affected=1)
        session.ok("ROLLBACK;")
        session.select("SELECT id FROM a WHERE id=1;",
                       expected_rows=[[1]])

        log_path = session.data_dir / "minivectordb.log"
        _, records = read_wal(log_path)
        check(records and records[-1]["type"] == RECORD_COMMIT,
              "setup did not end at a durable commit")
        durable_end = records[-1]["end"]

        # Place the next row's 24-byte header eight bytes before a 256 KiB
        # recovery-window boundary so header completion is exercised.  The
        # filler row record is 40+L bytes and its commit marker is 28 bytes.
        boundary = ((durable_end // WINDOW) + 1) * WINDOW
        target_offset = boundary - 8
        filler_length = target_offset - durable_end - 68
        if filler_length < 0:
            target_offset += WINDOW
            filler_length = target_offset - durable_end - 68
        check(0 <= filler_length <= 1024 * 1024 - 16,
              f"unusable alignment length {filler_length}")
        session.ok(f"INSERT INTO align VALUES (1,'{'f' * filler_length}');",
                   affected=1)
        session.ok("INSERT INTO align VALUES (2,'split');", affected=1)

        _, records = read_wal(log_path)
        align_id = table_id_for(records, "align")
        filler = row_record_for(records, align_id, 1)
        split = row_record_for(records, align_id, 2)
        check(filler["offset"] == durable_end,
              f"alignment filler moved: {filler['offset']} != {durable_end}")
        check(split["offset"] == target_offset and
              split["offset"] % WINDOW == WINDOW - 8,
              f"header did not straddle a recovery window: {split['offset']}")
        big_id = table_id_for(records, "big")
        big_row = row_record_for(records, big_id, 500000)
        check(big_row["payload_length"] > WINDOW,
              f"large record does not exceed the window: "
              f"{big_row['payload_length']}")
        check(big_row["offset"] // WINDOW !=
              (big_row["end"] - 1) // WINDOW,
              "large record does not span a recovery window boundary")

        before = collect_state(session, tables)
        before_digest = state_digest(before)
        session.kill()

        _, records = read_wal(log_path)
        last_commit_end = max(record["end"] for record in records
                              if record["type"] == RECORD_COMMIT)
        _append_torn_tail(log_path, last_commit_end)

        session.start()
        after = collect_state(session, tables)
        after_digest = state_digest(after)
        check(after == before,
              f"recovery changed committed state: {before_digest} != "
              f"{after_digest}")
        check(log_path.stat().st_size == last_commit_end,
              "recovery did not truncate to the durable commit boundary")
        check(any(row[0] == row_count + 1 for row in after["a"]),
              "multi-table committed row is missing")
        check(all(row[0] != row_count + 900 for row in after["a"]),
              "rolled-back row became visible")
        check(all(row[0] != b_count + 900 for row in after["b"]),
              "rolled-back row in the second table became visible")

        # A second recovery over the already-clean prefix must be idempotent.
        session.shutdown()
        clean_size = log_path.stat().st_size
        session.start()
        again = collect_state(session, tables)
        check(again == before,
              f"second recovery changed committed state: "
              f"{state_digest(again)} != {before_digest}")
        check(log_path.stat().st_size == clean_size,
              "second recovery truncated an already-clean prefix")
    finally:
        if session.proc is not None:
            session.kill()


def _close_after_eof(session):
    session.proc.stdin.close()
    returncode = session.proc.wait(timeout=10.0)
    extra = session.buffer
    while session.selector.select(0.1):
        chunk = os.read(session.proc.stdout.fileno(), 65536)
        if not chunk:
            break
        extra += chunk
    check(extra == b"", f"extra stdout after final request: {extra[:200]!r}")
    check(returncode == 0, f"database exited with code {returncode} after EOF")
    session.selector.close()
    session.selector = None
    session.proc.stdout.close()
    session.stderr_file.close()
    session.stderr_file = None
    session.proc = None


def test_eintr_retry_branch(runner, base):
    if runner.eintr_binary is None:
        if runner.actual_bounded:
            print("eintr: SKIP (actual static ELF has no synthetic trigger; "
                  "native normal/ASAN runs must pass --eintr-binary)",
                  flush=True)
            return "SKIP"
        raise TestFailure("--eintr-binary is required for the native EINTR "
                          "proof; only --actual-bounded may skip it")
    if not runner.eintr_binary.exists():
        raise TestFailure(f"EINTR executable missing: {runner.eintr_binary}")

    # Run 1: interrupted first request, interrupted third request, a normal
    # execute, a deterministic SQL error and a single shutdown reply.
    session = runner.eintr_session(base, "eintr-lifecycle")
    try:
        check(session.buffer == b"",
              f"unexpected bytes after the ready handshake: {session.buffer!r}")
        session.ok("CREATE TABLE e (id BIGINT PRIMARY KEY, s VARCHAR(16));")
        session.ok("INSERT INTO e VALUES (1,'one');", affected=1)
        session.error("SELECT nope FROM e;", expected_code="column_not_found")
        session.select("SELECT id, s FROM e WHERE id=1;",
                       expected_rows=[[1, "one"]])
        session.shutdown()
    finally:
        if session.proc is not None:
            session.kill()

    # Run 2: the final request has no trailing newline and stdin then reaches
    # genuine EOF.  The interrupted getline is retried, not duplicated.
    session = runner.eintr_session(base, "eintr-eof")
    try:
        session.ok("CREATE TABLE f (id BIGINT PRIMARY KEY);")
        session.ok("INSERT INTO f VALUES (1);", affected=1)
        request = {
            "id": "final-unterminated",
            "op": "execute",
            "sql": "SELECT id FROM f;",
            "search_mode": "exact",
        }
        session.proc.stdin.write(
            json.dumps(request, ensure_ascii=False).encode("utf-8"))
        session.proc.stdin.flush()
        session.proc.stdin.close()
        response = session._read_json_line(10.0)
        check(response.get("id") == "final-unterminated", response)
        check(response.get("ok") is True, response)
        check(response.get("rows") == [[1]], response)
        _close_after_eof(session)
    finally:
        if session.proc is not None:
            session.kill()

    # Run 3: a shutdown after the second synthetic interruption.
    session = runner.eintr_session(base, "eintr-shutdown")
    try:
        session.ok("CREATE TABLE g (id BIGINT PRIMARY KEY);")
        session.ok("INSERT INTO g VALUES (1);", affected=1)
        session.shutdown()
    finally:
        if session.proc is not None:
            session.kill()
    print("eintr: production retry branch exercised with finite synthetic "
          "-1/EINTR at the first and third reads; one reply per request",
          flush=True)


TESTS = [
    test_single_read_native_counters,
    test_actual_binary_row_values,
    test_corrupt_target_row_bounded_errors,
    test_two_neighbor_crc_scope,
    test_bounded_sequential_recovery,
    test_eintr_retry_branch,
]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default="build/minivectordb")
    parser.add_argument("--work-dir", default=".validation/stage8-io-tests")
    parser.add_argument("--stage1-counter-helper",
                        default=".validation/stage1-counter-build/"
                                "stage1_counter_helper")
    parser.add_argument("--eintr-binary", default=None)
    parser.add_argument("--asan-small", action="store_true")
    parser.add_argument("--actual-bounded", action="store_true")
    parser.add_argument("--filter", default=None)
    args = parser.parse_args(argv)
    runner = Stage8IoRunner(
        args.binary, args.work_dir, args.stage1_counter_helper,
        args.eintr_binary, args.actual_bounded, args.asan_small)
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
        "eintr_binary": (str(runner.eintr_binary)
                         if runner.eintr_binary else None),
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
