#!/usr/bin/env python3

import importlib.util
import os
import subprocess
import sys
import tempfile
import time
import unittest
import json
from unittest import mock as unittest_mock
from pathlib import Path


MODULE_PATH = Path(__file__).parents[1] / "ai-case-diagnostics.py"
SPEC = importlib.util.spec_from_file_location("ai_case_diagnostics", MODULE_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class AiCaseDiagnosticsTest(unittest.TestCase):
    def start_owned_server(self, base_dir):
        (base_dir / "run").mkdir(parents=True)
        server = subprocess.Popen([
            sys.executable, "-c", "import time;time.sleep(30)",
            "--base-dir={}".format(base_dir.resolve()),
        ])
        (base_dir / ".sdb-instance").write_text(
            "seekdb-instance-v1\n{}\n".format(Path(sys.executable).resolve()))
        (base_dir / "run" / "seekdb.pid").write_text(str(server.pid))
        return server

    def test_processlist_query_excludes_sql_text_and_own_connection(self):
        sql = MODULE.processlist_sql()
        self.assertIn("ID <> CONNECTION_ID()", sql)
        self.assertIn("SQL_ID", sql)
        self.assertIn("TRANS_ID", sql)
        self.assertIn("END AS SQL_OPERATION", sql)
        self.assertNotIn("SELECT INFO", sql.upper())
        for operation in MODULE.SQL_OPERATIONS + ("OTHER",):
            self.assertIn("'{}'".format(operation), sql)

    def test_timed_out_child_process_group_is_reaped(self):
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "child.pid"
            code = (
                "import pathlib,subprocess,sys,time;"
                "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)']);"
                "pathlib.Path(sys.argv[1]).write_text(str(p.pid));time.sleep(30)"
            )
            result = MODULE.run_bounded(
                [sys.executable, "-c", code, str(pid_file)], timeout=0.5)
            self.assertEqual("timeout", result["status"])
            child_pid = int(pid_file.read_text())
            state_path = Path("/proc") / str(child_pid) / "stat"
            deadline = time.monotonic() + 2
            while state_path.exists() and time.monotonic() < deadline:
                fields = state_path.read_text().split()
                if len(fields) > 2 and fields[2] == "Z":
                    break
                time.sleep(0.05)
            if state_path.exists():
                self.assertEqual("Z", state_path.read_text().split()[2])

    def test_timeout_kills_descendant_after_pipe_owner_exits(self):
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "child.pid"
            code = (
                "import pathlib,subprocess,sys;"
                "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)']);"
                "pathlib.Path(sys.argv[1]).write_text(str(p.pid))"
            )
            started = time.monotonic()
            result = MODULE.run_bounded(
                [sys.executable, "-c", code, str(pid_file)], timeout=0.5)
            self.assertLess(time.monotonic() - started, 2)
            self.assertEqual("timeout", result["status"])
            child_pid = int(pid_file.read_text())
            state_path = Path("/proc") / str(child_pid) / "stat"
            if state_path.exists():
                self.assertEqual("Z", state_path.read_text().split()[2])

    def test_invalid_instance_is_reported_without_failing_caller(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            rc = MODULE.main([
                "--base-dir", tmp, "--client", "missing-client", "--port", "1",
                "--output-dir", str(output), "--delay", "0",
            ])
            self.assertEqual(0, rc)
            self.assertIn('"status": "unavailable"',
                          (output / "status.json").read_text())

    def test_owned_instance_capture_uses_safe_processlist_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            base_dir = Path(tmp) / "instance"
            output = Path(tmp) / "out"
            client = Path(tmp) / "client.py"
            client.write_text("#!/usr/bin/env python3\nprint('7\\tQuery\\t2\\texecuting\\tsqlid\\ttxid\\t8\\ttrace\\tACTIVE')\n")
            client.chmod(0o755)
            server = self.start_owned_server(base_dir)
            try:
                rc = MODULE.main([
                    "--base-dir", str(base_dir), "--client", str(client),
                    "--port", "1", "--output-dir", str(output), "--delay", "0",
                ])
                self.assertEqual(0, rc)
                self.assertIn("sqlid", (output / "processlist.tsv").read_text())
                self.assertIn('"status": "captured"',
                              (output / "status.json").read_text())
            finally:
                server.terminate()
                server.wait(timeout=2)

    def test_typed_samples_land_before_case_finishes_and_preserve_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base_dir, output = root / "instance", root / "out"
            client = root / "client.py"
            client.write_text(
                "#!/usr/bin/env python3\n"
                "import sys\n"
                "q=sys.argv[-1]\n"
                "print('500018\\t22\\t2\\t0\\t2\\t0\\t{\\\"input\\\":null}\\t\\t`id` = 1' "
                "if '__all_ai_column_task' in q else "
                "'500018\\t22\\t20\\t21\\t23\\t3\\t0\\t1' "
                "if '__all_ai_column meta' in q else "
                "'1\\tOBJECT\\t{\\\"input\\\":\\\"Classify: initial\\\"}\\n'"
                "+'2\\tSTRING\\t\\\"scalar\\\"\\n3\\tNULL\\tNULL')\n")
            client.chmod(0o755)
            mock = root / "seekdb_ai_column_mock_19121"
            mock.mkdir()
            (mock / "events.jsonl").write_text(json.dumps({
                "path": "/v1/chat/completions", "status": 200, "attempt": 1,
                "system": "valid JSON value", "user": "Classify: initial",
                "authorization": "Bearer must-not-leak", "extra": "ignored",
            }) + "\n")
            server = self.start_owned_server(base_dir)
            old_delays, old_root = MODULE.EARLY_SAMPLE_DELAYS, MODULE.MOCK_ROOT
            MODULE.EARLY_SAMPLE_DELAYS, MODULE.MOCK_ROOT = (0.02, 0.04, 0.06), root
            try:
                rc = MODULE.main([
                    "--base-dir", str(base_dir), "--client", str(client),
                    "--port", "1", "--output-dir", str(output), "--delay", "0.09",
                    "--case-name", "ai_column.ai_column_t1_dml",
                ])
                self.assertEqual(0, rc)
                early = output / "typed-samples/early-1"
                self.assertTrue(early.is_dir())
                rows = early.joinpath("rows.tsv").read_text()
                self.assertIn('\tOBJECT\t{"input":"Classify: initial"}', rows)
                self.assertIn('\tSTRING\t"scalar"', rows)
                self.assertIn('\tNULL\tNULL', rows)
                self.assertIn("500018\t22\t20\t21\t23", early.joinpath(
                    "metadata.tsv").read_text())
                status = early.joinpath("status.json").read_text()
                self.assertIn("valid JSON value", status)
                self.assertIn("ordinary SQL visibility must remain denied", status)
                self.assertNotIn("must-not-leak", status)
                self.assertNotIn("authorization", status)
            finally:
                MODULE.EARLY_SAMPLE_DELAYS, MODULE.MOCK_ROOT = old_delays, old_root
                server.terminate()
                server.wait(timeout=2)

    def test_wrong_case_and_unowned_instance_do_not_run_sql(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            marker = root / "client-ran"
            client = root / "client.py"
            client.write_text("#!/usr/bin/env python3\nimport pathlib\npathlib.Path(%r).touch()\n" % str(marker))
            client.chmod(0o755)
            for case in ("ai_column.not_allowlisted", "ai_column.ai_column_t1_dml"):
                output = root / case.replace(".", "-")
                rc = MODULE.main([
                    "--base-dir", str(root), "--client", str(client), "--port", "1",
                    "--output-dir", str(output), "--delay", "0", "--case-name", case,
                ])
                self.assertEqual(0, rc)
            self.assertFalse(marker.exists())

    def test_cli_writes_early_sample_while_watchdog_is_still_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base_dir, output = root / "instance", root / "out"
            client = root / "client.py"
            client.write_text("#!/usr/bin/env python3\nprint('sample')\n")
            client.chmod(0o755)
            server = self.start_owned_server(base_dir)
            watchdog = subprocess.Popen([
                sys.executable, str(MODULE_PATH), "--base-dir", str(base_dir),
                "--client", str(client), "--port", "1", "--output-dir", str(output),
                "--delay", "3", "--case-name", "ai_column.ai_column_vector_index",
            ])
            try:
                deadline = time.monotonic() + 2.8
                early = output / "typed-samples/early-1/status.json"
                while not early.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(early.exists())
                self.assertIsNone(watchdog.poll())
                self.assertEqual(0, watchdog.wait(timeout=2))
            finally:
                if watchdog.poll() is None:
                    watchdog.terminate()
                    watchdog.wait(timeout=2)
                server.terminate()
                server.wait(timeout=2)

    def test_mock_capture_filters_secrets_and_is_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mock = root / "seekdb_ai_column_mock_19121"
            mock.mkdir()
            events = [json.dumps({"path": "/v1", "status": 200, "attempt": i,
                                  "system": "s", "user": "u",
                                  "authorization": "Bearer secret"})
                      for i in range(MODULE.MAX_MOCK_EVENTS + 3)]
            (mock / "events.jsonl").write_text("\n".join(events) + "\n")
            old_root = MODULE.MOCK_ROOT
            MODULE.MOCK_ROOT = root
            try:
                result = MODULE.capture_mock_events(19121)
                self.assertEqual(MODULE.MAX_MOCK_EVENTS, len(result["events"]))
                self.assertTrue(result["truncated"])
                self.assertNotIn("secret", json.dumps(result))
                (mock / "events.jsonl").unlink()
                (mock / "events.jsonl").symlink_to(root / "outside")
                self.assertEqual("unavailable", MODULE.capture_mock_events(19121)["status"])
            finally:
                MODULE.MOCK_ROOT = old_root

    def test_mock_capture_uses_open_directory_after_parent_path_is_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / "seekdb_ai_column_mock_19121"
            directory.mkdir()
            safe_event = {"path": "/safe", "status": 200, "attempt": 1,
                          "system": "safe", "user": "safe-user"}
            (directory / "events.jsonl").write_text(json.dumps(safe_event) + "\n")
            external = root / "external"
            external.mkdir()
            (external / "events.jsonl").write_text(json.dumps(
                {"path": "/external", "user": "external-secret"}) + "\n")
            original = root / "original"
            real_open = os.open
            swapped = False

            def swapping_open(path, flags, mode=0o777, *, dir_fd=None):
                nonlocal swapped
                fd = real_open(path, flags, mode, dir_fd=dir_fd)
                if dir_fd is None and Path(path) == directory and not swapped:
                    swapped = True
                    directory.rename(original)
                    directory.symlink_to(external, target_is_directory=True)
                return fd

            old_root = MODULE.MOCK_ROOT
            MODULE.MOCK_ROOT = root
            try:
                with unittest_mock.patch.object(MODULE.os, "open", swapping_open):
                    result = MODULE.capture_mock_events(19121)
                self.assertEqual("complete", result["status"])
                self.assertIn("safe-user", json.dumps(result))
                self.assertNotIn("external-secret", json.dumps(result))
            finally:
                MODULE.MOCK_ROOT = old_root

    def test_mock_capture_rejects_file_swapped_to_symlink_before_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / "seekdb_ai_column_mock_19121"
            directory.mkdir()
            event_path = directory / "events.jsonl"
            event_path.write_text("{}\n")
            external = root / "external.jsonl"
            external.write_text(json.dumps({"user": "external-secret"}) + "\n")
            real_open = os.open
            swapped = False

            def swapping_open(path, flags, mode=0o777, *, dir_fd=None):
                nonlocal swapped
                if dir_fd is not None and path == "events.jsonl" and not swapped:
                    swapped = True
                    event_path.unlink()
                    event_path.symlink_to(external)
                return real_open(path, flags, mode, dir_fd=dir_fd)

            old_root = MODULE.MOCK_ROOT
            MODULE.MOCK_ROOT = root
            try:
                with unittest_mock.patch.object(MODULE.os, "open", swapping_open):
                    result = MODULE.capture_mock_events(19121)
                self.assertEqual("unavailable", result["status"])
                self.assertNotIn("external-secret", json.dumps(result))
            finally:
                MODULE.MOCK_ROOT = old_root

    def test_mock_capture_detects_growth_past_bound_and_oversize_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / "seekdb_ai_column_mock_19121"
            directory.mkdir()
            event_path = directory / "events.jsonl"
            event_path.write_text("{}\n")
            real_read = os.read
            grown = False
            requested = 0

            def growing_read(fd, size):
                nonlocal grown, requested
                requested += size
                if not grown:
                    grown = True
                    with event_path.open("ab") as stream:
                        stream.write(b"x" * (MODULE.MAX_MOCK_BYTES + 1))
                return real_read(fd, size)

            old_root = MODULE.MOCK_ROOT
            MODULE.MOCK_ROOT = root
            try:
                with unittest_mock.patch.object(MODULE.os, "read", growing_read):
                    result = MODULE.capture_mock_events(19121)
                self.assertEqual("unavailable", result["status"])
                self.assertLessEqual(requested, MODULE.MAX_MOCK_BYTES + 1)
                event_path.write_bytes(b"x" * (MODULE.MAX_MOCK_BYTES + 1))
                self.assertEqual("unavailable",
                                 MODULE.capture_mock_events(19121)["status"])
            finally:
                MODULE.MOCK_ROOT = old_root

    def test_cli_sigterm_records_cancelled_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            process = subprocess.Popen([
                sys.executable, str(MODULE_PATH), "--base-dir", tmp,
                "--client", "unused", "--port", "1", "--output-dir", str(output),
                "--delay", "30",
            ])
            deadline = time.monotonic() + 2
            while not (output / "status.json").exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            process.terminate()
            self.assertEqual(130, process.wait(timeout=2))
            self.assertIn('"status": "cancelled"',
                          (output / "status.json").read_text())

    def test_signal_cleanup_reaps_owned_child(self):
        process = subprocess.Popen(
            [sys.executable, "-c", "import time;time.sleep(30)"],
            start_new_session=True,
        )
        MODULE.CHILDREN.add(process)
        with self.assertRaises(InterruptedError):
            MODULE.terminate_children()
        self.assertIsNotNone(process.poll())
        MODULE.CHILDREN.discard(process)


if __name__ == "__main__":
    unittest.main()
