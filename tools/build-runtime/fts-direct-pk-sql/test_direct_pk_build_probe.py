"""Exercise the build harness oracle and ordering, never fake engine evidence."""

from collections import Counter
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("direct_pk_build_probe", HERE / "direct_pk_build_probe.py")
build = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = build
SPEC.loader.exec_module(build)
base = build.base


class ClientRecorder:
    def __init__(self, failure=None, rows=None):
        self.sql = []
        self.failure = failure
        self.rows = rows

    def run(self, sql):
        self.sql.append(sql)
        if self.failure and sql.startswith(self.failure):
            raise base.ProbeFailure("deliberate SQL failure in mock")
        return self.rows if self.rows is not None else []


class InitialDatasetTests(unittest.TestCase):
    def test_four_boundaries_and_128_fillers_are_independent_and_in_range(self):
        for scenario in (base.SIGNED, base.UNSIGNED):
            with self.subTest(unsigned=scenario.unsigned):
                state = build.build_initial_state(scenario)
                self.assertEqual(len(state), 132)
                self.assertEqual(len({row.slot for row in state.values()}), 132)
                for row in scenario.initial:
                    self.assertEqual(state[row.key], row)
                lo = 0 if scenario.unsigned else -(2**63)
                hi = 2**64 - 1 if scenario.unsigned else 2**63 - 1
                self.assertTrue(all(lo <= key <= hi for key in state))
                groups = Counter(row.body for row in state.values() if row.body in build.FILLER_MARKERS)
                self.assertEqual(groups, {token: 32 for token in build.FILLER_MARKERS})
                self.assertEqual(len(build.historical_tokens(state)), 8)

    def test_oracle_rejects_parser_ambiguous_marker(self):
        for text in ["bad_marker", "number1", "中文"]:
            with self.subTest(text=text), self.assertRaises(AssertionError):
                build.historical_tokens({0: base.Row(0, 1, text)})

    def test_insert_contains_extreme_decimal_values_exactly(self):
        for scenario in (base.SIGNED, base.UNSIGNED):
            state = build.build_initial_state(scenario)
            sql = build.insert_state_sql("safe_db", scenario, state)
            for row in scenario.initial:
                self.assertIn(f"({row.key},{row.slot},", sql)
            self.assertNotIn("e+", sql.lower())


class BaseOracleTests(unittest.TestCase):
    def test_exact_rows_verified_without_match_when_index_absent(self):
        state = {base.UINT64_MAX: base.Row(base.UINT64_MAX, 3, "alpha")}
        client = ClientRecorder(rows=[["18446744073709551615", "3", "alpha"]])
        evidence = build.validate_base_only(client, "safe_db", base.UNSIGNED, state)
        self.assertEqual(evidence["row_count"], 1)
        self.assertFalse(evidence["fts_index_expected"])
        self.assertNotIn("MATCH", client.sql[0])

    def test_missing_extra_wrong_order_and_wrong_content_fail(self):
        state = {0: base.Row(0, 1, "alpha"), 2: base.Row(2, 3, "bravo")}
        correct = [["0", "1", "alpha"], ["2", "3", "bravo"]]
        for actual in [[], correct[:1], correct + correct, correct[::-1], [["0", "1", "altered"], correct[1]], [["0"]]]:
            with self.subTest(actual=actual), self.assertRaises(base.ProbeFailure):
                build.validate_base_only(ClientRecorder(rows=actual), "safe_db", base.SIGNED, state)


class BuildLifecycleTests(unittest.TestCase):
    def test_prefill_before_build_and_rebuild_after_each_checked_mutation(self):
        for scenario in (base.SIGNED, base.UNSIGNED):
            client = ClientRecorder()
            base_states, indexed_states = [], []

            def check_base(_client, _db, _scenario, state):
                base_states.append(dict(state))
                client.sql.append("ASSERT_BASE")
                return {"row_count": len(state)}

            def check_match(_client, _db, _scenario, state, tokens):
                indexed_states.append((dict(state), set(tokens)))
                client.sql.append("ASSERT_MATCH")
                return {"row_count": len(state)}

            with self.subTest(unsigned=scenario.unsigned), patch.object(build, "validate_base_only", side_effect=check_base), patch.object(base, "validate_state", side_effect=check_match):
                report = build.run_table(client, "safe_db", scenario)
            self.assertEqual(len(indexed_states), 2)
            self.assertGreaterEqual(len(base_states), 5)
            create_positions = [i for i, sql in enumerate(client.sql) if sql.startswith("CREATE FULLTEXT INDEX")]
            drop_positions = [i for i, sql in enumerate(client.sql) if sql.startswith("DROP INDEX")]
            self.assertEqual(len(create_positions), 2)
            self.assertEqual(len(drop_positions), 1)
            self.assertTrue(client.sql[0].startswith("INSERT INTO"))
            self.assertLess(client.sql.index("ASSERT_BASE"), create_positions[0])
            self.assertLess(create_positions[0], drop_positions[0])
            self.assertLess(drop_positions[0], create_positions[1])
            for i, sql in enumerate(client.sql):
                if sql.startswith(("UPDATE", "DELETE")):
                    self.assertLess(drop_positions[0], i)
                    self.assertLess(i, create_positions[1])
                    self.assertEqual(client.sql[i + 1], "ASSERT_BASE")
            before, after = indexed_states[0][0], indexed_states[1][0]
            self.assertEqual(len(before), 132)
            self.assertEqual(len(after), 132)
            self.assertIn(scenario.pk_old, before)
            self.assertNotIn(scenario.pk_old, after)
            self.assertIn(scenario.pk_new, after)
            self.assertIn(scenario.reinsert_key, after)
            self.assertNotEqual(before[scenario.reinsert_key].body, after[scenario.reinsert_key].body)
            self.assertTrue(any(scenario.reinsert_key not in state for state in base_states))
            self.assertTrue(indexed_states[0][1] <= indexed_states[1][1], "Old token absence must remain part of the rebuilt oracle")
            for state, tokens in indexed_states:
                self.assertTrue(all(token.isalpha() and token.isascii() for token in tokens))
            self.assertEqual(report["initial_row_count"], 132)

    def test_generated_ddl_is_scoped_to_named_table_and_index(self):
        self.assertEqual(build.drop_index_sql("safe_db", base.SIGNED), "DROP INDEX `direct_build_fts` ON `safe_db`.`signed_docs`")
        self.assertIn("WITH PARSER beng", build.create_index_sql("safe_db", base.UNSIGNED))
        with self.assertRaises(ValueError):
            build.drop_index_sql("unsafe;DROP DATABASE victim", base.SIGNED)


class ResultContractTests(unittest.TestCase):
    def run_mocked(self, client, mode="legacy", inspector=None):
        structure = inspector or {"verified": False, "reason": "unverified"}
        with patch.object(build, "run_table", return_value={"harness_mock_only": True}), patch.object(base, "verify_aux_structure", return_value=structure):
            return build.run_probe(client, mode, "0123456789abcdef")

    def test_collision_does_not_drop_existing_database(self):
        client = ClientRecorder(failure="CREATE DATABASE")
        result = self.run_mocked(client)
        self.assertEqual(result["status"], "FAIL")
        self.assertFalse(result["cleanup"]["attempted"])
        self.assertFalse(any(sql.startswith("DROP") for sql in client.sql))

    def test_cleanup_failure_overrides_success(self):
        result = self.run_mocked(ClientRecorder(failure="DROP DATABASE"))
        self.assertEqual(result["status"], "FAIL")
        self.assertFalse(result["cleanup"]["passed"])

    def test_legacy_reports_only_semantic_scoped_success(self):
        client = ClientRecorder()
        result = self.run_mocked(client)
        self.assertEqual(result["status"], "SCOPED_PASS")
        self.assertTrue(result["semantic_only"])
        self.assertFalse(result["performance_data"])
        self.assertEqual(result["aux_structure"]["index_used"], "unverified")
        self.assertEqual([sql for sql in client.sql if sql.startswith("DROP")], ["DROP DATABASE `fts_direct_pk_probe_0123456789abcdef`"])

    def test_direct_cannot_pass_with_only_positive_persisted_metadata(self):
        for structure in [{"verified": False, "reason": "missing"}, {"verified": True, "reason": "persisted marker present"}]:
            with self.subTest(structure=structure):
                result = self.run_mocked(ClientRecorder(), "direct", structure)
                self.assertEqual(result["status"], "COVERAGE_BOUNDARY")
                self.assertEqual(result["aux_structure"]["index_used"], "unverified")

    def test_invalid_mode_has_no_side_effect(self):
        client = ClientRecorder()
        with self.assertRaises(ValueError):
            self.run_mocked(client, "guess")
        self.assertEqual(client.sql, [])


if __name__ == "__main__":
    unittest.main()
