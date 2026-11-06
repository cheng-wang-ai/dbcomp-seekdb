"""Harness-only copied-family evidence gates; no live SQL claim."""

from copy import deepcopy
import unittest
from unittest.mock import patch

import test_direct_pk_like_probe as like_tests
import test_direct_pk_copy_probe as copy_tests
import test_direct_pk_correctness_probe as core_tests
from test_query_route import Answers, plan


like = like_tests.probe
copy = copy_tests.probe
base = like.base
DB = "fts_direct_pk_probe_0123456789abcdef"
LIKE_PAIRS = ("isolation", "drop_source", "drop_target")
FORK_PAIRS = ("fork_isolation_source_table_drop", "fork_drop_source_fts", "fork_drop_target_fts")


def catalog_answers(unsigned):
    keys = ("id", "name", "position", "type", "length", "nullable", "collation", "flags")
    result = []
    for table_id in (100, 200):
        _, columns, aux = core_tests.PersistedSchemaTests().fixture(unsigned=unsigned)
        for offset, entry in enumerate(aux, 1):
            entry["id"] = table_id + offset
            entry["name"] = entry["name"].replace("100", str(table_id))
        def rows(cols):
            return [[str(column[key]) for key in keys] for column in cols]
        result.extend([[[str(table_id)]], rows(columns),
                       [[str(a[k]) for k in ("id", "index_type", "status", "name")] for a in aux],
                       rows(aux[0]["columns"]), rows(aux[1]["columns"])])
    return result


def complete_scenarios(names=LIKE_PAIRS):
    return [{"unsigned": unsigned, "pairs": [
        {"pair": name, "stages": [{"stage": "copied_native_route",
          "aux_structure": {"verified": True},
          "query_route": {"query_routing_verified": True}}]} for name in names]}
        for unsigned in (False, True)]


class CopiedRouteTests(unittest.TestCase):
    def run_pair(self, unsigned=False, route_answers=None, catalogs=None):
        scenario = base.UNSIGNED if unsigned else base.SIGNED
        source = like.named_scenario(scenario, "owned_copy_source")
        target = like.named_scenario(scenario, "owned_copy_target")
        state = like.source_state(scenario)
        if route_answers is None:
            route_answers = []
            for table in (source.table, target.table):
                route_answers.extend([plan(table, like.INDEX_NAME),
                                      [["1000", "0.25"], ["1001", "0.25"]],
                                      plan(table, like.INDEX_NAME)])
        query = Answers(route_answers)
        catalog = Answers(catalogs if catalogs is not None else catalog_answers(unsigned))
        result = like.verify_copied_pair_route(query, DB, source, target, state, state, catalog)
        return result, query, catalog

    def test_real_inspectors_bind_both_copied_names_and_exact_sql(self):
        for unsigned in (False, True):
            with self.subTest(unsigned=unsigned):
                result, query, catalog = self.run_pair(unsigned)
                self.assertTrue(result["aux_structure"]["verified"])
                self.assertTrue(result["query_route"]["query_routing_verified"])
                self.assertFalse(result["query_route"]["runtime_doc_id_bytes_observed"])
                self.assertEqual([t["table"] for t in result["aux_structure"]["tables"]],
                                 ["owned_copy_source", "owned_copy_target"])
                self.assertEqual(len(catalog.calls), 10)
                for offset in (0, 3):
                    self.assertEqual(query.calls[offset], "EXPLAIN " + query.calls[offset + 1])
                    self.assertEqual(query.calls[offset], query.calls[offset + 2])

    def test_unavailable_catalog_never_executes_query(self):
        query = Answers([])
        scenario = base.SIGNED
        with self.assertRaises(base.CoverageBoundary):
            like.verify_copied_pair_route(query, DB, scenario,
                like.named_scenario(scenario, "owned_target"), {}, {},
                Answers([base.ProbeFailure("catalog denied")]))
        self.assertEqual(query.calls, [])

    def test_contradictory_copy_schema_or_query_fails(self):
        catalogs = catalog_answers(False)
        # The copied target must not retain a generated rowkey/doc-id mapping.
        catalogs[7].append(["203", "11", "2", "unexpected_mapping"])
        with self.assertRaises(base.ProbeFailure):
            self.run_pair(catalogs=catalogs)
        with self.assertRaises(base.ProbeFailure):
            self.run_pair(route_answers=[plan("different_table", like.INDEX_NAME)])
        with self.assertRaises(base.ProbeFailure):
            self.run_pair(route_answers=[plan("owned_copy_source", like.INDEX_NAME),
                                         [["1000", "0.25"]]])

    def test_wrong_or_duplicate_witness_identity_is_a_boundary(self):
        scenario = base.SIGNED
        witness = base.make_route_witness(DB, scenario, like.source_state(scenario),
                                         like.LIKE_MARKERS[0], like.INDEX_NAME)
        for expected in ((scenario.table, scenario.table), ("source", "target")):
            client = Answers([])
            result = base.verify_query_routes(client, "direct", {"verified": True},
                                               [witness, witness], expected)
            self.assertFalse(result["query_routing_verified"])
            self.assertEqual(client.calls, [])

    def test_like_setup_checks_route_after_target_population_only_in_direct(self):
        for mode in ("legacy", "direct"):
            client = like_tests.RecordingClient()
            def route(_client, _db, source, target, source_rows, target_rows):
                self.assertEqual(source_rows, target_rows)
                self.assertTrue(client.sql[-1].startswith("INSERT INTO"))
                return {"stage": "copied_native_route"}
            with patch.object(like.build, "validate_base_only", return_value={}), \
                 patch.object(base, "validate_state", return_value={}), \
                 patch.object(like, "verify_copied_pair_route", side_effect=route) as check:
                result = like.setup_pair(client, DB, base.SIGNED, "native", mode)
            self.assertEqual(check.call_count, int(mode == "direct"))
            self.assertEqual(result[-1][-1]["stage"],
                             "copied_native_route" if mode == "direct" else "explicit_target_row_copy")


class CompletenessTests(unittest.TestCase):
    def test_all_six_distinct_pairs_and_one_proof_each_required(self):
        good = complete_scenarios()
        self.assertTrue(like.has_complete_copied_routes(good))
        variants = [good[:1], [good[0], deepcopy(good[0])]]
        for change in ("missing_pair", "duplicate_pair", "missing_proof", "duplicate_proof",
                       "schema_gap", "query_gap", "missing_schema"):
            bad = deepcopy(good)
            pair = bad[1]["pairs"][2]
            if change == "missing_pair": bad[1]["pairs"].pop()
            elif change == "duplicate_pair": bad[1]["pairs"][2] = deepcopy(bad[1]["pairs"][0])
            elif change == "missing_proof": pair["stages"].clear()
            elif change == "duplicate_proof": pair["stages"] *= 2
            elif change == "schema_gap": pair["stages"][0]["aux_structure"]["verified"] = False
            elif change == "query_gap": pair["stages"][0]["query_route"]["query_routing_verified"] = False
            else: pair["stages"][0].pop("aux_structure")
            variants.append(bad)
        for bad in variants:
            with self.subTest(bad=bad):
                self.assertFalse(like.has_complete_copied_routes(bad))

    def test_copy_modes_require_every_requested_kind_and_propagate_mode(self):
        for mode in ("legacy", "direct"):
            for kind in ("like", "fork", "both"):
                with self.subTest(mode=mode, kind=kind), \
                     patch.object(copy.like, "run_scenario", side_effect=complete_scenarios()) as like_run, \
                     patch.object(copy, "run_fork_scenario", side_effect=complete_scenarios(FORK_PAIRS)) as fork_run:
                    result = copy.run_probe(copy_tests.ScriptedClient(), mode, kind, "0123456789abcdef")
                    self.assertEqual(result["status"], "SCOPED_PASS")
                    self.assertEqual(result["direct_route"]["verified"], mode == "direct")
                    for call in like_run.call_args_list + fork_run.call_args_list:
                        self.assertEqual(call.args[-1], mode)
        with patch.object(copy.like, "run_scenario", side_effect=complete_scenarios()), \
             patch.object(copy, "run_fork_scenario", side_effect=[{}, {}]):
            result = copy.run_probe(copy_tests.ScriptedClient(), "direct", "both", "0123456789abcdef")
        self.assertEqual(result["status"], "COVERAGE_BOUNDARY")
        self.assertTrue(result["cleanup"]["passed"])


if __name__ == "__main__":
    unittest.main()
