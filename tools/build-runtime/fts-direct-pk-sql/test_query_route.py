"""Actual EXPLAIN fixture and adversarial route-witness protocol tests."""

from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import sys
import unittest


HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("route_probe", HERE / "direct_pk_correctness_probe.py")
probe = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = probe
SPEC.loader.exec_module(probe)
ACTUAL = json.loads((HERE / "fixtures/score-explain-35f84.json").read_text())["raw_rows"]


def plan(table="signed_docs", index="fti"):
    # Only fixture identifiers change; the original hosted format is retained.
    return [[cell.replace("docs(fti_body)", f"{table}({index})") for cell in row]
            for row in ACTUAL]


class PlanTests(unittest.TestCase):
    def test_actual_hosted_fixture_parses(self):
        route = probe.parse_selected_fts_plan(ACTUAL, "docs", "fti_body")
        self.assertEqual(route["fingerprint"], ["TEXT RETRIEVAL SCAN", "docs(fti_body)", True])

    def test_hint_or_expression_text_cannot_substitute_for_operator(self):
        rows = deepcopy(ACTUAL)
        rows = [[cell.replace("TEXT RETRIEVAL SCAN", "TABLE FULL SCAN") for cell in row] for row in rows]
        rows.append(["  hint: TEXT RETRIEVAL SCAN docs(fti_body) calc_relevance=true"])
        with self.assertRaises(probe.ProbeFailure):
            probe.parse_selected_fts_plan(rows, "docs", "fti_body")

    def test_wrong_index_and_multiple_scans_fail(self):
        with self.assertRaises(probe.ProbeFailure):
            probe.parse_selected_fts_plan(ACTUAL, "docs", "wrong")
        rows = deepcopy(ACTUAL)
        index = next(i for i, row in enumerate(rows) if "TEXT RETRIEVAL SCAN" in row[0])
        rows.insert(index, [rows[index][0].replace("|1 ", "|2 ")])
        with self.assertRaises(probe.ProbeFailure):
            probe.parse_selected_fts_plan(rows, "docs", "fti_body")

    def test_relevance_is_bound_to_selected_operator(self):
        rows = [[cell.replace("calc_relevance=true", "calc_relevance=false") for cell in row] for row in ACTUAL]
        rows.append(["  2 - output(nil)"])
        rows.append(["      calc_relevance=true"])
        with self.assertRaises(probe.ProbeFailure):
            probe.parse_selected_fts_plan(rows, "docs", "fti_body")

    def test_unreadable_format_is_a_boundary(self):
        missing_detail = [row for row in ACTUAL if "calc_relevance" not in row[0]]
        for rows in [[], [["two", "columns"]], [["EXPLAIN unavailable"]],
                     ACTUAL[:5], missing_detail]:
            with self.subTest(rows=rows), self.assertRaises(probe.CoverageBoundary):
                probe.parse_selected_fts_plan(rows, "docs", "fti_body")


class Answers:
    def __init__(self, answers):
        self.answers = iter(answers)
        self.calls = []

    def run(self, sql):
        self.calls.append(sql)
        result = next(self.answers)
        if isinstance(result, Exception):
            raise result
        return result


class WitnessTests(unittest.TestCase):
    def witnesses(self):
        return [probe.make_route_witness("safe_db", scenario,
                    {key: probe.Row(key, 1, "routeword")}, "routeword", "fti")
                for scenario, key in ((probe.SIGNED, probe.INT64_MIN),
                                       (probe.UNSIGNED, probe.UINT64_MAX))]

    def answers(self):
        results = []
        for witness in self.witnesses():
            before = plan(witness["table"])
            after = [[cell.replace("|26", "|99") for cell in row] for row in before]
            results.extend([before, [[witness["expected_ids"][0], "0.25"]], after])
        return results

    def test_explain_execute_explain_uses_exact_sql_and_independent_boundary_ids(self):
        client = Answers(self.answers())
        witnesses = self.witnesses()
        report = probe.verify_query_routes(client, "direct", {"verified": True}, witnesses)
        self.assertTrue(report["query_routing_verified"])
        self.assertFalse(report["runtime_doc_id_bytes_observed"])
        self.assertEqual(client.calls, [sql for w in witnesses
            for sql in ("EXPLAIN " + w["sql"], w["sql"], "EXPLAIN " + w["sql"])])
        for table in report["tables"]:
            self.assertEqual(table["runtime_sql_sha256"], table["explain_before"]["inner_sql_sha256"])
            self.assertEqual(table["explain_before"]["fingerprint"], table["explain_after"]["fingerprint"])

    def test_schema_and_both_witnesses_are_required_before_sql(self):
        for structure, witnesses in [({"verified": False}, self.witnesses()),
                                     ({"verified": True}, self.witnesses()[:1]),
                                     ({"verified": True}, [{}, {}])]:
            client = Answers([])
            report = probe.verify_query_routes(client, "direct", structure, witnesses)
            self.assertFalse(report["query_routing_verified"])
            self.assertEqual(client.calls, [])

    def test_legacy_execution_never_claims_native_route(self):
        report = probe.verify_query_routes(Answers(self.answers()), "legacy",
                                            {"verified": True}, self.witnesses())
        self.assertTrue(report["selected_index_verified"])
        self.assertTrue(report["runtime_query_executed"])
        self.assertFalse(report["persisted_native_verified"])
        self.assertFalse(report["query_routing_verified"])

    def test_explain_failure_is_boundary_but_runtime_failure_is_failure(self):
        report = probe.verify_query_routes(Answers([probe.ProbeFailure("EXPLAIN denied")]),
                                            "direct", {"verified": True}, self.witnesses())
        self.assertFalse(report["query_routing_verified"])
        answers = self.answers()
        answers[1] = probe.ProbeFailure("MATCH failed")
        with self.assertRaises(probe.ProbeFailure):
            probe.verify_query_routes(Answers(answers), "direct", {"verified": True}, self.witnesses())

    def test_wrong_ids_duplicate_rows_and_bad_scores_fail(self):
        for rows in [[], [["0", "0.25"]], [[str(probe.INT64_MIN), "NaN"]],
                     [[str(probe.INT64_MIN), "0"]], [[str(probe.INT64_MIN)]],
                     [[str(probe.INT64_MIN), "0.25"]] * 2]:
            answers = self.answers()
            answers[1] = rows
            with self.subTest(rows=rows), self.assertRaises(probe.ProbeFailure):
                probe.verify_query_routes(Answers(answers), "direct", {"verified": True}, self.witnesses())

    def test_route_change_after_execution_fails(self):
        answers = self.answers()
        answers[2] = plan("signed_docs", "another_index")
        with self.assertRaises(probe.ProbeFailure):
            probe.verify_query_routes(Answers(answers), "direct", {"verified": True}, self.witnesses())


if __name__ == "__main__":
    unittest.main()
