#!/usr/bin/env python3
"""R90 output-path regression against the real product executable.

Builds nothing.  The runner supplies:
  --binary       normal product build/minivectordb
  --shim-binary  product main.cpp compiled with -DMVDB_STAGE8_TEST_WRITE and
                 linked with tests/stage8_write_shim.cpp
  --unit-binary  main.cpp send_line wrapper driver (empty-line semantics)
  --work-dir     per-run scratch directory

The shim replaces only STDOUT_FILENO write; the actual send_line loop, main
request loop, database and JSON serialization are exercised.  All child
processes have deadlines and are reaped.  No frozen input is changed.
"""

import argparse
import hashlib
import json
import os
import pathlib
import selectors
import shutil
import signal
import subprocess
import sys
import time
import traceback

READY = b'{"type":"ready"}\n'


class TestFailure(RuntimeError):
    pass


def check(condition, message):
    if not condition:
        raise TestFailure(message)


class RawSession:
    def __init__(self, binary, data_dir, log_path, extra_env=None):
        self.binary = str(binary)
        self.data_dir = pathlib.Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = pathlib.Path(log_path)
        self.extra_env = dict(extra_env or {})
        self.proc = None
        self.selector = None
        self.buffer = b""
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

    def read_line(self, timeout=20.0):
        deadline = time.monotonic() + timeout
        while b"\n" not in self.buffer:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TestFailure("timed out waiting for raw JSONL response")
            if not self.selector.select(remaining):
                raise TestFailure("timed out waiting for raw JSONL response")
            chunk = os.read(self.proc.stdout.fileno(), 65536)
            if not chunk:
                raise TestFailure("database exited before a complete response")
            self.buffer += chunk
        line, self.buffer = self.buffer.split(b"\n", 1)
        if self.buffer:
            raise TestFailure("unexpected extra bytes after one JSONL line")
        return line + b"\n"

    def send(self, request):
        data = (json.dumps(request, ensure_ascii=False, allow_nan=False) +
                "\n").encode()
        try:
            self.proc.stdin.write(data)
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise TestFailure(f"database stopped accepting requests: {exc}") from exc

    def finish(self, timeout=10.0):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            code = self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
            self.proc.wait(timeout=5)
            raise TestFailure("database process did not exit")
        finally:
            if self.selector is not None:
                self.selector.close()
            if self.stderr_file is not None:
                self.stderr_file.close()
        return code

    def kill(self):
        if self.proc is not None and self.proc.poll() is None:
            try:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        if self.selector is not None:
            self.selector.close()
        if self.stderr_file is not None:
            self.stderr_file.close()


def build_requests():
    requests = [{
        "id": 1,
        "op": "execute",
        "sql": "CREATE TABLE docs (id BIGINT PRIMARY KEY, category VARCHAR(8), "
               "embedding VECTOR(8));",
        "search_mode": "exact",
    }]
    vector = "[0.25,0,0,0,0,0,0,0]"
    ident = 2
    for start in range(1, 601, 100):
        values = []
        for row_id in range(start, start + 100):
            values.append("(" + str(row_id) + ",'" +
                          ("keep" if row_id % 2 == 0 else "other") + "','" +
                          vector + "')")
        requests.append({
            "id": ident,
            "op": "execute",
            "sql": "INSERT INTO docs VALUES " + ",".join(values) + ";",
            "search_mode": "exact",
        })
        ident += 1
    requests.append({
        "id": ident,
        "op": "execute",
        "sql": "SELECT id, category, embedding FROM docs ORDER BY id;",
        "search_mode": "exact",
    })
    ident += 1
    requests.append({
        "id": ident,
        "op": "execute",
        "sql": "SELECT id FROM docs WHERE id >= 450 AND id < 460 ORDER BY id;",
        "search_mode": "exact",
    })
    ident += 1
    requests.append({"id": ident, "op": "shutdown"})
    return requests


def parse_json_line(raw, context):
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TestFailure(f"{context}: response is not valid UTF-8: {exc}") from exc
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise TestFailure(f"{context}: response is not valid JSON: {exc}") from exc
    check(isinstance(value, dict), f"{context}: response is not a JSON object")
    return value


def verify_response_stream(name, lines, requests):
    """Reject a stream that is merely self-consistent but semantically wrong."""
    check(len(lines) == len(requests) + 1,
          f"{name}: response count differs from request count")
    ready = parse_json_line(lines[0], f"{name} ready")
    check(ready == {"type": "ready"}, f"{name}: bad ready object {ready!r}")
    full_select_line = None
    for request, raw in zip(requests, lines[1:]):
        response = parse_json_line(raw, f"{name} id={request['id']}")
        check(response.get("id") == request["id"],
              f"{name} id={request['id']}: response id {response.get('id')!r}")
        check(response.get("ok") is True,
              f"{name} id={request['id']}: response is not ok: {response!r}")
        sql = request.get("sql", "")
        if sql.startswith("SELECT id, category, embedding FROM docs"):
            rows = response.get("rows")
            check(isinstance(rows, list),
                  f"{name}: full select has no rows list")
            check(len(rows) == 600,
                  f"{name}: full select returned {len(rows)} rows, expected 600")
            actual_ids = []
            for row in rows:
                check(isinstance(row, list) and len(row) == 3,
                      f"{name}: full select row is not a 3-column list")
                actual_ids.append(row[0])
            check(actual_ids == list(range(1, 601)),
                  f"{name}: full select ids are not 1..600")
            check(all(row[1] == ("keep" if row[0] % 2 == 0 else "other")
                      for row in rows),
                  f"{name}: full select category values differ")
            check(len(raw) > 4096,
                  f"{name}: full select line {len(raw)} is not > PIPE_BUF")
            full_select_line = len(raw)
        elif "WHERE id >= 450 AND id < 460" in sql:
            rows = response.get("rows")
            check(rows == [[value] for value in range(450, 460)],
                  f"{name}: filtered select rows {rows!r} != 450..459")
    check(full_select_line is not None,
          f"{name}: full select response was not observed")
    return {
        "responses_checked": len(requests),
        "full_select_rows": 600,
        "full_select_line_bytes": full_select_line,
        "filtered_select_rows": 10,
    }


def run_raw_stream(binary, work_root, name, mode, requests):
    session = RawSession(binary, work_root / f"{name}-data",
                         work_root / f"{name}.stderr",
                         {"MVDB_STAGE8_TEST_WRITE_MODE": mode} if mode else None)
    lines = []
    try:
        session.start()
        ready = session.read_line()
        check(ready == READY, f"{name}: bad ready line {ready!r}")
        lines.append(ready)
        for request in requests:
            session.send(request)
            lines.append(session.read_line())
            if request["op"] == "shutdown":
                break
        stats = verify_response_stream(name, lines, requests)
        code = session.finish()
    except Exception:
        session.kill()
        raise
    check(code == 0, f"{name}: exit {code}")
    return b"".join(lines), lines, stats


def expect_nonzero_exit(binary, work_root, name, mode=None, close_stdout=False,
                        expected=1):
    env = dict(os.environ)
    if mode is not None:
        env["MVDB_STAGE8_TEST_WRITE_MODE"] = mode
    data_dir = work_root / f"{name}-data"
    data_dir.mkdir(parents=True, exist_ok=True)
    stderr_path = work_root / f"{name}.stderr"
    read_fd = write_fd = None
    stderr_file = None
    proc = None
    try:
        if close_stdout:
            # Close the only read end before spawn: the child must see EPIPE
            # (or default SIGPIPE) on its very first write, never a readable
            # pipe that lets it write "ready" and then wait for stdin while
            # this parent waits for exit.
            read_fd, write_fd = os.pipe()
            os.close(read_fd)
            read_fd = None
            stdout_target = write_fd
        else:
            stdout_target = subprocess.PIPE
        stderr_file = open(stderr_path, "wb", buffering=0)
        proc = subprocess.Popen(
            [str(binary), "--data-dir", str(data_dir)],
            stdin=subprocess.PIPE, stdout=stdout_target,
            stderr=stderr_file, start_new_session=True, env=env)
        if write_fd is not None:
            os.close(write_fd)
            write_fd = None
        try:
            code = proc.wait(timeout=8.0)
        except subprocess.TimeoutExpired:
            raise TestFailure(f"{name}: process hung with no exit")
    finally:
        if write_fd is not None:
            os.close(write_fd)
        if read_fd is not None:
            os.close(read_fd)
        if proc is not None:
            if proc.poll() is None:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            if proc.stdin is not None:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
        if stderr_file is not None:
            stderr_file.close()
    check(code == expected,
          f"{name}: exit {code}, expected {expected}")
    return code


def run_unit(unit_binary, work_root):
    results = {}
    for mode in ("pass", "partial", "eintr"):
        env = dict(os.environ)
        env.pop("MVDB_STAGE8_TEST_WRITE_MODE", None)
        proc = subprocess.run([str(unit_binary), mode], env=env,
                              cwd=str(work_root), stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=10.0)
        text = proc.stdout.decode("utf-8", errors="replace")
        check(proc.returncode == 0,
              f"unit driver mode={mode} exit {proc.returncode}: {text}")
        check(f"write_path_unit: PASS mode={mode}" in text,
              f"unit driver mode={mode} missing PASS: {text}")
        fields = {}
        for token in text.split():
            if "=" in token:
                key, value = token.split("=", 1)
                fields[key] = value
        check(fields.get("mode") == mode,
              f"unit driver mode={mode} reported {fields.get('mode')!r}: {text}")
        calls = int(fields.get("calls", "-1"))
        written = int(fields.get("bytes", "-1"))
        expected_calls = {"pass": 1, "partial": 4, "eintr": 8}[mode]
        check(calls == expected_calls,
              f"unit driver mode={mode} made {calls} calls, "
              f"expected {expected_calls}: {text}")
        check(written == 11,
              f"unit driver mode={mode} wrote {written} bytes, expected 11: {text}")
        results[mode] = {"calls": calls, "bytes": written}
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", required=True)
    parser.add_argument("--shim-binary", required=True)
    parser.add_argument("--unit-binary", required=True)
    parser.add_argument("--work-dir", required=True)
    args = parser.parse_args()

    binary = pathlib.Path(args.binary).resolve()
    shim_binary = pathlib.Path(args.shim_binary).resolve()
    unit_binary = pathlib.Path(args.unit_binary).resolve()
    work_root = pathlib.Path(args.work_dir).resolve()
    for path in (binary, shim_binary, unit_binary):
        check(path.exists(), f"missing executable: {path}")
    work_root.mkdir(parents=True, exist_ok=True)
    run_root = work_root / f"write-path-{os.getpid()}"
    suffix = 1
    while run_root.exists():
        suffix += 1
        run_root = work_root / f"write-path-{os.getpid()}-{suffix}"
    run_root.mkdir(parents=True)

    requests = build_requests()
    result = {
        "schema": "mvdb-r90-output-test-v1",
        "status": "RUNNING",
        "requests": len(requests),
        "modes": {},
        "max_line_bytes": 0,
        "unit_empty_line": False,
        "unit_modes": {},
        "closed_pipe": {},
    }
    try:
        normal_bytes, normal_lines, normal_stats = run_raw_stream(
            binary, run_root, "normal", None, requests)
        check(len(normal_lines) == len(requests) + 1,
              "normal response count differs from request count")
        max_line = max(len(line) for line in normal_lines)
        check(max_line > 4096,
              f"representative response {max_line} is not > PIPE_BUF")
        result["max_line_bytes"] = max_line
        result["normal_stream"] = normal_stats
        result["normal_sha256"] = hashlib.sha256(normal_bytes).hexdigest()

        for mode in ("pass", "partial", "eintr"):
            mode_bytes, mode_lines, mode_stats = run_raw_stream(
                shim_binary, run_root, f"shim-{mode}", mode, requests)
            check(mode_bytes == normal_bytes,
                  f"{mode}: raw JSONL bytes differ from normal build")
            check(mode_lines == normal_lines,
                  f"{mode}: raw JSONL lines differ from normal build")
            result["modes"][mode] = {
                "raw_bytes_match": True,
                "sha256": hashlib.sha256(mode_bytes).hexdigest(),
                "responses_checked": mode_stats["responses_checked"],
            }

        result["unit_modes"] = run_unit(unit_binary, run_root)
        result["unit_empty_line"] = True

        for mode in ("zero", "error"):
            code = expect_nonzero_exit(
                shim_binary, run_root, f"shim-{mode}", mode=mode, expected=1)
            result["modes"][mode] = {"exit": code, "expected": 1}

        closed_code = expect_nonzero_exit(
            shim_binary, run_root, "shim-epipe-closed", mode="epipe",
            close_stdout=True, expected=1)
        result["closed_pipe"] = {
            "shim_epipe_exit": closed_code,
            "shim_epipe_expected": 1,
            "hung": False,
        }

        normal_closed = expect_nonzero_exit(
            binary, run_root, "normal-closed", mode=None, close_stdout=True,
            expected=-int(signal.SIGPIPE))
        result["closed_pipe"]["normal_default_sigpipe_exit"] = normal_closed
        result["closed_pipe"]["normal_default_sigpipe_expected"] = (
            -int(signal.SIGPIPE))

        result["status"] = "PASS"
        result["work_root"] = str(run_root)
        (work_root / "result.json").write_text(
            json.dumps(result, indent=2) + "\n")
        print(f"stage8_write_path_tests: PASS ({run_root})")
        return 0
    except Exception:
        result["status"] = "FAIL"
        result["traceback"] = traceback.format_exc()
        (work_root / "result.json").write_text(
            json.dumps(result, indent=2) + "\n")
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
