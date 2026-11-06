"""Mock-only tests; no test here proves live FORK or LIKE behavior."""

import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("direct_pk_copy_probe", HERE / "direct_pk_copy_probe.py")
probe = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = probe
SPEC.loader.exec_module(probe)


class ScriptedClient:
    def __init__(self, rows=None, fail_create=False, fail_drop=False):
        self.rows = list(rows or [])
        self.sql = []
        self.fail_create = fail_create
        self.fail_drop = fail_drop

    def run(self, sql):
        self.sql.append(sql)
        if self.fail_create and sql.startswith("CREATE DATABASE"):
            raise probe.base.ProbeFailure("collision")
        if self.fail_drop and sql.startswith("DROP DATABASE"):
            raise probe.base.ProbeFailure("cleanup failed")
        return self.rows.pop(0) if self.rows else []


class CatalogTests(unittest.TestCase):
    def test_catalog_preflight_is_read_only_and_empty(self):
        client = ScriptedClient([[]])
        result = probe.catalog_preflight(client)
        self.assertTrue(result["readable"])
        self.assertIn("WHERE 1=0", client.sql[0])
        self.assertIn("CAST(ddl_type AS CHAR)", client.sql[0])
        self.assertIn("target_object_id", client.sql[0])
        with self.assertRaises(probe.base.ProbeFailure):
            probe.catalog_preflight(ScriptedClient([[["10009", "0", "1", "2", "3"]]]))

    def test_table_id_is_unique_positive_canonical(self):
        self.assertEqual(probe.resolve_table_id(ScriptedClient([[["42"]]]), "db", "t"), 42)
        for rows in ([], [["0"]], [["01"]], [["1"], ["2"]], [["x"]]):
            with self.subTest(rows=rows), self.assertRaises(
                    (probe.TableNotReady, probe.base.ProbeFailure)):
                probe.resolve_table_id(ScriptedClient([rows]), "db", "t")

    def test_catalog_permission_is_coverage_boundary_with_sql(self):
        class Denied:
            def run(self, _sql):
                raise probe.base.ProbeFailure("permission denied")
        with self.assertRaises(probe.base.CoverageBoundary) as caught:
            probe.resolve_table_id(Denied(), "db", "t")
        self.assertIn("__all_table", str(caught.exception))
        self.assertIn("permission denied", str(caught.exception))

    def test_task_query_filters_exact_pair(self):
        client = ScriptedClient([[["48", "77"]]])
        sql, tasks = probe.read_task_rows(client, 11, 22)
        self.assertIn("ddl_type=10009", sql)
        self.assertIn("object_id=11", sql)
        self.assertIn("target_object_id=22", sql)
        self.assertEqual(tasks, [{"status": 48, "task_id": 77}])

    def test_duplicate_task_ids_are_rejected(self):
        rows = [["48", "77"], ["100", "77"]]
        with self.assertRaises(probe.base.ProbeFailure) as caught:
            probe.read_task_rows(ScriptedClient([rows]), 11, 22)
        self.assertIn("duplicate fork task IDs", str(caught.exception))

    def test_fail99_is_immediate_failure_not_success(self):
        client = ScriptedClient([[["99", "7"]]])
        with self.assertRaises(probe.base.ProbeFailure) as caught:
            probe.wait_fork_completion(client, 1, 2, 1, lambda: {"bad": True})
        self.assertIn("FAIL99", str(caught.exception))

    def test_success100_requires_positive_target(self):
        now = [0.0]
        def clock():
            return now[0]
        def sleep(value):
            now[0] += value
        client = ScriptedClient([[["100", "7"]], [["100", "7"]], [["100", "7"]]])
        with self.assertRaises(probe.base.ProbeFailure) as caught:
            probe.wait_fork_completion(
                client, 1, 2, 0.2,
                lambda: (_ for _ in ()).throw(probe.base.ProbeFailure("target missing")),
                poll_interval=0.1, clock=clock, sleeper=sleep)
        self.assertIn("terminal_success_observed=True", str(caught.exception))
        self.assertIn("target missing", str(caught.exception))

    def test_empty_tasks_never_pass_without_positive_target(self):
        now = [0.0]
        def clock():
            return now[0]
        def sleep(value):
            now[0] += value
        client = ScriptedClient([[], [], []])
        with self.assertRaises(probe.base.ProbeFailure) as caught:
            probe.wait_fork_completion(
                client, 1, 2, 0.2,
                lambda: (_ for _ in ()).throw(probe.base.ProbeFailure("no target")),
                poll_interval=0.1, clock=clock, sleeper=sleep)
        self.assertIn("timed out", str(caught.exception))
        self.assertIn("no target", str(caught.exception))

    def test_empty_tasks_can_pass_only_with_positive_target(self):
        result = probe.wait_fork_completion(
            ScriptedClient([[]]), 1, 2, 1, lambda: {"rows": 12})
        self.assertFalse(result["task_terminal_observed"])
        self.assertEqual(result["positive_target"], {"rows": 12})

    def test_task_observations_are_bounded_with_total_poll_count(self):
        now = [0.0]
        def clock():
            return now[0]
        def sleep(value):
            now[0] += value
        active = [["48", "7"]]
        client = ScriptedClient([active] * 101 + [[["100", "7"]]])
        result = probe.wait_fork_completion(
            client, 1, 2, 20, lambda: {"rows": 12},
            poll_interval=0.1, clock=clock, sleeper=sleep)
        self.assertEqual(result["poll_count"], 102)
        self.assertEqual(len(result["observations_last_100"]), 100)

    def test_target_id_wait_has_monotonic_timeout(self):
        now = [0.0]
        def clock():
            return now[0]
        def sleep(value):
            now[0] += value
        with self.assertRaises(probe.base.ProbeFailure) as caught:
            probe.wait_table_id(ScriptedClient([[], [], []]), "db", "target", 0.2,
                                poll_interval=0.1, clock=clock, sleeper=sleep)
        self.assertIn("timed out", str(caught.exception))

    def test_mixed_success_and_active_tasks_do_not_complete(self):
        now = [0.0]
        def clock():
            return now[0]
        def sleep(value):
            now[0] += value
        rows = [["100", "7"], ["48", "8"]]
        with self.assertRaises(probe.base.ProbeFailure):
            probe.wait_fork_completion(ScriptedClient([rows, rows, rows]),
                                       1, 2, 0.2, lambda: {"should_not": "run"},
                                       poll_interval=0.1, clock=clock, sleeper=sleep)

    def test_task_catalog_permission_is_coverage_boundary(self):
        class Denied:
            def run(self, _sql):
                raise probe.base.ProbeFailure("unknown table")
        with self.assertRaises(probe.base.CoverageBoundary):
            probe.wait_fork_completion(Denied(), 1, 2, 1, lambda: {})

    def test_preflight_permission_fails_before_any_fork(self):
        class Denied:
            def run(self, _sql):
                raise probe.base.ProbeFailure("denied")
        with self.assertRaises(probe.base.CoverageBoundary):
            probe.catalog_preflight(Denied())


class ForkPairTests(unittest.TestCase):
    def test_setup_preflight_failure_sends_no_fork(self):
        class Denied:
            def run(self, _sql):
                raise probe.base.ProbeFailure("denied")
        client = ScriptedClient()
        with self.assertRaises(probe.base.CoverageBoundary):
            probe.setup_fork_pair(
                client, Denied(), "fts_direct_pk_probe_0123456789abcdef",
                probe.base.SIGNED, "preflight", 1)
        self.assertFalse(any("FORK TABLE" in sql for sql in client.sql))

    def test_setup_requires_real_copied_target_without_insert_repair(self):
        client = ScriptedClient()
        catalog = ScriptedClient()
        observations = []
        def validate(_client, _db, scenario, state, tokens):
            observations.append((scenario.table, dict(state), set(tokens)))
            return {"rows": len(state)}
        def wait(_catalog, source_id, target_id, _timeout, ready):
            return {"source_id": source_id, "target_id": target_id,
                    "positive_target": ready()}
        with patch.object(probe.like, "require_fulltext", return_value={}), \
             patch.object(probe.base, "validate_state", side_effect=validate), \
             patch.object(probe, "resolve_table_id", side_effect=[10, 20, 20]), \
             patch.object(probe, "wait_table_id", return_value=20), \
             patch.object(probe, "wait_fork_completion", side_effect=wait):
            result = probe.setup_fork_pair(
                client, catalog, "fts_direct_pk_probe_0123456789abcdef",
                probe.base.SIGNED, "copy", 1)
        target_state = result[3]
        self.assertEqual(len(target_state), 12)
        self.assertTrue(any(table.endswith("target") and len(state) == 12
                            for table, state, _ in observations))
        self.assertFalse(any(sql.startswith("INSERT INTO") and "target" in sql
                             for sql in client.sql))
        self.assertTrue(any(sql.startswith("USE ") and "FORK TABLE" in sql for sql in client.sql))

    def test_setup_rejects_identical_source_target_ids(self):
        client = ScriptedClient()
        with patch.object(probe.like, "require_fulltext", return_value={}), \
             patch.object(probe.base, "validate_state", return_value={}), \
             patch.object(probe, "resolve_table_id", return_value=10), \
             patch.object(probe, "wait_table_id", return_value=10):
            with self.assertRaises(probe.base.ProbeFailure) as caught:
                probe.setup_fork_pair(client, client, "fts_direct_pk_probe_0123456789abcdef",
                                      probe.base.SIGNED, "sameid", 1)
        self.assertIn("identical", str(caught.exception))

    def test_target_and_task_wait_share_one_deadline(self):
        client = ScriptedClient()
        waits = []
        def wait_target(_catalog, _db, _table, timeout):
            waits.append(("target", timeout))
            return 20
        def wait_task(_catalog, _source, _target, timeout, ready):
            waits.append(("task", timeout))
            return {"positive_target": ready()}
        with patch.object(probe.like, "require_fulltext", return_value={}), \
             patch.object(probe.base, "validate_state", return_value={}), \
             patch.object(probe, "resolve_table_id", side_effect=[10, 20]), \
             patch.object(probe, "wait_table_id", side_effect=wait_target), \
             patch.object(probe, "wait_fork_completion", side_effect=wait_task), \
             patch.object(probe.time, "monotonic", side_effect=[100.0, 100.4]):
            probe.setup_fork_pair(client, client, "fts_direct_pk_probe_0123456789abcdef",
                                  probe.base.SIGNED, "deadline", 1)
        self.assertEqual(waits[0], ("target", 1))
        self.assertAlmostEqual(waits[1][1], 0.6)

    def test_three_fork_pairs_are_fresh_and_directional(self):
        calls = []
        def setup(_client, _catalog, _db, scenario, label, _timeout, _mode="legacy"):
            calls.append(label)
            source = probe.like.named_scenario(scenario, f"s_{label}")
            target = probe.like.named_scenario(scenario, f"t_{label}")
            state = probe.like.source_state(source)
            return source, target, dict(state), dict(state), probe.like.tokens_for(state), []
        client = ScriptedClient()
        with patch.object(probe, "setup_fork_pair", side_effect=setup), \
             patch.object(probe.base, "validate_state", return_value={}), \
             patch.object(probe.build, "validate_base_only", return_value={}), \
             patch.object(probe.like, "require_fulltext", return_value={}), \
             patch.object(probe.like, "require_no_named_index", return_value={}):
            result = probe.run_fork_scenario(client, client, "db", probe.base.SIGNED, 1)
        self.assertEqual(calls, ["isolation", "dropsourcefts", "droptargetfts"])
        self.assertEqual(len(result["pairs"]), 3)
        self.assertTrue(any(sql.startswith("DROP TABLE") for sql in client.sql))
        drops = [sql for sql in client.sql if sql.startswith("DROP INDEX")]
        self.assertEqual(len(drops), 2)
        self.assertIn("s_dropsourcefts", drops[0])
        self.assertIn("t_droptargetfts", drops[1])


class ProbeTests(unittest.TestCase):
    def mocked(self, client, mode="legacy", copy_mode="fork", catalog=None):
        with patch.object(probe, "run_fork_scenario", return_value={}), \
             patch.object(probe.like, "run_scenario", return_value={}):
            return probe.run_probe(client, mode, copy_mode, "0123456789abcdef",
                                   catalog_client=catalog, task_timeout=1)

    def test_copy_modes_route_without_duplicate_like_implementation(self):
        for copy_mode, expected_like, expected_fork in (
                ("like", 2, 0), ("fork", 0, 2), ("both", 2, 2)):
            with self.subTest(copy_mode=copy_mode), \
                 patch.object(probe.like, "run_scenario", return_value={}) as like_run, \
                 patch.object(probe, "run_fork_scenario", return_value={}) as fork_run:
                report = probe.run_probe(ScriptedClient(), "legacy", copy_mode,
                                         "0123456789abcdef", task_timeout=1)
                self.assertEqual(report["status"], "SCOPED_PASS")
                self.assertEqual(like_run.call_count, expected_like)
                self.assertEqual(fork_run.call_count, expected_fork)

    def test_direct_and_cleanup_fail_closed(self):
        client = ScriptedClient()
        report = self.mocked(client, "direct", "both")
        self.assertEqual(report["status"], "COVERAGE_BOUNDARY")
        self.assertEqual(report["direct_route"]["index_used"], "unverified")
        self.assertEqual(client.sql[-1],
                         "DROP DATABASE `fts_direct_pk_probe_0123456789abcdef`")
        self.assertEqual(self.mocked(ScriptedClient(fail_drop=True))["status"], "FAIL")

    def test_collision_and_invalid_config_have_no_unsafe_cleanup(self):
        client = ScriptedClient(fail_create=True)
        report = self.mocked(client)
        self.assertFalse(report["cleanup"]["attempted"])
        self.assertFalse(any(sql.startswith("DROP DATABASE") for sql in client.sql))
        for mode, copy_mode, timeout in (("bad", "fork", 1),
                                         ("legacy", "bad", 1),
                                         ("legacy", "fork", 0)):
            fresh = ScriptedClient()
            with self.assertRaises(ValueError):
                probe.run_probe(fresh, mode, copy_mode, task_timeout=timeout)
            self.assertEqual(fresh.sql, [])


if __name__ == "__main__":
    unittest.main()
