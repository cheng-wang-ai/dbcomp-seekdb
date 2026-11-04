#!/usr/bin/env python3

from __future__ import annotations

import importlib.util
import hashlib
import re
import sys
import tempfile
import unittest
from unittest import mock
from collections import Counter
from pathlib import Path
from typing import Any


MODULE_PATH = Path(__file__).with_name("fts_aux_reuse_probe.py")
SPEC = importlib.util.spec_from_file_location("fts_aux_reuse_probe", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
probe = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = probe
SPEC.loader.exec_module(probe)


class FakeClient:
    def __init__(self, scripted: list[dict[str, Any]]) -> None:
        self.scripted = list(scripted)
        self.sql: list[str] = []

    def run(self, sql: str, *, check: bool = True) -> dict[str, Any]:
        self.sql.append(sql)
        if not self.scripted:
            raise AssertionError(f"unexpected SQL: {sql}")
        return self.scripted.pop(0)


class CounterComparisonTest(unittest.TestCase):
    def test_exact_equal_multiset_passes(self) -> None:
        left = Counter({("AA", "01", 2, 4): 2, ("BB", "02", 1, 4): 1})
        result = probe.compare_counters(left, left.copy())
        self.assertTrue(result["passed"])
        self.assertEqual(3, result["domain_rows"])

    def test_duplicate_multiplicity_is_not_lost_like_a_set(self) -> None:
        row = ("AA", "01", 2, 4)
        result = probe.compare_counters(Counter({row: 2}), Counter({row: 1}))
        self.assertFalse(result["passed"])
        self.assertEqual(1, result["domain_minus_docword_count"])
        self.assertEqual(1, result["domain_minus_docword_sample"][0]["multiplicity"])

    def test_bidirectional_difference(self) -> None:
        a = ("AA", "01", 1, 1)
        b = ("BB", "02", 1, 1)
        result = probe.compare_counters(Counter({a: 1}), Counter({b: 1}))
        self.assertEqual(1, result["domain_minus_docword_count"])
        self.assertEqual(1, result["docword_minus_domain_count"])

    def test_probe_content_gate_rejects_vacuous_empty_equality(self) -> None:
        result = probe.validate_seed_multiset(Counter())
        self.assertFalse(result["passed"])
        self.assertTrue(result["empty_unexpected"])

    def test_probe_content_gate_requires_positive_counts_and_repeat(self) -> None:
        degenerate = Counter({("AA", "01", 1, 4): 1, ("BB", "02", 0, 0): 1})
        result = probe.validate_seed_multiset(degenerate)
        self.assertFalse(result["passed"])
        self.assertFalse(result["repeated_frequency_observed"])
        self.assertEqual(1, len(result["nonpositive_count_or_length"]))

    def test_probe_content_gate_accepts_nonempty_repeated_seed_shape(self) -> None:
        result = probe.validate_seed_multiset(Counter({("AA", "01", 2, 4): 1}))
        self.assertTrue(result["passed"])


class CatalogAndReadGateTest(unittest.TestCase):
    COLUMNS = {"word": "__word_segment_1", "doc_id": "__doc_id_1",
               "word_count": "__word_count_1", "doc_length": "__doc_length_1"}

    @staticmethod
    def unknown_id_error() -> dict[str, Any]:
        return {"code": 1054, "message_sha256": "id",
                "message_excerpt": "Unknown column 'id' in 'field list'"}

    @classmethod
    def legacy_side_results(cls, *, physical_id: bool = False,
                            error_column: str = "id",
                            missing_field: bool = False) -> list[dict[str, Any]]:
        error = {"code": 1054, "message_sha256": error_column,
                 "message_excerpt": f"Unknown column '{error_column}' in 'field list'"}
        physical = [["__word_segment_1"], ["__doc_id_1"],
                    ["__word_count_1"], ["__doc_length_1"]]
        if physical_id:
            physical.append(["id"])
        if missing_field:
            physical.pop()
        return [
            {"ok": False, "error": error},
            {"ok": True, "rows": [["1", "p0", "1", "`id`"]]},
            {"ok": True, "rows": physical},
            {"ok": False, "error": error},
            {"ok": False, "error": error},
            {"ok": False, "error": error},
        ]

    @classmethod
    def generic_side_results(cls, *, errors: list[dict[str, Any]] | None = None,
                             expr: str = "id",
                             physical: list[list[str]] | None = None) -> list[dict[str, Any]]:
        digest = "45ddc2c23a3a41c09e94dff54c7a553c775a96ba99b84645d529621f0a6e7cad"
        generic = {"code": 1054, "message_sha256": digest,
                   "message_excerpt": "at line 1: Unknown column"}
        controls = errors or [dict(generic) for _ in range(4)]
        physical_rows = physical if physical is not None else [
            ["__word_segment_1"], ["__doc_id_1"],
            ["__word_count_1"], ["__doc_length_1"]]
        return [
            {"ok": False, "error": controls[0]},
            {"ok": True, "rows": [["1", "p0", "1", expr]]},
            {"ok": True, "rows": physical_rows},
            {"ok": False, "error": controls[1]},
            {"ok": False, "error": controls[2]},
            {"ok": False, "error": controls[3]},
        ]

    def test_pair_is_resolved_from_base_and_sibling_identity(self) -> None:
        client = FakeClient([{"ok": True, "rows": [["100", "101", "fti_fts_index", "2",
                                                      "102", "fti_fts_index_fts_doc_word", "2"]]}])
        pair = probe.locate_aux_pair(client, "fts_aux_reuse_probe_0123456789abcdef", "docs")
        self.assertEqual("101", pair.domain_id)
        self.assertIn("d.data_table_id=b.table_id", client.sql[0])
        self.assertNotIn("table_id=101", client.sql[0])

    def test_wrong_sibling_name_fails_closed(self) -> None:
        client = FakeClient([{"ok": True, "rows": [["100", "101", "domain", "2",
                                                      "102", "unrelated", "2"]]}])
        with self.assertRaises(probe.CoverageBoundary):
            probe.locate_aux_pair(client, "fts_aux_reuse_probe_0123456789abcdef", "docs")

    def test_ambiguous_generated_columns_fail_closed(self) -> None:
        pair = probe.AuxPair("100", "101", "domain", "2", "102", "domain_fts_doc_word", "2")
        rows = [["__doc_id_1"], ["__doc_id_2"], ["__word_segment_1"],
                ["__word_count_1"], ["__doc_length_1"]]
        with self.assertRaises(probe.CoverageBoundary):
            probe.locate_generated_columns(FakeClient([{"ok": True, "rows": rows}]), pair)

    def test_hidden_aux_permission_failure_is_coverage_boundary(self) -> None:
        columns = {"word": "__word_segment_1", "doc_id": "__doc_id_1",
                   "word_count": "__word_count_1", "doc_length": "__doc_length_1"}
        with self.assertRaises(probe.CoverageBoundary):
            probe.read_aux_multiset(FakeClient([{"ok": False, "error": {"code": 1142}}]),
                                    "fts_aux_reuse_probe_0123456789abcdef", "domain", columns)

    def test_aux_rows_preserve_duplicate_multiplicity(self) -> None:
        columns = {"word": "__word_segment_1", "doc_id": "__doc_id_1",
                   "word_count": "__word_count_1", "doc_length": "__doc_length_1"}
        rows = [["AA", "01", "2", "4"], ["AA", "01", "2", "4"]]
        client = FakeClient([{"ok": True, "rows": rows}])
        result = probe.read_aux_multiset(client, "fts_aux_reuse_probe_0123456789abcdef",
                                         "domain", columns)
        self.assertEqual(2, result[("AA", "01", 2, 4)])
        self.assertIn("ob_enable_index_direct_select=ON", client.sql[0])

    def test_compare_pair_rejects_two_equal_empty_aux_tables(self) -> None:
        pair = {"ok": True, "rows": [["100", "101", "domain", "2",
                                       "102", "domain_fts_doc_word", "2"]]}
        columns = {"ok": True, "rows": [["__doc_id_1"], ["__doc_length_1"],
                                          ["__word_count_1"], ["__word_segment_1"]]}
        client = FakeClient([pair, columns, {"ok": True, "rows": []},
                             {"ok": True, "rows": []}])
        result = probe.compare_pair(client, "fts_aux_reuse_probe_0123456789abcdef", "docs")
        self.assertFalse(result["difference"]["passed"])
        self.assertTrue(result["domain_content_gate"]["empty_unexpected"])
        self.assertTrue(result["docword_content_gate"]["empty_unexpected"])

    def test_1054_fallback_merges_partition_multiplicity_and_reports_mode(self) -> None:
        client = FakeClient([
            {"ok": False, "error": {"code": 1054, "message_sha256": "direct"}},
            {"ok": True, "rows": [["1", "p0", "2", "id"],
                                     ["2", "p1", "2", "id"]]},
            {"ok": True, "rows": [["__word_segment_1"], ["__doc_id_1"],
                                     ["__word_count_1"], ["__doc_length_1"]]},
            {"ok": True, "rows": [["3"]]},
            {"ok": True, "rows": [["2"]]},
            {"ok": True, "rows": [["AA", "01", "2", "4"],
                                     ["AA", "01", "2", "4"]]},
            {"ok": True, "rows": [["1"]]},
            {"ok": True, "rows": [["BB", "02", "1", "4"]]},
        ])
        evidence: dict[str, Any] = {}
        result = probe.read_aux_multiset(
            client, "fts_aux_reuse_probe_0123456789abcdef", "domain",
            self.COLUMNS, table_id="101", evidence_out=evidence)
        self.assertEqual(2, result[("AA", "01", 2, 4)])
        self.assertEqual(1, result[("BB", "02", 1, 4)])
        self.assertEqual("partition_physical", evidence["mode"])
        self.assertEqual(["p0", "p1"],
                         [item["part_name"] for item in evidence["partitions"]])
        self.assertTrue(all("PARTITION (`p" in sql for sql in client.sql[4:]))

    def test_1054_fallback_missing_partition_cannot_pass_total_count_control(self) -> None:
        client = FakeClient([
            {"ok": False, "error": {"code": 1054}},
            {"ok": True, "rows": [["1", "p0", "2", "id"]]},
        ])
        with self.assertRaises(probe.CoverageBoundary) as raised:
            probe.read_aux_multiset(client, "fts_aux_reuse_probe_0123456789abcdef",
                                    "domain", self.COLUMNS, table_id="101")
        self.assertIn("invalid partition metadata", str(raised.exception))
        self.assertIn("catalog count", raised.exception.evidence["partition_catalog"]["reason"])

    def test_1054_fallback_any_partition_projection_failure_preserves_errors(self) -> None:
        direct_error = {"code": 1054, "message_sha256": "direct"}
        projection_error = {"code": 1054, "message_sha256": "partition"}
        client = FakeClient([
            {"ok": False, "error": direct_error},
            {"ok": True, "rows": [["1", "p0", "1", "id"]]},
            {"ok": True, "rows": [["__word_segment_1"], ["__doc_id_1"],
                                     ["__word_count_1"], ["__doc_length_1"]]},
            {"ok": True, "rows": [["1"]]},
            {"ok": True, "rows": [["1"]]},
            {"ok": False, "error": projection_error},
        ])
        with self.assertRaises(probe.CoverageBoundary) as raised:
            probe.read_aux_multiset(client, "fts_aux_reuse_probe_0123456789abcdef",
                                    "domain", self.COLUMNS, table_id="101")
        evidence = raised.exception.evidence
        self.assertEqual(direct_error, evidence["direct_error"])
        self.assertEqual(projection_error, evidence["partitions"][0]["error"])

    def test_1054_fallback_projection_count_mismatch_cannot_pass(self) -> None:
        client = FakeClient([
            {"ok": False, "error": {"code": 1054}},
            {"ok": True, "rows": [["1", "p0", "1", "id"]]},
            {"ok": True, "rows": [["__word_segment_1"], ["__doc_id_1"],
                                     ["__word_count_1"], ["__doc_length_1"]]},
            {"ok": True, "rows": [["1"]]},
            {"ok": True, "rows": [["1"]]},
            {"ok": True, "rows": [["AA", "01", "2", "4"],
                                     ["AA", "01", "2", "4"]]},
        ])
        with self.assertRaises(probe.CoverageBoundary) as raised:
            probe.read_aux_multiset(client, "fts_aux_reuse_probe_0123456789abcdef",
                                    "domain", self.COLUMNS, table_id="101")
        self.assertIn("projection count mismatch", str(raised.exception))
        self.assertFalse(raised.exception.evidence["partitions"][0]["ok"])

    def test_1054_fallback_metadata_error_is_retained(self) -> None:
        direct_error = {"code": 1054, "message_sha256": "direct"}
        catalog_error = {"code": 1142, "message_sha256": "catalog"}
        client = FakeClient([{"ok": False, "error": direct_error},
                             {"ok": False, "error": catalog_error}])
        with self.assertRaises(probe.CoverageBoundary) as raised:
            probe.read_aux_multiset(client, "fts_aux_reuse_probe_0123456789abcdef",
                                    "domain", self.COLUMNS, table_id="101")
        evidence = raised.exception.evidence
        self.assertEqual(direct_error, evidence["direct_error"])
        self.assertEqual(catalog_error, evidence["partition_catalog"]["error"])

    def test_strict_two_sided_legacy_boundary_is_scoped_not_tuple_pass(self) -> None:
        pair = {"ok": True, "rows": [["100", "101", "domain", "2",
                                       "102", "domain_fts_doc_word", "2"]]}
        columns = {"ok": True, "rows": [["__doc_id_1"], ["__doc_length_1"],
                                          ["__word_count_1"], ["__word_segment_1"]]}
        client = FakeClient([pair, columns, *self.legacy_side_results(),
                             *self.legacy_side_results()])
        result = probe.compare_pair(
            client, "fts_aux_reuse_probe_0123456789abcdef", "docs",
            allow_legacy_partition_boundary=True)
        self.assertIsNone(result["difference"]["passed"])
        self.assertTrue(result["legacy_partition_boundary"]["validated"])
        self.assertFalse(probe.comparison_passes_for_scope(result))
        self.assertTrue(probe.comparison_passes_for_scope(
            result, allow_legacy_partition_boundary=True))

    def test_legacy_boundary_without_explicit_opt_in_is_not_accepted(self) -> None:
        client = FakeClient(self.legacy_side_results())
        with self.assertRaises(probe.CoverageBoundary) as raised:
            probe.read_aux_multiset(
                client, "fts_aux_reuse_probe_0123456789abcdef", "domain",
                self.COLUMNS, table_id="101", allow_legacy_partition_boundary=False)
        self.assertNotIsInstance(raised.exception, probe.LegacyPartitionBoundary)
        self.assertTrue(raised.exception.evidence["legacy_boundary_candidate"]["validated"])
        self.assertFalse(raised.exception.evidence["legacy_boundary_candidate"]["opted_in"])

    def test_wrong_error_column_or_physical_id_cannot_validate_legacy_boundary(self) -> None:
        for scripted in (self.legacy_side_results(error_column="word"),
                         self.legacy_side_results(error_column="identity"),
                         self.legacy_side_results(error_column="id_suffix"),
                         self.legacy_side_results(missing_field=True),
                         self.legacy_side_results(physical_id=True)):
            with self.subTest(scripted=scripted):
                with self.assertRaises(probe.CoverageBoundary) as raised:
                    probe.read_aux_multiset(
                        FakeClient(scripted), "fts_aux_reuse_probe_0123456789abcdef",
                        "domain", self.COLUMNS, table_id="101",
                        allow_legacy_partition_boundary=True)
                self.assertNotIsInstance(raised.exception, probe.LegacyPartitionBoundary)
                self.assertFalse(
                    raised.exception.evidence["legacy_boundary_candidate"]["validated"])

    def test_non_1054_never_enters_legacy_boundary(self) -> None:
        error = {"code": 1142, "message_excerpt": "permission denied"}
        with self.assertRaises(probe.CoverageBoundary) as raised:
            probe.read_aux_multiset(
                FakeClient([{"ok": False, "error": error}]),
                "fts_aux_reuse_probe_0123456789abcdef", "domain", self.COLUMNS,
                table_id="101", allow_legacy_partition_boundary=True)
        self.assertEqual(error, raised.exception.evidence["direct_error"])

    def test_real_generic_unknown_column_fixture_validates_with_explicit_inference(self) -> None:
        pair = {"ok": True, "rows": [["100", "101", "domain", "2",
                                       "102", "domain_fts_doc_word", "2"]]}
        columns = {"ok": True, "rows": [["__doc_id_1"], ["__doc_length_1"],
                                          ["__word_count_1"], ["__word_segment_1"]]}
        client = FakeClient([pair, columns, *self.generic_side_results(),
                             *self.generic_side_results()])
        guard = {"path": "/repo/src/sql/resolver/dml/ob_dml_resolver.cpp",
                 "expected_sha256": probe.GENERIC_RESOLVER_EXPECTED_SHA256,
                 "actual_sha256": probe.GENERIC_RESOLVER_EXPECTED_SHA256,
                 "matched": True}
        with mock.patch.object(probe, "_resolver_source_guard", return_value=guard):
            result = probe.compare_pair(
                client, "fts_aux_reuse_probe_0123456789abcdef", "docs",
                allow_legacy_partition_boundary=True)
        candidate = result["read_evidence"]["domain"]["legacy_boundary_candidate"]
        self.assertTrue(result["legacy_partition_boundary"]["validated"])
        self.assertEqual("generic_identical_unknown_column", candidate["branch"])
        self.assertFalse(candidate["error_identifies_column"])
        self.assertEqual("id", candidate["inferred_missing_partition_column"])
        self.assertEqual(4, len(candidate["all_four_error_fingerprints"]))
        self.assertEqual(1, len({item["message_sha256"]
                                for item in candidate["all_four_error_fingerprints"]}))
        self.assertTrue(candidate["resolver_source_guard"]["matched"])

    def test_generic_unknown_column_requires_identical_complete_fingerprints_and_schema(self) -> None:
        digest = hashlib.sha256(b"at line 1: Unknown column").hexdigest()
        base_error = {"code": 1054, "message_sha256": digest,
                      "message_excerpt": "at line 1: Unknown column"}
        variants = []
        hash_mismatch = [dict(base_error) for _ in range(4)]
        hash_mismatch[3]["message_sha256"] = "b" * 64
        variants.append(self.generic_side_results(errors=hash_mismatch))
        missing_hash = [dict(base_error) for _ in range(4)]
        missing_hash[2].pop("message_sha256")
        variants.append(self.generic_side_results(errors=missing_hash))
        wrong_code = [dict(base_error) for _ in range(4)]
        wrong_code[1]["code"] = 1142
        variants.append(self.generic_side_results(errors=wrong_code))
        wrong_message = [dict(base_error) for _ in range(4)]
        wrong_message[0]["message_excerpt"] = "at line 1: Unknown column truncated"
        variants.append(self.generic_side_results(errors=wrong_message))
        line_two = [dict(base_error) for _ in range(4)]
        line_two[0]["message_excerpt"] = "at line 2: Unknown column"
        variants.append(self.generic_side_results(errors=line_two))
        id_suffix = [dict(base_error) for _ in range(4)]
        id_suffix[0]["message_excerpt"] = "at line 1: Unknown column id"
        variants.append(self.generic_side_results(errors=id_suffix))
        variants.append(self.generic_side_results(expr="other_id"))
        variants.append(self.generic_side_results(physical=[
            ["__word_segment_1"], ["__doc_id_1"], ["__word_count_1"],
            ["__doc_length_1"], ["extra"]]))
        variants.append(self.generic_side_results(physical=[
            ["__word_segment_1"], ["__doc_id_1"], ["__word_count_1"]]))
        for scripted in variants:
            with self.subTest(scripted=scripted):
                with self.assertRaises(probe.CoverageBoundary) as raised:
                    probe.read_aux_multiset(
                        FakeClient(scripted), "fts_aux_reuse_probe_0123456789abcdef",
                        "domain", self.COLUMNS, table_id="101",
                        allow_legacy_partition_boundary=True)
                self.assertNotIsInstance(raised.exception, probe.LegacyPartitionBoundary)
                self.assertFalse(
                    raised.exception.evidence["legacy_boundary_candidate"]["validated"])

    def test_generic_boundary_without_opt_in_remains_coverage_only(self) -> None:
        guard = {"path": "/repo/src/sql/resolver/dml/ob_dml_resolver.cpp",
                 "expected_sha256": probe.GENERIC_RESOLVER_EXPECTED_SHA256,
                 "actual_sha256": probe.GENERIC_RESOLVER_EXPECTED_SHA256,
                 "matched": True}
        with mock.patch.object(probe, "_resolver_source_guard", return_value=guard), \
                self.assertRaises(probe.CoverageBoundary) as raised:
            probe.read_aux_multiset(
                FakeClient(self.generic_side_results()),
                "fts_aux_reuse_probe_0123456789abcdef", "domain", self.COLUMNS,
                table_id="101", allow_legacy_partition_boundary=False)
        self.assertNotIsInstance(raised.exception, probe.LegacyPartitionBoundary)
        self.assertTrue(raised.exception.evidence["legacy_boundary_candidate"]["validated"])
        self.assertFalse(raised.exception.evidence["legacy_boundary_candidate"]["opted_in"])

    def test_generic_boundary_rejects_source_guard_mismatch(self) -> None:
        guard = {"path": "/repo/src/sql/resolver/dml/ob_dml_resolver.cpp",
                 "expected_sha256": probe.GENERIC_RESOLVER_EXPECTED_SHA256,
                 "actual_sha256": "f" * 64, "matched": False}
        with mock.patch.object(probe, "_resolver_source_guard", return_value=guard), \
                self.assertRaises(probe.CoverageBoundary) as raised:
            probe.read_aux_multiset(
                FakeClient(self.generic_side_results()),
                "fts_aux_reuse_probe_0123456789abcdef", "domain", self.COLUMNS,
                table_id="101", allow_legacy_partition_boundary=True)
        candidate = raised.exception.evidence["legacy_boundary_candidate"]
        self.assertTrue(candidate["generic_server_evidence_validated"])
        self.assertFalse(candidate["resolver_source_guard"]["matched"])
        self.assertFalse(candidate["validated"])

    def test_generic_source_guard_hash_match_mutation_and_missing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ob_dml_resolver.cpp"
            original = b"resolver fixture, not a kernel compile\n"
            expected = hashlib.sha256(original).hexdigest()
            path.write_bytes(original)
            with mock.patch.object(probe, "GENERIC_RESOLVER_EXPECTED_SHA256", expected):
                matched = probe._resolver_source_guard(path)
                self.assertTrue(matched["matched"])
                self.assertEqual(expected, matched["actual_sha256"])
                path.write_bytes(original + b"mutation")
                mutated = probe._resolver_source_guard(path)
                self.assertFalse(mutated["matched"])
                self.assertNotEqual(expected, mutated["actual_sha256"])
                missing = probe._resolver_source_guard(Path(tmp) / "missing.cpp")
                self.assertFalse(missing["matched"])
                self.assertIsNone(missing["actual_sha256"])


class HalfReadyGateTest(unittest.TestCase):
    class Process:
        def __init__(self) -> None:
            self.done = False
            self.returncode = 0

        def poll(self) -> int | None:
            return 0 if self.done else None

        def communicate(self, timeout: float | None = None) -> tuple[str, str]:
            self.done = True
            return "", ""

    class Client:
        def __init__(self, explain_ok: bool, match_ok: bool,
                     after_docword_status: str = "1",
                     fail_dml_prefix: str | None = None) -> None:
            self.process = HalfReadyGateTest.Process()
            self.explain_ok = explain_ok
            self.match_ok = match_ok
            self.after_docword_status = after_docword_status
            self.fail_dml_prefix = fail_dml_prefix
            self.catalog_reads = 0

        def start(self, sql: str) -> Any:
            return self.process

        def run(self, sql: str, *, check: bool = True) -> dict[str, Any]:
            if "SELECT i.index_type" in sql:
                self.catalog_reads += 1
                if self.catalog_reads == 2:
                    self.process.done = True
                docword_status = ("1" if self.catalog_reads == 1
                                  else self.after_docword_status)
                return {"ok": True, "rows": [["13", "2", "domain"],
                                               ["14", docword_status,
                                                "domain_fts_doc_word"]]}
            if sql.startswith("EXPLAIN"):
                return {"ok": self.explain_ok, "rows": []}
            if sql.startswith(("INSERT", "UPDATE", "DELETE")):
                return {"ok": not (self.fail_dml_prefix
                                    and sql.startswith(self.fail_dml_prefix)), "rows": []}
            return {"ok": self.match_ok, "rows": []}

    def test_rejected_explain_and_match_pass_stable_half_ready_gate(self) -> None:
        gate, ddl = probe.half_ready_gate_probe(self.Client(False, False),
                                                "fts_aux_reuse_probe_0123456789abcdef",
                                                "docs", "ik", "", 1)
        self.assertTrue(ddl["ok"])
        self.assertTrue(gate["observed"])
        self.assertTrue(gate["passed"])
        self.assertTrue(gate["build_dml_overlap"]["observed_overlap"])
        self.assertEqual(2, len(gate["build_dml_overlap"]["before_catalog_rows"]))
        self.assertEqual(2, len(gate["build_dml_overlap"]["after_catalog_rows"]))

    def test_successful_match_fails_stable_half_ready_gate(self) -> None:
        gate, _ = probe.half_ready_gate_probe(self.Client(False, True),
                                              "fts_aux_reuse_probe_0123456789abcdef",
                                              "docs", "ik", "", 1)
        self.assertTrue(gate["observed"])
        self.assertFalse(gate["passed"])

    def test_dml_finishing_after_window_is_coverage_boundary(self) -> None:
        gate, _ = probe.half_ready_gate_probe(self.Client(False, False, "2"),
                                              "fts_aux_reuse_probe_0123456789abcdef",
                                              "docs", "ik", "", 1)
        self.assertFalse(gate["build_dml_overlap"]["observed_overlap"])
        self.assertIn("stable half-ready", gate["coverage_boundary"])
        self.assertEqual("COVERAGE_BOUNDARY",
                         probe.determine_status(True, True, True, gate))

    def test_dml_failure_in_observed_window_is_fail_not_coverage(self) -> None:
        gate, _ = probe.half_ready_gate_probe(
            self.Client(False, False, fail_dml_prefix="UPDATE"),
            "fts_aux_reuse_probe_0123456789abcdef", "docs", "ik", "", 1)
        self.assertTrue(gate["observed"])
        self.assertTrue(gate["build_dml_failed"])
        status = probe.determine_status(True, True, True, gate)
        self.assertEqual("FAIL", status)


class PhaseDmlTest(unittest.TestCase):
    DB = "fts_aux_reuse_probe_0123456789abcdef"

    class RecordingClient:
        def __init__(self) -> None:
            self.sql: list[str] = []

        def run(self, sql: str, *, check: bool = True) -> dict[str, Any]:
            self.sql.append(sql)
            return {"ok": True, "rows": []}

    def test_two_phases_use_distinct_owned_insert_and_existing_seed_delete_ids(self) -> None:
        client = self.RecordingClient()
        during = probe.run_phase_dml(client, self.DB, "docs", "during_build")
        post = probe.run_phase_dml(client, self.DB, "docs", "post_build")
        self.assertTrue(during["all_ok"])
        self.assertTrue(post["all_ok"])
        self.assertEqual("during_build", during["phase"])
        self.assertEqual("post_build", post["phase"])

        inserts = [sql for sql in client.sql if sql.startswith("INSERT")]
        deletes = [sql for sql in client.sql if sql.startswith("DELETE")]
        updates = [sql for sql in client.sql if sql.startswith("UPDATE")]
        insert_ids = [int(re.search(r"VALUES \(([0-9]+),", sql).group(1)) for sql in inserts]
        delete_ids = [int(re.search(r"WHERE id=([0-9]+)$", sql).group(1)) for sql in deletes]
        update_ids = [int(re.search(r"WHERE id=([0-9]+)$", sql).group(1)) for sql in updates]
        update_bodies = [sql.split(" SET body=", 1)[1].split(" WHERE id=", 1)[0]
                         for sql in updates]

        self.assertEqual({101, 201}, set(insert_ids))
        self.assertEqual(2, len(set(insert_ids)))
        self.assertEqual({2, 5}, set(delete_ids))
        self.assertTrue(set(delete_ids).issubset({row_id for row_id, _ in probe.CORPUS}))
        self.assertEqual({1, 7}, set(update_ids))
        self.assertEqual(2, len(set(update_bodies)), "phase-specific UPDATE bodies must differ")

    def test_unknown_phase_is_rejected_before_sql(self) -> None:
        with self.assertRaises(ValueError):
            probe.phase_dml_sql(self.DB, "docs", "again")

    def test_all_six_phase_action_sentinels_are_distinct_ascii_tokens(self) -> None:
        tokens = [token for phase in ("during_build", "post_build")
                  for token in probe.phase_mutation_spec(phase)["tokens"].values()]
        self.assertEqual(6, len(set(tokens)))
        self.assertTrue(all(re.fullmatch(r"[a-z]+", token) for token in tokens))

    def test_equal_but_stale_aux_is_rejected_by_independent_mutation_oracle(self) -> None:
        equal_aux = Counter({("AA", "01", 2, 4): 1})
        self.assertTrue(probe.compare_counters(equal_aux, equal_aux.copy())["passed"])
        spec = probe.phase_mutation_spec("post_build")
        expected_base = sorted([
            [str(spec["insert_id"]), probe.sql_hex(spec["insert_body"])],
            [str(spec["update_id"]), probe.sql_hex(spec["update_body"])],
        ], key=lambda row: int(row[0]))
        # Base DML is correct, but both equal aux tables are stale: MATCH cannot
        # see insert/update sentinels. Delete's expected empty result still passes.
        client = FakeClient([{"ok": True, "rows": expected_base},
                             {"ok": True, "rows": []},
                             {"ok": True, "rows": []},
                             {"ok": True, "rows": []}])
        oracle = probe.verify_phase_mutations(client, self.DB, "docs", "post_build")
        self.assertTrue(oracle["base_rows"]["passed"])
        self.assertFalse(oracle["match"]["insert"]["passed"])
        self.assertFalse(oracle["match"]["update"]["passed"])
        self.assertFalse(oracle["passed"])
        passing_gate = {"observed": True, "passed": True, "build_dml_failed": False,
                        "build_dml_overlap": {"observed_overlap": True}}
        self.assertEqual("FAIL", probe.determine_status(True, True, oracle["passed"],
                                                        passing_gate))

    def test_partition_mutation_oracle_requires_id_routed_match_and_explain(self) -> None:
        spec = probe.phase_mutation_spec("post_build")
        expected_base = sorted([
            [str(spec["insert_id"]), probe.sql_hex(spec["insert_body"])],
            [str(spec["update_id"]), probe.sql_hex(spec["update_body"])],
        ], key=lambda row: int(row[0]))
        client = FakeClient([
            {"ok": True, "rows": expected_base},
            {"ok": True, "rows": [["201"]]}, {"ok": True, "rows": []},
            {"ok": True, "rows": [["201"]]},
            {"ok": True, "rows": [["7"]]}, {"ok": True, "rows": []},
            {"ok": True, "rows": [["7"]]},
            {"ok": True, "rows": []}, {"ok": True, "rows": []},
            {"ok": True, "rows": []},
        ])
        result = probe.verify_phase_mutations(
            client, self.DB, "docs", "post_build", require_partition_routing=True)
        self.assertTrue(result["passed"])
        self.assertTrue(result["partition_routing_required"])
        self.assertTrue(all(item["passed"]
                            for item in result["partition_routing"].values()))
        routed_sql = [sql for sql in client.sql if " AND id=" in sql]
        self.assertEqual(6, len(routed_sql))
        self.assertEqual(3, len([sql for sql in routed_sql if sql.startswith("EXPLAIN")]))

    def test_partition_routing_explain_failure_fails_public_oracle(self) -> None:
        spec = probe.phase_mutation_spec("post_build")
        expected_base = sorted([
            [str(spec["insert_id"]), probe.sql_hex(spec["insert_body"])],
            [str(spec["update_id"]), probe.sql_hex(spec["update_body"])],
        ], key=lambda row: int(row[0]))
        client = FakeClient([
            {"ok": True, "rows": expected_base},
            {"ok": True, "rows": [["201"]]},
            {"ok": False, "error": {"code": 1054}},
            {"ok": True, "rows": [["201"]]},
            {"ok": True, "rows": [["7"]]}, {"ok": True, "rows": []},
            {"ok": True, "rows": [["7"]]},
            {"ok": True, "rows": []}, {"ok": True, "rows": []},
            {"ok": True, "rows": []},
        ])
        result = probe.verify_phase_mutations(
            client, self.DB, "docs", "post_build", require_partition_routing=True)
        self.assertFalse(result["passed"])
        self.assertFalse(result["partition_routing"]["insert"]["passed"])


class OwnershipCleanupTest(unittest.TestCase):
    DB = "fts_aux_reuse_probe_0123456789abcdef"

    def test_marker_mismatch_never_drops_database(self) -> None:
        client = FakeClient([{"ok": True, "rows": [["someone-else"]]}])
        result = probe.cleanup_owned(client, self.DB, "ours")
        self.assertFalse(result["dropped"])
        self.assertEqual(1, len(client.sql))
        self.assertNotIn("DROP DATABASE", client.sql[0])

    def test_matching_marker_allows_exact_owned_drop(self) -> None:
        client = FakeClient([{"ok": True, "rows": [["ours"]]}, {"ok": True, "rows": []}])
        result = probe.cleanup_owned(client, self.DB, "ours")
        self.assertTrue(result["dropped"])
        self.assertEqual(f"DROP DATABASE `{self.DB}`", client.sql[1])

    def test_unsafe_database_name_never_queries_or_drops(self) -> None:
        client = FakeClient([])
        result = probe.cleanup_owned(client, "production", "ours")
        self.assertFalse(result["dropped"])
        self.assertEqual([], client.sql)

    def test_cleanup_exception_is_recorded_and_forces_fail(self) -> None:
        class RaisingClient:
            def run(self, sql: str, *, check: bool = True) -> dict[str, Any]:
                raise RuntimeError("catalog unavailable")

        report = {"status": "PASS"}
        probe.finalize_cleanup(report, RaisingClient(), self.DB, "ours", True)
        self.assertEqual("FAIL", report["status"])
        self.assertEqual("PASS", report["prior_status"])
        self.assertFalse(report["cleanup"]["dropped"])
        self.assertEqual("cleanup raised", report["cleanup"]["reason"])

    def test_cleanup_false_forces_fail_from_pass_or_coverage_and_preserves_status(self) -> None:
        for status in ("PASS", "COVERAGE_BOUNDARY"):
            with self.subTest(status=status):
                client = FakeClient([{"ok": True, "rows": [["someone-else"]]}])
                report = {"status": status}
                probe.finalize_cleanup(report, client, self.DB, "ours", True)
                self.assertEqual("FAIL", report["status"])
                self.assertEqual(status, report["prior_status"])
                self.assertFalse(report["cleanup"]["dropped"])


if __name__ == "__main__":
    unittest.main()
