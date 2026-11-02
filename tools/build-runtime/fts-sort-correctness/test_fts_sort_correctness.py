import importlib.util
import pathlib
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


class ProbeTests(unittest.TestCase):
    def test_database_name_rejects_sql_metacharacters(self):
        with self.assertRaises(ValueError):
            probe.make_database_name("0123456789abcdef`;DROP DATABASE prod")

    def test_insert_sql_encodes_embedded_nul_without_argv_nul(self):
        sql = probe.insert_values_sql("fts_sort_probe_0123456789abcdef")
        self.assertNotIn("\x00", sql)
        self.assertIn("6E756C00696E73696465", sql)

    def test_compare_paths_reports_equal_id_sequences(self):
        result = {"ok": True, "returncode": 0, "rows": [["1"], ["2"]]}
        comparison = probe.compare_paths(FakeClient([result, result]), "safe", "items")
        self.assertTrue(comparison["equal"])

    def test_compare_paths_detects_different_id_sequences(self):
        first = {"ok": True, "returncode": 0, "rows": [["1"], ["2"]]}
        second = {"ok": True, "returncode": 0, "rows": [["2"], ["1"]]}
        comparison = probe.compare_paths(FakeClient([first, second]), "safe", "items")
        self.assertFalse(comparison["equal"])

    def test_matching_invalid_utf8_errors_are_comparable(self):
        error = {"ok": False, "returncode": 1, "rows": [],
                 "error": {"code": 1366, "message_sha256": "same", "message_excerpt": "bad"}}
        self.assertEqual(probe.comparable_outcome(error), probe.comparable_outcome(error))

    def test_explain_does_not_treat_newsort_hint_as_activation(self):
        plan = {"ok": True, "returncode": 0,
                "rows": [["SELECT /*+ opt_param('enable_newsort','true') */ id"]]}
        report = probe.explain_activation(FakeClient([plan, plan]), "safe", "items")
        self.assertEqual(report["true"]["activation"], "not_observed")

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

    def test_parameter_read_requires_uniform_values(self):
        result = {"ok": True, "returncode": 0, "rows": [
            ["_sort_area_size", "32M"], ["_sort_area_size", "64M"],
            ["workarea_size_policy", "AUTO"],
        ]}
        report = probe.read_parameters(FakeClient([result]))
        self.assertFalse(report["ok"])


if __name__ == "__main__":
    unittest.main()
