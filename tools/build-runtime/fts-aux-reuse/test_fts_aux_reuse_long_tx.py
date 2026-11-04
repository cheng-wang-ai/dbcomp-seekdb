#!/usr/bin/env python3

from __future__ import annotations

import importlib.util
import itertools
import os
import stat
import sys
import tempfile
import time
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


class PretaskBaseLockGateTest(unittest.TestCase):
    DB = "fts_aux_longtx_0123456789abcdef"
    TABLE = "normal_docs"
    TABLE_ID = "500101"
    TRACE = "YB427F000001-00065F6CEBBBF1D9-0-0"
    EMPTY_TASKS = {"ok": True, "rows": []}
    AUX_UNAVAILABLE = {"ok": True, "rows": [["13", "1"], ["14", "1"]]}
    PROCESS_VISIBLE = {"ok": True, "visible": True, "visible_rows": [["owned create"]]}
    TX_PROOF = {"passed": True, "persistent_client_running": True}
    TASK = {"ok": True, "rows": [["10", "9", "5", "2", "0"]]}

    def _adjust(self, *, db: str | None = None, table: str | None = None,
                trace: str | None = None) -> str:
        return (f'[2026-11-04 05:49:04.400000] INFO [STORAGE.FTS] adjust_fts_args '
                f'[ReqWorker][{trace or self.TRACE}] adjust fts arg finished '
                f'(index_arg={{table_name:"{table or self.TABLE}",'
                f'database_name:"{db or self.DB}"}})')

    def _lock(self, stamp: str, *, trace: str | None = None,
              table_id: str | None = None) -> str:
        return (f'[{stamp}] INFO [STORAGE.TABLELOCK] process_lock_task_ '
                f'[ReqWorker][{trace or self.TRACE}] [table lock] '
                f'lock_table(ret=-6003, ctx={{table_id_:{table_id or self.TABLE_ID},'
                ' partition_id_:18446744073709551615})')

    def _inspect(self, lines: list[str], **kwargs: Any) -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            log_dir = base / "log"
            log_dir.mkdir()
            log = log_dir / "seekdb.log"
            log.write_text("before CREATE\n")
            cursor = long_tx.capture_log_cursor(base)
            with log.open("a") as stream:
                stream.write("\n".join(lines) + "\n")
            now = kwargs.pop("now_epoch", time.mktime(time.strptime(
                "2026-11-04 05:49:06", "%Y-%m-%d %H:%M:%S")))
            return long_tx.inspect_pretask_lock_log(
                base, self.DB, self.TABLE, self.TABLE_ID,
                cursor=cursor, now_epoch=now, **kwargs)

    def _valid_lines(self) -> list[str]:
        return [self._adjust(),
                self._lock("2026-11-04 05:49:04.491506"),
                self._lock("2026-11-04 05:49:05.655050")]

    def test_real_shape_trace_bound_conflicts_validate_harness_protocol(self) -> None:
        window_start = time.mktime(time.strptime(
            "2026-11-04 05:49:04", "%Y-%m-%d %H:%M:%S")) + 0.5
        evidence = self._inspect(self._valid_lines(), window_start_epoch=window_start)
        self.assertTrue(evidence["validated"])
        self.assertEqual(self.TRACE, evidence["validated_trace"])
        self.assertGreaterEqual(evidence["candidates"][0]["span_seconds"], 1.0)
        self.assertLess(evidence["candidates"][0]["first_lock_epoch"],
                        evidence["candidates"][0]["last_lock_epoch"])
        self.assertTrue(evidence["candidates"][0]["stable_window_bound"])
        gate = long_tx.evaluate_pretask_observation(
            True, self.EMPTY_TASKS, self.AUX_UNAVAILABLE,
            self.PROCESS_VISIBLE, evidence, self.TX_PROOF)
        self.assertTrue(gate["passed"])
        self.assertEqual("pre_task_base_lock", gate["stage"])
        self.assertIn("not a child or docword barrier", gate["scope"])

    def test_wrong_database_table_or_trace_cannot_validate(self) -> None:
        cases = [
            [self._adjust(db="fts_aux_longtx_ffffffffffffffff"),
             self._lock("2026-11-04 05:49:04.4"),
             self._lock("2026-11-04 05:49:05.6")],
            [self._adjust(table="other_docs"),
             self._lock("2026-11-04 05:49:04.400000"),
             self._lock("2026-11-04 05:49:05.600000")],
            [self._adjust(),
             self._lock("2026-11-04 05:49:04.400000", trace="YB1-AAAA-0-0"),
             self._lock("2026-11-04 05:49:05.600000", trace="YB1-AAAA-0-0")],
            [self._adjust(),
             self._lock("2026-11-04 05:49:04.400000", table_id="500102"),
             self._lock("2026-11-04 05:49:05.600000", table_id="500102")],
        ]
        for lines in cases:
            with self.subTest(lines=lines[0]):
                self.assertFalse(self._inspect(lines)["validated"])

    def test_one_lock_or_subsecond_span_cannot_validate(self) -> None:
        one = self._inspect([self._adjust(), self._lock("2026-11-04 05:49:05.000000")])
        short = self._inspect([
            self._adjust(), self._lock("2026-11-04 05:49:04.900000"),
            self._lock("2026-11-04 05:49:05.100000")])
        self.assertFalse(one["validated"])
        self.assertFalse(short["validated"])

    def test_stale_old_lock_or_pre_window_span_cannot_be_reused(self) -> None:
        stale_now = time.mktime(time.strptime(
            "2026-11-04 05:49:08", "%Y-%m-%d %H:%M:%S"))
        stale = self._inspect(self._valid_lines(), now_epoch=stale_now)
        after_locks = time.mktime(time.strptime(
            "2026-11-04 05:49:06", "%Y-%m-%d %H:%M:%S"))
        pre_window = self._inspect(
            self._valid_lines(), window_start_epoch=after_locks)
        self.assertFalse(stale["validated"])
        self.assertGreater(stale["candidates"][0]["fresh_age_seconds"], 2.0)
        self.assertFalse(pre_window["validated"])
        self.assertFalse(pre_window["candidates"][0]["stable_window_bound"])
        precommit = long_tx.evaluate_pretask_observation(
            True, self.EMPTY_TASKS, self.AUX_UNAVAILABLE,
            self.PROCESS_VISIBLE, stale, self.TX_PROOF)
        self.assertEqual("COVERAGE_BOUNDARY", precommit["classification"])
        self.assertFalse(precommit["passed"])

    def test_generic_trace_shape_is_supported(self) -> None:
        trace = "Y100B-00065F6CEBBBF1D9-0-0"
        lines = [self._adjust(trace=trace),
                 self._lock("2026-11-04 05:49:04.491506", trace=trace),
                 self._lock("2026-11-04 05:49:05.655050", trace=trace)]
        result = self._inspect(lines)
        self.assertTrue(result["validated"])
        self.assertEqual(trace, result["validated_trace"])

    def test_embedded_table_field_and_unlock_event_are_rejected(self) -> None:
        embedded = [self._adjust(),
                    self._lock("2026-11-04 05:49:04.491506").replace(
                        "table_id_:", "data_table_id_:"),
                    self._lock("2026-11-04 05:49:05.655050").replace(
                        "table_id_:", "data_table_id_:")]
        unlock = [self._adjust(),
                  self._lock("2026-11-04 05:49:04.491506").replace(
                      "lock_table(", "unlock_table("),
                  self._lock("2026-11-04 05:49:05.655050").replace(
                      "lock_table(", "unlock_table(")]
        self.assertFalse(self._inspect(embedded)["validated"])
        self.assertFalse(self._inspect(unlock)["validated"])

    def test_pre_create_lock_lines_are_excluded_by_captured_offset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "log").mkdir()
            log = base / "log" / "seekdb.log"
            log.write_text("\n".join(self._valid_lines()) + "\n")
            cursor = long_tx.capture_log_cursor(base)
            with log.open("a") as stream:
                stream.write("unrelated post-create line\n")
            now = time.mktime(time.strptime("2026-11-04 05:49:06", "%Y-%m-%d %H:%M:%S"))
            result = long_tx.inspect_pretask_lock_log(
                base, self.DB, self.TABLE, self.TABLE_ID, cursor=cursor, now_epoch=now)
        self.assertFalse(result["validated"])
        self.assertEqual(cursor["offset"], result["tail_start"])

    def test_processlist_requires_exact_owned_create_database_and_table(self) -> None:
        client = FakeClient([{"ok": True, "rows": [
            ["1", "root", "host", self.DB, "Query", "1", "", "CREATE FULLTEXT INDEX fti ON "
             f"{self.DB}.{self.TABLE}_other(body) WITH PARSER ik"],
            ["2", "root", "host", self.DB, "Query", "1", "", "CREATE FULLTEXT INDEX fti ON "
             f"`{self.DB}`.`{self.TABLE}`(body) WITH PARSER ik"],
        ]}])
        result = long_tx.processlist_create(client, self.DB, self.TABLE)
        self.assertTrue(result["visible"])
        self.assertEqual(1, len(result["visible_rows"]))

    def test_missing_processlist_positive_snapshot_and_ended_ddl_reject(self) -> None:
        lock = {"validated": True}
        missing = long_tx.evaluate_pretask_observation(
            True, self.EMPTY_TASKS, self.AUX_UNAVAILABLE,
            {"ok": True, "visible": False}, lock, self.TX_PROOF)
        snapshot = long_tx.evaluate_pretask_observation(
            True, {"ok": True, "rows": [["1", "0", "7", "25", "9"]]},
            self.AUX_UNAVAILABLE, self.PROCESS_VISIBLE, lock, self.TX_PROOF)
        ended = long_tx.evaluate_pretask_observation(
            False, self.EMPTY_TASKS, self.AUX_UNAVAILABLE,
            self.PROCESS_VISIBLE, lock, self.TX_PROOF)
        self.assertEqual("COVERAGE_BOUNDARY", missing["classification"])
        self.assertEqual("FAIL", snapshot["classification"])
        self.assertEqual("FAIL", ended["classification"])

    def test_any_existing_task_is_not_mislabeled_pretask(self) -> None:
        result = long_tx.evaluate_pretask_observation(
            True, {"ok": True, "rows": [["1", "0", "7", "25", "0"]]},
            self.AUX_UNAVAILABLE, self.PROCESS_VISIBLE,
            {"validated": True}, self.TX_PROOF)
        self.assertFalse(result["passed"])
        self.assertNotEqual("pre_task_base_lock", result.get("stage"))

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

    def test_run_table_initializes_shared_report_before_first_sql_failure(self) -> None:
        report: dict[str, Any] = {}
        with self.assertRaises(AssertionError):
            long_tx.run_table(FakeClient([]), self.DB, "docs", False, 1, out=report)
        self.assertEqual("docs", report["table"])
        self.assertFalse(report["passed"])


if __name__ == "__main__":
    unittest.main()
