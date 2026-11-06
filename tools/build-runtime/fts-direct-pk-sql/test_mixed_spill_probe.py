"""Mock-only tests; they do not claim a live spill or mixed-route execution."""

from decimal import Decimal
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("mixed_spill_probe", HERE / "mixed_spill_probe.py")
probe = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = probe
SPEC.loader.exec_module(probe)


TRACE = "YB427F000001-00065F6EE6464EB0-0-a"


def plan(*, rowset=4, outer_sort=False):
    operators = [
        "|ID|OPERATOR             |NAME                         |EST.ROWS|EST.TIME(us)|",
        "--------------------------------------------------------------------------",
    ]
    if outer_sort:
        operators.append("|0 |SORT                 |                             |2       |1           |")
    operators.append(
        "|3 |└─TEXT RETRIEVAL SCAN|functional_signed(fta)|2       |26          |"
    )
    return [[line] for line in [
        "==========================================================================",
        *operators,
        "==========================================================================",
        "Outputs & filters:",
        "-------------------------------------",
        f"  3 - output([functional_signed.id]), filter(nil), rowset={rowset}",
        "      match_expr(MATCH(functional_signed.a^1,functional_signed.b^1, "
        "'alpha beta', 'operator=or;type=best_fields;boost=1'))",
    ]]


class Session:
    def __init__(self, owner):
        self.owner = owner

    def execute(self, sql):
        self.owner.sql.append(sql)
        return self.owner.rows

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None


class SessionClient:
    def __init__(self, rows):
        self.rows = rows
        self.sql = []

    def session(self):
        return Session(self)

    def run(self, sql):
        self.sql.append(sql)
        return []


class FramingAndResultTests(unittest.TestCase):
    def test_target_and_last_trace_are_one_execute_before_auto_sentinel(self):
        expected = {1: Decimal("2.5"), 2: Decimal("1.25")}
        client = SessionClient([["2", "1.25"], ["1", "2.5"],
                                [probe.TRACE_TAG, TRACE]])
        runner = probe.BoundedRunner(client, 10, max_calls=1)
        result = probe.execute_tagged(runner, probe.target_sql("spill_db"), expected)
        self.assertEqual(result["trace_id"], TRACE)
        self.assertEqual(len(client.sql), 1)
        self.assertRegex(client.sql[0],
                         r"\)\s*;\nSELECT 'mixed_spill_trace_v1',last_trace_id\(\)$")
        self.assertNotIn("ORDER BY", client.sql[0].upper())

    def test_wrong_trace_is_failure(self):
        with self.assertRaises(probe.base.ProbeFailure):
            probe.parse_tagged_result([["1", "2.5"], [probe.TRACE_TAG, "not-a-trace"]],
                                      {1: Decimal("2.5")})

    def test_score_mismatch_is_failure(self):
        with self.assertRaises(probe.base.ProbeFailure):
            probe.parse_tagged_result([["1", "2.6"], [probe.TRACE_TAG, TRACE]],
                                      {1: Decimal("2.5")})

    def test_rank_is_score_desc_then_pk(self):
        parsed = probe.parse_tagged_result(
            [["2", "1"], ["1", "1"], [probe.TRACE_TAG, TRACE]],
            {1: Decimal(1), 2: Decimal(1)})
        self.assertEqual(parsed["ranked"], [["1", "1", 1], ["2", "1", 2]])


class PlanTests(unittest.TestCase):
    def test_effective_rowsets_four_is_required(self):
        self.assertEqual(probe.validate_mixed_plan(plan())["effective_rowsets"], 4)
        with self.assertRaises(probe.SpillBoundary):
            probe.validate_mixed_plan(plan(rowset=16))

    def test_visible_outer_sort_is_boundary(self):
        with self.assertRaises(probe.SpillBoundary):
            probe.validate_mixed_plan(plan(outer_sort=True))


class LogWindowTests(unittest.TestCase):
    def test_rotation_reads_held_old_inode_and_new_main_file(self):
        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw)
            log = base / "log"
            log.mkdir()
            current = log / "seekdb.log"
            current.write_text("before\n", encoding="utf-8")
            window = probe.LogWindow(base).open()
            try:
                rotated = log / "seekdb.log.1"
                current.rename(rotated)
                with rotated.open("a", encoding="utf-8") as stream:
                    stream.write(f"[{TRACE}] dump sort file rows=5 file_size=9\n")
                current.write_text("new-file\n", encoding="utf-8")
                lines = window.read()
            finally:
                window.close()
            evidence = probe.find_dump(lines, TRACE)
            self.assertEqual(evidence["records"][0]["rows"], 5)

    def test_truncation_is_boundary(self):
        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw)
            log = base / "log"
            log.mkdir()
            current = log / "seekdb.log"
            current.write_text("existing bytes\n", encoding="utf-8")
            window = probe.LogWindow(base).open()
            try:
                current.write_text("", encoding="utf-8")
                with self.assertRaises(probe.SpillBoundary):
                    window.read()
            finally:
                window.close()

    def test_unique_initial_eight_plus_new_ninth_inode_is_boundary(self):
        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw)
            log = base / "log"
            log.mkdir()
            for number in range(8):
                (log / ("seekdb.log" if number == 0 else f"seekdb.log.{number}")) \
                    .write_text(f"initial-{number}\n", encoding="utf-8")
            window = probe.LogWindow(base).open()
            try:
                (log / "seekdb.log.8").write_text("new ninth inode\n", encoding="utf-8")
                with self.assertRaises(probe.SpillBoundary):
                    window.read()
            finally:
                window.close()

    def test_wrong_trace_or_zero_rows_is_not_a_dump(self):
        lines = [f"[{TRACE}] dump sort file rows=0 file_size=0",
                 "[Y1-1-1-1] dump sort file rows=7 file_size=9",
                 f"[{TRACE}f] dump sort file rows=7 file_size=9"]
        with self.assertRaises(probe.SpillBoundary):
            probe.find_dump(lines, TRACE)


class RestoreTests(unittest.TestCase):
    class FailingClient:
        def run(self, sql):
            raise probe.base.ProbeFailure("restore rejected")

    def test_restore_failure_is_reported_and_both_restores_are_attempted(self):
        state = probe.EventState(246, "EN_SORT_IMPL_FORCE_DO_DUMP", 0, 0, 0, 0)
        result = probe.restore_mutations(self.FailingClient(), state, "WARN", 5)
        self.assertFalse(result["passed"])
        self.assertEqual(len(result["errors"]), 2)
        self.assertTrue(result["errors"][0].startswith("event:"))
        self.assertTrue(result["errors"][1].startswith("syslog:"))

    def test_restore_sql_preserves_nondefault_mutable_fields(self):
        state = probe.EventState(246, "EN_SORT_IMPL_FORCE_DO_DUMP", 7, -64, 3, 9)
        self.assertEqual(
            probe._event_sql(state),
            "ALTER SYSTEM SET_TP tp_no=246,error_code=64,frequency=7,match=9,occur=3")

    def test_full_probe_initial_restore_failure_retry_success_stays_failure(self):
        class Client:
            def __init__(self):
                self.rows = []
                self.sql = []

            def run(self, _sql):
                return []

            def session(self):
                return Session(self)

        class Window:
            def __init__(self, _base):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def read(self):
                return [f"[{TRACE}] dump sort file rows=5 file_size=9"]

        qualification = probe.RuntimeQualification(
            "a" * 40, "/tmp/seekdb", "b" * 64, (1, 2, 3, 4, 5),
            123, 456, "/tmp/instance")
        selected_refs = [
            {"name": "functional_signed(fta)"},
            {"name": "functional_signed(ftb)"},
        ]
        result = {"trace_id": TRACE, "scores": {"1": "2"},
                  "ranked": [["1", "2", 1]], "raw_rows": []}
        restores = [
            {"attempted": True, "passed": False, "errors": ["event:first"],
             "observed": {"syslog_level": "WARN"}},
            {"attempted": True, "passed": True, "errors": [],
             "observed": {"event": {"error_code": 0}, "syslog_level": "WARN"}},
        ]
        with patch.object(probe, "verify_qualified_process"), \
                patch.object(probe, "verify_engine_revision", return_value="build-" + "a" * 40), \
                patch.object(probe, "verify_synchronous_logging", return_value="False"), \
                patch.object(probe, "verify_catalog", return_value={}), \
                patch.object(probe.functional, "parse_selected_plan", side_effect=selected_refs), \
                patch.object(probe, "expected_es_scores", return_value={1: Decimal(2)}), \
                patch.object(probe, "validate_mixed_plan",
                             return_value={"fingerprint": ["mixed"]}), \
                patch.object(probe, "read_syslog_level", return_value="WARN"), \
                patch.object(probe, "read_event", return_value=probe.event_off()), \
                patch.object(probe, "set_syslog"), patch.object(probe, "set_event"), \
                patch.object(probe, "execute_tagged", side_effect=[dict(result), dict(result)]), \
                patch.object(probe, "LogWindow", Window), \
                patch.object(probe, "find_dump", return_value={"records": [{"rows": 5}]}), \
                patch.object(probe, "restore_mutations", side_effect=restores):
            report = probe.run_probe(
                Client(), Path("/tmp/instance"), qualification,
                token="a1b2c3d4e5f60718")
        self.assertEqual(report["status"], "FAIL")
        self.assertEqual([item["phase"] for item in report["restoration"]["attempts"]],
                         ["initial", "retry"])
        self.assertFalse(report["restoration"]["attempts"][0]["passed"])
        self.assertTrue(report["restoration"]["attempts"][1]["passed"])
        self.assertTrue(report["restoration"]["final_restored"])
        self.assertEqual(report["restoration"]["final_state"], restores[1]["observed"])


class QualificationTests(unittest.TestCase):
    class Rows:
        def __init__(self, rows):
            self.rows = rows

        def run(self, _sql):
            return self.rows

    def test_engine_version_must_bind_full_source_sha(self):
        sha = "a" * 40
        runner = probe.BoundedRunner(self.Rows([[f"seekdb build-1-{sha}"]]), 5, max_calls=1)
        self.assertIn(sha, probe.verify_engine_revision(runner, sha))
        with self.assertRaises(probe.SpillBoundary):
            probe.verify_engine_revision(
                probe.BoundedRunner(self.Rows([["seekdb build-other"]]), 5, max_calls=1), sha)

    def test_missing_event_is_boundary_but_malformed_event_is_failure(self):
        with self.assertRaises(probe.SpillBoundary):
            probe.read_event(probe.BoundedRunner(self.Rows([]), 5, max_calls=1))
        malformed = [["246", "WRONG_EVENT", "0", "0", "0", "0"]]
        with self.assertRaises(probe.base.ProbeFailure):
            probe.read_event(probe.BoundedRunner(self.Rows(malformed), 5, max_calls=1))

    def test_async_logging_must_be_disabled(self):
        runner = probe.BoundedRunner(
            self.Rows([["enable_async_syslog", "False"]]), 5, max_calls=1)
        self.assertEqual(probe.verify_synchronous_logging(runner), "False")
        with self.assertRaises(probe.SpillBoundary):
            probe.verify_synchronous_logging(probe.BoundedRunner(
                self.Rows([["enable_async_syslog", "True"]]), 5, max_calls=1))


class CatalogClassificationTests(unittest.TestCase):
    class ErrorRows:
        def __init__(self, message):
            self.message = message

        def run(self, _sql):
            raise probe.base.ProbeFailure(self.message)

    @staticmethod
    def wrapped_read(reader, _db, _table):
        try:
            reader.run("catalog sql")
        except Exception as exc:
            raise probe.base.CoverageBoundary("catalog unavailable") from exc

    def test_catalog_transport_error_is_failure_not_boundary(self):
        runner = probe.BoundedRunner(self.ErrorRows("command timed out"), 5, max_calls=1)
        with patch.object(probe.catalog, "read_multi_fts_catalog", self.wrapped_read), \
                self.assertRaises(probe.base.ProbeFailure) as caught:
            probe.verify_catalog(runner, "spill_db", {})
        self.assertNotIsInstance(caught.exception, probe.base.CoverageBoundary)

    def test_catalog_permission_is_actual_capability_boundary(self):
        runner = probe.BoundedRunner(self.ErrorRows("permission denied"), 5, max_calls=1)
        with patch.object(probe.catalog, "read_multi_fts_catalog", self.wrapped_read), \
                self.assertRaises(probe.SpillBoundary):
            probe.verify_catalog(runner, "spill_db", {})


class SqlShapeTests(unittest.TestCase):
    def test_fixture_orders_standalone_native_before_alter_legacy(self):
        statements, state = probe.fixture_sql("spill_db")
        self.assertTrue(statements[1].startswith("CREATE FULLTEXT INDEX `fta`"))
        self.assertTrue(statements[2].startswith("ALTER TABLE"))
        self.assertIn("ADD FULLTEXT INDEX `ftb`", statements[2])
        self.assertGreater(len(state), probe.ROWSETS)

    def test_target_has_only_approved_rowsets_hint_and_no_visible_sort_clause(self):
        sql = probe.target_sql("spill_db")
        self.assertIn("OPT_PARAM('ROWSETS_MAX_ROWS',4)", sql)
        for forbidden in ("ORDER BY", "DISTINCT", "GROUP BY", "WINDOW", "LIMIT"):
            self.assertNotIn(forbidden, sql.upper())


if __name__ == "__main__":
    unittest.main()
