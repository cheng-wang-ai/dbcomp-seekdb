from __future__ import annotations

import importlib.util
import os
import signal
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("fts_aux_reuse_recovery", HERE / "fts_aux_reuse_recovery.py")
assert SPEC is not None and SPEC.loader is not None
recovery = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = recovery
SPEC.loader.exec_module(recovery)


def make_proc_fixture(root: Path, *, pid: int = 42, port: int = 2881):
    runner = root / "runner"
    base = runner / "seekdb-direct-runtime" / "fts-instance"
    base.mkdir(parents=True)
    binary = root / "seekdb"
    binary.write_bytes(b"fixture-binary")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    (base / ".sdb-instance").write_text(
        f"seekdb-instance-v1\n{binary.resolve()}\n", encoding="utf-8")
    (base / "run").mkdir()
    (base / "run" / "seekdb.pid").write_text(str(pid), encoding="utf-8")
    proc_root = root / "proc"
    proc = proc_root / str(pid)
    proc.mkdir(parents=True)
    (proc / "exe").symlink_to(binary)
    (proc / "cwd").symlink_to(base)
    (proc / "cmdline").write_bytes(
        f"{binary}\0--base-dir={base.resolve()}\0--port={port}\0".encode())
    fields = ["S"] + ["0"] * 18 + ["777"] + ["0"] * 20
    (proc / "stat").write_text(f"{pid} (seekdb fixture) {' '.join(fields)}\n", encoding="utf-8")
    return runner, base, binary, proc_root


class RecoveryProbeTests(unittest.TestCase):
    def test_recovery_seed_sql_preserves_special_rows_and_batch_extent(self):
        class Client:
            def __init__(self):
                self.sql = []
            def run(self, sql, check=True):
                self.sql.append(sql)
                return {"ok": True, "rows": []}

        client = Client()
        recovery.create_recovery_table(client, "owned_db", "docs", False)
        self.assertEqual(321, len(client.sql))
        first_insert = client.sql[1]
        self.assertIn(recovery.probe.utf8(
            "recovery repeat repeat database OceanBase restartupdateseedq row 1 sentinel"),
            first_insert)
        self.assertIn(recovery.probe.utf8(
            "recovery repeat repeat database OceanBase restartdeleteq row 2 sentinel"),
            first_insert)
        self.assertIn("(250,", first_insert)
        self.assertIn("(80000,", client.sql[-1])

    def test_partition_routing_oracle_requires_filtered_match_and_explain(self):
        class Client:
            def __init__(self, fail_delete=False):
                self.sql = []
                self.fail_delete = fail_delete
            def run(self, sql, check=False):
                self.sql.append(sql)
                if sql.startswith("EXPLAIN "):
                    return {"ok": True, "rows": [["plan"]]}
                if "id=900001" in sql:
                    return {"ok": True, "rows": [["900001"]]}
                if "id=1 " in sql:
                    return {"ok": True, "rows": [["1"]]}
                if "id=2 " in sql:
                    return {"ok": True, "rows": [["2"]] if self.fail_delete else []}
                raise AssertionError(sql)
        good = Client()
        report = recovery.verify_partition_routing(good, "`db`.`docs`")
        self.assertTrue(report["passed"])
        self.assertEqual(6, len(good.sql))
        self.assertTrue(all("WHERE id=" in sql for sql in good.sql))
        self.assertFalse(recovery.verify_partition_routing(
            Client(fail_delete=True), "`db`.`docs`")["passed"])

    def test_scoped_comparison_only_accepts_validated_partition_boundary(self):
        boundary = {"difference": {"passed": None},
                    "legacy_partition_boundary": {"validated": True}}
        with mock.patch.object(recovery.probe, "compare_pair", return_value=boundary) as compare, \
             mock.patch.object(recovery.probe, "comparison_passes_for_scope",
                               return_value=True, create=True) as scoped:
            self.assertIs(boundary, recovery.compare_for_scenario(
                object(), "db", "partitioned", False))
        compare.assert_called_once_with(
            mock.ANY, "db", "partitioned", allow_legacy_partition_boundary=True)
        scoped.assert_called_once_with(boundary, allow_legacy_partition_boundary=True)

        with mock.patch.object(recovery.probe, "compare_pair", return_value=boundary), \
             mock.patch.object(recovery.probe, "comparison_passes_for_scope",
                               return_value=True, create=True):
            with self.assertRaisesRegex(RuntimeError, "normal domain-reuse"):
                recovery.compare_for_scenario(object(), "db", "normal", True)

    def test_scoped_comparison_rejects_unvalidated_or_public_oracle_failure(self):
        unvalidated = {"difference": {"passed": None},
                       "legacy_partition_boundary": {"validated": False}}
        with mock.patch.object(recovery.probe, "compare_pair", return_value=unvalidated), \
             mock.patch.object(recovery.probe, "comparison_passes_for_scope",
                               return_value=True, create=True):
            with self.assertRaisesRegex(RuntimeError, "unvalidated"):
                recovery.compare_for_scenario(object(), "db", "partitioned", False)
        failed = {"difference": {"passed": False}}
        with mock.patch.object(recovery.probe, "compare_pair", return_value=failed), \
             mock.patch.object(recovery.probe, "comparison_passes_for_scope",
                               return_value=False, create=True):
            with self.assertRaisesRegex(RuntimeError, "did not pass"):
                recovery.compare_for_scenario(object(), "db", "partitioned", False)

    def test_failed_tuple_or_frequency_gate_preserves_actual_comparison(self):
        cases = (
            {"difference": {"passed": False, "left_only": [["word", "1", "2", "3"]]}},
            {"difference": {"passed": False, "domain_minus_docword_count": 0,
                            "docword_minus_domain_count": 0},
             "domain_content_gate": {"passed": False,
                                     "repeated_frequency_observed": False},
             "docword_content_gate": {"passed": False,
                                      "repeated_frequency_observed": False}},
        )
        for actual in cases:
            progress = {}
            with self.subTest(actual=actual), \
                 mock.patch.object(recovery.probe, "compare_pair", return_value=actual):
                with self.assertRaisesRegex(RuntimeError, "did not pass"):
                    recovery.compare_for_scenario(
                        object(), "db", "normal", True, progress=progress)
            self.assertIs(actual, progress["comparison"])
            self.assertIn("comparison_failure", progress)
            self.assertNotEqual("PASS", progress.get("status"))

    def test_wait_for_recovery_retains_post_dml_diff_in_external_progress(self):
        class Client:
            def __init__(self):
                self.match_rows = iter(([['900001']], [['1']], [], []))
            def run(self, sql, check=True):
                if "COUNT(*) FROM oceanbase.__all_ddl_task_status" in sql:
                    return {"ok": True, "rows": [["0"]]}
                if sql.startswith(("INSERT ", "UPDATE ", "DELETE ")):
                    return {"ok": True, "rows": []}
                if "WHERE MATCH(body)" in sql:
                    return {"ok": True, "rows": next(self.match_rows)}
                if "HEX(CAST(body AS BINARY))" in sql:
                    return {"ok": True, "rows": [
                        ["1", recovery.probe.sql_hex("restartupdateq")],
                        ["900001", recovery.probe.sql_hex("restartmutationq")]]}
                raise AssertionError(sql)

        pair = recovery.probe.AuxPair(
            "100", "103", "domain", recovery.probe.AVAILABLE,
            "104", "docword", recovery.probe.AVAILABLE)
        initial = {"difference": {"passed": True},
                   "domain_content_gate": {"passed": True},
                   "docword_content_gate": {"passed": True}}
        post_dml = {"difference": {"passed": False,
                                   "domain_minus_docword_count": 1,
                                   "domain_minus_docword_sample": [["repeat", "1", "2", "3"]]},
                    "domain_content_gate": {"passed": True},
                    "docword_content_gate": {"passed": True}}
        inflight = {"pair": {"domain_id": "103", "docword_id": "104"},
                    "expected_reuse": True, "task_cleanup_where": "task_id IN (7)",
                    "acquired_snapshots": [["1", "900", "7", "11"]]}
        progress = {}
        with mock.patch.object(recovery.probe, "locate_aux_pair", return_value=pair), \
             mock.patch.object(recovery.probe, "compare_pair",
                               side_effect=(initial, post_dml)), \
             mock.patch.object(recovery.probe, "comparison_passes_for_scope",
                               side_effect=(True, False), create=True):
            with self.assertRaisesRegex(RuntimeError, "did not pass"):
                recovery.wait_for_recovery(
                    Client(), "db", "docs", inflight,
                    {"source": [], "reorder": []}, Path("/unused"), 1,
                    progress=progress)
        self.assertIs(post_dml, progress["post_dml"])
        self.assertEqual(1, progress["post_dml"]["difference"]
                         ["domain_minus_docword_count"])
        self.assertTrue(progress["mutation_oracle_passed"])
        self.assertEqual(["900001"], progress["matches"]["restartmutationq"]["actual"][0])
        self.assertEqual(["1", recovery.probe.sql_hex("restartupdateq")],
                         progress["base_rows"]["rows"][0])
        self.assertEqual("post_dml", progress["failure"]["stage"])

    def test_restart_failure_retains_inflight_kill_and_failed_stage(self):
        class Client:
            def start(self, _sql):
                return mock.Mock(poll=mock.Mock(return_value=None))

        proof = recovery.ProcessProof(
            42, os.getuid(), "/bin/seekdb", "binary-hash", "/tmp/instance",
            ("seekdb",), 7, "marker-hash")
        pin = recovery.BinaryPin("/bin/seekdb", "binary-hash", (1, 2, 3, 4, 5))
        inflight = {"pair": {"domain_id": "10", "docword_id": "11"}}
        progress = {}
        args = SimpleNamespace(timeout=5, port=2881)
        events = []
        def killed(*_args):
            events.append("kill")
            return proof
        def stopped_logs(*_args):
            self.assertEqual(["kill"], events)
            events.append("read_logs")
            return {"source": [], "reorder": []}
        with mock.patch.object(recovery, "create_recovery_table"), \
             mock.patch.object(recovery, "wait_for_inflight", return_value=inflight), \
             mock.patch.object(recovery, "activation_lines", side_effect=stopped_logs), \
             mock.patch.object(recovery, "assert_copy_window"), \
             mock.patch.object(recovery, "inspect_owned_process", return_value=proof), \
             mock.patch.object(recovery, "kill_owned_process", side_effect=killed), \
             mock.patch.object(recovery, "capture_recovery_log_cursor",
                               return_value={"inode": 1, "offset": 0}), \
             mock.patch.object(recovery, "restart_same_instance",
                               side_effect=RuntimeError("restart fixture failure")), \
             mock.patch.object(recovery.probe, "reap_owned_process", return_value={"reaped": False}):
            with self.assertRaisesRegex(RuntimeError, "restart fixture failure"):
                recovery.run_scenario(
                    args, Client(), Path("/tmp/instance"), Path("/bin/seekdb"), pin,
                    "db", "docs", False, True, out=progress)
        self.assertEqual("FAIL", progress["status"])
        self.assertEqual(["kill", "read_logs"], events)
        self.assertEqual("restart", progress["failed_stage"])
        self.assertEqual(inflight, progress["inflight"])
        self.assertEqual(42, progress["killed_process"]["pid"])
        self.assertTrue(progress["process_cleanup_failed"])
        self.assertEqual("restart fixture failure", progress["error"])

    def test_successful_scenario_fails_closed_when_ddl_client_is_not_reaped(self):
        class Client:
            def start(self, _sql):
                return mock.Mock(poll=mock.Mock(return_value=None))

        proof = recovery.ProcessProof(
            42, os.getuid(), "/bin/seekdb", "binary-hash", "/tmp/instance",
            ("seekdb",), 7, "marker-hash")
        pin = recovery.BinaryPin("/bin/seekdb", "binary-hash", (1, 2, 3, 4, 5))
        inflight = {"pair": {"domain_id": "10", "docword_id": "11"}}
        recovered = {"physical_tuple_boundary": {"present": False}}
        progress = {}
        args = SimpleNamespace(timeout=5, port=2881)
        with mock.patch.object(recovery, "create_recovery_table"), \
             mock.patch.object(recovery, "wait_for_inflight", return_value=inflight), \
             mock.patch.object(recovery, "activation_lines",
                               return_value={"source": [], "reorder": []}), \
             mock.patch.object(recovery, "assert_copy_window"), \
             mock.patch.object(recovery, "inspect_owned_process", return_value=proof), \
             mock.patch.object(recovery, "kill_owned_process", return_value=proof), \
             mock.patch.object(recovery, "capture_recovery_log_cursor",
                               return_value={"inode": 1, "offset": 0}), \
             mock.patch.object(recovery, "restart_same_instance", return_value=proof), \
             mock.patch.object(recovery, "wait_for_recovery", return_value=recovered), \
             mock.patch.object(recovery.probe, "reap_owned_process",
                               return_value={"reaped": False}):
            with self.assertRaisesRegex(RuntimeError, "cleanup failed"):
                recovery.run_scenario(
                    args, Client(), Path("/tmp/instance"), Path("/bin/seekdb"), pin,
                    "db", "docs", False, True, out=progress)
        self.assertEqual("FAIL", progress["status"])
        self.assertEqual("PASS", progress["prior_status"])
        self.assertEqual("ddl_process_cleanup", progress["failed_stage"])

    def test_run_probe_keeps_preappended_scenario_when_tuple_gate_raises(self):
        actual = {"difference": {"passed": False, "right_only": [["repeat", "7", "2", "9"]]},
                  "content_contract": {"passed": True}}
        def fail_scenario(*_args, **kwargs):
            kwargs["out"].update(
                status="FAIL", stage="recovery", failed_stage="comparison",
                recovered={"comparison": actual,
                           "failure": {"stage": "comparison", "error": "tuple gate"}})
            raise RuntimeError("tuple gate")

        args = SimpleNamespace(
            base_dir=Path("/tmp/base"), binary=Path("/tmp/seekdb"),
            runner_temp=Path("/tmp"), obclient=Path("/tmp/obclient"),
            host="127.0.0.1", port=2881, user="root", timeout=5)
        pin = recovery.BinaryPin("/tmp/seekdb", "hash", (1, 2, 3, 4, 5))
        with mock.patch.object(recovery, "validate_instance_paths",
                               return_value=(args.base_dir, args.binary)), \
             mock.patch.object(recovery, "pin_binary", return_value=pin), \
             mock.patch.object(recovery.probe, "Client", return_value=object()), \
             mock.patch.object(recovery.probe, "make_database_name", return_value="owned"), \
             mock.patch.object(recovery.probe, "create_owned_database"), \
             mock.patch.object(recovery.probe, "cleanup_owned",
                               return_value={"dropped": True}), \
             mock.patch.object(recovery, "run_scenario", side_effect=fail_scenario):
            report = recovery.run_probe(args)
        self.assertEqual("FAIL", report["status"])
        self.assertEqual(1, len(report["scenarios"]))
        self.assertIs(actual, report["scenarios"][0]["recovered"]["comparison"])
        self.assertEqual("comparison", report["scenarios"][0]["failed_stage"])

    def test_snapshot_evidence_requires_exact_child_scn_and_both_tablet_sets(self):
        tasks = [["7", "100", "202", "9000", "3", "6"]]
        mappings = [["11", "201"], ["12", "201"], ["21", "202"]]
        complete = [["1", "9000", "88", "11"], ["1", "9000", "88", "12"],
                    ["1", "9000", "88", "21"]]
        self.assertEqual(complete, recovery.validate_snapshot_evidence(
            tasks, mappings, complete, "201", "202"))
        with self.assertRaisesRegex(recovery.CoverageBoundary, "every physical source and target"):
            recovery.validate_snapshot_evidence(tasks, mappings, complete[:2], "201", "202")
        wrong_scn = [["1", "8999", "88", row[3]] for row in complete]
        with self.assertRaisesRegex(recovery.CoverageBoundary, "every physical source and target"):
            recovery.validate_snapshot_evidence(tasks, mappings, wrong_scn, "201", "202")

    def test_partition_snapshot_rejects_domain_hold_without_base_hold(self):
        tasks = [["7", "100", "202", "9000", "3", "6"]]
        base_and_target = [["31", "100"], ["21", "202"]]
        domain_and_target_holds = [["1", "9000", "88", "11"],
                                   ["1", "9000", "88", "21"]]
        with self.assertRaisesRegex(recovery.CoverageBoundary,
                                    "every physical source and target"):
            recovery.validate_snapshot_evidence(
                tasks, base_and_target, domain_and_target_holds, "100", "202")

    def test_activation_contract_distinguishes_reuse_from_partition_fallback(self):
        before = {"source": ["selection"], "reorder": ["pre-crash-reorder"]}
        with self.assertRaisesRegex(recovery.CoverageBoundary, "checkpoint"):
            recovery.validate_activation(
                True, before, before, {"decoded_identity_validated": True})
        normal = recovery.validate_activation(
            True, before,
            {"source": ["selection"], "reorder": ["pre-crash-reorder", "new-reorder"]},
            {"decoded_identity_validated": True, "rescan_validated": True})
        self.assertTrue(normal["optimized"])
        self.assertEqual("rescan_resume", normal["mode"])
        checkpoint = recovery.validate_activation(
            True, before, before,
            {"validated": True, "decoded_identity_validated": True})
        self.assertEqual("checkpoint_resume", checkpoint["mode"])
        with self.assertRaisesRegex(RuntimeError, "contradictory"):
            recovery.validate_activation(
                True, before,
                {"source": ["selection"],
                 "reorder": ["pre-crash-reorder", "new-reorder"]},
                {"validated": False, "decoded_identity_validated": True,
                 "rescan_validated": True, "checkpoint_chain_complete": True,
                 "checkpoint_chain_observed": True, "postcursor_reorder": True})
        fallback = recovery.validate_activation(
            False, {"source": [], "reorder": []}, {"source": [], "reorder": []},
            {"decoded_identity_validated": True})
        self.assertEqual("legacy_base_fallback", fallback["mode"])
        self.assertFalse(fallback["optimized"])
        with self.assertRaisesRegex(RuntimeError, "unexpectedly activated"):
            recovery.validate_activation(
                False, {"source": [], "reorder": []},
                {"source": [], "reorder": ["unexpected"]})

    def test_actual_a701_rescan_log_uses_printed_source_and_exact_function(self):
        # Four unmodified post-restart lines from failed-gate CI41795822099.
        # The execution-id helper is not another decoded task-queue push.
        fixture = Path(__file__).parent / "fixtures" / "recovery-a701-rescan.txt"
        inflight = {
            "pair": {"base_id": "500145", "domain_id": "500150",
                     "docword_id": "500151"},
            "physical_source_id": "500150",
            "task_metadata": [["10246", "10134", "500145", "500151",
                               "1793779836810294002", "3", "2", "1",
                               "YB427F000001-00065F6EE6464EB0-0-0"]],
        }
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "log").mkdir()
            log = base / "log" / "seekdb.log"
            log.write_text("")
            cursor = recovery.capture_recovery_log_cursor(base)
            log.write_bytes(fixture.read_bytes())
            evidence = recovery.checkpoint_resume_evidence(base, cursor, inflight)
        self.assertEqual(1, evidence["task_bound_push_candidates"])
        self.assertTrue(evidence["decoded_identity_validated"])
        self.assertIn("build_source_table_id:500150",
                      evidence["selected_line_excerpts"]["push_task"][0])
        self.assertTrue(evidence["rescan_validated"])
        self.assertFalse(evidence["checkpoint_chain_observed"])
        activation = recovery.validate_activation(
            True, {"source": ["before"], "reorder": ["before"]},
            {"source": ["before"], "reorder": ["before", "after"]}, evidence)
        self.assertEqual("rescan_resume", activation["mode"])

    def test_restart_log_read_remains_bounded_and_reports_interval_size(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "log").mkdir()
            path = base / "log" / "seekdb.log"
            path.write_text("")
            cursor = recovery.capture_recovery_log_cursor(base)
            too_large = recovery.MAX_POST_RESTART_LOG_BYTES + 1
            with path.open("r+b") as stream:
                stream.truncate(too_large)  # Sparse extent; no large allocation/read.
            evidence = recovery.checkpoint_resume_evidence(base, cursor, {})
        self.assertFalse(evidence["validated"])
        self.assertEqual(too_large, evidence["post_restart_bytes"])
        self.assertIn("exceeds bounded read", evidence["reason"])

    def test_checkpoint_resume_requires_complete_decoded_identity_and_chain(self):
        trace = "YB427F000001-00065F6DEBCCC6D8-0-0"
        inflight = {
            "pair": {"base_id": "100", "domain_id": "103", "docword_id": "104"},
            "physical_source_id": "103",
            "task_metadata": [["8504", "8417", "100", "104", "9000", "3",
                               "2", "1", trace]],
        }
        push = (f'[12895][TxLoopWorker_LocalLoadDDL][{trace}] push_task (ob_ddl_scheduler.cpp:114) '
                'add task(*task={task_id:8504, '
                'parent_task_id:8417, object_id_:100, target_object_id_:104, '
                'snapshot_version_:9000, task_status_:3, task_version:2, execution_id_:1, '
                f'trace_id_:{trace}, build_source_table_id:103}})')
        check = (f'[12951][DDLTaskExecutor][{trace}] check_and_wait_old_complement_task '
                 'end(ret=0, table_id=104, is_old_task_session_exist=false, '
                 'is_dst_checksums_all_report=true, need_exec_new_inner_sql=false)')
        update = (f'[12951][DDLTaskExecutor][{trace}] update_complete_sstable_job_status '
                  'done(ret=0, target_object_id_=104, snapshot_version=9000, '
                  'ret_code=0, execution_id_=1)')
        switch = (f'[12951][DDLTaskExecutor][{trace}] event="switch_state" payload="ret=0, '
                  'task_id=8504, target_object_id=104, snapshot_version=9000, '
                  'info=VALIDATE_CHECKSUM"')
        valid_lines = [push, check, update, switch]

        def inspect(lines, *, old_cursor=False, before_lines=()):
            with tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                (base / "log").mkdir()
                log = base / "log" / "seekdb.log"
                initial = list(lines) if old_cursor else ["before", *before_lines]
                log.write_text("\n".join(initial) + "\n")
                cursor = recovery.capture_recovery_log_cursor(base)
                if not old_cursor:
                    with log.open("a") as stream:
                        stream.write("\n".join(lines) + "\n")
                return recovery.checkpoint_resume_evidence(base, cursor, inflight)

        valid = inspect(valid_lines)
        self.assertTrue(valid["validated"])
        self.assertEqual("12895", valid["loader_thread_id"])
        self.assertEqual("12951", valid["executor_thread_id"])
        self.assertEqual(["1"], valid["observed_execution_ids"])
        self.assertEqual("103", valid["expected"]["source_id"])
        self.assertEqual(64, len(valid["selected"]["push_task"][0]))

        replacements = {
            "wrong_source": ("build_source_table_id:103", "build_source_table_id:102"),
            "wrong_base": ("object_id_:100", "object_id_:101"),
            "wrong_target": ("target_object_id_:104", "target_object_id_:105"),
            "wrong_snapshot": ("snapshot_version_:9000", "snapshot_version_:9001"),
            "wrong_execution": ("execution_id_:1", "execution_id_:2"),
            "wrong_version": ("task_version:2", "task_version:3"),
            "wrong_trace": (f"trace_id_:{trace}", "trace_id_:Y1-AAAA-0-0"),
            "wrong_task": ("task_id:8504", "task_id:8505"),
        }
        for name, (old, new) in replacements.items():
            with self.subTest(name=name):
                changed = [line.replace(old, new) if "push_task" in line else line
                           for line in valid_lines]
                self.assertFalse(inspect(changed)["validated"])

        c0_without_source = [line.replace(", build_source_table_id:103", "")
                             if "push_task" in line else line for line in valid_lines]
        no_checksums = [line.replace("is_dst_checksums_all_report=true",
                                    "is_dst_checksums_all_report=false")
                        for line in valid_lines]
        need_execution = [line.replace("need_exec_new_inner_sql=false",
                                       "need_exec_new_inner_sql=true")
                          for line in valid_lines]
        mixed_reorder = valid_lines + [
            "use FTS aux physical direct reorder build_source_table_id_=103 "
            "index_table_id_=104"]
        conflicting_push = valid_lines + [push.replace(
            "build_source_table_id:103", "build_source_table_id:102")]
        cross_thread_retry = valid_lines + [
            f'[77777][RetryWorker][{trace}] check_and_wait_old_complement_task '
            'end(ret=0, table_id=104, is_old_task_session_exist=false, '
            'is_dst_checksums_all_report=false, need_exec_new_inner_sql=true)']
        wrong_order = [push, update, check, switch]
        ret01 = [line.replace("done(ret=0,", "done(ret=01,")
                 if "update_complete" in line else line for line in valid_lines]
        failed_check = [line.replace("end(ret=0,", "end(ret=01,")
                        if "check_and_wait" in line else line for line in valid_lines]
        failed_switch = [line.replace('payload="ret=0,', 'payload="ret=01,')
                         if "switch_state" in line else line for line in valid_lines]
        wrong_observed_execution = valid_lines + [
            f'[88888][RetryWorker][{trace}] retry target_object_id_=104 execution_id_:2']
        reorder = ("use FTS aux physical direct reorder build_source_table_id_=103 "
                   "index_table_id_=104")
        false_checkpoint_plus_rescan = cross_thread_retry + [reorder]
        rescan_lines = [push, cross_thread_retry[-1], reorder]
        rescan = inspect(rescan_lines)
        self.assertTrue(rescan["decoded_identity_validated"])
        self.assertTrue(rescan["rescan_validated"])
        self.assertEqual("rescan_resume", recovery.validate_activation(
            True, {"source": ["s"], "reorder": ["old"]},
            {"source": ["s"], "reorder": ["old", "new"]}, rescan)["mode"])
        pre_cursor_reorder = inspect(
            [push, cross_thread_retry[-1]], before_lines=[reorder])
        self.assertFalse(inspect(c0_without_source)["validated"])
        self.assertFalse(inspect(no_checksums)["validated"])
        self.assertFalse(inspect(need_execution)["validated"])
        mixed = inspect(mixed_reorder)
        self.assertFalse(mixed["validated"])
        with self.assertRaisesRegex(RuntimeError, "contradictory"):
            recovery.validate_activation(
                True, {"source": ["s"], "reorder": ["old"]},
                {"source": ["s"], "reorder": ["old", "new"]}, mixed)
        self.assertFalse(inspect(conflicting_push)["decoded_identity_validated"])
        self.assertFalse(inspect(cross_thread_retry)["validated"])
        self.assertFalse(inspect(wrong_order)["validated"])
        self.assertFalse(inspect(ret01)["validated"])
        self.assertFalse(inspect(failed_check)["validated"])
        self.assertFalse(inspect(failed_switch)["validated"])
        wrong_execution_evidence = inspect(wrong_observed_execution)
        self.assertFalse(wrong_execution_evidence["validated"])
        self.assertEqual(["1", "2"], wrong_execution_evidence["observed_execution_ids"])
        combined = inspect(false_checkpoint_plus_rescan)
        self.assertTrue(combined["checkpoint_chain_observed"])
        self.assertFalse(combined["rescan_validated"])
        with self.assertRaisesRegex(RuntimeError, "contradictory"):
            recovery.validate_activation(
                True, {"source": ["s"], "reorder": ["old"]},
                {"source": ["s"], "reorder": ["old", "new"]}, combined)
        self.assertFalse(pre_cursor_reorder["rescan_validated"])
        self.assertFalse(inspect(valid_lines, old_cursor=True)["validated"])
        self.assertFalse(inspect([])["validated"])

    def test_task_cleanup_predicate_includes_child_parent_and_all_siblings(self):
        where = recovery.task_cleanup_where(
            [["7", "100", "202", "9000", "3", "6"]])
        self.assertEqual("task_id IN (6,7) OR parent_task_id IN (6)", where)

    def test_automatic_source_drop_is_observation_not_cancel_proof(self):
        with self.assertRaisesRegex(recovery.CoverageBoundary, "not concurrently active"):
            recovery.require_source_drop_outcome(False, {"ok": True}, {"ok": False})
        with self.assertRaisesRegex(RuntimeError, "DROP TABLE failed"):
            recovery.require_source_drop_outcome(True, {"ok": False, "error": "locked"},
                                                 {"ok": False})
        self.assertFalse(recovery.require_source_drop_outcome(
            True, {"ok": True}, {"ok": True}))
        with self.assertRaisesRegex(recovery.CoverageBoundary, "without exact 1317"):
            recovery.require_source_drop_outcome(
                True, {"ok": True}, {"ok": False, "error": {"code": 999}})
        self.assertTrue(recovery.require_source_drop_outcome(
            True, {"ok": True}, {"ok": False, "error": {"code": 1317}},
            backend_cancel_validated=True))

    def test_source_drop_disables_recyclebin_in_the_drop_session(self):
        class Client:
            def __init__(self):
                self.commands = []
            def start(self, sql):
                self.commands.append(sql)
                return mock.Mock(poll=mock.Mock(return_value=None))

        client = Client()
        inflight = {"pair": {"base_id": "100", "domain_id": "103",
                             "docword_id": "104"}}
        with mock.patch.object(recovery, "create_recovery_table"), \
             mock.patch.object(recovery, "wait_for_inflight", return_value=inflight), \
             mock.patch.object(recovery, "all_source_family_ids", return_value={}), \
             mock.patch.object(recovery, "assert_copy_window"), \
             mock.patch.object(recovery.probe, "process_result",
                               side_effect=({"ok": True}, {"ok": True})), \
             mock.patch.object(recovery, "wait_source_drop_cleanup", return_value={}), \
             mock.patch.object(recovery.probe, "reap_owned_process",
                               return_value={"reaped": True}):
            result = recovery.run_source_drop_scenario(
                SimpleNamespace(timeout=5), client, "owned_db", "docs")
        self.assertEqual("SCOPED_PASS", result["status"])
        self.assertFalse(result["automatic_cancel_observed"])
        self.assertEqual(2, len(client.commands))
        self.assertEqual("SET SESSION recyclebin=OFF; DROP TABLE `owned_db`.`docs`",
                         client.commands[1])

    def test_processlist_requires_unique_exact_owned_create_and_drop(self):
        create = ["41", "root", "host", "owned_db", "Query", "1", "running",
                  'CREATE FULLTEXT INDEX fti ON `owned_db`.`docs`(body) WITH PARSER ik '
                  'PARSER_PROPERTIES=(ik_mode="smart")']
        drop = ["42", "root", "host", "owned_db", "Query", "1", "waiting",
                "DROP TABLE `owned_db`.`docs`"]
        wrong = ["43", "root", "host", "owned_db", "Query", "1", "running",
                 'CREATE FULLTEXT INDEX fti ON `owned_db`.`docs_extra`(body) WITH PARSER ik '
                 'PARSER_PROPERTIES=(ik_mode="smart")']
        wrong_db = ["44", "root", "host", "other_db", "Query", "1", "running",
                    'CREATE FULLTEXT INDEX fti ON `other_db`.`docs`(body) WITH PARSER ik '
                    'PARSER_PROPERTIES=(ik_mode="smart")']
        select_text = ["45", "root", "host", "owned_db", "Query", "1", "running",
                       "SELECT 'create fulltext index fti on `owned_db`.`docs`(body) "
                       "with parser ik parser_properties=(ik_mode=\"smart\")'"]
        extra_sql = ["46", "root", "host", "owned_db", "Query", "1", "running",
                     create[-1] + "; SELECT 1"]
        wrong_index = ["47", "root", "host", "owned_db", "Query", "1", "running",
                       create[-1].replace("INDEX fti", "INDEX other")]
        self.assertEqual([41], [item["session_id"] for item in
            recovery.owned_processlist_sessions(
                [create, wrong, wrong_db, select_text, extra_sql, wrong_index],
                "owned_db", "docs", "create")])
        compound_drop = drop.copy()
        compound_drop[-1] = "SET SESSION recyclebin=OFF; DROP TABLE `owned_db`.`docs`"
        self.assertEqual([42], [item["session_id"] for item in
            recovery.owned_processlist_sessions(
                [compound_drop], "owned_db", "docs", "drop")])

        class Process:
            def poll(self):
                return None
        class Client:
            def __init__(self, rows):
                self.rows = rows
            def run(self, _sql, check=False):
                return {"ok": True, "rows": self.rows}
        proof = recovery.exact_owned_processlist(
            Client([create, drop, wrong]), "owned_db", "docs", Process(), Process())
        self.assertEqual(41, proof["create"]["session_id"])
        with self.assertRaisesRegex(recovery.CoverageBoundary, "missing or ambiguous"):
            recovery.exact_owned_processlist(
                Client([create, create, drop]), "owned_db", "docs", Process(), Process())
        with self.assertRaisesRegex(recovery.CoverageBoundary, "missing or ambiguous"):
            recovery.exact_owned_processlist(
                Client([wrong, drop]), "owned_db", "docs", Process(), Process())

    def test_processlist_uses_stable_projection_and_retains_owned_mismatch(self):
        create = ["41", "root", "127.0.0.1:1234", "NULL", "Query", "1", "ACTIVE",
                  'CREATE FULLTEXT INDEX fti ON `owned_db`.`docs`(body) WITH PARSER ik '
                  'PARSER_PROPERTIES=(ik_mode="smart")']
        # A701's underlying SHOW virtual table has sql_id before time and 33 columns.
        virtual = create[:5] + ["sql-id"] + create[5:] + ["0"] * 24
        self.assertEqual(33, len(virtual))
        self.assertEqual([], recovery.owned_processlist_sessions(
            [virtual], "owned_db", "docs", "create"))

        class Client:
            def __init__(self, row):
                self.row, self.queries = row, []
            def run(self, sql, check=False):
                self.queries.append(sql)
                return {"ok": True, "rows": [self.row]}

        process = mock.Mock(poll=mock.Mock(return_value=None))
        client, observations = Client(create), {}
        proof = recovery.exact_owned_processlist(
            client, "owned_db", "docs", process, observations=observations)
        self.assertEqual(41, proof["create"]["session_id"])
        self.assertEqual([recovery.PROCESSLIST_PROJECTION], client.queries)
        self.assertEqual([8], observations["column_counts"])
        wrong = create.copy()
        wrong[-1] = wrong[-1].replace("INDEX fti", "INDEX other")
        client, observations = Client(wrong), {}
        with self.assertRaisesRegex(recovery.CoverageBoundary, "missing or ambiguous"):
            recovery.exact_owned_processlist(
                client, "owned_db", "docs", process, observations=observations)
        self.assertEqual([wrong], observations["owned_rows"])
        self.assertEqual(0, observations["matching_create_count"])
        self.assertEqual([recovery.PROCESSLIST_PROJECTION], client.queries)

    def test_explicit_cancel_requires_1317_and_backend_parent_child_fail(self):
        trace = "Y100B-ABC"
        inflight = {"task_metadata": [["12", "10", "100", "104", "999", "3",
                                        "2", "1", trace]]}
        lines = [
            f'[{trace}] finish cancel ddl task ret=0 trace_id={trace}',
            f'[{trace}] event="switch_state" payload="ret=-4072, trace_id={trace}, '
            'task_id=10, info=FAIL"',
            f'[{trace}] event="switch_state" payload="ret=-5065, trace_id={trace}, '
            'task_id=12, info=FAIL"',
        ]
        backend = recovery.cancel_backend_evidence("\n".join(lines), inflight)
        self.assertTrue(backend["validated"])
        recovery.require_explicit_cancel_outcome(
            {"ok": False, "error": {"code": 1317}}, backend)
        with self.assertRaisesRegex(RuntimeError, "1317"):
            recovery.require_explicit_cancel_outcome(
                {"ok": False, "error": {"code": 5065}}, backend)
        with self.assertRaisesRegex(RuntimeError, "backend cancellation"):
            recovery.require_explicit_cancel_outcome(
                {"ok": False, "error": {"code": 1317}}, {"validated": False})

        missing_parent = recovery.cancel_backend_evidence("\n".join(
            [lines[0], lines[2]]), inflight)
        self.assertFalse(missing_parent["validated"])
        missing_child = recovery.cancel_backend_evidence("\n".join(
            [lines[0], lines[1]]), inflight)
        self.assertFalse(missing_child["validated"])
        fail_other = recovery.cancel_backend_evidence("\n".join([
            lines[0], lines[1].replace("info=FAIL", "info=FAIL_OTHER"), lines[2]]), inflight)
        self.assertFalse(fail_other["validated"])
        for invalid_ret in ("-4000", "0"):
            with self.subTest(invalid_fail_ret=invalid_ret):
                invalid_failure = recovery.cancel_backend_evidence("\n".join([
                    lines[0], lines[1].replace("ret=-4072", f"ret={invalid_ret}"), lines[2]
                ]), inflight)
                self.assertFalse(invalid_failure["validated"])
                self.assertEqual(["10"], invalid_failure["invalid_cancel_fail_task_ids"])
        backend_success = recovery.cancel_backend_evidence(
            "\n".join(lines + [
                f'[{trace}] event="switch_state" payload="ret=0, trace_id={trace}, '
                'task_id=12, info=SUCCESS"']), inflight)
        self.assertFalse(backend_success["validated"])

    def test_explicit_cancel_kills_exact_create_session_then_requires_cleanup(self):
        class Process:
            def poll(self):
                return None
        class Client:
            def __init__(self):
                self.started = []
                self.run_sql = []
            def start(self, sql):
                self.started.append(sql)
                return Process()
            def run(self, sql, check=False):
                self.run_sql.append(sql)
                return {"ok": True, "rows": []}
        client = Client()
        pair = {"base_id": "100", "domain_id": "103", "docword_id": "104"}
        inflight = {"pair": pair, "tasks": [["12", "100", "104", "999", "3", "10"]],
                    "task_metadata": [["12", "10", "100", "104", "999", "3",
                                       "2", "1", "Y100B-ABC"]],
                    "task_cleanup_where": "task_id IN (10,12) OR parent_task_id IN (10)",
                    "acquired_snapshots": [["1", "999", "1", "300"]]}
        create_only = {"create": {"session_id": 41}, "drop": None}
        overlap = {"create": {"session_id": 41}, "drop": {"session_id": 42}}
        backend = {"validated": True}
        events = []
        def cleanup(*_args, **_kwargs):
            events.append("cleanup")
            return {"schema_count": [["0"]], "task_count": [["0"]],
                    "snapshot_count": [["0"]]}
        def final_log(*_args, **_kwargs):
            self.assertEqual(["cleanup"], events)
            events.append("final_log")
            return {"validated": True, "text": "proof", "bytes": 5}
        with mock.patch.object(recovery, "create_recovery_table"), \
             mock.patch.object(recovery, "wait_for_inflight", return_value=inflight), \
             mock.patch.object(recovery, "all_source_family_ids",
                               return_value={"table_ids": ["100", "101", "102", "103", "104"]}), \
             mock.patch.object(recovery, "assert_copy_window"), \
             mock.patch.object(recovery, "wait_exact_owned_processlist",
                               side_effect=(create_only, overlap)), \
             mock.patch.object(recovery, "exact_owned_processlist", return_value=overlap), \
             mock.patch.object(recovery, "task_family_reproof", return_value={"rows": []}), \
             mock.patch.object(recovery, "capture_recovery_log_cursor",
                               return_value={"inode": 1, "offset": 2}), \
             mock.patch.object(recovery, "wait_cancel_backend_evidence", return_value=backend), \
             mock.patch.object(recovery, "read_log_after_cursor", side_effect=final_log), \
             mock.patch.object(recovery, "cancel_backend_evidence", return_value=backend), \
             mock.patch.object(recovery, "query_rows", side_effect=([], [])), \
             mock.patch.object(recovery.probe, "process_result", side_effect=(
                 {"ok": False, "error": {"code": 1317}}, {"ok": True})), \
             mock.patch.object(recovery, "wait_source_drop_cleanup", side_effect=cleanup), \
             mock.patch.object(recovery.probe, "reap_owned_process",
                               return_value={"reaped": True}):
            result = recovery.run_client_cancel_source_drop_scenario(
                SimpleNamespace(timeout=5), client, Path("/owned/base"),
                "owned_db", "docs")
        self.assertEqual("PASS", result["status"])
        self.assertEqual(["cleanup", "final_log"], events)
        self.assertIn("KILL QUERY 41", client.run_sql)
        self.assertEqual("SET SESSION recyclebin=OFF; DROP TABLE `owned_db`.`docs`",
                         client.started[1])

    def test_source_drop_cleanup_rejects_any_schema_task_or_snapshot_residue(self):
        class Client:
            def __init__(self, residue):
                self.residue = residue
            def run(self, sql, check=False):
                kind = ("schema" if "__all_table WHERE table_id IN" in sql else
                        "task" if "__all_ddl_task_status" in sql else "snapshot")
                return {"ok": True, "rows": [["1" if kind == self.residue else "0"]]}
        inflight = {"acquired_snapshots": [["1", "999", "1", "300"]],
                    "task_cleanup_where": "task_id IN (10,12) OR parent_task_id IN (10)"}
        family = {"table_ids": ["100", "101", "102", "103", "104"]}
        for residue in ("schema", "task", "snapshot"):
            with self.subTest(residue=residue), self.assertRaisesRegex(RuntimeError, "residue"):
                recovery.wait_source_drop_cleanup(Client(residue), inflight, family, 0.01)

    def test_explicit_cancel_rejects_success_logged_during_cleanup(self):
        class Process:
            def poll(self):
                return None
        class Client:
            def start(self, _sql):
                return Process()
            def run(self, _sql, check=False):
                return {"ok": True, "rows": []}
        client = Client()
        inflight = {"pair": {"base_id": "100", "domain_id": "103", "docword_id": "104"},
                    "tasks": [["12", "100", "104", "999", "3", "10"]],
                    "task_metadata": [["12", "10", "100", "104", "999", "3",
                                       "2", "1", "Y100B-ABC"]],
                    "task_cleanup_where": "task_id IN (10,12) OR parent_task_id IN (10)",
                    "acquired_snapshots": [["1", "999", "1", "300"]]}
        create_only = {"create": {"session_id": 41}, "drop": None}
        overlap = {"create": {"session_id": 41}, "drop": {"session_id": 42}}
        initial_backend = {"validated": True}
        final_backend = {"validated": False,
                         "reason": "task reached SUCCESS after cancellation"}
        progress = {}
        def cleanup(*_args, **_kwargs):
            progress["cleanup_zero"] = True
            return {"schema_count": [["0"]], "task_count": [["0"]],
                    "snapshot_count": [["0"]]}
        def parse_final(*_args, **_kwargs):
            self.assertTrue(progress.get("cleanup_zero"))
            return final_backend
        with mock.patch.object(recovery, "create_recovery_table"), \
             mock.patch.object(recovery, "wait_for_inflight", return_value=inflight), \
             mock.patch.object(recovery, "all_source_family_ids",
                               return_value={"table_ids": ["100", "101", "102", "103", "104"]}), \
             mock.patch.object(recovery, "assert_copy_window"), \
             mock.patch.object(recovery, "wait_exact_owned_processlist",
                               side_effect=(create_only, overlap)), \
             mock.patch.object(recovery, "exact_owned_processlist", return_value=overlap), \
             mock.patch.object(recovery, "task_family_reproof", return_value={"rows": []}), \
             mock.patch.object(recovery, "capture_recovery_log_cursor",
                               return_value={"inode": 1, "offset": 2}), \
             mock.patch.object(recovery, "wait_cancel_backend_evidence",
                               return_value=initial_backend), \
             mock.patch.object(recovery, "read_log_after_cursor",
                               return_value={"validated": True, "text": "late success", "bytes": 12}), \
             mock.patch.object(recovery, "cancel_backend_evidence", side_effect=parse_final), \
             mock.patch.object(recovery, "query_rows", side_effect=([], [])), \
             mock.patch.object(recovery.probe, "process_result", side_effect=(
                 {"ok": False, "error": {"code": 1317}}, {"ok": True})), \
             mock.patch.object(recovery, "wait_source_drop_cleanup", side_effect=cleanup), \
             mock.patch.object(recovery.probe, "reap_owned_process",
                               return_value={"reaped": True}):
            with self.assertRaisesRegex(RuntimeError, "backend cancellation"):
                recovery.run_client_cancel_source_drop_scenario(
                    SimpleNamespace(timeout=5), client, Path("/owned/base"),
                    "owned_db", "docs", out=progress)
        self.assertEqual("FAIL", progress["status"])
        self.assertEqual("final_cancel_reproof", progress["failed_stage"])

    def test_source_family_rejects_missing_rowkey_aux_schema(self):
        pair = {"base_id": "100", "domain_id": "103", "docword_id": "104"}
        class Client:
            def run(self, _sql, check=False):
                return {"ok": True, "rows": [["100", "0", "base"],
                    ["102", "12", "doc_rowkey"], ["103", "13", "domain"],
                    ["104", "14", "docword"]]}
        with self.assertRaisesRegex(recovery.CoverageBoundary, "rowkey-doc"):
            recovery.all_source_family_ids(Client(), pair)

    def test_process_proof_checks_uid_exe_cwd_cmdline_start_and_hashes(self):
        with tempfile.TemporaryDirectory() as directory:
            runner, base, binary, proc_root = make_proc_fixture(Path(directory))
            validated = recovery.validate_instance_paths(base, binary, runner)
            self.assertEqual((base.resolve(), binary.resolve()), validated)
            proof = recovery.inspect_owned_process(base.resolve(), binary.resolve(), 2881, proc_root)
            self.assertEqual(42, proof.pid)
            self.assertEqual(777, proof.start_ticks)
            self.assertEqual(str(binary.resolve()), proof.executable)
            self.assertEqual(str(base.resolve()), proof.cwd)
            self.assertEqual(recovery.sha256_file(binary), proof.executable_sha256)

    def test_process_proof_rejects_wrong_cwd_and_cmdline(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, base, binary, proc_root = make_proc_fixture(root)
            (proc_root / "42" / "cwd").unlink()
            (proc_root / "42" / "cwd").symlink_to(root)
            with self.assertRaisesRegex(RuntimeError, "does not match"):
                recovery.inspect_owned_process(base.resolve(), binary.resolve(), 2881, proc_root)

    def test_process_proof_rejects_marker_or_base_outside_runner_temp(self):
        with tempfile.TemporaryDirectory() as directory:
            runner, base, binary, _ = make_proc_fixture(Path(directory))
            with self.assertRaisesRegex(RuntimeError, "exact RUNNER_TEMP"):
                recovery.validate_instance_paths(base, binary, runner / "other")
            (base / ".sdb-instance").write_text(
                f"seekdb-instance-v1\n{base / 'other'}\n", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "does not pin"):
                recovery.validate_instance_paths(base, binary, runner)

    def test_kill_reproofs_identity_before_sigkill(self):
        proof = recovery.ProcessProof(42, os.getuid(), "/bin/x", "a", "/tmp/x",
                                      ("x",), 7, "b")
        calls = []
        exists = iter((True, False, False))
        result = recovery.kill_owned_process(
            proof, lambda: proof, lambda pid, sig: calls.append((pid, sig)),
            lambda _pid: next(exists), timeout=1)
        self.assertEqual(proof, result)
        self.assertEqual([(42, signal.SIGKILL)], calls)

    def test_kill_refuses_pid_reuse_or_changed_identity(self):
        proof = recovery.ProcessProof(42, os.getuid(), "/bin/x", "a", "/tmp/x",
                                      ("x",), 7, "b")
        reused = recovery.ProcessProof(42, os.getuid(), "/bin/x", "a", "/tmp/x",
                                       ("x",), 8, "b")
        calls = []
        with self.assertRaisesRegex(RuntimeError, "identity changed"):
            recovery.kill_owned_process(proof, lambda: reused,
                                        lambda *args: calls.append(args))
        self.assertEqual([], calls)

    def test_restart_uses_same_binary_base_flags_and_never_destroy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runner, base, binary, _ = make_proc_fixture(root)
            sdb = root / "sdb.py"
            client = root / "obclient"
            sdb.write_text("fixture", encoding="utf-8")
            client.write_text("fixture", encoding="utf-8")
            args = SimpleNamespace(sdb=sdb, obclient=client, host="127.0.0.1",
                                   port=2881, user="root", timeout=90, runner_temp=runner)
            old = recovery.ProcessProof(42, os.getuid(), str(binary.resolve()),
                recovery.sha256_file(binary), str(base.resolve()), ("x",), 7,
                recovery.sha256_file(base / ".sdb-instance"))
            new = recovery.ProcessProof(43, os.getuid(), str(binary.resolve()),
                old.executable_sha256, str(base.resolve()), ("x",), 8,
                old.marker_sha256)
            commands = []
            def run(command, timeout):
                commands.append(command)
            with mock.patch.object(recovery, "run_checked", side_effect=run), \
                 mock.patch.object(recovery, "inspect_owned_process", return_value=new):
                result = recovery.restart_same_instance(args, base.resolve(), binary.resolve(), old)
            self.assertEqual(new, result)
            self.assertEqual(["start", "wait-ready"], [command[2] for command in commands])
            self.assertFalse(any("destroy" in command for command in commands))
            start = commands[0]
            self.assertEqual(str(binary.resolve()), start[start.index("--binary") + 1])
            self.assertEqual(str(base.resolve()), start[start.index("--base-dir") + 1])
            for parameter in recovery.START_PARAMETERS:
                self.assertIn(parameter, start)

    def test_missing_inflight_window_is_coverage_boundary(self):
        class DDL:
            def poll(self):
                return 0
        with self.assertRaises(recovery.CoverageBoundary):
            recovery.wait_for_inflight(object(), "db", "table", DDL(), 1)

    def test_activation_requires_source_and_target_on_same_line(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "log"
            log.mkdir()
            (log / "seekdb.log").write_text(
                "use FTS domain source for docword build build_source_table_id_=10 index_table_id_=11\n"
                "use FTS aux physical direct reorder source_table_id=10 target_table_id=99\n",
                encoding="utf-8")
            found = recovery.activation_lines(Path(directory), "10", "11")
            self.assertEqual(1, len(found["source"]))
            self.assertEqual([], found["reorder"])


if __name__ == "__main__":
    unittest.main()
