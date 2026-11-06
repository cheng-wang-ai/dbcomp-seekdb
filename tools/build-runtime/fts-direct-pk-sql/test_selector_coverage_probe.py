"""Offline oracle/lifecycle checks; no database execution evidence."""

from copy import deepcopy
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("selector_coverage_probe", HERE / "selector_coverage_probe.py")
probe = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = probe
SPEC.loader.exec_module(probe)


class Client:
    def __init__(self, answers=(), fail_create=False, fail_drop=False, nullable_error=True):
        self.answers = list(answers)
        self.sql = []
        self.fail_create = fail_create
        self.fail_drop = fail_drop
        self.nullable_error = nullable_error

    def run(self, sql):
        self.sql.append(sql)
        if self.fail_create and sql.startswith("CREATE DATABASE"):
            raise probe.base.ProbeFailure("database creation outcome unknown")
        if self.fail_drop and sql.startswith("DROP DATABASE"):
            raise probe.base.ProbeFailure("cleanup rejected")
        if ".nullable_pk(" in sql and self.nullable_error:
            raise probe.base.ProbeFailure("ERROR 1171 (42000): All parts of a PRIMARY KEY must be NOT NULL")
        if "CAST(COUNT(*) AS CHAR)" in sql:
            return [["0"]]
        return self.answers.pop(0) if self.answers else []


def recorder(client):
    return probe.RecordingRunner(probe.functional.DeadlineRunner(client, 30), [])


def plan(table, index=probe.INDEX):
    return [[line] for line in (
        "=====================================",
        "|ID|OPERATOR|NAME|EST.ROWS|EST.TIME(us)|",
        "-------------------------------------",
        f"|1|TEXT RETRIEVAL SCAN|{table}({index})|3|26|",
        "=====================================",
        "Outputs & filters:",
        f"  1 - output([{table}.id]), filter(nil), rowset=16",
        f"      calc_relevance=true, match_expr(MATCH({table}.body) AGAINST('alpha'))",
    )]


class SemanticOracleTests(unittest.TestCase):
    def setUp(self):
        self.case = probe.SCENARIOS[0]
        self.state = {1: "alpha atlas", 2: "gamma grove", 3: "alpha amber"}
        self.rows = [[str(k), "7", v] for k, v in self.state.items()]

    def test_exact_membership_and_same_query_plan_before_after(self):
        selected = plan(self.case.table)
        client = Client([self.rows, selected, [["1", "0.2"], ["3", "0.3"]], selected])
        evidence = {}
        probe.verify_semantics(recorder(client), "owned_db", self.case, self.state, evidence)
        self.assertEqual(evidence["status"], "PASS")
        self.assertEqual(client.sql[1], "EXPLAIN " + client.sql[2])
        self.assertEqual(client.sql[3], client.sql[1])
        self.assertEqual(evidence["expected_match_ids"], [1, 3])

    def test_missing_duplicate_foreign_and_invalid_scores_fail(self):
        for rows in ([['1', '0.2']], [['1', '0.2'], ['1', '0.2']],
                     [['1', '0.2'], ['2', '0.3']], [['1', 'NaN'], ['3', '0.3']],
                     [['1', '0'], ['3', '0.3']]):
            with self.subTest(rows=rows), self.assertRaises(probe.base.ProbeFailure):
                probe.verify_semantics(recorder(Client([self.rows, plan(self.case.table), rows])),
                                       "owned_db", self.case, self.state, {})

    def test_base_content_and_selected_index_are_required(self):
        with self.assertRaises(probe.base.ProbeFailure):
            probe.verify_semantics(recorder(Client([self.rows[:2]])), "owned_db", self.case, self.state, {})
        evidence = {}
        with self.assertRaises(probe.base.CoverageBoundary):
            probe.verify_semantics(recorder(Client([self.rows, plan(self.case.table, "foreign_fts")])),
                                   "owned_db", self.case, self.state, evidence)
        self.assertIn("explain_before", evidence)


class ControlTests(unittest.TestCase):
    def test_nullable_rejection_requires_exact_error_and_absent_table(self):
        evidence = {}
        probe.verify_nullable_rejection(recorder(Client()), "owned_db", evidence)
        self.assertEqual(evidence["status"], "PASS")
        with self.assertRaises(probe.base.ProbeFailure):
            probe.verify_nullable_rejection(recorder(Client(nullable_error=False)), "owned_db", {})
        with patch.object(Client, "run", side_effect=probe.base.ProbeFailure("connection timeout")):
            with self.assertRaises(probe.base.ProbeFailure):
                probe.verify_nullable_rejection(recorder(Client()), "owned_db", {})
        client = SimpleNamespace(run=lambda sql: (_ for _ in ()).throw(
            probe.base.ProbeFailure("ERROR 1171 (42000): rejected")) if sql.startswith("CREATE") else [["1"]])
        with self.assertRaises(probe.base.ProbeFailure):
            probe.verify_nullable_rejection(recorder(client), "owned_db", {})

    def test_catalog_transport_and_successful_empty_read_stay_failures(self):
        case = probe.SCENARIOS[0]
        for client in (Client(), SimpleNamespace(run=lambda sql: (_ for _ in ()).throw(
                probe.base.ProbeFailure("deadline exhausted")))):
            evidence = {}
            runner = recorder(client)
            with self.assertRaises(probe.base.ProbeFailure):
                probe.verify_catalog(runner, "owned_db", case, evidence)
            self.assertEqual(evidence["status"], "FAIL")
            self.assertTrue(runner.queries)

    def test_hidden_and_fallback_ddl_and_mutation_order(self):
        for case in probe.SCENARIOS:
            with self.subTest(table=case.table):
                client = Client()
                states = []
                resolution = SimpleNamespace(base_table_id=100, families=("stable",), mapping_table_ids=())
                with patch.object(probe, "verify_catalog", return_value=resolution), \
                        patch.object(probe, "verify_semantics", side_effect=lambda r, d, c, s, e: states.append(deepcopy(s))):
                    progress = {}
                    probe.run_case(recorder(client), "owned_db", case, progress)
                self.assertEqual(progress["status"], "PASS")
                self.assertEqual(states, [{1: "alpha atlas", 2: "gamma grove", 3: "alpha amber"},
                                          {1: "gamma granite", 2: "gamma grove", 4: "alpha azure"}])
                self.assertTrue(client.sql[0].startswith("CREATE TABLE"))
                if case.placement == "inline":
                    self.assertIn("FULLTEXT INDEX", client.sql[0])
                    self.assertFalse(any(s.startswith("CREATE FULLTEXT") for s in client.sql))
                else:
                    self.assertNotIn("FULLTEXT INDEX", client.sql[0])
                    self.assertTrue(client.sql[1].startswith("INSERT"))
                    self.assertEqual(client.sql[2], probe.index_sql("owned_db", case))
                if case.expected_kind == "hidden_increment":
                    self.assertNotIn("PRIMARY KEY", client.sql[0])
                self.assertTrue(any(s.startswith("UPDATE") for s in client.sql))
                self.assertTrue(any(s.startswith("DELETE") for s in client.sql))


class CleanupTests(unittest.TestCase):
    def test_unknown_create_outcome_is_not_claimed_owned_or_dropped(self):
        client = Client(fail_create=True)
        report = probe.run_probe(client, token="0123456789abcdef")
        self.assertEqual(report["status"], "FAIL")
        self.assertIsNone(report["cleanup"]["passed"])
        self.assertFalse(any(s.startswith("DROP") for s in client.sql))

    def test_case_failure_retains_progress_and_drops_only_owned_database(self):
        client = Client()
        with patch.object(probe, "run_case", side_effect=probe.base.ProbeFailure("case failure")):
            report = probe.run_probe(client, token="0123456789abcdef")
        self.assertEqual(report["status"], "FAIL")
        self.assertEqual(len(report["tables"]), 1)
        self.assertTrue(report["cleanup"]["passed"])
        self.assertEqual(client.sql[-1], f"DROP DATABASE `{report['database']}`")

    def test_cleanup_failure_overrides_success(self):
        with patch.object(probe, "run_case"):
            report = probe.run_probe(Client(fail_drop=True), token="0123456789abcdef")
        self.assertEqual((report["prior_status"], report["status"]), ("SCOPED_PASS", "FAIL"))
        self.assertFalse(report["cleanup"]["passed"])

    def test_cleanup_keeps_independent_budget_after_main_deadline(self):
        now = [0.0]
        client = Client()
        original = client.run
        def advance(sql):
            result = original(sql)
            if sql.startswith("CREATE DATABASE"):
                now[0] = 6.0
            return result
        client.run = advance
        report = probe.run_probe(client, token="0123456789abcdef", overall_timeout=5,
                                 clock=lambda: now[0])
        self.assertEqual(report["status"], "FAIL")
        self.assertTrue(report["cleanup"]["passed"])
        self.assertEqual(len(client.sql), 2)


if __name__ == "__main__":
    unittest.main()
