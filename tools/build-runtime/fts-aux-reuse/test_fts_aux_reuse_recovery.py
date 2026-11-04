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
        self.assertEqual(81, len(client.sql))
        first_insert = client.sql[1]
        self.assertIn(recovery.probe.utf8(
            "recovery repeat repeat database OceanBase restartupdateseedq row 1 sentinel"),
            first_insert)
        self.assertIn(recovery.probe.utf8(
            "recovery repeat repeat database OceanBase restartdeleteq row 2 sentinel"),
            first_insert)
        self.assertIn("(250,", first_insert)
        self.assertIn("(20000,", client.sql[-1])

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
        with mock.patch.object(recovery, "create_recovery_table"), \
             mock.patch.object(recovery, "wait_for_inflight", return_value=inflight), \
             mock.patch.object(recovery, "activation_lines",
                               return_value={"source": [], "reorder": []}), \
             mock.patch.object(recovery, "assert_copy_window"), \
             mock.patch.object(recovery, "inspect_owned_process", return_value=proof), \
             mock.patch.object(recovery, "kill_owned_process", return_value=proof), \
             mock.patch.object(recovery, "restart_same_instance",
                               side_effect=RuntimeError("restart fixture failure")), \
             mock.patch.object(recovery.probe, "reap_owned_process", return_value={"reaped": False}):
            with self.assertRaisesRegex(RuntimeError, "restart fixture failure"):
                recovery.run_scenario(
                    args, Client(), Path("/tmp/instance"), Path("/bin/seekdb"), pin,
                    "db", "docs", False, True, out=progress)
        self.assertEqual("FAIL", progress["status"])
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
        before = {"source": ["selection"], "reorder": []}
        with self.assertRaisesRegex(RuntimeError, "did not activate"):
            recovery.validate_activation(True, before, before)
        normal = recovery.validate_activation(
            True, before, {"source": ["selection"], "reorder": ["new-reorder"]})
        self.assertTrue(normal["optimized"])
        fallback = recovery.validate_activation(
            False, {"source": [], "reorder": []}, {"source": [], "reorder": []})
        self.assertEqual("legacy_base_fallback", fallback["mode"])
        self.assertFalse(fallback["optimized"])
        with self.assertRaisesRegex(RuntimeError, "unexpectedly activated"):
            recovery.validate_activation(
                False, {"source": [], "reorder": []},
                {"source": [], "reorder": ["unexpected"]})

    def test_task_cleanup_predicate_includes_child_parent_and_all_siblings(self):
        where = recovery.task_cleanup_where(
            [["7", "100", "202", "9000", "3", "6"]])
        self.assertEqual("task_id IN (6,7) OR parent_task_id IN (6)", where)

    def test_source_drop_requires_overlap_and_cancelled_create(self):
        with self.assertRaisesRegex(recovery.CoverageBoundary, "not concurrently active"):
            recovery.require_source_drop_outcome(False, {"ok": True}, {"ok": False})
        with self.assertRaisesRegex(recovery.CoverageBoundary, "completed successfully"):
            recovery.require_source_drop_outcome(True, {"ok": True}, {"ok": True})
        with self.assertRaisesRegex(RuntimeError, "DROP TABLE failed"):
            recovery.require_source_drop_outcome(True, {"ok": False, "error": "locked"},
                                                 {"ok": False})
        recovery.require_source_drop_outcome(True, {"ok": True}, {"ok": False})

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
