#!/usr/bin/env python3

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "compare-paired-fts.py"
CONFIG = ("rows", "batch", "rounds", "query_rounds", "samples", "warmup", "skip_load")
HITS = ("query_cn_hits", "query_beng_hits", "query_mixed_hits", "query_limit_hits")
PERFORMANCE = (
    "raw_load_sec",
    "build_total_sec",
    "build_ik_all_sec",
    "build_ik_content_sec",
    "build_beng_en_sec",
    "tokenize_ik_avg_ms",
    "tokenize_beng_avg_ms",
    "query_cn_avg_ms",
    "query_beng_avg_ms",
    "query_mixed_avg_ms",
    "query_limit_avg_ms",
)


def report(candidate=False, regression=False, nonfinite=False):
    values = {metric: 1 for metric in CONFIG}
    values.update({metric: 3 for metric in HITS})
    values["select1_avg_ms"] = 1
    values.update({metric: 8 if candidate else 10 for metric in PERFORMANCE})
    if regression:
        values["raw_load_sec"] = 11
    lines = ["{}: {}".format(metric, value) for metric, value in values.items()]
    if nonfinite:
        lines = [line for line in lines if not line.startswith("raw_load_sec:")]
        lines.append("raw_load_sec: " + "9" * 400)
    return "\n".join(lines) + "\n"


def outcome(rows):
    return {"ok": True, "rows": rows}


def probe(label, score="1.0", spill_hash="a" * 64, mvcc_evidence=True):
    ordering = outcome([[str(ident)] for ident in range(1, 29)])
    equal_values = outcome([[str(ident), "1"] for ident in range(1, 29)])
    unsupported = {"ok": False, "error": {
        "code": 1235, "message_sha256": "unsupported", "message_excerpt": "Not supported"}}

    def equal_paths(result):
        return {"mode": "legacy_encoded_equal", "legacy": result, "encoded": result,
                "equal": True, "passed": True}

    def unsupported_encoded(result):
        return {"mode": "legacy_only_unsupported_encoded", "legacy": result,
                "encoded": unsupported, "equal": False, "passed": True,
                "encoded_supported": False,
                "encoded_boundary": "explicit_error_1235_not_supported"}

    invalid = {"ok": False, "error": {"code": 1300, "message_sha256": "same"}}
    spill_ordering = {
        "ok": True,
        "count": 3000,
        "sha256": spill_hash,
        "first": ["1"],
        "last": ["3000"],
    }
    spill_workarea = {
        "available": True,
        "spill_observed": True,
        "changed": [{"onepass_delta": 1, "multipass_delta": 0}],
    }
    expected_ids = {
        "concurrentmarker": ["1", "900001"],
        "insertedmarker": ["900001"],
        "updatedmarker": ["1"],
        "deletemarker": [],
    }
    count_query = {"ok": True, "returncode": 0, "error_code": None,
                   "raw_rows": [["2"]]}
    count_queries = {
        stage: {name: {**count_query, "raw_rows": (
            [["2"], ["1"]] if name == "prepared_terms" else [["2"]])} for name in (
            "single_token", "two_token_overlap", "repeated_token", "empty", "no_hit",
            "null_search", "stopword", "ordinary_and", "count_argument",
            "scalar_subquery", "any_subquery", "prepared_terms", "long_taat_fallback",
            "derived_limit_zero", "derived_limit_two", "derived_limit_three",
            "derived_limit_twenty", "derived_limit_no_hit", "derived_limit_empty",
            "derived_prepared_limits")}
        for stage in ("initial", "post_update", "post_delete")
    }
    for queries in count_queries.values():
        queries["derived_limit_zero"]["raw_rows"] = [["0"]]
        for name in ("derived_limit_two", "derived_limit_three",
                     "derived_limit_twenty", "derived_limit_no_hit",
                     "derived_limit_empty"):
            queries[name]["raw_rows"] = [["2"]]
        queries["derived_prepared_limits"]["raw_rows"] = [["0"], ["1"], ["2"]]
    eligible_explains = {
        "eligible_single", "eligible_multi", "eligible_ordinary_and"}
    nested_explains = {"nested_count_limit_two", "nested_count_limit_twenty"}
    ineligible_explains = {
        "ineligible_or", "ineligible_not", "ineligible_boolean",
        "ineligible_score_observing",
        "ineligible_scalar_subquery", "ineligible_any_subquery",
        "ineligible_count_argument", "ineligible_outer_where_score",
        "ineligible_outer_sum_score", "ineligible_outer_count_argument",
        "ineligible_inner_order_match", "ineligible_inner_offset",
        "ineligible_inner_ordinary_filter", "ineligible_named_view",
        "ineligible_sampled_view", "ineligible_shared_cte"}
    tokenize_detail = {
        "tokens": [{"token{:03d}".format(index): 1} for index in range(257)],
        "doc_len": 257,
    }
    fts = {
        "initial": {"database": outcome([["1", score], ["2", "0.5"]])},
        "post_update": {"database": outcome([["6", "1.2"]])},
        "post_delete": {"repeated": outcome([["3", "0.7"]])},
    }
    fts_stability = {}
    for stage, queries in fts.items():
        expected_count = 5 if stage == "post_delete" else 6
        fts_stability[stage] = {
            "passed": True,
            "expected_row_count": expected_count,
            "actual_row_count": expected_count,
            "score_tolerance": 1e-6,
            "synchronization": {
                "analyze": {"ok": True, "returncode": 0, "error_code": None,
                            "raw_rows": []},
                "plan_cache_flush": {"ok": True, "returncode": 0,
                                     "error_code": None, "raw_rows": []},
                "row_count": {"ok": True, "returncode": 0, "error_code": None,
                              "raw_rows": [[str(expected_count)]]},
            },
            "queries": {
                name: {"passed": True,
                       "first": json.loads(json.dumps(value)),
                       "repeat": json.loads(json.dumps(value))}
                for name, value in queries.items()
            },
        }
    return {
        "schema_version": 2,
        "label": label,
        "seed": "fts-sort-correctness-v2",
        "status": "passed",
        "extended": True,
        "cleanup": {"dropped": True},
        "extended_parameters_before": {
            "ok": True,
            "values": {"_sort_area_size": "32M", "workarea_size_policy": "AUTO"},
        },
        "extended_parameters_set": {"ok": True, "alter_issued": True, "effective": True},
        "extended_parameters_restore": {"ok": True, "alter_issued": True, "effective": True},
        "ordering": {
            "utf8mb4_general_ci": equal_paths(ordering),
            "equal_values_utf8mb4_general_ci": equal_paths(equal_values),
            "utf8mb4_bin": equal_paths(ordering),
            "equal_values_utf8mb4_bin": equal_paths(equal_values),
            "utf8mb4_unicode_ci": unsupported_encoded(ordering),
            "equal_values_utf8mb4_unicode_ci": equal_paths(equal_values),
            "binary": equal_paths(ordering),
            "equal_values_binary": equal_paths(equal_values),
        },
        "invalid_utf8": {"false": invalid, "true": invalid, "equal": True},
        "fts": fts,
        "fts_stability": fts_stability,
        "count_queries": count_queries,
        "long_query_tokenization": {
            "ok": True, "returncode": 0, "error_code": None,
            "raw_rows": [[json.dumps(tokenize_detail)]],
            "token_count": 257, "doc_len": 257,
        },
        "count_explain": {
            name: {"ok": True,
                   "activation": ("false" if label == "candidate"
                                  and name in eligible_explains else "true"),
                   "calc_relevance_values": [
                       "false" if label == "candidate" and name in eligible_explains else "true"],
                   "match_order_operator_observed": False,
                   "match_order_operator_markers": [],
                   "raw_rows": [[name]]}
            for name in eligible_explains | nested_explains | ineligible_explains
        },
        "partitioned_count": {"supported": True, "query": dict(count_query)},
        "spill": {
            "data": {"rows": 3000, "bytes": 40_000_000, "at_least_32_mib": True},
            "legacy": {"ordering": spill_ordering, "workarea": spill_workarea},
            "encoded": {"ordering": spill_ordering, "workarea": spill_workarea},
            "ordering_equal": True,
            "spill_observed": True,
            "both_paths_spilled": True,
            "passed": True,
        },
        "concurrent_fts": {
            "passed": True,
            "queries": {
                "concurrentmarker": outcome([["1", "2.0"], ["900001", "1.0"]]),
                "insertedmarker": outcome([["900001", "1.5"]]),
                "updatedmarker": outcome([["1", "1.25"]]),
                "deletemarker": outcome([]),
            },
            "expected_ids": expected_ids,
            "actual_ids": expected_ids,
            "final_ids_match": True,
            "mvcc_evidence": mvcc_evidence,
        },
    }


class ComparatorTest(unittest.TestCase):
    def run_calibration(self, probes, strategy="encoded_sort"):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = []
            for index, content in enumerate(probes):
                path = root / "baseline-{}.json".format(index)
                path.write_text(json.dumps(content), encoding="utf-8")
                paths.append(path)
            output = root / "calibration.json"
            command = [sys.executable, str(SCRIPT), "--strategy", strategy,
                       "--baseline-correctness", *(str(path) for path in paths),
                       "--output", str(output)]
            result = subprocess.run(command, text=True, capture_output=True, check=False)
            return result, json.loads(output.read_text(encoding="utf-8"))

    def run_comparator(self, *, candidate_report=None, base_before_probe=None,
                       candidate_probe=None, base_after_probe=None,
                       base_after_report=None,
                       strategy="encoded_sort"):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reports = {
                "base-before": report(),
                "candidate": candidate_report or report(candidate=True),
                "base-after": base_after_report or report(),
            }
            probes = {
                "base-before": base_before_probe or probe("base-before"),
                "candidate": candidate_probe or probe("candidate", "1.0000005"),
                "base-after": base_after_probe or probe("base-after"),
            }
            command = [sys.executable, str(SCRIPT), "--strategy", strategy]
            for name, content in reports.items():
                path = root / (name + ".txt")
                path.write_text(content, encoding="utf-8")
                command.extend(("--" + name, str(path)))
            for name, content in probes.items():
                path = root / (name + ".json")
                path.write_text(json.dumps(content), encoding="utf-8")
                command.extend(("--" + name + "-correctness", str(path)))
            output = root / "comparison.json"
            command.extend(("--output", str(output)))
            result = subprocess.run(command, text=True, capture_output=True, check=False)
            return result, json.loads(output.read_text(encoding="utf-8"))

    def test_accepts_matching_probe_and_improvement(self):
        result, comparison = self.run_comparator()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(comparison["valid"])
        self.assertTrue(comparison["accepted"])
        self.assertTrue(comparison["correctness"]["passed"])
        self.assertEqual(comparison["correctness"]["not_verified"],
                         ["utf8mb4_unicode_ci_encoded_sort",
                          "prepared_limit_explain_activation",
                          "independent_outer_inner_sample_mutation"])
        self.assertEqual(
            comparison["correctness"]["coverage_boundaries"]
            ["utf8mb4_unicode_ci_encoded_sort"],
            "not_supported_error_1235")
        self.assertTrue(comparison["correctness"]["verified"]
                        ["utf8mb4_unicode_ci_legacy_ordering"])
        self.assertTrue(comparison["correctness"]["verified"]
                        ["utf8mb4_unicode_ci_encoded_unsupported_1235"])
        self.assertTrue(comparison["correctness"]["verified"]
                        ["utf8mb4_unicode_ci_equal_values_both_paths"])
        self.assertTrue(comparison["correctness"]["verified"]["low_memory_spill"])
        self.assertTrue(comparison["correctness"]["verified"]["mvcc_concurrency"])

    def test_boolean_count_taat_requires_count_activation_flip(self):
        result, comparison = self.run_comparator(strategy="boolean_count_taat")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(comparison["correctness"]["verified"]["count_differential"])
        self.assertTrue(comparison["correctness"]["verified"]
                        ["count_calc_relevance_activation"])

    def test_boolean_count_daat_requires_activation_and_long_fallback(self):
        result, comparison = self.run_comparator(strategy="boolean_count_daat")
        self.assertEqual(result.returncode, 0, result.stderr)
        verified = comparison["correctness"]["verified"]
        self.assertTrue(verified["count_differential"])
        self.assertTrue(verified["count_calc_relevance_activation"])
        self.assertTrue(verified["long_query_taat_fallback"])

    def test_cardinality_count_limit_requires_versioned_nested_activation(self):
        probes = [probe("base-before"), probe("candidate"), probe("base-after")]
        direct = {"eligible_single", "eligible_multi", "eligible_ordinary_and"}
        nested = {"nested_count_limit_two", "nested_count_limit_twenty"}
        for item in probes:
            for name in direct:
                item["count_explain"][name]["activation"] = "false"
                item["count_explain"][name]["calc_relevance_values"] = ["false"]
        for name in nested:
            probes[1]["count_explain"][name]["activation"] = "false"
            probes[1]["count_explain"][name]["calc_relevance_values"] = ["false"]
        result, comparison = self.run_comparator(
            base_before_probe=probes[0], candidate_probe=probes[1],
            base_after_probe=probes[2], strategy="cardinality_count_limit")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(comparison["correctness"]["verified"]
                        ["derived_limit_cardinality"])

    def test_old_count_strategy_rejects_nested_activation_flip(self):
        changed = probe("candidate")
        evidence = changed["count_explain"]["nested_count_limit_two"]
        evidence["activation"] = "false"
        evidence["calc_relevance_values"] = ["false"]
        result, comparison = self.run_comparator(
            candidate_probe=changed, strategy="boolean_count_taat")
        self.assertEqual(result.returncode, 2)
        self.assertIn("calc_relevance activation mismatch", comparison["errors"][0])

    def test_cardinality_source_rejects_old_direct_role(self):
        probes = [probe("base-before"), probe("candidate"), probe("base-after")]
        result, comparison = self.run_comparator(
            base_before_probe=probes[0], candidate_probe=probes[1],
            base_after_probe=probes[2], strategy="cardinality_count_limit")
        self.assertEqual(result.returncode, 2)
        self.assertIn("calc_relevance activation mismatch", comparison["errors"][0])

    def test_cardinality_candidate_rejects_retained_nested_match_sort(self):
        probes = [probe("base-before"), probe("candidate"), probe("base-after")]
        direct = {"eligible_single", "eligible_multi", "eligible_ordinary_and"}
        nested = {"nested_count_limit_two", "nested_count_limit_twenty"}
        for item in probes:
            for name in direct:
                item["count_explain"][name]["activation"] = "false"
                item["count_explain"][name]["calc_relevance_values"] = ["false"]
        for name in nested:
            probes[1]["count_explain"][name]["activation"] = "false"
            probes[1]["count_explain"][name]["calc_relevance_values"] = ["false"]
        evidence = probes[1]["count_explain"]["nested_count_limit_two"]
        evidence["match_order_operator_observed"] = True
        evidence["match_order_operator_markers"] = ["sort"]
        result, comparison = self.run_comparator(
            base_before_probe=probes[0], candidate_probe=probes[1],
            base_after_probe=probes[2], strategy="cardinality_count_limit")
        self.assertEqual(result.returncode, 2)
        self.assertIn("retained MATCH sort/top-k", comparison["errors"][0])

    def test_rejects_wrong_derived_min_cardinality(self):
        changed = probe("candidate")
        changed["count_queries"]["post_update"]["derived_limit_zero"] \
            ["raw_rows"] = [["1"]]
        result, comparison = self.run_comparator(candidate_probe=changed)
        self.assertEqual(result.returncode, 2)
        self.assertIn("derived COUNT min-cardinality mismatch", comparison["errors"][0])

    def test_rejects_missing_derived_prepared_row(self):
        changed = probe("candidate")
        changed["count_queries"]["initial"]["derived_prepared_limits"] \
            ["raw_rows"] = [["0"], ["1"]]
        result, comparison = self.run_comparator(candidate_probe=changed)
        self.assertEqual(result.returncode, 2)
        self.assertIn("row count is not 3", comparison["errors"][0])

    def test_records_typed_unsupported_new_control_as_coverage_gap(self):
        probes = [probe("base-before"), probe("candidate"), probe("base-after")]
        for item in probes:
            item["count_explain"]["ineligible_sampled_view"] = {
                "ok": False, "returncode": 1, "error_code": 1235,
                "raw_rows": [], "activation": "unsupported",
                "calc_relevance_values": [],
                "coverage_boundary": "typed_sql_unsupported_1235",
            }
        result, comparison = self.run_comparator(
            base_before_probe=probes[0], candidate_probe=probes[1],
            base_after_probe=probes[2], strategy="boolean_count_taat")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ineligible_sampled_view",
                      comparison["correctness"]["not_verified"])
        self.assertEqual(
            comparison["correctness"]["coverage_boundaries"]
            ["ineligible_sampled_view"], "typed_sql_unsupported_1235")

    def test_rejects_typed_unsupported_boundary_drift(self):
        probes = [probe("base-before"), probe("candidate"), probe("base-after")]
        for index, item in enumerate(probes):
            code = 1064 if index == 1 else 1235
            item["count_explain"]["ineligible_shared_cte"] = {
                "ok": False, "returncode": 1, "error_code": code,
                "raw_rows": [], "activation": "unsupported",
                "calc_relevance_values": [],
                "coverage_boundary": f"typed_sql_unsupported_{code}",
            }
        result, comparison = self.run_comparator(
            base_before_probe=probes[0], candidate_probe=probes[1],
            base_after_probe=probes[2], strategy="boolean_count_taat")
        self.assertEqual(result.returncode, 2)
        self.assertIn("unsupported boundary drift", comparison["errors"][0])

    def test_boolean_count_daat_rejects_at_most_256_observed_tokens(self):
        changed = probe("candidate")
        detail = {"tokens": [{"t{}".format(index): 1} for index in range(256)],
                  "doc_len": 256}
        evidence = changed["long_query_tokenization"]
        evidence["raw_rows"] = [[json.dumps(detail)]]
        evidence["token_count"] = 256
        evidence["doc_len"] = 256
        result, comparison = self.run_comparator(
            candidate_probe=changed, strategy="boolean_count_daat")
        self.assertEqual(result.returncode, 2)
        self.assertIn("observed only 256 tokens", comparison["errors"][0])

    def test_boolean_count_daat_rejects_tokenization_drift(self):
        changed = probe("candidate")
        detail = json.loads(changed["long_query_tokenization"]["raw_rows"][0][0])
        detail["tokens"][0] = {"different": 1}
        changed["long_query_tokenization"]["raw_rows"] = [[json.dumps(detail)]]
        result, comparison = self.run_comparator(
            candidate_probe=changed, strategy="boolean_count_daat")
        self.assertEqual(result.returncode, 2)
        self.assertIn("TOKENIZE mismatch", comparison["errors"][0])

    def test_boolean_count_daat_rejects_long_query_without_hits(self):
        changed = probe("candidate")
        changed["count_queries"]["initial"]["long_taat_fallback"]["raw_rows"] = [["0"]]
        result, comparison = self.run_comparator(
            candidate_probe=changed, strategy="boolean_count_daat")
        self.assertEqual(result.returncode, 2)
        self.assertIn("long-query COUNT did not hit a row", comparison["errors"][0])

    def test_boolean_count_daat_rejects_false_count_argument_control(self):
        changed = probe("candidate")
        evidence = changed["count_explain"]["ineligible_count_argument"]
        evidence["activation"] = "false"
        evidence["calc_relevance_values"] = ["false"]
        result, comparison = self.run_comparator(
            candidate_probe=changed, strategy="boolean_count_daat")
        self.assertEqual(result.returncode, 2)
        self.assertIn("calc_relevance activation mismatch", comparison["errors"][0])

    def test_boolean_count_daat_rejects_count_argument_drift(self):
        changed = probe("candidate")
        changed["count_queries"]["post_update"]["count_argument"]["raw_rows"] = [["999"]]
        result, comparison = self.run_comparator(
            candidate_probe=changed, strategy="boolean_count_daat")
        self.assertEqual(result.returncode, 2)
        self.assertIn("COUNT outcomes mismatch", comparison["errors"][0])

    def test_boolean_count_taat_rejects_count_mismatch(self):
        changed = probe("candidate")
        changed["count_queries"]["post_update"]["two_token_overlap"]["raw_rows"] = [["3"]]
        result, comparison = self.run_comparator(
            candidate_probe=changed, strategy="boolean_count_taat")
        self.assertEqual(result.returncode, 2)
        self.assertIn("COUNT outcomes mismatch", comparison["errors"][0])

    def test_boolean_count_taat_rejects_positive_count_error(self):
        changed = probe("candidate")
        changed["count_queries"]["initial"]["two_token_overlap"] = {
            "ok": False, "returncode": 1, "error_code": 4000, "raw_rows": []}
        result, comparison = self.run_comparator(
            candidate_probe=changed, strategy="boolean_count_taat")
        self.assertEqual(result.returncode, 2)
        self.assertIn("positive COUNT failed", comparison["errors"][0])

    def test_boolean_count_taat_rejects_one_row_prepared_result(self):
        changed = probe("candidate")
        changed["count_queries"]["initial"]["prepared_terms"]["raw_rows"] = [["2"]]
        result, comparison = self.run_comparator(
            candidate_probe=changed, strategy="boolean_count_taat")
        self.assertEqual(result.returncode, 2)
        self.assertIn("row count is not 2", comparison["errors"][0])

    def test_boolean_count_taat_rejects_two_row_direct_count(self):
        changed = probe("candidate")
        changed["count_queries"]["initial"]["single_token"]["raw_rows"] = [
            ["2"], ["1"]]
        result, comparison = self.run_comparator(
            candidate_probe=changed, strategy="boolean_count_taat")
        self.assertEqual(result.returncode, 2)
        self.assertIn("row count is not 1", comparison["errors"][0])

    def test_boolean_count_taat_rejects_missing_false_activation(self):
        changed = probe("candidate")
        for evidence in changed["count_explain"].values():
            evidence["activation"] = "true"
            evidence["calc_relevance_values"] = ["true"]
        result, comparison = self.run_comparator(
            candidate_probe=changed, strategy="boolean_count_taat")
        self.assertEqual(result.returncode, 2)
        self.assertIn("calc_relevance activation mismatch", comparison["errors"][0])

    def test_boolean_count_taat_rejects_false_ineligible_control(self):
        changed = probe("candidate")
        evidence = changed["count_explain"]["ineligible_or"]
        evidence["activation"] = "false"
        evidence["calc_relevance_values"] = ["false"]
        result, comparison = self.run_comparator(
            candidate_probe=changed, strategy="boolean_count_taat")
        self.assertEqual(result.returncode, 2)
        self.assertIn("calc_relevance activation mismatch", comparison["errors"][0])

    def test_boolean_count_taat_rejects_false_subquery_controls(self):
        for query in ("ineligible_scalar_subquery", "ineligible_any_subquery"):
            with self.subTest(query=query):
                changed = probe("candidate")
                evidence = changed["count_explain"][query]
                evidence["activation"] = "false"
                evidence["calc_relevance_values"] = ["false"]
                result, comparison = self.run_comparator(
                    candidate_probe=changed, strategy="boolean_count_taat")
                self.assertEqual(result.returncode, 2)
                self.assertIn(
                    "calc_relevance activation mismatch", comparison["errors"][0])

    def test_boolean_count_taat_rejects_subquery_count_drift(self):
        for query in ("scalar_subquery", "any_subquery"):
            with self.subTest(query=query):
                changed = probe("candidate")
                changed["count_queries"]["post_update"][query]["raw_rows"] = [["999"]]
                result, comparison = self.run_comparator(
                    candidate_probe=changed, strategy="boolean_count_taat")
                self.assertEqual(result.returncode, 2)
                self.assertIn("COUNT outcomes mismatch", comparison["errors"][0])

    def test_legacy_strategy_accepts_reports_without_count_evidence(self):
        probes = [probe("base-before"), probe("candidate"), probe("base-after")]
        for item in probes:
            item.pop("count_queries")
            item.pop("count_explain")
            item.pop("partitioned_count")
        result, comparison = self.run_comparator(
            base_before_probe=probes[0], candidate_probe=probes[1],
            base_after_probe=probes[2], strategy="encoded_sort")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(comparison["correctness"]["verified"]["count_differential"])

    def test_boolean_count_taat_rejects_reports_without_count_evidence(self):
        probes = [probe("base-before"), probe("candidate"), probe("base-after")]
        for item in probes:
            item.pop("count_queries")
            item.pop("count_explain")
            item.pop("partitioned_count")
        result, comparison = self.run_comparator(
            base_before_probe=probes[0], candidate_probe=probes[1],
            base_after_probe=probes[2], strategy="boolean_count_taat")
        self.assertEqual(result.returncode, 2)
        self.assertIn("requires COUNT evidence", comparison["errors"][0])

    def test_rejects_schema_one_probe(self):
        changed = probe("candidate")
        changed["schema_version"] = 1
        result, comparison = self.run_comparator(candidate_probe=changed)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(comparison["valid"])
        self.assertIn("unexpected correctness probe schema", comparison["errors"][0])

    def test_rejects_failed_unicode_legacy_ordering(self):
        changed = probe("candidate")
        changed["ordering"]["utf8mb4_unicode_ci"]["legacy"] = {
            "ok": False, "error": {"code": 4000}}
        result, comparison = self.run_comparator(candidate_probe=changed)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(comparison["valid"])
        self.assertIn("legacy ordering failed for utf8mb4_unicode_ci",
                      comparison["errors"][0])

    def test_rejects_unicode_encoded_error_other_than_1235(self):
        changed = probe("candidate")
        changed["ordering"]["utf8mb4_unicode_ci"]["encoded"] = {
            "ok": False, "error": {"code": 4000}}
        result, comparison = self.run_comparator(candidate_probe=changed)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(comparison["valid"])
        self.assertIn("not explicit error 1235", comparison["errors"][0])

    def test_rejects_unicode_equal_values_disguised_as_unsupported_1235(self):
        changed = probe("candidate")
        entry = changed["ordering"]["equal_values_utf8mb4_unicode_ci"]
        entry.update({
            "mode": "legacy_only_unsupported_encoded",
            "encoded": {"ok": False, "error": {"code": 1235}},
            "equal": False,
            "passed": True,
            "encoded_supported": False,
            "encoded_boundary": "explicit_error_1235_not_supported",
        })
        result, comparison = self.run_comparator(candidate_probe=changed)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(comparison["valid"])
        self.assertIn("invalid ordering mode for equal_values_utf8mb4_unicode_ci",
                      comparison["errors"][0])

    def test_rejects_unicode_legacy_order_change_across_stages(self):
        changed = probe("candidate")
        changed["ordering"]["utf8mb4_unicode_ci"]["legacy"] = outcome(
            [[str(ident)] for ident in range(28, 0, -1)])
        result, comparison = self.run_comparator(candidate_probe=changed)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(comparison["valid"])
        self.assertIn("ordering mismatch between base_before and candidate",
                      comparison["errors"][0])

    def test_rejects_downgraded_mode_for_supported_collation(self):
        changed = probe("candidate")
        changed["ordering"]["utf8mb4_general_ci"]["mode"] = \
            "legacy_only_unsupported_encoded"
        result, comparison = self.run_comparator(candidate_probe=changed)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(comparison["valid"])
        self.assertIn("invalid ordering mode for utf8mb4_general_ci",
                      comparison["errors"][0])

    def test_rejects_spill_ordering_mismatch(self):
        changed = probe("candidate", spill_hash="b" * 64)
        result, comparison = self.run_comparator(candidate_probe=changed)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(comparison["valid"])
        self.assertIn("spill ordering or row counts mismatch", comparison["errors"][0])

    def test_rejects_missing_spill_counter_evidence(self):
        changed = probe("candidate")
        changed["spill"]["legacy"]["workarea"]["spill_observed"] = False
        result, comparison = self.run_comparator(candidate_probe=changed)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(comparison["valid"])
        self.assertIn("actual spill evidence", comparison["errors"][0])

    def test_rejects_failed_parameter_restore(self):
        changed = probe("candidate")
        changed["extended_parameters_restore"] = {"ok": False}
        result, comparison = self.run_comparator(candidate_probe=changed)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(comparison["valid"])
        self.assertIn("restore global parameters", comparison["errors"][0])

    def test_rejects_unobserved_mvcc_in_any_probe(self):
        cases = {
            "base_before_probe": probe("base-before", mvcc_evidence=False),
            "candidate_probe": probe("candidate", mvcc_evidence=False),
            "base_after_probe": probe("base-after", mvcc_evidence=False),
        }
        for argument, changed in cases.items():
            with self.subTest(argument=argument):
                result, comparison = self.run_comparator(**{argument: changed})
                self.assertEqual(result.returncode, 2)
                self.assertFalse(comparison["valid"])
                self.assertIn("no MVCC evidence", comparison["errors"][0])

    def test_rejects_probe_hit_mismatch(self):
        changed = probe("candidate")
        changed["fts"]["post_delete"]["repeated"]["rows"][0][0] = "4"
        changed["fts_stability"]["post_delete"]["queries"]["repeated"] \
            ["first"]["rows"][0][0] = "4"
        changed["fts_stability"]["post_delete"]["queries"]["repeated"] \
            ["repeat"]["rows"][0][0] = "4"
        result, comparison = self.run_comparator(candidate_probe=changed)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(comparison["valid"])
        self.assertIn("FTS/post_delete hit IDs mismatch", comparison["errors"][0])

    def test_rejects_unstable_repeated_scored_query(self):
        changed = probe("candidate")
        changed["fts_stability"]["initial"]["queries"]["database"] \
            ["repeat"]["rows"][0][1] = "1.00001"
        changed["fts_stability"]["initial"]["queries"]["database"]["passed"] = False
        changed["fts_stability"]["initial"]["passed"] = False
        result, comparison = self.run_comparator(candidate_probe=changed)
        self.assertEqual(result.returncode, 2)
        self.assertIn("scored-query stability failed", comparison["errors"][0])

    def test_rejects_wrong_actual_stage_count(self):
        changed = probe("candidate")
        stage = changed["fts_stability"]["post_delete"]
        stage["actual_row_count"] = 6
        stage["synchronization"]["row_count"]["raw_rows"] = [["6"]]
        stage["passed"] = False
        result, comparison = self.run_comparator(candidate_probe=changed)
        self.assertEqual(result.returncode, 2)
        self.assertIn("actual COUNT is 6, expected 5", comparison["errors"][0])

    def test_reports_baseline_oracle_instability_before_candidate_difference(self):
        candidate = probe("candidate")
        candidate["fts"]["post_delete"]["repeated"]["rows"][0][0] = "4"
        candidate["fts_stability"]["post_delete"]["queries"]["repeated"] \
            ["first"]["rows"][0][0] = "4"
        candidate["fts_stability"]["post_delete"]["queries"]["repeated"] \
            ["repeat"]["rows"][0][0] = "4"
        after = probe("base-after")
        after["fts"]["initial"]["database"]["rows"][0][1] = "1.1"
        after["fts_stability"]["initial"]["queries"]["database"] \
            ["first"]["rows"][0][1] = "1.1"
        after["fts_stability"]["initial"]["queries"]["database"] \
            ["repeat"]["rows"][0][1] = "1.1"
        result, comparison = self.run_comparator(
            candidate_probe=candidate, base_after_probe=after)
        self.assertEqual(result.returncode, 2)
        self.assertIn("baseline_oracle_unstable", comparison["errors"][0])
        self.assertIn("base_after", comparison["errors"][0])

    def test_baseline_calibration_accepts_two_then_three_probes_without_timing(self):
        preflight = probe("base-before")
        a1 = probe("base-before")
        a2 = probe("base-after")
        for probes in ((preflight, a1), (preflight, a1, a2)):
            with self.subTest(probe_count=len(probes)):
                result, calibration = self.run_calibration(probes)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(calibration["valid"])
                self.assertEqual(calibration["probe_count"], len(probes))
                self.assertFalse(calibration["timing_included"])

    def test_baseline_calibration_rejects_preflight_rank_drift(self):
        preflight = probe("base-before", score="1.1")
        a1 = probe("base-before")
        a2 = probe("base-after")
        result, calibration = self.run_calibration((preflight, a1, a2))
        self.assertEqual(result.returncode, 2)
        self.assertFalse(calibration["valid"])
        self.assertIn("baseline_oracle_unstable", calibration["errors"][0])

    def test_baseline_calibration_rejects_missing_preflight_stability(self):
        preflight = probe("base-before")
        preflight.pop("fts_stability")
        result, calibration = self.run_calibration(
            (preflight, probe("base-before")))
        self.assertEqual(result.returncode, 2)
        self.assertFalse(calibration["valid"])
        self.assertIn("baseline_oracle_unstable", calibration["errors"][0])

    def test_malformed_candidate_does_not_mask_baseline_oracle_instability(self):
        candidate = probe("candidate")
        candidate["status"] = "failed"
        candidate.pop("fts")
        after = probe("base-after")
        after["fts"]["initial"]["database"]["rows"][0][1] = "1.1"
        after["fts_stability"]["initial"]["queries"]["database"] \
            ["first"]["rows"][0][1] = "1.1"
        after["fts_stability"]["initial"]["queries"]["database"] \
            ["repeat"]["rows"][0][1] = "1.1"
        result, comparison = self.run_comparator(
            candidate_probe=candidate, base_after_probe=after)
        self.assertEqual(result.returncode, 2)
        self.assertIn("baseline_oracle_unstable", comparison["errors"][0])
        self.assertNotIn("candidate", comparison["errors"][0])

    def test_rejects_nonfinite_benchmark_metric(self):
        result, comparison = self.run_comparator(candidate_report=report(nonfinite=True))
        self.assertEqual(result.returncode, 2)
        self.assertFalse(comparison["valid"])
        self.assertIn("non-finite metric", comparison["errors"][0])

    def test_rejects_nonfinite_probe_rank(self):
        changed = probe("candidate", "nan")
        result, comparison = self.run_comparator(candidate_probe=changed)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(comparison["valid"])
        self.assertIn("duplicate or non-finite", comparison["errors"][0])

    def test_material_regression_fails_acceptance_gate(self):
        result, comparison = self.run_comparator(
            candidate_report=report(candidate=True, regression=True)
        )
        self.assertEqual(result.returncode, 1)
        self.assertTrue(comparison["valid"])
        self.assertFalse(comparison["accepted"])
        self.assertFalse(comparison["material_regression_gate"]["passed"])
        self.assertTrue(comparison["material_regressions_over_5_percent"])
        self.assertEqual(comparison["gate_policy"]["valid_but_unaccepted_exit"], 1)

    def test_unstable_timing_baseline_has_explicit_oracle_reason(self):
        result, comparison = self.run_comparator(
            base_after_report=report(candidate=True))
        self.assertEqual(result.returncode, 1)
        self.assertTrue(comparison["valid"])
        self.assertFalse(comparison["accepted"])
        self.assertFalse(comparison["stability"]["passed"])
        self.assertEqual(comparison["stability"]["reason"],
                         "baseline_oracle_unstable")
        self.assertIn("baseline_oracle_unstable", comparison["rejection_reasons"])


if __name__ == "__main__":
    unittest.main()
