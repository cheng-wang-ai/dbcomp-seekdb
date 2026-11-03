#!/usr/bin/env python3

import json
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path


WRAPPER_PATH = Path(__file__).resolve().parents[1] / "run-selected-mysqltests.py"

FAKE_RUNNER = r'''
import argparse
import json
from pathlib import Path
from types import SimpleNamespace

READY_TIMEOUT = 1
OBSERVED = []
MODE = None

class RunnerError(RuntimeError):
    pass

def discover_cases(_repo_root):
    return []

def files_equal_ignoring_trailing_whitespace(_expected, _actual):
    return False

def destroy_instance(*_args, **_kwargs):
    return None

def mysqltest_environment(_args):
    if MODE == "missing-pwd":
        return {"MARKER": "preserved"}
    return {"PWD": "/stale/repository/root", "MARKER": "preserved"}

def run_case(args, _deploy_dir, case, _tmp_dir, _log_dir):
    environment = mysqltest_environment(args)
    OBSERVED.append(
        {
            "case": case.name,
            "pwd": environment.get("PWD"),
            "marker": environment.get("MARKER"),
        }
    )
    if MODE == "failure-restore" and case.name.startswith("file_sql."):
        return 1, "expected file_sql failure\n"
    return 0, ""

def main(argv):
    global MODE
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--deploy-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    MODE = args.mode
    args.work_dir = args.work_dir.resolve()
    args.work_dir.mkdir(parents=True, exist_ok=True)
    args.base_dir = args.work_dir / "instance"
    args.obclient = args.work_dir / "obclient"
    args.seekdb = args.work_dir / "seekdb"
    args.host = "127.0.0.1"
    args.port = 10000

    names = {
        "file-only": ("file_sql.file_sql_basic",),
        "non-file": ("ai_function.fixture",),
        "success-restore": ("file_sql.file_sql_basic", "ai_function.fixture"),
        "failure-restore": ("file_sql.file_sql_basic", "ai_function.fixture"),
        "missing-pwd": ("file_sql.file_sql_basic", "ai_function.fixture"),
    }[MODE]
    for name in names:
        case = SimpleNamespace(
            name=name,
            result_file=args.work_dir / (name.replace(".", "_") + ".result"),
        )
        run_case(args, args.deploy_dir.resolve(), case, args.work_dir, args.work_dir)
    (args.work_dir / "observed.json").write_text(json.dumps(OBSERVED))
    return 0
'''


class FileSqlPwdTest(unittest.TestCase):
    def run_wrapper(self, mode):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            deploy = root / "repo" / "tools" / "deploy"
            deploy.mkdir(parents=True)
            work = root / "work"
            runner = root / "fake_runner.py"
            runner.write_text(textwrap.dedent(FAKE_RUNNER), encoding="utf-8")
            result = subprocess.run(
                [
                    sys.executable,
                    str(WRAPPER_PATH),
                    "--runner", str(runner),
                    "--suite", "file_sql",
                    "--",
                    "--mode", mode,
                    "--work-dir", str(work),
                    "--deploy-dir", str(deploy),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout)
            observed = json.loads((work / "observed.json").read_text())
            self.assertFalse((work / "mysql_test").exists())
            return deploy.resolve(), observed

    def test_file_sql_uses_runner_deploy_directory_as_pwd(self):
        deploy, observed = self.run_wrapper("file-only")
        self.assertEqual(observed[0]["pwd"], str(deploy))
        self.assertEqual(observed[0]["marker"], "preserved")

    def test_non_file_sql_case_keeps_original_pwd(self):
        _, observed = self.run_wrapper("non-file")
        self.assertEqual(observed[0]["pwd"], "/stale/repository/root")

    def test_success_restores_original_pwd_for_next_case(self):
        deploy, observed = self.run_wrapper("success-restore")
        self.assertEqual(
            [entry["pwd"] for entry in observed],
            [str(deploy), "/stale/repository/root"],
        )

    def test_failure_restores_original_pwd_for_next_case(self):
        deploy, observed = self.run_wrapper("failure-restore")
        self.assertEqual(
            [entry["pwd"] for entry in observed],
            [str(deploy), "/stale/repository/root"],
        )

    def test_missing_pwd_is_added_only_for_file_sql_case(self):
        deploy, observed = self.run_wrapper("missing-pwd")
        self.assertEqual([entry["pwd"] for entry in observed], [str(deploy), None])
        self.assertEqual([entry["marker"] for entry in observed], ["preserved"] * 2)


if __name__ == "__main__":
    unittest.main()
