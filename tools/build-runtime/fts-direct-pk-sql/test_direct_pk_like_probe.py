"""Mock-only tests; they do not establish live seekdb LIKE semantics."""

import importlib.util
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("direct_pk_like_probe", HERE / "direct_pk_like_probe.py")
probe = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = probe
SPEC.loader.exec_module(probe)


def fulltext_row(table="t"):
    return [table, "1", probe.INDEX_NAME, "1", "body", "A", "0", "NULL",
            "NULL", "YES", "FULLTEXT", "available", "", "YES", "NULL"]


def anchor_rows(table="t"):
    return [
        [table, "0", "PRIMARY", "1", "id", "A", "0", "NULL", "NULL", "",
         "BTREE", "available", "", "YES", "NULL"],
        [table, "0", "uq_slot", "1", "slot", "A", "0", "NULL", "NULL", "",
         "BTREE", "available", "", "YES", "NULL"],
    ]


class RecordingClient:
    def __init__(self, show_rows=None, fail_create=False, fail_drop=False):
        self.sql = []
        self.show_rows = show_rows
        self.fail_create = fail_create
        self.fail_drop = fail_drop
        self.dropped_tables = set()

    def run(self, sql):
        self.sql.append(sql)
        if self.fail_create and sql.startswith("CREATE DATABASE"):
            raise probe.base.ProbeFailure("collision")
        if self.fail_drop and sql.startswith("DROP DATABASE"):
            raise probe.base.ProbeFailure("cleanup failed")
        dropped = re.fullmatch(r"DROP INDEX `[^`]+` ON `[^`]+`\.`([^`]+)`", sql)
        if dropped:
            self.dropped_tables.add(dropped[1])
        if sql.startswith("SHOW INDEX"):
            if self.show_rows is not None:
                return self.show_rows
            table = re.fullmatch(r"SHOW INDEX FROM `[^`]+`\.`([^`]+)`", sql)[1]
            return anchor_rows(table) if table in self.dropped_tables \
                else [*anchor_rows(table), fulltext_row(table)]
        return []


class OracleTests(unittest.TestCase):
    def test_source_state_has_boundaries_and_small_marker_groups(self):
        for scenario in (probe.base.SIGNED, probe.base.UNSIGNED):
            state = probe.source_state(scenario)
            self.assertEqual(len(state), 12)
            self.assertTrue(set(row.key for row in scenario.initial) <= set(state))
            self.assertEqual({m: sum(row.body == m for row in state.values())
                              for m in probe.LIKE_MARKERS}, {m: 2 for m in probe.LIKE_MARKERS})
            self.assertTrue(all(t.isascii() and t.isalpha() for t in probe.tokens_for(state)))

    def test_named_scenario_preserves_boundary_contract(self):
        named = probe.named_scenario(probe.base.UNSIGNED, "safe_target")
        self.assertEqual(named.table, "safe_target")
        self.assertTrue(named.unsigned)
        self.assertEqual(named.initial, probe.base.UNSIGNED.initial)


class SchemaTests(unittest.TestCase):
    def test_fulltext_requires_exact_name_column_and_type(self):
        client = RecordingClient([*anchor_rows(), fulltext_row()])
        evidence = probe.require_fulltext(client, "fts_direct_pk_probe_0123456789abcdef", "t", "stage")
        self.assertEqual(evidence["index_type"], "FULLTEXT")
        variants = [[], [fulltext_row()[:10]],
                    [*anchor_rows(), fulltext_row("wrong")],
                    [*anchor_rows(), [*fulltext_row()[:2], "other", *fulltext_row()[3:]]],
                    [*anchor_rows(), [*fulltext_row()[:4], "other", *fulltext_row()[5:]]],
                    [*anchor_rows(), [*fulltext_row()[:10], "BTREE", *fulltext_row()[11:]]],
                    [*anchor_rows(), [*fulltext_row()[:11], "unavailable", *fulltext_row()[12:]]],
                    [*anchor_rows(), fulltext_row(), fulltext_row()],
                    [*anchor_rows(), fulltext_row(),
                     [*fulltext_row()[:3], "2", "extra", *fulltext_row()[5:]]]]
        for rows in variants:
            with self.subTest(rows=rows), self.assertRaises(probe.base.ProbeFailure) as caught:
                probe.require_fulltext(RecordingClient(rows), "fts_direct_pk_probe_0123456789abcdef", "t", "copy")
            self.assertIn("SHOW INDEX", str(caught.exception))

    def test_no_named_index_rejects_survivor(self):
        with self.assertRaises(probe.base.ProbeFailure):
            probe.require_no_named_index(RecordingClient([*anchor_rows(), fulltext_row()]),
                                         "fts_direct_pk_probe_0123456789abcdef", "t", "drop")
        result = probe.require_no_named_index(RecordingClient(anchor_rows()),
                                              "fts_direct_pk_probe_0123456789abcdef", "t", "drop")
        self.assertTrue(result["named_index_absent"])
        for rows in ([], [["t", "0", "PRIMARY"]], anchor_rows("other")):
            with self.subTest(rows=rows), self.assertRaises(probe.base.ProbeFailure):
                probe.require_no_named_index(RecordingClient(rows),
                                             "fts_direct_pk_probe_0123456789abcdef", "t", "drop")

    def test_show_index_error_retains_original_sql(self):
        class FailingClient:
            def run(self, _sql):
                raise probe.base.ProbeFailure("permission denied")

        with self.assertRaises(probe.base.ProbeFailure) as caught:
            probe.require_fulltext(FailingClient(),
                                   "fts_direct_pk_probe_0123456789abcdef", "t", "permission")
        self.assertIn("SHOW INDEX FROM `fts_direct_pk_probe_0123456789abcdef`.`t`",
                      str(caught.exception))
        self.assertIn("permission denied", str(caught.exception))


class PairTests(unittest.TestCase):
    def test_setup_never_repairs_missing_target_index(self):
        class TargetMissingClient(RecordingClient):
            def run(self, sql):
                self.sql.append(sql)
                if sql.startswith("SHOW INDEX"):
                    table = re.fullmatch(r"SHOW INDEX FROM `[^`]+`\.`([^`]+)`", sql)[1]
                    return anchor_rows(table) if table.endswith("target") \
                        else [*anchor_rows(table), fulltext_row(table)]
                return []

        client = TargetMissingClient()
        with patch.object(probe.build, "validate_base_only", return_value={}), \
             patch.object(probe.base, "validate_state", return_value={}):
            with self.assertRaises(probe.base.ProbeFailure):
                probe.setup_pair(client, "fts_direct_pk_probe_0123456789abcdef",
                                 probe.base.SIGNED, "missing")
        target_fts = [sql for sql in client.sql if sql.startswith("CREATE FULLTEXT INDEX")
                      and "target" in sql]
        self.assertEqual(target_fts, [])
        self.assertTrue(any(sql.startswith("CREATE TABLE") and " LIKE " in sql
                            for sql in client.sql))

    def test_like_failure_retains_pair_type_and_original_sql(self):
        class LikeFailClient(RecordingClient):
            def run(self, sql):
                if sql.startswith("CREATE TABLE") and " LIKE " in sql:
                    self.sql.append(sql)
                    raise probe.base.ProbeFailure("DDL rejected")
                return super().run(sql)

        client = LikeFailClient()
        with patch.object(probe.build, "validate_base_only", return_value={}), \
             patch.object(probe.base, "validate_state", return_value={}):
            with self.assertRaises(probe.base.ProbeFailure) as caught:
                probe.setup_pair(client, "fts_direct_pk_probe_0123456789abcdef",
                                 probe.base.UNSIGNED, "pairdiag")
        message = str(caught.exception)
        self.assertIn("pair=pairdiag", message)
        self.assertIn("unsigned=True", message)
        self.assertIn("CREATE TABLE", message)
        self.assertIn(" LIKE ", message)

    def test_isolation_uses_separate_expected_states_and_markers(self):
        client = RecordingClient()
        observations = []

        def validate(_client, _db, scenario, state, tokens):
            observations.append((scenario.table, dict(state), set(tokens)))
            return {"rows": len(state)}

        with patch.object(probe.build, "validate_base_only", return_value={}), \
             patch.object(probe.base, "validate_state", side_effect=validate):
            result = probe.run_isolation_pair(client, "fts_direct_pk_probe_0123456789abcdef",
                                              probe.base.SIGNED)
        self.assertEqual(result["pair"], "isolation")
        source_last = [item for item in observations if item[0].endswith("source")][-1]
        target_last = [item for item in observations if item[0].endswith("target")][-1]
        self.assertIn(probe.base.SIGNED.pk_new, source_last[1])
        self.assertNotIn(probe.base.SIGNED.pk_old, source_last[1])
        self.assertIn(probe.base.SIGNED.rollback_key, target_last[1])
        self.assertIn(probe.base.SIGNED.conflict_key, target_last[1])
        self.assertNotEqual(source_last[1], target_last[1])
        self.assertIn("likesourceupdate", target_last[2])
        self.assertIn("liketargetupdate", source_last[2])

    def test_drop_directions_use_fresh_pairs_and_exact_index(self):
        client = RecordingClient()
        with patch.object(probe.build, "validate_base_only", return_value={}), \
             patch.object(probe.base, "validate_state", return_value={}):
            probe.run_drop_source_pair(client, "fts_direct_pk_probe_0123456789abcdef",
                                       probe.base.SIGNED)
            probe.run_drop_target_pair(client, "fts_direct_pk_probe_0123456789abcdef",
                                       probe.base.SIGNED)
        drops = [sql for sql in client.sql if sql.startswith("DROP INDEX")]
        self.assertEqual(len(drops), 2)
        self.assertIn("dropsource_source", drops[0])
        self.assertIn("droptarget_target", drops[1])
        self.assertTrue(all(f"DROP INDEX `{probe.INDEX_NAME}`" in sql for sql in drops))


class OwnershipTests(unittest.TestCase):
    def mocked(self, client, mode="legacy"):
        with patch.object(probe, "run_scenario", return_value={}):
            return probe.run_probe(client, mode, "0123456789abcdef")

    def test_collision_never_drops_foreign_database(self):
        client = RecordingClient(fail_create=True)
        report = self.mocked(client)
        self.assertEqual(report["status"], "FAIL")
        self.assertFalse(report["cleanup"]["attempted"])
        self.assertFalse(any(sql.startswith("DROP DATABASE") for sql in client.sql))

    def test_cleanup_and_direct_fail_closed(self):
        client = RecordingClient()
        report = self.mocked(client, "direct")
        self.assertEqual(report["status"], "COVERAGE_BOUNDARY")
        self.assertEqual(report["direct_route"]["index_used"], "unverified")
        self.assertEqual(client.sql[-1], "DROP DATABASE `fts_direct_pk_probe_0123456789abcdef`")
        failed = self.mocked(RecordingClient(fail_drop=True))
        self.assertEqual(failed["status"], "FAIL")

    def test_invalid_mode_has_no_side_effect(self):
        client = RecordingClient()
        with self.assertRaises(ValueError):
            self.mocked(client, "guess")
        self.assertEqual(client.sql, [])


if __name__ == "__main__":
    unittest.main()
