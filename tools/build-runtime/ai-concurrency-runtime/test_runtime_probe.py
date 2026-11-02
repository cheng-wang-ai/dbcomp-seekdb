import importlib.util
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace


PATH = Path(__file__).with_name("runtime_probe.py")
SPEC = importlib.util.spec_from_file_location("runtime_probe", PATH)
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)


class FakeClient:
    def __init__(self):
        self.sql = []

    def run(self, sql, *, check=True):
        self.sql.append((sql, check))
        rows = [["0123456789abcdef"]] if sql.startswith("SELECT token") else []
        return {"ok": True, "rows": rows}


class VisibilityClient:
    def __init__(self, denied_code=1054, allow_one=False):
        self.sql = []
        self.denied_code = denied_code
        self.allow_one = allow_one
        self.denial_count = 0

    def run(self, sql, *, check=True):
        self.sql.append((sql, check))
        if "SELECT a.table_id,c.column_name FROM oceanbase.__all_ai_column" in sql:
            return {"ok": True, "rows": [["500024", "__ai_state_18"],
                                           ["500024", "__ai_request_18"],
                                           ["500024", "__ai_spec_18"]]}
        if sql.startswith("SELECT `__ai_") or sql.startswith("UPDATE "):
            self.denial_count += 1
            if self.allow_one and self.denial_count == 1:
                return {"ok": True, "rows": []}
            return {"ok": False, "rows": [],
                    "error": f"ERROR {self.denied_code} (42S22): hidden column"}
        return {"ok": True, "rows": []}


class VectorRegressionClient:
    def __init__(self, primary_duplicate_code=1062, unique_duplicate_code=1062,
                 wrong_ann=False, empty_null_ann=False,
                 wrong_delete_rollback=False, empty_delete_ann=False,
                 wrong_recovery=False, cleanup_ok=True):
        self.sql = []
        self.primary_duplicate_code = primary_duplicate_code
        self.unique_duplicate_code = unique_duplicate_code
        self.wrong_ann = wrong_ann
        self.empty_null_ann = empty_null_ann
        self.wrong_delete_rollback = wrong_delete_rollback
        self.empty_delete_ann = empty_delete_ann
        self.wrong_recovery = wrong_recovery
        self.cleanup_ok = cleanup_ok
        self.deleted = False

    def run(self, sql, *, check=True):
        self.sql.append((sql, check))
        if sql.startswith("INSERT INTO") and "VALUES(5,50,'[2,0,0,0]')" in sql:
            return {"ok": False, "rows": [], "returncode": 1,
                    "error": f"ERROR {self.primary_duplicate_code} (23000): duplicate"}
        if sql.startswith("INSERT INTO") and "VALUES(6,20,'[2,0,0,0]')" in sql:
            return {"ok": False, "rows": [], "returncode": 1,
                    "error": f"ERROR {self.unique_duplicate_code} (23000): duplicate"}
        if sql.startswith("START TRANSACTION"):
            if "DELETE FROM" in sql:
                return {"ok": True, "rows": ([['1'], ['1'], ['4'], ['3'], ['0'], ['3']]
                                                if self.wrong_delete_rollback else
                                                [["1"], ["1"], ["4"], ["3"], ["1"], ["5"]])}
            return {"ok": True, "rows": [["1"], ["1"], ["2"]]}
        if sql.startswith("UPDATE ") and "SET id=5 WHERE id=2" in sql:
            return {"ok": True, "rows": [["1"], ["1"], ["5"]]}
        if sql.startswith("DELETE FROM"):
            self.deleted = True
            return {"ok": True, "rows": []}
        if sql.startswith("SELECT COUNT(*)=0"):
            return {"ok": True, "rows": [["1"]]}
        if sql.startswith("SELECT id FROM"):
            if "l2_distance(v,[0,0,0,0])" in sql and "LIMIT 3" in sql:
                empty = self.empty_null_ann or (self.deleted and self.empty_delete_ann)
                return {"ok": True, "rows": [] if empty else [["1"], ["4"], ["3"]]}
            if "l2_distance(v,[4,0,0,0])" in sql:
                return {"ok": True, "rows": [["3" if self.wrong_ann else "4"]]}
            return {"ok": True, "rows": [["3" if self.wrong_ann else "2"]]}
        if sql.startswith("SELECT v=[4,0,0,0]") and ";SELECT id FROM" in sql:
            return {"ok": True, "rows": ([['0'], ['1'], ['4'], ['3']]
                                           if self.wrong_recovery else
                                           [["1"], ["1"], ["4"], ["3"]])}
        if sql.startswith("SELECT v=") or sql.startswith("SELECT v IS NULL"):
            return {"ok": True, "rows": [["1"]]}
        if sql.startswith("DROP TABLE"):
            return {"ok": self.cleanup_ok, "rows": []}
        return {"ok": True, "rows": []}


class RuntimeProbeTest(unittest.TestCase):
    def test_peak_below_cap_is_inconclusive(self):
        self.assertEqual(probe.classify_peak(2, 3), "inconclusive")

    def test_peak_equal_to_cap_passes(self):
        self.assertEqual(probe.classify_peak(7, 7), "passed")

    def test_peak_above_cap_fails(self):
        self.assertEqual(probe.classify_peak(4, 3), "failed")

    def test_validate_result_rows_accepts_plain_text_values(self):
        rows = [[str(i), f"reply:probe-{i:03d}"] for i in range(1, probe.ROWS + 1)]
        self.assertEqual(probe.validate_result_rows(rows), (True, None))

    def test_validate_result_rows_rejects_quoted_json_string(self):
        rows = [[str(i), f"reply:probe-{i:03d}"] for i in range(1, probe.ROWS + 1)]
        rows[2][1] = '"reply:probe-003"'
        self.assertEqual(probe.validate_result_rows(rows),
                         (False, {"reason": "response_format_or_value_mismatch",
                                  "row": 3, "expected_format": "plain_text"}))

    def test_validate_result_rows_rejects_null_text(self):
        rows = [[str(i), f"reply:probe-{i:03d}"] for i in range(1, probe.ROWS + 1)]
        rows[4][1] = "NULL"
        self.assertEqual(probe.validate_result_rows(rows),
                         (False, {"reason": "response_format_or_value_mismatch",
                                  "row": 5, "expected_format": "plain_text"}))

    def test_validate_result_rows_rejects_wrong_row_count(self):
        rows = [[str(i), f"reply:probe-{i:03d}"] for i in range(1, probe.ROWS)]
        self.assertEqual(probe.validate_result_rows(rows),
                         (False, {"reason": "wrong_row_count", "count": 23}))

    def test_probe_server_backlog_exceeds_batch_size(self):
        self.assertGreater(probe.ProbeHTTPServer.request_queue_size, probe.ROWS)

    def test_sql_literal_encodes_untrusted_text(self):
        literal = probe.sql_literal("x'); DROP DATABASE prod; --")
        self.assertRegex(literal, r"^CONVERT\(UNHEX\('[0-9A-F]+'\) USING utf8mb4\)$")
        self.assertEqual(probe.sql_identifier("hidden` FROM prod --"),
                         "`hidden`` FROM prod --`")

    def test_rows_preserve_empty_fields(self):
        self.assertEqual(probe.parse_rows("1\t\n2\tvalue\n"), [["1", ""], ["2", "value"]])

    def test_tracker_counts_peak_and_completion_order(self):
        tracker = probe.Tracker()
        tracker.begin("a")
        tracker.begin("b")
        tracker.end("b")
        tracker.end("a")
        self.assertEqual(tracker.snapshot(), {
            "request_count": 2, "peak": 2, "completion_order": ["b", "a"]})

    def test_tracker_is_thread_safe(self):
        tracker = probe.Tracker()
        barrier = threading.Barrier(5)

        def visit(index):
            tracker.begin(str(index))
            barrier.wait()
            tracker.end(str(index))

        threads = [threading.Thread(target=visit, args=(i,)) for i in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(tracker.snapshot()["peak"], 5)

    def test_ordinary_suffix_echo_rejects_changed_prompt(self):
        class EchoClient:
            def run(self, _sql):
                tracker.begin(probe.ORDINARY_SUFFIX_PROMPT)
                tracker.end(probe.ORDINARY_SUFFIX_PROMPT)
                return {"ok": True, "rows": [["reply:ordinary-suffix"]]}

        tracker = probe.Tracker()
        owned = probe.Owned("ai_mc_probe_0123456789abcdef", "aimc_0123456789abcdef",
                            "aiep_0123456789abcdef", "0123456789abcdef")
        self.assertFalse(probe.run_ordinary_suffix_echo(EchoClient(), owned, tracker))

    def test_cleanup_only_uses_validated_owned_names(self):
        client = FakeClient()
        owned = probe.Owned("ai_mc_probe_0123456789abcdef", "aimc_0123456789abcdef",
                            "aiep_0123456789abcdef", "0123456789abcdef")
        probe.cleanup(client, owned, endpoint_created=True, model_created=True,
                      database_created=True)
        combined = "\n".join(sql for sql, _ in client.sql)
        self.assertIn(probe.sql_literal("aiep_0123456789abcdef"), combined)
        self.assertIn(probe.sql_literal("aimc_0123456789abcdef"), combined)
        self.assertIn("DROP DATABASE `ai_mc_probe_0123456789abcdef`", combined)

    def test_cleanup_reports_failed_drop(self):
        class FailingClient(FakeClient):
            def run(self, sql, *, check=True):
                result = super().run(sql, check=check)
                if "DROP_AI_MODEL_ENDPOINT" in sql:
                    result["ok"] = False
                return result

        owned = probe.Owned("ai_mc_probe_0123456789abcdef", "aimc_0123456789abcdef",
                            "aiep_0123456789abcdef", "0123456789abcdef")
        result = probe.cleanup(FailingClient(), owned, True, True, True)
        self.assertFalse(result["ok"])

    def test_cleanup_rejects_unowned_database_name(self):
        client = FakeClient()
        owned = probe.Owned("prod", "aimc_0123456789abcdef",
                            "aiep_0123456789abcdef", "0123456789abcdef")
        with self.assertRaises(ValueError):
            probe.cleanup(client, owned, False, False, True)
        self.assertEqual(client.sql, [])

    def test_companion_visibility_requires_select_and_update_1054(self):
        client = VisibilityClient()
        report, created = probe.run_companion_visibility(
            client, probe.Owned("ai_mc_probe_0123456789abcdef", "aimc_0123456789abcdef",
                                "aiep_0123456789abcdef", "0123456789abcdef"))
        self.assertTrue(created)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["select_denied_1054"], 3)
        self.assertEqual(report["update_denied_1054"], 3)

    def test_companion_visibility_rejects_wrong_error_code(self):
        report, _ = probe.run_companion_visibility(
            VisibilityClient(denied_code=1044),
            probe.Owned("ai_mc_probe_0123456789abcdef", "aimc_0123456789abcdef",
                        "aiep_0123456789abcdef", "0123456789abcdef"))
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["failure_stage"], "ordinary_visibility")

    def test_companion_visibility_rejects_accidental_access(self):
        report, _ = probe.run_companion_visibility(
            VisibilityClient(allow_one=True),
            probe.Owned("ai_mc_probe_0123456789abcdef", "aimc_0123456789abcdef",
                        "aiep_0123456789abcdef", "0123456789abcdef"))
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["select_denied_1054"], 2)

    def test_companion_cleanup_rejects_stale_ai_metadata_after_drop(self):
        class StaleMetadataClient(FakeClient):
            def run(self, sql, *, check=True):
                if sql.startswith("SET @dbcomp_prev_rb"):
                    self.cleanup_sql = sql
                    return {"ok": True, "rows": [["1"]]}
                if sql.startswith("SELECT COUNT(*) FROM oceanbase.__all_ai_column"):
                    return {"ok": True, "rows": [["1"]]}
                return super().run(sql, check=check)

        client = StaleMetadataClient()
        result = probe.cleanup_companion_visibility(
            client,
            probe.Owned("ai_mc_probe_0123456789abcdef", "aimc_0123456789abcdef",
                        "aiep_0123456789abcdef", "0123456789abcdef"), 500024)
        self.assertTrue(result["drop_table"])
        self.assertTrue(result["session_recyclebin_restored"])
        self.assertFalse(result["metadata_absent"])
        self.assertIn("SET SESSION recyclebin=OFF", client.cleanup_sql)
        self.assertNotIn("GLOBAL", client.cleanup_sql)

    def test_companion_cleanup_rejects_session_restore_mismatch(self):
        class RestoreMismatchClient(FakeClient):
            def run(self, sql, *, check=True):
                if sql.startswith("SET @dbcomp_prev_rb"):
                    return {"ok": True, "rows": [["0"]]}
                if sql.startswith("SELECT COUNT(*) FROM oceanbase.__all_ai_column"):
                    return {"ok": True, "rows": [["0"]]}
                return super().run(sql, check=check)

        result = probe.cleanup_companion_visibility(
            RestoreMismatchClient(),
            probe.Owned("ai_mc_probe_0123456789abcdef", "aimc_0123456789abcdef",
                        "aiep_0123456789abcdef", "0123456789abcdef"), 500024)
        self.assertTrue(result["drop_table"])
        self.assertFalse(result["session_recyclebin_restored"])
        self.assertTrue(result["metadata_absent"])

    def test_companion_cleanup_rejects_drop_failure(self):
        class DropFailureClient(FakeClient):
            def run(self, sql, *, check=True):
                if sql.startswith("SET @dbcomp_prev_rb"):
                    return {"ok": False, "rows": [], "error": "drop failed"}
                if sql.startswith("SELECT COUNT(*) FROM oceanbase.__all_ai_column"):
                    return {"ok": True, "rows": [["0"]]}
                return super().run(sql, check=check)

        result = probe.cleanup_companion_visibility(
            DropFailureClient(),
            probe.Owned("ai_mc_probe_0123456789abcdef", "aimc_0123456789abcdef",
                        "aiep_0123456789abcdef", "0123456789abcdef"), 500024)
        self.assertFalse(result["drop_table"])
        self.assertFalse(result["session_recyclebin_restored"])

    def test_vector_update_regression_covers_updates_null_rollback_and_duplicate(self):
        client = VectorRegressionClient()
        report = probe.run_vector_update_regression(
            client, "ai_mc_probe_0123456789abcdef", lambda: {"ok": True})
        self.assertEqual("passed", report["status"])
        self.assertEqual(["insert_after_index", "vector_30", "vector_5", "null",
                          "vector_1", "delete"],
                         [stage["name"] for stage in report["stages"]])
        self.assertTrue(all(stage["passed"] for stage in report["stages"]))
        self.assertTrue(report["rollback_restored"])
        self.assertTrue(report["primary_key_update"])
        self.assertTrue(report["duplicate_primary_key_1062"])
        self.assertTrue(report["duplicate_unique_key_1062"])
        self.assertTrue(report["delete_rollback_restored"])
        delete_stage = next(stage for stage in report["stages"] if stage["name"] == "delete")
        self.assertTrue(delete_stage["passed"])
        self.assertEqual([["1"], ["4"], ["3"]], delete_stage["ann_rows"])
        self.assertTrue(report["recovery_restored"])
        combined = "\n".join(sql for sql, _ in client.sql)
        self.assertIn("CREATE VECTOR INDEX idx_vector_regression", combined)
        self.assertIn("SET v=NULL WHERE id=2", combined)
        self.assertIn("START TRANSACTION", combined)
        self.assertIn("ROLLBACK", combined)
        self.assertLess(combined.index("VALUES(6,20,'[2,0,0,0]')"),
                        combined.index("DELETE FROM"))
        self.assertLess(combined.index("VALUES(5,50,'[2,0,0,0]')"),
                        combined.index("VALUES(6,20,'[2,0,0,0]')"))
        self.assertNotIn("CAST(v AS CHAR)", combined)

    def test_vector_update_regression_requires_exact_1062_and_ann_results(self):
        wrong_ann = probe.run_vector_update_regression(
            VectorRegressionClient(wrong_ann=True),
            "ai_mc_probe_0123456789abcdef", lambda: {"ok": True})
        empty_null_ann = probe.run_vector_update_regression(
            VectorRegressionClient(empty_null_ann=True),
            "ai_mc_probe_0123456789abcdef", lambda: {"ok": True})
        self.assertEqual("failed", wrong_ann["status"])
        self.assertTrue(any(not stage["passed"] for stage in wrong_ann["stages"]))
        self.assertEqual("failed", empty_null_ann["status"])
        null_stage = next(stage for stage in empty_null_ann["stages"]
                          if stage["name"] == "null")
        self.assertFalse(null_stage["passed"])
        self.assertEqual([], null_stage["ann_rows"])

    def test_vector_update_regression_requires_both_primary_and_unique_1062(self):
        wrong_primary = probe.run_vector_update_regression(
            VectorRegressionClient(primary_duplicate_code=4016),
            "ai_mc_probe_0123456789abcdef", lambda: {"ok": True})
        wrong_unique = probe.run_vector_update_regression(
            VectorRegressionClient(unique_duplicate_code=4016),
            "ai_mc_probe_0123456789abcdef", lambda: {"ok": True})
        self.assertEqual("failed", wrong_primary["status"])
        self.assertFalse(wrong_primary["duplicate_primary_key_1062"])
        self.assertTrue(wrong_primary["duplicate_unique_key_1062"])
        self.assertEqual("failed", wrong_unique["status"])
        self.assertTrue(wrong_unique["duplicate_primary_key_1062"])
        self.assertFalse(wrong_unique["duplicate_unique_key_1062"])

    def test_vector_update_regression_rejects_delete_ann_loss_and_rollback_loss(self):
        empty_delete = probe.run_vector_update_regression(
            VectorRegressionClient(empty_delete_ann=True),
            "ai_mc_probe_0123456789abcdef", lambda: {"ok": True})
        rollback_lost = probe.run_vector_update_regression(
            VectorRegressionClient(wrong_delete_rollback=True),
            "ai_mc_probe_0123456789abcdef", lambda: {"ok": True})
        self.assertEqual("failed", empty_delete["status"])
        delete_stage = next(stage for stage in empty_delete["stages"]
                            if stage["name"] == "delete")
        self.assertFalse(delete_stage["passed"])
        self.assertEqual([], delete_stage["ann_rows"])
        self.assertEqual("failed", rollback_lost["status"])
        self.assertFalse(rollback_lost["delete_rollback_restored"])
        self.assertEqual([["1"], ["1"], ["4"], ["3"], ["0"], ["3"]],
                         rollback_lost["delete_rollback_rows"])

    def test_vector_update_regression_rejects_recovery_loss(self):
        report = probe.run_vector_update_regression(
            VectorRegressionClient(wrong_recovery=True),
            "ai_mc_probe_0123456789abcdef", lambda: {"ok": True})
        self.assertEqual("failed", report["status"])
        self.assertFalse(report["recovery_restored"])

    def test_owned_restart_reproofs_and_uses_only_stop_start_wait_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            binary = base / "seekdb"
            binary.write_text("fixture", encoding="utf-8")
            (base / ".sdb-instance").write_text(
                "seekdb-instance-v1\n{}\n".format(binary), encoding="utf-8")
            pids = iter((11, 12))
            commands = []
            def run(command, **kwargs):
                commands.append((command, kwargs))
                return subprocess.CompletedProcess(command, 0, "", "")
            args = SimpleNamespace(base_dir=base, host="127.0.0.1", port=2881,
                                   user="root", obclient=base / "obclient")
            result = probe.restart_owned_instance(
                args, lambda _base: next(pids), lambda _pid: binary.resolve(), run)
            self.assertEqual({"ok": True, "old_pid": 11, "new_pid": 12}, result)
            self.assertEqual(["stop", "start", "wait-ready"],
                             [command[0][2] for command in commands])
            self.assertIn("--require-match", commands[0][0])
            start = commands[1][0]
            self.assertEqual(str(binary.resolve()), start[start.index("--binary") + 1])
            self.assertTrue(all("destroy" not in command[0] for command in commands))

    def test_owned_restart_does_not_stop_when_proof_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            calls = []
            args = SimpleNamespace(base_dir=base, host="127.0.0.1", port=2881,
                                   user="root", obclient=base / "obclient")
            with self.assertRaisesRegex(RuntimeError, "proof failed"):
                probe.restart_owned_instance(
                    args, lambda _base: (_ for _ in ()).throw(RuntimeError("proof failed")),
                    run_command=lambda *call, **kwargs: calls.append((call, kwargs)))
            self.assertEqual([], calls)

    def test_owned_restart_rejects_marker_swap_before_stop(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            pinned = base / "seekdb-a"
            swapped = base / "seekdb-b"
            pinned.write_text("a", encoding="utf-8")
            swapped.write_text("b", encoding="utf-8")
            (base / ".sdb-instance").write_text(
                "seekdb-instance-v1\n{}\n".format(swapped), encoding="utf-8")
            calls = []
            args = SimpleNamespace(base_dir=base, host="127.0.0.1", port=2881,
                                   user="root", obclient=base / "obclient")
            with self.assertRaisesRegex(RuntimeError, "marker changed"):
                probe.restart_owned_instance(
                    args, lambda _base: 11, lambda _pid: pinned.resolve(),
                    lambda *call, **kwargs: calls.append((call, kwargs)))
            self.assertEqual([], calls)

    def test_owned_restart_rejects_new_process_with_different_executable(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            pinned = base / "seekdb-a"
            other = base / "seekdb-b"
            pinned.write_text("a", encoding="utf-8")
            other.write_text("b", encoding="utf-8")
            (base / ".sdb-instance").write_text(
                "seekdb-instance-v1\n{}\n".format(pinned), encoding="utf-8")
            pids = iter((11, 12))
            exes = iter((pinned.resolve(), other.resolve()))
            args = SimpleNamespace(base_dir=base, host="127.0.0.1", port=2881,
                                   user="root", obclient=base / "obclient")
            with self.assertRaisesRegex(RuntimeError, "pinned binary"):
                probe.restart_owned_instance(
                    args, lambda _base: next(pids), lambda _pid: next(exes),
                    lambda command, **kwargs: subprocess.CompletedProcess(
                        command, 0, "", ""))

    def test_vector_update_regression_fails_closed_on_cleanup_and_unsafe_database(self):
        report = probe.run_vector_update_regression(
            VectorRegressionClient(cleanup_ok=False),
            "ai_mc_probe_0123456789abcdef", lambda: {"ok": True})
        self.assertEqual("failed", report["status"])
        self.assertFalse(report["cleanup"])
        client = VectorRegressionClient()
        with self.assertRaises(ValueError):
            probe.run_vector_update_regression(client, "production")
        self.assertEqual([], client.sql)


if __name__ == "__main__":
    unittest.main()
