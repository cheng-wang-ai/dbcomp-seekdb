"""Synthetic boundary tests; no live database, decoder, restart or recovery claim."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import direct_pk_correctness_probe as base  # noqa: E402
import multi_fts_family_catalog as catalog  # noqa: E402
import native_copy_window_observer as observer  # noqa: E402
import task_message_observer as tasks  # noqa: E402


COMMIT = "1" * 40


def source_evidence(**changes):
    values = dict(server_source_commit=COMMIT, decoder_source_commit=COMMIT,
                  decoder_binary_sha256="2" * 64,
                  caller_verified_same_source=True,
                  verification_reference="caller syntax receipt plus source equality check")
    values.update(changes)
    return observer.SourceEvidence(**values)


def request(**changes):
    values = dict(database="probe_db", table="docs", parent_task_id=41,
                  base_table_id=101, inverse_table_id=102, logical_name="fti",
                  kind="native_signed", source_columns=("body",),
                  decoder=Path("/bounded/decoder"), source_evidence=source_evidence())
    values.update(changes)
    return observer.ObservationRequest(**values)


def decoded():
    value = {"format_version": 1, "message_bytes": 2, "doc_id_type": 3,
             "doc_id_source_col_id": 16, "use_doc_id": False,
             "rowkey_doc_schema_owned_by_parent": False,
             "doc_rowkey_schema_owned_by_parent": False,
             "drop_index_task_id": -1, "drop_index_task_submitted": False,
             "dependency_count": 2, "dependency_set_exact": True,
             "roundtrip_exact": True}
    for field in tasks.TABLE_FIELDS:
        value[field] = tasks.UINT64_MAX
    for prefix in tasks.PREFIXES:
        value.update({prefix + "_task_id": 0, prefix + "_task_submitted": False,
                      prefix + "_succeeded": False, prefix + "_dependency_exact": True})
    value.update(rowkey_doc_task_submitted=True, doc_rowkey_task_submitted=True,
                 domain_index_aux_table_id=102, fts_doc_word_aux_table_id=103,
                 domain_index_aux_task_submitted=True,
                 fts_doc_word_task_submitted=True, domain_index_aux_task_id=90,
                 fts_doc_word_task_id=91)
    return value


def parent(message_hash="a" * 64):
    metadata = {"task_id": 41, "ddl_type": 7, "object_id": 101,
                "target_object_id": 102, "status": 28, "parent_task_id": 0,
                "task_version": 1, "execution_id": 1, "trace_id": "Y1-2-3-4"}
    return {"status": "OBSERVED",
            "captured": {"metadata": metadata, "message_hex": "AABB",
                         "message_bytes": 2, "message_sha256": message_hash},
            "decoded": decoded()}


def child(*, base_id=101, status=3, version=1, snapshot=555, trace="Y1-2-3-4"):
    return ["91", "41", str(base_id), "103", str(snapshot), str(status),
            str(version), "1", trace, "5"]


def snapshot():
    return catalog.CatalogSnapshot(
        {"id": 101, "database_id": 10, "name": "docs", "table_type": 0,
         "schema_version": 1}, (), (), ())


def resolution():
    family = catalog.FamilyResolution(
        "fti", "native_signed", ("body",), 102, "__idx_101_fti",
        103, "__idx_101_fti_fts_doc_word", 16, 20)
    return catalog.NativeCopyWindowResolution(
        "native catalog copy window only", 101, 10, family, (), ())


def replace_resolution(*, base_table_id=101, doc_id_column_id=16):
    original = resolution()
    return replace(
        original, base_table_id=base_table_id,
        family=replace(original.family, doc_id_column_id=doc_id_column_id))


class FakeRunner:
    timeout = 30

    def __init__(self, answers):
        self.answers = iter(answers)
        self.sql = []

    def run(self, sql):
        self.sql.append(sql)
        answer = next(self.answers)
        if isinstance(answer, Exception):
            raise answer
        return answer


class LiveObserverTests(unittest.TestCase):
    def run_observer(self, answers, parents=None, catalog_side_effect=None,
                     resolution_side_effect=None, max_sql_calls=observer.MAX_SQL_CALLS,
                     overall_timeout=60.0, clock=None):
        parents = iter(parents or (parent(), parent()))
        catalog_side_effect = catalog_side_effect or (snapshot(), snapshot())
        resolution_side_effect = resolution_side_effect or (resolution(), resolution())
        runner = FakeRunner(answers)

        def capture(_runner, _decoder, _sha, _task, _base, _target, evidence):
            value = next(parents)
            evidence.update(status="OBSERVED", raw="synthetic", captured=value["captured"],
                            decoded=value["decoded"])
            return value

        with patch.object(observer.tasks, "capture_parent", side_effect=capture), \
             patch.object(observer.catalog, "read_multi_fts_catalog",
                          side_effect=catalog_side_effect), \
             patch.object(observer.catalog, "resolve_native_copy_window",
                          side_effect=resolution_side_effect):
            kwargs = {"max_sql_calls": max_sql_calls, "overall_timeout": overall_timeout}
            if clock is not None:
                kwargs["clock"] = clock
            return observer.observe_native_copy_window(runner, request(), **kwargs), runner

    def test_stable_non_atomic_double_read_retains_raw_evidence(self):
        answers = ([child()], [["1001", "102"], ["1002", "103"]],
                   [["1", "555", "77", "1001"], ["1", "555", "78", "1002"]],
                   [child()], [["1001", "102"], ["1002", "103"]],
                   [["1", "555", "77", "1001"], ["1", "555", "78", "1002"]])
        result, runner = self.run_observer(answers)
        self.assertEqual(result["status"], "OBSERVED")
        self.assertEqual(result["scope"], observer.SCOPE)
        self.assertFalse(result["atomic"])
        self.assertFalse(result["recovery_validated"])
        self.assertEqual(result["binding"]["snapshot_version"], 555)
        self.assertEqual(len(result["samples"]), 2)
        self.assertEqual(len(runner.sql), 6)
        self.assertIn("table_id IN (102,103)", runner.sql[1])
        self.assertIn("snapshot_type=1", runner.sql[2])
        self.assertIn("caller asserted", result["source_proof_note"])

    def test_legal_window_close_or_identity_change_is_boundary(self):
        base_answers = [[child()], [["1001", "102"], ["1002", "103"]],
                        [["1", "555", "77", "1001"], ["1", "555", "78", "1002"]]]
        variants = (
            base_answers + [[child(status=4)]],
            base_answers + [[child()], [["1003", "102"], ["1002", "103"]],
                            [["1", "555", "77", "1003"], ["1", "555", "78", "1002"]]],
            base_answers + [[child()], [["1001", "102"], ["1002", "103"]], []],
        )
        for answers in variants:
            with self.subTest(answers=answers):
                with self.assertRaises(base.CoverageBoundary) as caught:
                    self.run_observer(answers)
                evidence = caught.exception.observation_evidence
                self.assertEqual(evidence["status"], "COVERAGE_BOUNDARY")
                self.assertGreaterEqual(len(evidence["samples"]), 2)

    def test_cross_base_child_and_durable_parent_change_are_failures(self):
        first = [[child()], [["1001", "102"], ["1002", "103"]],
                 [["1", "555", "77", "1001"], ["1", "555", "78", "1002"]]]
        with self.assertRaises(base.ProbeFailure) as caught:
            self.run_observer(first + [[child(base_id=999)]])
        self.assertEqual(caught.exception.observation_evidence["status"], "FAIL")
        with self.assertRaises(base.ProbeFailure):
            self.run_observer(first + [[child(version=2)]])

        changed = parent()
        changed["decoded"] = dict(changed["decoded"], doc_id_source_col_id=17)
        with self.assertRaises(base.ProbeFailure):
            self.run_observer(first * 2, parents=(parent(), changed))

    def test_catalog_contradiction_is_failure_with_partial_raw_evidence(self):
        with self.assertRaises(base.ProbeFailure) as caught:
            self.run_observer(
                ([child()],),
                resolution_side_effect=(base.ProbeFailure("wrong persisted source"),))
        evidence = caught.exception.observation_evidence
        self.assertEqual(evidence["status"], "FAIL")
        self.assertEqual(evidence["samples"][0]["docword_child"]["rows"], [child()])
        self.assertIn("catalog", evidence["samples"][0])

    def test_bound_catalog_base_and_source_must_match_parent(self):
        answers = ([child()], [["1001", "102"], ["1002", "103"]],
                   [["1", "555", "77", "1001"], ["1", "555", "78", "1002"]])
        wrong_base = replace_resolution(base_table_id=999)
        wrong_source = replace_resolution(doc_id_column_id=17)
        for wrong in (wrong_base, wrong_source):
            with self.subTest(wrong=wrong), self.assertRaises(base.ProbeFailure):
                self.run_observer(answers, resolution_side_effect=(wrong,))

    def test_status_precheck_precedes_missing_child_id(self):
        for status, error_type in ((27, base.CoverageBoundary), (99, base.ProbeFailure)):
            changed = parent()
            changed["captured"]["metadata"]["status"] = status
            changed["decoded"]["fts_doc_word_task_id"] = 0
            changed["decoded"]["dependency_count"] = 1
            with self.subTest(status=status), self.assertRaises(error_type):
                self.run_observer((), parents=(changed,))

        changed = parent()
        changed["captured"]["metadata"]["status"] = 27
        changed["decoded"]["rowkey_doc_aux_table_id"] = 999
        with self.assertRaises(base.ProbeFailure):
            self.run_observer((), parents=(changed,))

        prepare = parent()
        prepare["captured"]["metadata"]["status"] = 0
        prepare["decoded"]["rowkey_doc_task_submitted"] = False
        prepare["decoded"]["doc_rowkey_task_submitted"] = False
        prepare["decoded"]["fts_doc_word_task_id"] = 0
        prepare["decoded"]["dependency_count"] = 1
        with self.assertRaises(base.CoverageBoundary):
            self.run_observer((), parents=(prepare,))

        wait_aux = parent()
        wait_aux["decoded"]["rowkey_doc_task_submitted"] = False
        wait_aux["decoded"]["doc_rowkey_task_submitted"] = False
        with self.assertRaises(base.ProbeFailure):
            self.run_observer((), parents=(wait_aux,))

    def test_sql_errors_deadline_and_explicit_unavailable_are_not_conflated(self):
        with self.assertRaises(base.ProbeFailure) as caught:
            self.run_observer((base.ProbeFailure("child SQL denied"),))
        self.assertEqual(caught.exception.observation_evidence["status"], "FAIL")
        self.assertEqual(caught.exception.observation_evidence["samples"][0]
                         ["docword_child"]["error_type"], "ProbeFailure")

        with self.assertRaises(base.ProbeFailure):
            self.run_observer(([child()], base.ProbeFailure("tablet SQL denied")))

        def catalog_transport(recording_runner, *_args, **_kwargs):
            try:
                recording_runner.run("SELECT catalog transport")
            except base.ProbeFailure as exc:
                raise base.CoverageBoundary("catalog unavailable") from exc

        with self.assertRaises(base.ProbeFailure) as caught:
            self.run_observer(
                ([child()], base.ProbeFailure("catalog SQL denied")),
                catalog_side_effect=catalog_transport)
        catalog_reads = caught.exception.observation_evidence["samples"][0]["catalog_reads"]
        self.assertEqual(catalog_reads[0]["error_type"], "ProbeFailure")

        with self.assertRaises(base.ProbeFailure) as caught:
            self.run_observer(([child()], [["1001", "102"], ["1002", "103"]],
                               [["1", "555", "77", "1001"],
                                ["1", "555", "78", "1002"]]),
                              max_sql_calls=1)
        self.assertIn("call bound exceeded", str(caught.exception))

        times = iter((0.0, 2.0))
        with self.assertRaises(base.ProbeFailure) as caught:
            self.run_observer((), overall_timeout=1.0, clock=lambda: next(times))
        self.assertIn("deadline exhausted", str(caught.exception))

        first = ([child()], [["1001", "102"], ["1002", "103"]],
                 [["1", "555", "77", "1001"], ["1", "555", "78", "1002"]])
        with self.assertRaises(base.CoverageBoundary):
            self.run_observer(first + ([],))

    def test_source_contract_and_bounded_runner_are_required(self):
        invalid_sources = (
            source_evidence(decoder_source_commit="3" * 40),
            source_evidence(server_source_commit="1" * 64),
            source_evidence(server_source_commit="1" * 39),
            source_evidence(caller_verified_same_source=False),
            source_evidence(verification_reference=""),
        )
        for source in invalid_sources:
            with self.subTest(source=source), self.assertRaises(ValueError):
                observer.observe_native_copy_window(FakeRunner(()), request(source_evidence=source))
        self.assertEqual(source_evidence().server_source_commit, COMMIT)

    def test_sql_and_physical_parsers_fail_closed(self):
        self.assertIn("ORDER BY table_id,tablet_id", observer.tablet_mapping_sql(102, 103))
        mapping = observer.parse_tablet_mapping(
            [["1001", "102"], ["1002", "103"]], 102, 103)
        self.assertEqual(mapping, {102: (1001,), 103: (1002,)})
        hold = observer.parse_snapshot_hold(
            [["1", "555", "NULL", "1001"], ["1", "555", "78", "1002"]],
            555, mapping)
        self.assertEqual({row[3] for row in hold}, {1001, 1002})
        self.assertIsNone(hold[0][2])
        for rows in ([], [["1001", "102"], ["1001", "103"]]):
            with self.subTest(rows=rows), self.assertRaises(
                    (base.CoverageBoundary, base.ProbeFailure)):
                observer.parse_tablet_mapping(rows, 102, 103)
        with self.assertRaises(base.CoverageBoundary):
            observer.parse_snapshot_hold([["1", "555", "77", "1001"]], 555, mapping)
        with self.assertRaises(base.ProbeFailure):
            observer.parse_snapshot_hold([["2", "555", "77", "1001"]], 555, mapping)



if __name__ == "__main__":
    unittest.main()
