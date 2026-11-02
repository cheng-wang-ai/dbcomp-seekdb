#!/usr/bin/env python3

import importlib.util
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).parents[1] / "ai-case-diagnostics.py"
SPEC = importlib.util.spec_from_file_location("ai_case_diagnostics", MODULE_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class AiCaseDiagnosticsTest(unittest.TestCase):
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
                [sys.executable, "-c", code, str(pid_file)], timeout=0.2)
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
            (base_dir / "run").mkdir(parents=True)
            output = Path(tmp) / "out"
            client = Path(tmp) / "client.py"
            client.write_text("#!/usr/bin/env python3\nprint('7\\tQuery\\t2\\texecuting\\tsqlid\\ttxid\\t8\\ttrace\\tACTIVE')\n")
            client.chmod(0o755)
            server = subprocess.Popen([
                sys.executable, "-c", "import time;time.sleep(30)",
                "--base-dir={}".format(base_dir.resolve()),
            ])
            try:
                (base_dir / ".sdb-instance").write_text(
                    "seekdb-instance-v1\n{}\n".format(Path(sys.executable).resolve()))
                (base_dir / "run" / "seekdb.pid").write_text(str(server.pid))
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
