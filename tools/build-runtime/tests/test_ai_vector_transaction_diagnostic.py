#!/usr/bin/env python3

import importlib.util
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "ai-vector-transaction-diagnostic.py"
SPEC = importlib.util.spec_from_file_location("ai_vector_transaction_diagnostic", SCRIPT)
DIAGNOSTIC = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(DIAGNOSTIC)
REPO_ROOT = Path(__file__).resolve().parents[3]
if not (REPO_ROOT / "tools/deploy").is_dir():
    REPO_ROOT = REPO_ROOT / "repos" / "seekdb"
DEPLOY_DIR = REPO_ROOT / "tools" / "deploy"
TEST_FILE = (
    DEPLOY_DIR
    / "mysql_test/test_suite/ai_column/t/ai_column_vector_index.test"
)
RESULT_FILE = (
    DEPLOY_DIR
    / "mysql_test/test_suite/ai_column/r/mysql/ai_column_vector_index.result"
)


FAKE_MYSQLTEST = r'''#!/usr/bin/env python3
import os
import subprocess
import sys
import time
from pathlib import Path

mode = os.environ.get("FAKE_MYSQLTEST_MODE", "capture")
if "--help" in sys.argv:
    if mode == "no-record":
        print("mysqltest help")
    else:
        print("mysqltest help --record")
    raise SystemExit(0)

Path(os.environ["FAKE_INVOKED"]).write_text("invoked\n")
if mode == "sleep":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    Path(os.environ["FAKE_CHILD_PID"]).write_text(str(child.pid))
    time.sleep(30)
if mode == "replace-state":
    state = Path("/tmp/seekdb_ai_column_mock_19129")
    replaced = Path(os.environ["FAKE_REPLACED_STATE"])
    state.rename(replaced)
    state.mkdir()
    (state / "foreign-sentinel").write_text("do not remove\n")
if mode == "fail":
    raise SystemExit(7)

result = next(item.split("=", 1)[1] for item in sys.argv if item.startswith("--result-file="))
test_file = next(item.split("=", 1)[1] for item in sys.argv if item.startswith("--test-file="))
Path(result).write_text("recorded\n" + Path(test_file).read_text())
'''

FAKE_WRAPPER_RUNNER = r'''
import argparse
import json
import os
from pathlib import Path
from types import SimpleNamespace

READY_TIMEOUT = 1

class RunnerError(RuntimeError):
    pass

def discover_cases(_repo_root):
    return []

def files_equal_ignoring_trailing_whitespace(_expected, _actual):
    return False

def destroy_instance(*_args, **_kwargs):
    return None

def mysqltest_environment(_args):
    return os.environ.copy()

def run_case(_args, _deploy_dir, _case, _tmp_dir, _log_dir):
    return 1, "original vector failure\n"

def main(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--deploy-dir", type=Path, required=True)
    parser.add_argument("--mysqltest", type=Path, required=True)
    parser.add_argument("--test-file", type=Path, required=True)
    parser.add_argument("--result-file", type=Path, required=True)
    args = parser.parse_args(argv)
    args.work_dir.mkdir(parents=True)
    args.base_dir = args.work_dir / "instance"
    args.obclient = args.work_dir / "obclient"
    args.seekdb = args.work_dir / "seekdb"
    args.host = "127.0.0.1"
    args.port = 10000
    case = SimpleNamespace(
        name="ai_column.ai_column_vector_index",
        test_file=args.test_file,
        result_file=args.result_file,
    )
    results = [
        run_case(args, args.deploy_dir, case, args.work_dir, args.work_dir),
        run_case(args, args.deploy_dir, case, args.work_dir, args.work_dir),
    ]
    (args.work_dir / "runner-results.json").write_text(json.dumps(results))
    return 0
'''


class AiVectorTransactionDiagnosticTest(unittest.TestCase):
    def make_fake_mysqltest(self, root):
        path = root / "mysqltest"
        path.write_text(textwrap.dedent(FAKE_MYSQLTEST), encoding="utf-8")
        path.chmod(0o755)
        return path

    def run_diagnostic(self, mode="capture", timeout="2", occupied=None):
        temporary = tempfile.TemporaryDirectory()
        root = Path(temporary.name)
        work = root / "work"
        work.mkdir()
        fake = self.make_fake_mysqltest(root)
        invoked = root / "invoked"
        child_pid = root / "child-pid"
        environment = os.environ.copy()
        environment.update(
            {
                "FAKE_MYSQLTEST_MODE": mode,
                "FAKE_INVOKED": str(invoked),
                "FAKE_CHILD_PID": str(child_pid),
                "FAKE_REPLACED_STATE": str(root / "replaced-state"),
            }
        )
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--mysqltest", str(fake),
                "--test-file", str(TEST_FILE),
                "--result-file", str(RESULT_FILE),
                "--deploy-dir", str(DEPLOY_DIR),
                "--work-dir", str(work),
                "--base-dir", str(root / "instance"),
                "--host", "127.0.0.1",
                "--port", "10000",
                "--timeout-seconds", timeout,
            ],
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
        status = json.loads(
            (work / DIAGNOSTIC.DIAGNOSTIC_DIR / "status.json").read_text()
        )
        return temporary, root, work, invoked, child_pid, result, status

    def test_copy_adds_observations_without_changing_originals(self):
        original = TEST_FILE.read_text(encoding="utf-8")
        transformed = DIAGNOSTIC.build_diagnostic_test(original, "safe123")
        self.assertIn("ai_col_vec_safe123", transformed)
        self.assertIn("vec_model_safe123", transformed)
        self.assertIn("127.0.0.1:19129", transformed)
        self.assertIn("execute diag_delta;", transformed)
        self.assertIn("execute diag_rowkey_vid;", transformed)
        self.assertIn("execute diag_vid_rowkey;", transformed)
        self.assertLess(
            transformed.index("execute diag_delta;"),
            transformed.index("old_vector_removed_from_ann"),
        )
        self.assertGreater(
            transformed.index("ordinary vector same-transaction visibility"),
            transformed.index("--exec python3 mysql_test/test_suite/ai_column/include/ai_column_mock.py stop 19129"),
        )
        self.assertIn("update vec_tx_safe123.docs set vec = null where id = 2;", transformed)
        self.assertEqual(TEST_FILE.read_text(encoding="utf-8"), original)

    def test_capture_records_owned_output_and_hashes(self):
        temporary, _, work, invoked, _, result, status = self.run_diagnostic()
        try:
            output = work / DIAGNOSTIC.DIAGNOSTIC_DIR
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertEqual(status["status"], "captured")
            self.assertTrue(status["diagnostic_only"])
            self.assertTrue(invoked.is_file())
            self.assertTrue((output / "observed.result").is_file())
            self.assertTrue(status["original_test_unchanged"])
            self.assertTrue(status["original_result_unchanged"])
            self.assertEqual(status["original_test_sha256"], DIAGNOSTIC.sha256_file(TEST_FILE))
            self.assertEqual(status["original_result_sha256"], DIAGNOSTIC.sha256_file(RESULT_FILE))
            self.assertNotIn("--password=admin", result.stdout)
            self.assertNotIn("--password=admin", json.dumps(status))
        finally:
            temporary.cleanup()

    def test_missing_record_support_is_unavailable_without_running_test(self):
        temporary, _, _, invoked, _, result, status = self.run_diagnostic("no-record")
        try:
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertEqual(status["status"], "unavailable")
            self.assertIn("--record", status["error"])
            self.assertFalse(invoked.exists())
        finally:
            temporary.cleanup()

    def test_timeout_kills_mysqltest_process_group(self):
        temporary, _, _, _, child_pid_path, result, status = self.run_diagnostic(
            "sleep", "0.2"
        )
        try:
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertEqual(status["status"], "unavailable")
            self.assertTrue(status["timed_out"])
            child_pid = int(child_pid_path.read_text())
            for _ in range(30):
                if not (Path("/proc") / str(child_pid)).exists():
                    break
                time.sleep(0.05)
            self.assertFalse((Path("/proc") / str(child_pid)).exists())
        finally:
            temporary.cleanup()

    def test_mysqltest_failure_cleans_only_owned_state(self):
        temporary, _, _, invoked, _, result, status = self.run_diagnostic("fail")
        try:
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertTrue(invoked.is_file())
            self.assertEqual(status["status"], "unavailable")
            self.assertEqual(status["mysqltest_exit"], 7)
            self.assertEqual(status["cleanup"], "cleaned")
            self.assertFalse(
                Path("/tmp/seekdb_ai_column_mock_{}".format(DIAGNOSTIC.MOCK_PORT)).exists()
            )
        finally:
            temporary.cleanup()

    def test_occupied_mock_port_is_unavailable_without_launch(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", DIAGNOSTIC.MOCK_PORT))
        listener.listen(1)
        try:
            temporary, _, _, invoked, _, result, status = self.run_diagnostic()
            try:
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertEqual(status["status"], "unavailable")
                self.assertIn("already in use", status["error"])
                self.assertFalse(invoked.exists())
            finally:
                temporary.cleanup()
        finally:
            listener.close()

    def test_preexisting_state_directory_is_not_modified(self):
        state = Path("/tmp/seekdb_ai_column_mock_{}".format(DIAGNOSTIC.MOCK_PORT))
        state.mkdir()
        sentinel = state / "foreign-sentinel"
        sentinel.write_text("keep\n", encoding="utf-8")
        try:
            temporary, _, _, invoked, _, result, status = self.run_diagnostic()
            try:
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertEqual(status["status"], "unavailable")
                self.assertEqual(status["cleanup"], "not_owned")
                self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep\n")
                self.assertFalse(invoked.exists())
            finally:
                temporary.cleanup()
        finally:
            shutil.rmtree(str(state))

    def test_existing_same_mock_server_is_not_killed(self):
        state = Path("/tmp/seekdb_ai_column_mock_{}".format(DIAGNOSTIC.MOCK_PORT))
        state.mkdir()
        sentinel = state / "foreign-sentinel"
        sentinel.write_text("keep\n", encoding="utf-8")
        mock_script = (
            DEPLOY_DIR
            / "mysql_test/test_suite/ai_column/include/ai_column_mock.py"
        )
        server = subprocess.Popen(
            [sys.executable, str(mock_script), "serve", str(DIAGNOSTIC.MOCK_PORT)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        (state / "server.pid").write_text(str(server.pid), encoding="ascii")
        try:
            for _ in range(50):
                try:
                    with socket.create_connection(
                        ("127.0.0.1", DIAGNOSTIC.MOCK_PORT), timeout=0.05
                    ):
                        break
                except OSError:
                    time.sleep(0.02)
            else:
                self.fail("mock server did not listen")
            temporary, _, _, invoked, _, result, status = self.run_diagnostic()
            try:
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertEqual(status["status"], "unavailable")
                self.assertEqual(status["cleanup"], "not_owned")
                self.assertIsNone(server.poll())
                self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep\n")
                self.assertFalse(invoked.exists())
            finally:
                temporary.cleanup()
        finally:
            try:
                os.killpg(server.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            server.wait(timeout=3)
            shutil.rmtree(str(state))

    def test_replaced_owned_directory_is_not_cleaned(self):
        temporary, root, _, _, _, result, status = self.run_diagnostic(
            "replace-state"
        )
        state = Path("/tmp/seekdb_ai_column_mock_{}".format(DIAGNOSTIC.MOCK_PORT))
        replaced = root / "replaced-state"
        try:
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertEqual(status["status"], "unavailable")
            self.assertIn("ownership changed", status["cleanup"])
            self.assertEqual(
                (state / "foreign-sentinel").read_text(encoding="utf-8"),
                "do not remove\n",
            )
            self.assertTrue((replaced / ".diagnostic-owner").is_file())
        finally:
            if state.exists():
                shutil.rmtree(str(state))
            if replaced.exists():
                shutil.rmtree(str(replaced))
            temporary.cleanup()

    def test_wrapper_runs_diagnostic_once_without_changing_case_result(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            work = root / "work"
            fake_mysqltest = self.make_fake_mysqltest(root)
            fake_runner = root / "fake_runner.py"
            fake_runner.write_text(
                textwrap.dedent(FAKE_WRAPPER_RUNNER), encoding="utf-8"
            )
            environment = os.environ.copy()
            environment.update(
                {
                    "RUN_AI_CONCURRENCY_CHECK": "0",
                    "FAKE_MYSQLTEST_MODE": "capture",
                    "FAKE_INVOKED": str(root / "invoked"),
                    "FAKE_CHILD_PID": str(root / "child-pid"),
                }
            )
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT.with_name("run-selected-mysqltests.py")),
                    "--runner", str(fake_runner),
                    "--suite", "file_sql",
                    "--",
                    "--work-dir", str(work),
                    "--deploy-dir", str(DEPLOY_DIR),
                    "--mysqltest", str(fake_mysqltest),
                    "--test-file", str(TEST_FILE),
                    "--result-file", str(RESULT_FILE),
                ],
                env=environment,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertEqual(
                json.loads((work / "runner-results.json").read_text()),
                [[1, "original vector failure\n"], [1, "original vector failure\n"]],
            )
            current = json.loads((work / "current-case.json").read_text())
            self.assertEqual(current["name"], "ai_column.ai_column_vector_index")
            self.assertEqual(current["attempt"], 2)
            self.assertEqual(current["status"], "failed")
            status = json.loads(
                (work / DIAGNOSTIC.DIAGNOSTIC_DIR / "status.json").read_text()
            )
            self.assertEqual(status["status"], "captured")
            self.assertFalse(
                (work / "ai-vector-transaction-diagnostic-launch.log").exists()
            )


if __name__ == "__main__":
    unittest.main()
