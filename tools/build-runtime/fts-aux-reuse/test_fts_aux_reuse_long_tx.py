#!/usr/bin/env python3

from __future__ import annotations

import importlib.util
import itertools
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path
from typing import Any


MODULE_PATH = Path(__file__).with_name("fts_aux_reuse_long_tx.py")
SPEC = importlib.util.spec_from_file_location("fts_aux_reuse_long_tx", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
long_tx = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = long_tx
SPEC.loader.exec_module(long_tx)


class FakeClient:
    def __init__(self, results: list[dict[str, Any]]) -> None:
        self.results = list(results)
        self.sql: list[str] = []

    def run(self, sql: str, *, check: bool = True) -> dict[str, Any]:
        self.sql.append(sql)
        if not self.results:
            raise AssertionError(f"unexpected SQL: {sql}")
        return self.results.pop(0)


class PersistentTransactionTest(unittest.TestCase):
    def test_real_child_process_stays_alive_between_commands_and_is_reaped(self) -> None:
        source = """#!/usr/bin/env python3
import re, sys
for line in sys.stdin:
    if line.startswith('QUIT'):
        break
    marker = re.search(r'LONG_TX_MARKER_[0-9A-F]+', line)
    print('1\\tAA', flush=True)
    if marker:
        print(marker.group(0), flush=True)
"""
        with tempfile.TemporaryDirectory() as tmp:
            executable = Path(tmp) / "fake_obclient.py"
            executable.write_text(source)
            executable.chmod(executable.stat().st_mode | stat.S_IXUSR)

            class Client:
                command = [str(executable)]

            tx = long_tx.PersistentTransaction(Client())
            self.assertEqual([["1", "AA"]], tx.execute("BEGIN; SELECT 1", 2))
            self.assertIsNone(tx.proc.poll())
            self.assertEqual([["1", "AA"]], tx.execute("COMMIT", 2))
            cleanup = tx.close()
            self.assertTrue(cleanup["reaped"])
            self.assertIsNotNone(tx.proc.poll())


class BlockingGateTest(unittest.TestCase):
    TASK = {"ok": True, "rows": [["10", "9", "5", "2", "0"]]}
    AUX_UNAVAILABLE = {"ok": True, "rows": [["13", "1"], ["14", "1"]]}

    def test_running_task_without_snapshot_and_unavailable_aux_proves_wait(self) -> None:
        result = long_tx.evaluate_blocking_observation(True, self.TASK, self.AUX_UNAVAILABLE)
        self.assertTrue(result["passed"])
        self.assertEqual("PASS", result["classification"])

    def test_unobserved_task_is_coverage_boundary(self) -> None:
        result = long_tx.evaluate_blocking_observation(
            True, {"ok": True, "rows": []}, self.AUX_UNAVAILABLE)
        self.assertEqual("COVERAGE_BOUNDARY", result["classification"])

    def test_ddl_completion_before_commit_is_fail(self) -> None:
        result = long_tx.evaluate_blocking_observation(False, self.TASK, self.AUX_UNAVAILABLE)
        self.assertEqual("FAIL", result["classification"])

    def test_snapshot_before_commit_is_fail(self) -> None:
        task = {"ok": True, "rows": [["10", "9", "5", "2", "12345"]]}
        result = long_tx.evaluate_blocking_observation(True, task, self.AUX_UNAVAILABLE)
        self.assertEqual("FAIL", result["classification"])
        self.assertIn("snapshot", result["reason"])

    def test_both_aux_available_before_commit_is_fail(self) -> None:
        aux = {"ok": True, "rows": [["13", "2"], ["14", "2"]]}
        result = long_tx.evaluate_blocking_observation(True, self.TASK, aux)
        self.assertEqual("FAIL", result["classification"])

    def test_parent_prepare_without_child_waiter_is_only_coverage_boundary(self) -> None:
        parent = {"ok": True, "rows": [["9", "0", "7", "25", "0"]]}
        result = long_tx.evaluate_blocking_observation(True, parent, self.AUX_UNAVAILABLE)
        self.assertEqual("COVERAGE_BOUNDARY", result["classification"])
        self.assertIn("WAIT_TRANS_END", result["reason"])

    def test_changing_waiter_never_proves_one_second_barrier(self) -> None:
        ticks = itertools.count()
        tasks = itertools.count(10)
        ddl = mock.Mock()
        ddl.poll.return_value = None
        with mock.patch.object(long_tx.time, "monotonic", side_effect=lambda: next(ticks) / 10), \
             mock.patch.object(long_tx.time, "sleep"), \
             mock.patch.object(long_tx, "task_rows", side_effect=lambda *_: {
                 "ok": True, "rows": [[str(next(tasks)), "9", "5", "2", "0"]]}), \
             mock.patch.object(long_tx, "aux_status_rows", return_value=self.AUX_UNAVAILABLE):
            result = long_tx.wait_for_blocking(object(), ddl, "123", 2)
        self.assertFalse(result["passed"])
        self.assertEqual("COVERAGE_BOUNDARY", result["classification"])


class MutationOracleTest(unittest.TestCase):
    DB = "fts_aux_longtx_0123456789abcdef"

    def test_exact_base_and_match_ids_pass(self) -> None:
        client = FakeClient([
            {"ok": True, "rows": long_tx.expected_uncommitted_inside()},
            {"ok": True, "rows": [["101"]]},
            {"ok": True, "rows": [["1"]]},
            {"ok": True, "rows": []},
        ])
        result = long_tx.verify_mutations(client, self.DB, "docs")
        self.assertTrue(result["passed"])
        self.assertIn("MATCH(body)", client.sql[1])

    def test_equal_but_stale_match_results_fail(self) -> None:
        client = FakeClient([
            {"ok": True, "rows": long_tx.expected_uncommitted_inside()},
            {"ok": True, "rows": []},
            {"ok": True, "rows": []},
            {"ok": True, "rows": []},
        ])
        result = long_tx.verify_mutations(client, self.DB, "docs")
        self.assertTrue(result["base"]["passed"])
        self.assertFalse(result["passed"])

    def test_seed_delete_token_is_unique_and_present_before_transaction(self) -> None:
        tokens = list(long_tx.MUTATION["tokens"].values())
        self.assertEqual(3, len(set(tokens)))
        self.assertIn(long_tx.MUTATION["tokens"]["delete"], long_tx.SEED[1][1])

    def test_partition_routing_failure_is_not_hidden_by_global_match(self) -> None:
        client = FakeClient([
            {"ok": True, "rows": long_tx.expected_uncommitted_inside()},
            {"ok": True, "rows": [["101"]]},
            {"ok": True, "rows": [["1"]]},
            {"ok": True, "rows": []},
            {"ok": True, "rows": []},  # The inserted row is missing under id pruning.
            {"ok": True, "rows": [["TEXT RETRIEVAL SCAN"]]},
            {"ok": True, "rows": [["1"]]},
            {"ok": True, "rows": [["TEXT RETRIEVAL SCAN"]]},
            {"ok": True, "rows": []},
            {"ok": True, "rows": [["TEXT RETRIEVAL SCAN"]]},
        ])
        result = long_tx.verify_mutations(
            client, self.DB, "docs", require_partition_routing=True)
        self.assertTrue(all(item["passed"] for item in result["match"].values()))
        self.assertFalse(result["partition_routing"]["insert"]["passed"])
        self.assertFalse(result["passed"])


class OwnershipTest(unittest.TestCase):
    DB = "fts_aux_longtx_0123456789abcdef"

    def test_wrong_marker_never_drops_database(self) -> None:
        client = FakeClient([{"ok": True, "rows": [["other"]]}])
        result = long_tx.cleanup_owned(client, self.DB, "ours")
        self.assertFalse(result["dropped"])
        self.assertEqual(1, len(client.sql))

    def test_unsafe_name_never_runs_sql(self) -> None:
        client = FakeClient([])
        result = long_tx.cleanup_owned(client, "production", "ours")
        self.assertFalse(result["dropped"])
        self.assertEqual([], client.sql)

    def test_task_cleanup_checks_parent_and_normal_partition_child_types(self) -> None:
        client = FakeClient([{"ok": True, "rows": []}])
        result = long_tx.wait_task_cleanup(client, ["11", "12"], "100", 1)
        self.assertTrue(result["passed"])
        self.assertIn("task_id IN (11,12)", client.sql[0])
        self.assertIn("ddl_type IN (7,5,10)", client.sql[0])


if __name__ == "__main__":
    unittest.main()
