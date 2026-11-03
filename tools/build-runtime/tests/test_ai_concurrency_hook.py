#!/usr/bin/env python3

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


WRAPPER_PATH = Path(__file__).resolve().parents[1] / "run-selected-mysqltests.py"
SPEC = importlib.util.spec_from_file_location("selected_mysqltests", WRAPPER_PATH)
wrapper = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wrapper)

FAKE_RUNNER = r'''
import argparse
from pathlib import Path
from types import SimpleNamespace

READY_TIMEOUT = 600

class RunnerError(RuntimeError):
    pass

def discover_cases(_repo_root):
    return []

def files_equal_ignoring_trailing_whitespace(_expected, _actual):
    return False

def destroy_instance(*_args, **_kwargs):
    return None

def run_sdb(*_args, **_kwargs):
    return None

def execute_init_sql(*_args, **_kwargs):
    return None

def run_case(args, _deploy_dir, _case, _tmp_dir, _log_dir):
    if args.mode == "interrupt":
        raise KeyboardInterrupt()
    if args.mode == "no-pass":
        return 1, "original failure\n"
    return 0, "original success\n"

def main(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    options = parser.parse_args(argv)
    options.work_dir = options.work_dir.resolve()
    options.base_dir = options.work_dir / "instance"
    options.obclient = options.work_dir / "obclient"
    options.seekdb = options.work_dir / "seekdb"
    options.host = "127.0.0.1"
    options.port = 10101
    options.work_dir.mkdir(parents=True)
    prepare_instance(options, Path.cwd(), Path("sdb.py"), Path.cwd())
    case = SimpleNamespace(name="ai_function.fixture", result_file=options.work_dir / "fixture.result")
    first = run_case(options, Path.cwd(), case, options.work_dir, options.work_dir)
    if options.mode in ("success-twice", "timeout-official7") and first != (0, "original success\n"):
        return 99
    if options.mode == "success-twice":
        second = run_case(options, Path.cwd(), case, options.work_dir, options.work_dir)
        if second != (0, "original success\n"):
            return 98
    return 7 if options.mode == "timeout-official7" else 0
'''


class AiConcurrencyHookTest(unittest.TestCase):
    def test_exact_case_filter_combines_with_suite_filter(self):
        cases = [
            SimpleNamespace(name="fts_index.partitioned_simple_query"),
            SimpleNamespace(name="fts_index.simple_query"),
            SimpleNamespace(name="ai_column.fixture"),
        ]
        selected = wrapper.select_cases(
            cases,
            ["fts_index"],
            ["fts_index/simple_query"],
            RuntimeError,
        )
        self.assertEqual(
            [case.name for case in selected],
            ["fts_index.simple_query"],
        )

    def test_exact_case_filter_accepts_multiple_cases(self):
        cases = [
            SimpleNamespace(name="fts_index.partitioned_simple_query"),
            SimpleNamespace(name="fts_index.simple_query"),
        ]
        selected = wrapper.select_cases(
            cases,
            ["fts_index"],
            [
                "fts_index/simple_query",
                "fts_index/partitioned_simple_query",
            ],
            RuntimeError,
        )
        self.assertEqual([case.name for case in selected], [case.name for case in cases])

    def test_exact_case_filter_fails_closed_for_missing_request(self):
        cases = [SimpleNamespace(name="fts_index.simple_query")]
        with self.assertRaisesRegex(
            RuntimeError,
            "requested mysqltest cases are missing: fts_index/missing",
        ):
            wrapper.select_cases(
                cases,
                ["fts_index"],
                ["fts_index/simple_query", "fts_index/missing"],
                RuntimeError,
            )

    def run_wrapper(self, mode, enabled, probe_behavior="passed"):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fake_runner = root / "fake_runner.py"
            fake_runner.write_text(textwrap.dedent(FAKE_RUNNER), encoding="utf-8")
            work_dir = root / "work"
            probe_calls = []
            watchdogs = []
            watchdog_signals = []

            class FakeWatchdog:
                def __init__(self, command, kwargs):
                    self.command = command
                    self.kwargs = kwargs
                    self.pid = 42000 + len(watchdogs)
                    self.returncode = None

                def poll(self):
                    return self.returncode

                def wait(self, timeout=None):
                    if self.returncode is None:
                        raise subprocess.TimeoutExpired(self.command, timeout)
                    return self.returncode

            def fake_popen(command, **kwargs):
                process = FakeWatchdog(command, kwargs)
                watchdogs.append(process)
                return process

            def fake_killpg(pid, sig):
                watchdog_signals.append((pid, sig))
                process = next(item for item in watchdogs if item.pid == pid)
                process.returncode = -sig

            def fake_subprocess(command, **kwargs):
                if any(str(item).endswith("ai-concurrency-runtime/runtime_probe.py") for item in command):
                    probe_calls.append((command, kwargs))
                    self.assertNotIn("--password", command)
                    self.assertEqual(kwargs["timeout"], 180)
                    self.assertIn("--base-dir", command)
                    self.assertEqual(kwargs["env"], {"LC_ALL": "C.UTF-8", "LANG": "C.UTF-8"})
                    if probe_behavior == "timeout":
                        raise subprocess.TimeoutExpired(command, 180, output="partial probe output\n")
                    payload = {"status": probe_behavior}
                    return subprocess.CompletedProcess(command, 0 if probe_behavior == "passed" else 1,
                                                       stdout=json.dumps(payload) + "\n")
                return subprocess.CompletedProcess(command, 0, stdout="diagnostic fixture\n")

            argv = [
                str(WRAPPER_PATH), "--runner", str(fake_runner), "--suite", "ai_function", "--",
                "--mode", mode, "--work-dir", str(work_dir),
            ]
            with mock.patch.object(sys, "argv", argv), \
                 mock.patch.dict(os.environ, {"RUN_AI_CONCURRENCY_CHECK": "1" if enabled else "0"}), \
                 mock.patch.object(wrapper.subprocess, "run", side_effect=fake_subprocess), \
                 mock.patch.object(wrapper.subprocess, "Popen", side_effect=fake_popen), \
                 mock.patch.object(wrapper.os, "killpg", side_effect=fake_killpg):
                try:
                    status = wrapper.main()
                    interrupted = False
                except KeyboardInterrupt:
                    status = None
                    interrupted = True
            files = {
                path.name: path.read_text(encoding="utf-8")
                for path in work_dir.glob("ai-concurrency-*")
            }
            current_case = json.loads(
                (work_dir / "current-case.json").read_text(encoding="utf-8")
            )
            self.assertEqual(current_case["name"], "ai_function.fixture")
            self.assertEqual(
                current_case["attempt"], 2 if mode == "success-twice" else 1
            )
            expected_status = {
                "interrupt": "interrupted",
                "no-pass": "failed",
            }.get(mode, "passed")
            self.assertEqual(current_case["status"], expected_status)
            self.assertIsInstance(current_case["start_time_unix"], float)
            self.assertEqual(len(watchdogs), 2 if mode == "success-twice" else 1)
            for process in watchdogs:
                self.assertTrue(process.kwargs["start_new_session"])
                self.assertEqual(process.command[-2:], ["--delay", "120"])
                self.assertNotIn("--password", process.command)
                self.assertEqual(
                    process.kwargs["env"].keys(), {"LANG", "LC_ALL", "PATH"}
                )
                self.assertIsNotNone(process.returncode)
            self.assertEqual(
                [sig for _, sig in watchdog_signals],
                [wrapper.signal.SIGTERM] * len(watchdogs),
            )
            return status, interrupted, probe_calls, files

    def test_probe_runs_once_after_first_success(self):
        status, interrupted, calls, files = self.run_wrapper("success-twice", True)
        self.assertFalse(interrupted)
        self.assertEqual(status, 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(files["ai-concurrency-status.txt"], "exit=0 result=passed\n")

    def test_timeout_preserves_later_official_failure(self):
        status, interrupted, calls, files = self.run_wrapper(
            "timeout-official7", True, probe_behavior="timeout"
        )
        self.assertFalse(interrupted)
        self.assertEqual(status, 7)
        self.assertEqual(len(calls), 1)
        self.assertEqual(files["ai-concurrency-status.txt"], "exit=124 result=failed\n")

    def test_timeout_fails_closed_after_official_success(self):
        status, _, calls, _ = self.run_wrapper("success-twice", True, probe_behavior="timeout")
        self.assertEqual(status, wrapper.AI_CONCURRENCY_FAILURE)
        self.assertEqual(len(calls), 1)

    def test_disabled_flag_does_not_touch_probe(self):
        status, interrupted, calls, files = self.run_wrapper("success-twice", False)
        self.assertFalse(interrupted)
        self.assertEqual(status, 0)
        self.assertEqual(calls, [])
        self.assertEqual(files, {})

    def test_no_passing_case_remains_not_run_and_fails_closed(self):
        status, interrupted, calls, files = self.run_wrapper("no-pass", True)
        self.assertFalse(interrupted)
        self.assertEqual(status, wrapper.AI_CONCURRENCY_FAILURE)
        self.assertEqual(calls, [])
        self.assertEqual(files["ai-concurrency-status.txt"], "not_run\n")

    def test_original_interrupt_propagates_without_probe(self):
        status, interrupted, calls, files = self.run_wrapper("interrupt", True)
        self.assertIsNone(status)
        self.assertTrue(interrupted)
        self.assertEqual(calls, [])
        self.assertEqual(files["ai-concurrency-status.txt"], "not_run\n")


if __name__ == "__main__":
    unittest.main()
