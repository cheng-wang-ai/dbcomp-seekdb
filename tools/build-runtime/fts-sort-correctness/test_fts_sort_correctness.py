import importlib.util
import json
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock


MODULE_PATH = pathlib.Path(__file__).with_name("fts_sort_correctness.py")
SPEC = importlib.util.spec_from_file_location("fts_sort_correctness", MODULE_PATH)
probe = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(probe)


class FakeClient:
    def __init__(self, results):
        self.results = iter(results)

    def run(self, _sql, check=True):
        return next(self.results)


class RecordingClient:
    def __init__(self):
        self.sql = []

    def run(self, sql, check=True):
        self.sql.append(sql)
        return {"ok": True, "returncode": 0, "rows": []}


class StageClient(RecordingClient):
    def __init__(self, row_count=6, failed_sql=None):
        super().__init__()
        self.row_count = row_count
        self.failed_sql = failed_sql

    def run(self, sql, check=True):
        self.sql.append(sql)
        if self.failed_sql and self.failed_sql in sql:
            return {"ok": False, "returncode": 1, "rows": [],
                    "error": {"code": 4000}}
        rows = [[str(self.row_count)]] if sql.startswith("SELECT COUNT(*)") else []
        return {"ok": True, "returncode": 0, "rows": rows}


class RunningChild:
    def __init__(self):
        self.terminated = False
        self.killed = False
        self.reaped = False

    def poll(self):
        return 0 if self.reaped else None

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True

    def communicate(self, timeout=None):
        self.reaped = True
        return "", ""


class RaisingDmlClient:
    def __init__(self, child):
        self.child = child

    def start(self, _sql):
        return self.child

    def run(self, _sql, check=True):
        raise subprocess.TimeoutExpired("dml", 1)


class ProbeTests(unittest.TestCase):
    def test_database_name_rejects_sql_metacharacters(self):
        with self.assertRaises(ValueError):
            probe.make_database_name("0123456789abcdef`;DROP DATABASE prod")

    def test_insert_sql_encodes_embedded_nul_without_argv_nul(self):
        sql = probe.insert_values_sql("fts_sort_probe_0123456789abcdef")
        self.assertNotIn("\x00", sql)
        self.assertIn("6E756C00696E73696465", sql)

    def test_binary_insert_preserves_bytes_without_utf8_conversion(self):
        sql = probe.insert_values_sql(
            "fts_sort_probe_0123456789abcdef", "sort_values_binary", binary=True)
        self.assertIn("`sort_values_binary`", sql)
        self.assertIn("UNHEX('6E756C00696E73696465')", sql)
        self.assertNotIn("USING utf8mb4", sql)

    def test_setup_creates_all_retained_collation_tables(self):
        client = RecordingClient()
        probe.setup(client, "safe")
        setup_sql = "\n".join(client.sql)
        self.assertIn("COLLATE utf8mb4_general_ci", setup_sql)
        self.assertIn("COLLATE utf8mb4_bin", setup_sql)
        self.assertIn("COLLATE utf8mb4_unicode_ci", setup_sql)
        self.assertIn("val VARBINARY(512)", setup_sql)
        self.assertNotIn("VARBINARY(512)) DEFAULT CHARACTER SET", setup_sql)

    def test_binary_equal_value_probe_does_not_force_utf8_collation(self):
        client = RecordingClient()
        probe.compare_equal_values(client, "safe", "sort_values_binary", None)
        self.assertEqual(len(client.sql), 2)
        self.assertTrue(all(" COLLATE " not in sql for sql in client.sql))
        self.assertTrue(all("UNHEX('7A')" in sql for sql in client.sql))

    def test_sort_matrix_lists_four_retained_collations(self):
        self.assertEqual(
            [label for label, _, _, _ in probe.SORT_TABLES],
            ["utf8mb4_general_ci", "utf8mb4_bin", "utf8mb4_unicode_ci", "binary"],
        )

    def test_compare_paths_reports_equal_id_sequences(self):
        result = {"ok": True, "returncode": 0, "rows": [["1"], ["2"]]}
        comparison = probe.compare_paths(FakeClient([result, result]), "safe", "items")
        self.assertTrue(comparison["equal"])

    def test_compare_paths_detects_different_id_sequences(self):
        first = {"ok": True, "returncode": 0, "rows": [["1"], ["2"]]}
        second = {"ok": True, "returncode": 0, "rows": [["2"], ["1"]]}
        comparison = probe.compare_paths(FakeClient([first, second]), "safe", "items")
        self.assertFalse(comparison["equal"])

    def test_unicode_paths_accept_complete_legacy_and_explicit_1235(self):
        legacy = {"ok": True, "returncode": 0, "rows": [[str(i)] for i in range(1, 29)]}
        unsupported = {"ok": False, "returncode": 1, "rows": [],
                       "error": {"code": 1235, "message_sha256": "unsupported",
                                 "message_excerpt": "Not supported"}}
        comparison = probe.compare_paths(
            FakeClient([legacy, unsupported]), "safe", "items",
            "legacy_only_unsupported_encoded")
        self.assertTrue(comparison["passed"])
        self.assertFalse(comparison["equal"])
        self.assertFalse(comparison["encoded_supported"])
        self.assertEqual(comparison["encoded_boundary"],
                         "explicit_error_1235_not_supported")

    def test_unicode_paths_reject_failed_legacy(self):
        failed = {"ok": False, "returncode": 1, "rows": [],
                  "error": {"code": 4000, "message_sha256": "failed",
                            "message_excerpt": "legacy failed"}}
        unsupported = {"ok": False, "returncode": 1, "rows": [],
                       "error": {"code": 1235, "message_sha256": "unsupported",
                                 "message_excerpt": "Not supported"}}
        comparison = probe.compare_paths(
            FakeClient([failed, unsupported]), "safe", "items",
            "legacy_only_unsupported_encoded")
        self.assertFalse(comparison["passed"])

    def test_unicode_paths_reject_encoded_error_other_than_1235(self):
        legacy = {"ok": True, "returncode": 0, "rows": [[str(i)] for i in range(1, 29)]}
        wrong_error = {"ok": False, "returncode": 1, "rows": [],
                       "error": {"code": 4000, "message_sha256": "wrong",
                                 "message_excerpt": "unexpected"}}
        comparison = probe.compare_paths(
            FakeClient([legacy, wrong_error]), "safe", "items",
            "legacy_only_unsupported_encoded")
        self.assertFalse(comparison["passed"])

    def test_unicode_equal_values_requires_both_complete_success_paths(self):
        expected = [[str(ident), "1"] for ident in range(1, 29)]
        success = {"ok": True, "returncode": 0, "rows": expected}
        comparison = probe.compare_equal_values(
            FakeClient([success, success]), "safe", "items", "utf8mb4_unicode_ci")
        self.assertEqual(comparison["mode"], "legacy_encoded_equal")
        self.assertTrue(comparison["equal"])
        self.assertTrue(comparison["passed"])

        unsupported = {"ok": False, "returncode": 1, "rows": [],
                       "error": {"code": 1235, "message_sha256": "unsupported",
                                 "message_excerpt": "Not supported"}}
        rejected = probe.compare_equal_values(
            FakeClient([success, unsupported]), "safe", "items", "utf8mb4_unicode_ci")
        self.assertFalse(rejected["equal"])
        self.assertFalse(rejected["passed"])

    def test_matching_invalid_utf8_errors_are_comparable(self):
        error = {"ok": False, "returncode": 1, "rows": [],
                 "error": {"code": 1366, "message_sha256": "same", "message_excerpt": "bad"}}
        self.assertEqual(probe.comparable_outcome(error), probe.comparable_outcome(error))

    def test_explain_does_not_treat_newsort_hint_as_activation(self):
        plan = {"ok": True, "returncode": 0,
                "rows": [["SELECT /*+ opt_param('enable_newsort','true') */ id"]]}
        report = probe.explain_activation(FakeClient([plan, plan]), "safe", "items")
        self.assertEqual(report["true"]["activation"], "not_observed")

    def test_count_sql_projects_only_count_and_keeps_match_in_where(self):
        sql = probe.count_match_sql("safe", "database audit", ordinary_and=True)
        self.assertTrue(sql.startswith("SELECT COUNT(*) FROM `safe`.`docs` WHERE MATCH(body)"))
        self.assertNotIn("ORDER BY", sql)
        self.assertIn(" AND id > 1", sql)

    def test_count_argument_sql_preserves_count_one(self):
        sql = probe.count_argument_sql("safe")
        self.assertTrue(sql.startswith("SELECT COUNT(1) FROM `safe`.`docs` WHERE MATCH(body)"))
        self.assertNotIn("COUNT(*)", sql)

    def test_scored_stage_synchronizes_counts_and_repeats_each_query(self):
        client = StageClient(row_count=6)
        stable = {"ok": True, "rows": [["1", "1.0"], ["2", "0.5"]]}
        with mock.patch.object(probe, "fts_query", side_effect=[stable, stable] * 2) \
                as query:
            results, evidence = probe.scored_stage(
                client, "safe", (("database", "database", False),
                                 ("boolean_database", "+database", True)), 6)
        self.assertEqual(query.call_count, 4)
        self.assertEqual(list(results), ["database", "boolean_database"])
        self.assertTrue(evidence["passed"])
        self.assertEqual(evidence["actual_row_count"], 6)
        self.assertEqual(client.sql, [
            "ANALYZE TABLE `safe`.docs",
            "ALTER SYSTEM FLUSH PLAN CACHE",
            "SELECT COUNT(*) FROM `safe`.docs",
        ])
        self.assertTrue(all(item["passed"] for item in evidence["queries"].values()))

    def test_scored_stage_fails_closed_on_count_or_repeat_drift(self):
        first = {"ok": True, "rows": [["1", "1.0"]]}
        changed = {"ok": True, "rows": [["1", "1.00001"]]}
        with mock.patch.object(probe, "fts_query", side_effect=[first, changed]):
            _, evidence = probe.scored_stage(
                StageClient(row_count=5), "safe",
                (("database", "database", False),), 6)
        self.assertFalse(evidence["passed"])
        self.assertEqual(evidence["actual_row_count"], 5)
        self.assertFalse(evidence["queries"]["database"]["passed"])

    def test_scored_stage_fails_closed_when_plan_flush_fails(self):
        stable = {"ok": True, "rows": [["1", "1.0"]]}
        with mock.patch.object(probe, "fts_query", side_effect=[stable, stable]):
            _, evidence = probe.scored_stage(
                StageClient(failed_sql="FLUSH PLAN CACHE"), "safe",
                (("database", "database", False),), 6)
        self.assertFalse(evidence["passed"])
        self.assertFalse(evidence["synchronization"]["plan_cache_flush"]["ok"])

    def test_fts_probe_requires_initial_update_delete_counts_6_6_5(self):
        client = RecordingClient()
        evidence = {"passed": True}
        with mock.patch.object(probe, "scored_stage",
                               side_effect=[({}, evidence), ({}, evidence), ({}, evidence)]) \
                as scored, \
             mock.patch.object(probe, "count_stage", return_value={}), \
             mock.patch.object(probe, "long_query_tokenization", return_value={}), \
             mock.patch.object(probe, "count_explain_matrix", return_value={}), \
             mock.patch.object(probe, "partitioned_count_probe", return_value={}):
            result = probe.fts_probe(client, "safe")
        self.assertEqual([call.args[3] for call in scored.call_args_list], [6, 6, 5])
        self.assertIn("UPDATE `safe`.docs", "\n".join(client.sql))
        self.assertIn("DELETE FROM `safe`.docs", "\n".join(client.sql))
        self.assertEqual(set(result["scored_query_stability"]),
                         {"initial", "post_update", "post_delete"})

    def test_prepared_count_reuses_one_connection_for_two_terms(self):
        client = RecordingClient()
        result = probe.prepared_count_query(client, "safe")
        self.assertTrue(result["ok"])
        self.assertEqual(len(client.sql), 1)
        self.assertEqual(client.sql[0].count("EXECUTE fts_count_stmt"), 2)
        self.assertIn("PREPARE fts_count_stmt", client.sql[0])
        self.assertIn("DEALLOCATE PREPARE fts_count_stmt", client.sql[0])

    def test_derived_count_sql_is_pure_count_over_limited_single_column(self):
        sql = probe.derived_count_sql("safe", "database", 20)
        self.assertTrue(sql.startswith("SELECT COUNT(*) FROM (SELECT body FROM `safe`.docs"))
        self.assertIn("WHERE MATCH(body)", sql)
        self.assertTrue(sql.endswith("LIMIT 20) counted_docs"))
        self.assertNotIn("ORDER BY", sql)

    def test_prepared_derived_count_binds_three_integer_limits(self):
        client = RecordingClient()
        result = probe.prepared_derived_count_query(client, "safe")
        self.assertTrue(result["ok"])
        self.assertEqual(len(client.sql), 1)
        self.assertEqual(client.sql[0].count("EXECUTE fts_derived_count_stmt"), 3)
        self.assertIn("LIMIT ?", client.sql[0])
        for limit in (0, 1, 20):
            self.assertIn(f"SET @fts_derived_limit={limit}", client.sql[0])

    def test_long_query_has_320_unique_lowercase_nonsense_terms(self):
        terms = probe.long_query_terms()
        self.assertEqual(len(terms), 320)
        self.assertEqual(len(set(terms)), 320)
        self.assertTrue(all(term.isascii() and term.isalpha() and term.islower()
                            for term in terms))
        self.assertNotIn("database", terms)
        self.assertEqual(probe.LONG_QUERY_TEXT.split()[0], "database")
        self.assertEqual(len(probe.LONG_QUERY_TEXT.split()), 321)

    def test_long_query_tokenization_parses_real_output_all_shape(self):
        detail = {"tokens": [{"database": 1}] + [
            {term: 1} for term in probe.long_query_terms()], "doc_len": 321}
        result = {"ok": True, "returncode": 0,
                  "rows": [[json.dumps(detail)]]}
        report = probe.long_query_tokenization(FakeClient([result]))
        self.assertEqual(report["raw_rows"], result["rows"])
        self.assertEqual(report["token_count"], 321)
        self.assertEqual(report["doc_len"], 321)

    def test_subquery_counts_repeat_match_and_depend_on_outer_row(self):
        scalar = probe.count_subquery_sql("safe")
        quantified = probe.count_subquery_sql("safe", quantified=True)
        self.assertEqual(scalar.count("MATCH(d.body)"), 2)
        self.assertIn("MAX(c.cutoff)", scalar)
        self.assertIn("c.id<=d.id", scalar)
        self.assertEqual(quantified.count("MATCH(d.body)"), 2)
        self.assertIn("> ANY (SELECT c.cutoff", quantified)
        self.assertIn("c.id=d.id", quantified)

    def test_count_explain_parses_actual_calc_relevance_marker(self):
        plan = {"ok": True, "returncode": 0,
                "rows": [["TABLE SCAN", "calc_relevance=false, match_expr(...)"]]}
        report = probe.explain_evidence(
            FakeClient([plan]), probe.count_match_sql("safe", "database"))
        self.assertEqual(report["activation"], "false")
        self.assertEqual(report["calc_relevance_values"], ["false"])
        self.assertEqual(report["raw_rows"], plan["rows"])
        self.assertFalse(report["match_order_operator_observed"])

    def test_count_explain_observes_sort_and_topn_plan_operators(self):
        plan = {"ok": True, "returncode": 0,
                "rows": [["TOP-N SORT", "calc_relevance=true"]]}
        report = probe.explain_evidence(FakeClient([plan]), "SELECT counted")
        self.assertTrue(report["match_order_operator_observed"])
        self.assertEqual(report["match_order_operator_markers"], ["sort", "top-n"])

    def test_new_explain_control_records_only_typed_unsupported_error(self):
        unsupported = {"ok": False, "returncode": 1, "rows": [],
                       "error": {"code": 1235}}
        report = probe.explain_evidence(
            FakeClient([unsupported]), "SELECT unsupported",
            allow_typed_unsupported=True)
        self.assertEqual(report["activation"], "unsupported")
        self.assertEqual(report["coverage_boundary"], "typed_sql_unsupported_1235")
        unexpected = {"ok": False, "returncode": 1, "rows": [],
                      "error": {"code": 4000}}
        rejected = probe.explain_evidence(
            FakeClient([unexpected]), "SELECT broken",
            allow_typed_unsupported=True)
        self.assertEqual(rejected["activation"], "not_observed")
        self.assertNotIn("coverage_boundary", rejected)

    def test_count_explain_matrix_contains_eligible_and_exclusion_controls(self):
        plan = {"ok": True, "returncode": 0,
                "rows": [["calc_relevance=true"]]}
        client = FakeClient([plan] * 22)
        matrix = probe.count_explain_matrix(client, "safe")
        self.assertEqual(set(matrix), {
            "eligible_single", "eligible_multi", "eligible_ordinary_and",
            "ineligible_count_argument",
            "ineligible_or", "ineligible_not", "ineligible_boolean",
            "ineligible_score_observing", "nested_count_limit_two",
            "nested_count_limit_twenty",
            "ineligible_scalar_subquery", "ineligible_any_subquery",
            "ineligible_outer_where_score", "ineligible_outer_sum_score",
            "ineligible_outer_count_argument", "ineligible_inner_order_match",
            "ineligible_inner_offset", "ineligible_inner_ordinary_filter",
            "ineligible_named_view", "ineligible_sampled_view",
            "ineligible_shared_cte",
        })

    def test_sample_control_is_explicitly_the_named_view_combination(self):
        client = RecordingClient()
        probe.count_explain_matrix(client, "safe")
        sampled = [sql for sql in client.sql if "SAMPLE BLOCK(50) SEED(42)" in sql]
        self.assertEqual(len(sampled), 1)
        self.assertIn("FROM `safe`.`derived_count_view`", sampled[0])

    def test_positive_count_validation_rejects_error_and_negative(self):
        valid = {name: {"ok": True, "raw_rows": [["1"]]}
                 for name in probe.POSITIVE_COUNT_QUERIES}
        valid["prepared_terms"]["raw_rows"] = [["1"], ["2"]]
        valid["derived_limit_zero"]["raw_rows"] = [["0"]]
        valid["derived_prepared_limits"]["raw_rows"] = [["0"], ["1"], ["1"]]
        self.assertTrue(probe.positive_counts_are_valid({"initial": valid}))
        invalid = dict(valid)
        invalid["single_token"] = {"ok": True, "raw_rows": [["-1"]]}
        self.assertFalse(probe.positive_counts_are_valid({"initial": invalid}))

    def test_positive_count_validation_rejects_wrong_derived_minimum(self):
        valid = {name: {"ok": True, "raw_rows": [["1"]]}
                 for name in probe.POSITIVE_COUNT_QUERIES}
        valid["prepared_terms"]["raw_rows"] = [["1"], ["2"]]
        valid["derived_limit_zero"]["raw_rows"] = [["0"]]
        valid["derived_prepared_limits"]["raw_rows"] = [["0"], ["1"], ["1"]]
        valid["derived_limit_two"]["raw_rows"] = [["2"]]
        self.assertFalse(probe.positive_counts_are_valid({"initial": valid}))

    def test_cleanup_refuses_database_without_matching_marker(self):
        mismatch = {"ok": True, "returncode": 0, "rows": [["other"]]}
        result = probe.cleanup_owned(FakeClient([mismatch]),
                                     "fts_sort_probe_0123456789abcdef", "ours")
        self.assertFalse(result["dropped"])

    def test_workarea_delta_requires_onepass_or_multipass_increment(self):
        before = {"ok": True, "entries": {"sql:1": {
            "total": 1, "onepass": 0, "multipass": 0}}}
        after = {"ok": True, "entries": {"sql:1": {
            "sql_id": "sql", "operation_type": "SORT", "total": 2,
            "onepass": 1, "multipass": 0, "last_execution": "ONE PASS",
            "max_tempseg_size": 4096, "last_tempseg_size": 4096}}}
        delta = probe.workarea_delta(before, after)
        self.assertTrue(delta["spill_observed"])

    def test_workarea_delta_does_not_infer_spill_from_execution_alone(self):
        before = {"ok": True, "entries": {}}
        after = {"ok": True, "entries": {"sql:1": {
            "sql_id": "sql", "operation_type": "SORT", "total": 1,
            "onepass": 0, "multipass": 0, "last_execution": "OPTIMAL",
            "max_tempseg_size": 0, "last_tempseg_size": 0}}}
        delta = probe.workarea_delta(before, after)
        self.assertFalse(delta["spill_observed"])

    def test_sort_digest_is_stable_for_same_id_order(self):
        result = {"ok": True, "rows": [["2"], ["1"], ["3"]]}
        first = probe.sort_digest(result)
        second = probe.sort_digest(result)
        self.assertEqual(first, second)

    def test_spill_requires_evidence_from_both_sort_paths(self):
        ordering = {"ok": True, "count": 2, "sha256": "same", "first": [], "last": []}
        legacy = {"ordering": ordering, "workarea": {"spill_observed": True}}
        encoded = {"ordering": ordering, "workarea": {"spill_observed": False}}
        data = {"rows": 3000, "bytes": 40_000_000, "at_least_32_mib": True}
        with mock.patch.object(probe, "create_spill_data", return_value=data), \
             mock.patch.object(probe, "spill_sort_path", side_effect=[legacy, encoded]):
            report = probe.spill_probe(object(), "safe")
        self.assertFalse(report["passed"])

    def test_parameter_restore_rejects_untrusted_value(self):
        result = probe.set_parameters(FakeClient([]), {
            "_sort_area_size": "2M'; DROP DATABASE prod; --",
            "workarea_size_policy": "MANUAL",
        })
        self.assertFalse(result["ok"])

    def test_extended_is_opt_in(self):
        common = ["--obclient", "/tmp/obclient", "--port", "10100",
                  "--label", "base", "--output", "/tmp/out.json"]
        self.assertFalse(probe.parse_args(common).extended)
        self.assertTrue(probe.parse_args(common + ["--extended"]).extended)

    def test_concurrent_seed_marks_only_delete_target(self):
        client = RecordingClient()
        probe.create_concurrent_fts_seed(client, "safe", row_count=3)
        insert = client.sql[1]
        self.assertEqual(insert.count("deletemarker"), 1)
        self.assertIn("(2,CONCAT", insert)

    def test_base_table_identity_accepts_one_positive_numeric_row(self):
        result = {"ok": True, "rows": [["500024", "200021"]]}
        identity = probe.read_base_table_identity(
            FakeClient([result]), "fts_sort_probe_0123456789abcdef")
        self.assertEqual(identity, {"ok": True, "table_id": 500024,
                                    "tablet_id": 200021})

    def test_base_table_identity_rejects_empty_or_multiple_rows(self):
        cases = ([], [["500024", "200021"], ["500025", "200022"]])
        for rows in cases:
            with self.subTest(row_count=len(rows)):
                identity = probe.read_base_table_identity(
                    FakeClient([{"ok": True, "rows": rows}]),
                    "fts_sort_probe_0123456789abcdef")
                self.assertFalse(identity["ok"])
                self.assertEqual(identity["reason"], "expected exactly one metadata row")
                self.assertNotIn("table_id", identity)
                self.assertNotIn("tablet_id", identity)

    def test_base_table_identity_rejects_non_numeric_identifiers(self):
        result = {"ok": True, "rows": [["not-a-table", "200021"]]}
        identity = probe.read_base_table_identity(
            FakeClient([result]), "fts_sort_probe_0123456789abcdef")
        self.assertFalse(identity["ok"])
        self.assertEqual(identity["reason"], "metadata identifiers are not integers")
        self.assertNotIn("table_id", identity)
        self.assertNotIn("tablet_id", identity)

    def test_base_table_identity_reports_query_failure_without_ids(self):
        result = {"ok": False, "error": {"code": 1146}}
        identity = probe.read_base_table_identity(
            FakeClient([result]), "fts_sort_probe_0123456789abcdef")
        self.assertFalse(identity["ok"])
        self.assertEqual(identity["reason"], "metadata query failed")
        self.assertEqual(identity["error"], {"code": 1146})
        self.assertNotIn("table_id", identity)
        self.assertNotIn("tablet_id", identity)

    def test_parameter_read_requires_uniform_values(self):
        result = {"ok": True, "returncode": 0, "rows": [
            ["_sort_area_size", "32M"], ["_sort_area_size", "64M"],
            ["workarea_size_policy", "AUTO"],
        ]}
        report = probe.read_parameters(FakeClient([result]))
        self.assertFalse(report["ok"])

    def test_parameter_timeout_after_dispatch_still_attempts_restore(self):
        client = RecordingClient()
        saved = {"_sort_area_size": "32M", "workarea_size_policy": "AUTO"}
        ordering = {"equal": True, "passed": True}
        fts = {
            "scored_queries": {"initial": {"term": {"ok": True}}},
            "scored_query_stability": {},
            "count_queries": {}, "count_explain": {},
            "partitioned_count": {"supported": False,
                                  "boundary": "explicit_error_1235_not_supported"},
            "long_query_tokenization": {"ok": True, "token_count": 321,
                                        "doc_len": 321, "raw_rows": []},
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            output = pathlib.Path(temp_dir) / "report.json"
            args = ["--obclient", "/missing/obclient", "--port", "10100",
                    "--label", "candidate", "--output", str(output), "--extended"]
            with mock.patch.object(probe, "Client", return_value=client), \
                 mock.patch.object(probe, "create_owned_database"), \
                 mock.patch.object(probe, "setup"), \
                 mock.patch.object(probe, "compare_paths", return_value=ordering), \
                 mock.patch.object(probe, "explain_activation", return_value={}), \
                 mock.patch.object(probe, "invalid_utf8_probe", return_value={"equal": True}), \
                 mock.patch.object(probe, "fts_probe", return_value=fts), \
                 mock.patch.object(probe, "read_parameters",
                                   return_value={"ok": True, "values": saved}), \
                 mock.patch.object(probe, "set_parameters", side_effect=[
                     subprocess.TimeoutExpired("alter", 1), {"ok": True}]) as setter, \
                 mock.patch.object(probe, "cleanup_owned", return_value={"dropped": True}):
                exit_code = probe.main(args)
            report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(setter.call_count, 2)
        self.assertEqual(setter.call_args_list[1].args[1], saved)
        self.assertEqual(report["status"], "failed")
        self.assertNotEqual(exit_code, 0)

    def test_dml_timeout_terminates_and_reaps_owned_ddl_child(self):
        child = RunningChild()
        client = RaisingDmlClient(child)
        with mock.patch.object(probe, "create_concurrent_fts_seed"), \
             mock.patch.object(probe, "ddl_visible", return_value=True):
            with self.assertRaises(probe.ConcurrentFtsProbeError) as raised:
                probe.concurrent_fts_probe(client, "safe", 1)
        self.assertIsInstance(raised.exception.original, subprocess.TimeoutExpired)
        self.assertTrue(child.terminated)
        self.assertTrue(child.reaped)
        self.assertTrue(raised.exception.child_cleanup["reaped"])


if __name__ == "__main__":
    unittest.main()
