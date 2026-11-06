"""Mock-only harness tests; they are not live MATCH calibration evidence."""

import importlib.util
from decimal import Decimal
from pathlib import Path
import stat
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location(
    "functional_match_calibration_probe", HERE / "functional_match_calibration_probe.py")
probe = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = probe
SPEC.loader.exec_module(probe)


def plan(table="functional_signed", index="fta", field="a", functional=True,
         token="alpha"):
    marker = ", has_functional_lookup=true" if functional else ""
    return [[line] for line in [
        "===============================================================",
        "|ID|OPERATOR             |NAME                      |EST.ROWS|EST.TIME(us)|",
        "-----------------------------------------------------------------",
        f"|1 |└─TEXT RETRIEVAL SCAN|{table}({index})|300     |26          |",
        "=================================================================",
        "Outputs & filters:",
        "-------------------------------------",
        f"  1 - output([{table}.id]), filter(nil), rowset=16",
        f"      calc_relevance=true, match_expr(MATCH({table}.{field}) "
        f"AGAINST('{token}')){marker}",
    ]]


def es_plan(table="functional_signed", index="some_es_index", fields=("a", "b"),
            score_type="best_fields"):
    field_sql = ",".join(f"{table}.{field}^1" for field in fields)
    return [[line] for line in [
        "===============================================================",
        "|ID|OPERATOR             |NAME                              |EST.ROWS|EST.TIME(us)|",
        "-----------------------------------------------------------------",
        f"|3 |\u2514\u2500TEXT RETRIEVAL SCAN|{table}({index})|300     |26          |",
        "=================================================================",
        "Outputs & filters:",
        "-------------------------------------",
        f"  3 - output([{table}.id]), filter(nil), rowset=16",
        f"      match_expr(MATCH({field_sql}, 'alpha beta', "
        f"'operator=or;type={score_type};boost=1'))",
    ]]


class RecordingClient:
    def __init__(self, answers=None, fail_create=False, fail_drop=False):
        self.answers = list(answers or [])
        self.sql = []
        self.fail_create = fail_create
        self.fail_drop = fail_drop

    def run(self, sql):
        self.sql.append(sql)
        if self.fail_create and sql.startswith("CREATE DATABASE"):
            raise probe.base.ProbeFailure("collision")
        if self.fail_drop and sql.startswith("DROP DATABASE"):
            raise probe.base.ProbeFailure("cleanup")
        return self.answers.pop(0) if self.answers else []


class MatrixClient:
    def __init__(self, corrupt_ordinary=False, corrupt_es=False):
        self.state = probe.fixture(probe.SIGNED)
        self.sql = []
        self.corrupt_ordinary = corrupt_ordinary
        self.corrupt_es = corrupt_es

    class _Session:
        def __init__(self, owner):
            self.owner = owner

        def execute(self, sql):
            self.owner.sql.append(sql)
            return []

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    def session(self):
        return self._Session(self)

    @staticmethod
    def score(row, field, tokens):
        words = getattr(row, field).split()
        occurrences = sum(words.count(token) for token in tokens)
        return Decimal(occurrences) + Decimal(len(words)) / Decimal(100)

    def score_rows(self, fields, tokens, score_type=None):
        rows = []
        for row in sorted(self.state.values(), key=lambda item: item.key):
            scores = [self.score(row, field, tokens) for field in fields]
            present = [score for score in scores if score >= Decimal(1)]
            if not present:
                continue
            if score_type == "best_fields":
                output = [max(present)]
            elif score_type == "most_fields":
                output = [sum(present, Decimal(0))]
            else:
                output = scores
            rows.append([str(row.key), *(str(value) for value in output)])
        return rows

    def run(self, sql):
        self.sql.append(sql)
        inner = sql[len("EXPLAIN "):] if sql.startswith("EXPLAIN ") else sql
        if sql.startswith("EXPLAIN "):
            if "SCORE()" in inner:
                fields = ("a", "b") if "MATCH(a^1,b^1" in inner else \
                    (("a",) if "MATCH(a^1" in inner else ("b",))
                score_type = "best_fields" if "type=best_fields" in inner else "most_fields"
                return es_plan(fields=fields, score_type=score_type)
            index = "fta" if "INDEX(functional_signed fta)" in inner else "ftb"
            field = "a" if index == "fta" else "b"
            token = "alpha" if field == "a" else "beta"
            functional = "MATCH(a) AGAINST('alpha') AND MATCH(b)" in inner
            return plan(index=index, field=field, functional=functional, token=token)
        if inner.startswith("CREATE TABLE"):
            return []
        if inner.startswith("SELECT CAST(id AS CHAR),a,b"):
            return [[str(row.key), row.a, row.b]
                    for row in sorted(self.state.values(), key=lambda item: item.key)]
        if "SCORE()" in inner:
            fields = ("a", "b") if "MATCH(a^1,b^1" in inner else \
                (("a",) if "MATCH(a^1" in inner else ("b",))
            score_type = "best_fields" if "type=best_fields" in inner else "most_fields"
            rows = self.score_rows(fields, {"alpha", "beta"},
                                   score_type if len(fields) == 2 else None)
            if self.corrupt_es and len(fields) == 2:
                rows[0][1] = str(Decimal(rows[0][1]) + Decimal("0.0001"))
            return rows
        if "CAST(MATCH(a)" in inner and "CAST(MATCH(b)" in inner:
            rows = self.score_rows(("a", "b"), {"alpha", "beta"})
            # Dual ordinary membership requires alpha in A and beta in B.
            rows = [row for row in rows if "alpha" in self.state[int(row[0])].a.split()
                    and "beta" in self.state[int(row[0])].b.split()]
            if self.corrupt_ordinary:
                replacement = next(row[1] for row in rows[1:] if row[1] != rows[0][1])
                rows[0][1] = replacement
            return rows
        if "CAST(MATCH(a)" in inner:
            return self.score_rows(("a",), {"alpha"})
        if "CAST(MATCH(b)" in inner:
            return self.score_rows(("b",), {"beta"})
        return []


class FixtureTests(unittest.TestCase):
    def test_boundaries_and_both_main_sets_exceed_256(self):
        for scenario in (probe.SIGNED, probe.UNSIGNED):
            state = probe.fixture(scenario)
            self.assertEqual(len(state), 406)
            self.assertTrue(set(scenario.boundary_keys).issubset(state))
            self.assertGreater(len(probe.expected_ids(state, "a", {probe.TOKEN_A})), 256)
            self.assertGreater(len(probe.expected_ids(state, "b", {probe.TOKEN_B})), 256)
            self.assertTrue(all(token.isascii() and token.isalpha()
                                for row in state.values()
                                for text in (row.a, row.b) for token in text.split()))

    def test_expected_membership_is_independent_of_results(self):
        state = {1: probe.Doc(1, "alpha atlas", "delta dune"),
                 2: probe.Doc(2, "gamma grove", "beta birch"),
                 3: probe.Doc(3, "beta bronze", "alpha azure")}
        self.assertEqual(probe.expected_ids(state, "a", {"alpha"}), [1])
        self.assertEqual(probe.expected_ids(state, "b", {"beta"}), [2])
        self.assertEqual(probe.expected_ids(state, "a", {"alpha", "beta"}), [1, 3])


class ScoreValidationTests(unittest.TestCase):
    def test_exact_members_duplicates_and_finite_scores(self):
        parsed = probe.parse_score_rows([["-1", "0.25"], ["2", "1.5"]], [-1, 2], 1)
        self.assertEqual(parsed[2], (Decimal("1.5"),))
        bad = (
            ([['1', '1']], [2]),
            ([['1', '1'], ['1', '1']], [1, 1]),
            ([['+1', '1']], [1]),
            ([['1', 'NaN']], [1]),
            ([['1', 'Infinity']], [1]),
            ([['1', '0']], [1]),
            ([['1']], [1]),
        )
        for rows, expected in bad:
            with self.subTest(rows=rows), self.assertRaises(probe.base.ProbeFailure):
                probe.parse_score_rows(rows, expected, 1)

    def test_score_comparison_is_exact_not_epsilon(self):
        left = probe.parse_score_rows([["1", "0.3000000000000000"]], [1], 1)[1][0]
        right = probe.parse_score_rows([["1", "0.3000000000000001"]], [1], 1)[1][0]
        self.assertNotEqual(left, right)


class PlanTests(unittest.TestCase):
    def test_selected_operator_and_local_functional_evidence(self):
        result = probe.parse_selected_plan(
            plan(), "functional_signed", "fta", "a", ("a",), True,
            query_token="alpha")
        self.assertEqual(result["operator_id"], "1")
        self.assertFalse(result["internal_child_identity_verified"])

    def test_hint_echo_and_other_operator_cannot_spoof_selected_details(self):
        rows = plan(functional=False)
        rows.extend([["  9 - output([hint fta has_functional_lookup=true])"],
                     ["      calc_relevance=true, match_expr(MATCH(functional_signed.a))"]])
        with self.assertRaises(probe.CalibrationUnsupported):
            probe.parse_selected_plan(
                rows, "functional_signed", "fta", "a", ("a",), True,
                query_token="alpha")

    def test_wrong_index_field_or_malformed_plan_is_boundary(self):
        cases = [
            (plan(index="ftb"), "fta", "a"),
            (plan(field="b"), "fta", "a"),
            ([['not a plan']], "fta", "a"),
            ([], "fta", "a"),
        ]
        for rows, index, field in cases:
            with self.subTest(rows=rows[:1]), self.assertRaises(probe.CalibrationUnsupported):
                probe.parse_selected_plan(
                    rows, "functional_signed", index, field, (field,), True,
                    query_token="alpha")

    def test_es_uses_local_full_expression_without_ordinary_only_markers(self):
        result = probe.parse_selected_plan(
            es_plan(), "functional_signed", "fta", "a", ("a", "b"), False,
            "es", es_score_type="best_fields")
        self.assertEqual(result["calc_relevance"], "not_printed_for_es")
        self.assertFalse(result["selected_index_identity_verified"])
        with self.assertRaises(probe.CalibrationUnsupported):
            probe.parse_selected_plan(
                es_plan(score_type="most_fields"), "functional_signed", "fta", "a",
                ("a", "b"), False, "es", es_score_type="best_fields")

    def test_strict_expression_rejects_false_positive_variants(self):
        ordinary_bad = plan(token="beta")
        with self.assertRaises(probe.CalibrationUnsupported):
            probe.parse_selected_plan(
                ordinary_bad, "functional_signed", "fta", "a", ("a",), True,
                query_token="alpha")
        for expr in (
                "MATCH(functional_signed.a^1,functional_signed.b^1,'alpha beta',"
                "'operator=or;type=best_fields;boost=10')",
                "MATCH(functional_signed.a^1,functional_signed.b^1,'alpha beta',"
                "'operator=and;type=best_fields;boost=1')",
                "MATCH(functional_signed.a^1,functional_signed.b^1,"
                "functional_signed.c^1,'alpha beta','operator=or;type=best_fields;boost=1')"):
            rows = es_plan()
            rows[-1] = [f"      match_expr({expr})"]
            with self.subTest(expr=expr), self.assertRaises(probe.CalibrationUnsupported):
                probe.parse_selected_plan(
                    rows, "functional_signed", "fta", "a", ("a", "b"), False,
                    "es", es_score_type="best_fields")


class ExecutionTests(unittest.TestCase):
    def test_explain_execute_explain_uses_exact_identical_sql(self):
        sql = probe.ordinary_dual_sql("fts_direct_pk_probe_0123456789abcdef",
                                      "functional_signed", "fta", 4)
        client = RecordingClient([plan(), [["1", "0.2", "0.3"]], plan()])
        result = probe.execute_case(
            client, sql, "functional_signed", "fta", "a", ("a",), True,
            lambda rows: {"rows": len(rows)}, query_token="alpha")
        self.assertEqual(client.sql, ["EXPLAIN " + sql, sql, "EXPLAIN " + sql])
        self.assertTrue(result["exact_sql_parity"])

    def test_sql_error_preserves_exact_sql_as_coverage_boundary(self):
        class Unsupported:
            def run(self, _sql):
                raise probe.base.ProbeFailure("syntax denied")
        sql = "SELECT exact_source_derived_sql"
        with self.assertRaises(probe.CalibrationUnsupported) as caught:
            probe.execute_case(Unsupported(), sql, "t", "fta", "a", ("a",), True,
                               lambda _rows: {}, query_token="alpha")
        self.assertIn(sql, str(caught.exception))
        self.assertIn("syntax denied", str(caught.exception))

    def test_malformed_plan_and_semantic_failure_preserve_sql(self):
        sql = "SELECT exact_candidate"
        malformed = RecordingClient([[['not a plan']]])
        with self.assertRaises(probe.CalibrationUnsupported) as caught:
            probe.execute_case(malformed, sql, "t", "fta", "a", ("a",), True,
                               lambda _rows: {}, query_token="alpha")
        self.assertIn(sql, str(caught.exception))
        semantic = RecordingClient([plan(), [["9", "0.2"]], plan()])
        with self.assertRaises(probe.base.ProbeFailure) as caught:
            probe.execute_case(
                semantic, sql, "functional_signed", "fta", "a", ("a",), True,
                lambda rows: probe.parse_score_rows(rows, [1], 1),
                query_token="alpha")
        self.assertIn(sql, str(caught.exception))
        self.assertIn("raw_rows_first_20", str(caught.exception))

    def test_transport_timeout_is_failure_not_unsupported_boundary(self):
        class Timeout:
            def run(self, _sql):
                raise probe.base.ProbeFailure("obclient command timed out")
        with self.assertRaises(probe.base.ProbeFailure) as caught:
            probe.execute_case(
                Timeout(), "SELECT exact", "t", "fta", "a", ("a",), True,
                lambda _rows: {}, query_token="alpha")
        self.assertNotIsInstance(caught.exception, probe.CalibrationUnsupported)

    def test_deadline_and_call_count_are_hard_bounds(self):
        client = RecordingClient()
        times = iter((0.0, 2.0))
        runner = probe.DeadlineRunner(client, 1, clock=lambda: next(times))
        with self.assertRaises(probe.base.ProbeFailure):
            runner.run("SELECT never_sent")
        self.assertEqual(client.sql, [])
        runner = probe.DeadlineRunner(client, 10, clock=lambda: 0.0, max_calls=1)
        runner.run("SELECT once")
        with self.assertRaises(probe.base.ProbeFailure):
            runner.run("SELECT twice")

    def test_bulk_insert_timeout_covers_blocked_stdin_write(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "never-read.py"
            executable.write_text(
                "#!/usr/bin/env python3\nimport time\ntime.sleep(60)\n")
            executable.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
            client = probe.Client(executable, "127.0.0.1", 2881, "root", 1)
            runner = probe.DeadlineRunner(client, 0.1)
            started = time.monotonic()
            with self.assertRaises(probe.base.ProbeFailure) as caught:
                runner.execute_insert("INSERT INTO t VALUES ('" + "x" * 200000 + "')")
            elapsed = time.monotonic() - started
            self.assertIn("timed out", str(caught.exception))
            self.assertLess(elapsed, 2.0)
            self.assertEqual(runner.dispatched_calls, 1)


class MatrixTests(unittest.TestCase):
    DB = "fts_direct_pk_probe_0123456789abcdef"

    def test_complete_matrix_checks_both_directions_and_es_aggregates(self):
        evidence = []
        result = probe.run_table(MatrixClient(), self.DB, probe.SIGNED, evidence)
        self.assertEqual(len(result["ordinary"]["dual"]), 4)
        self.assertEqual(set(result["es"]), {"best_fields", "most_fields"})
        self.assertEqual(len(evidence), 12)
        self.assertTrue(all(case["stage"] == "complete" for case in evidence))

    def test_wrong_pk_score_and_es_aggregate_are_rejected_with_evidence(self):
        for client, expected_text in ((MatrixClient(corrupt_ordinary=True), "aligned"),
                                      (MatrixClient(corrupt_es=True), "calibration mismatch")):
            evidence = []
            with self.subTest(expected=expected_text):
                with self.assertRaises(probe.base.ProbeFailure) as caught:
                    probe.run_table(client, self.DB, probe.SIGNED, evidence)
                self.assertIn(expected_text, str(caught.exception))
                self.assertTrue(evidence)
                self.assertIn("error", evidence[-1])
                self.assertIn("raw_rows", evidence[-1]["runtime"])


class ProbeTests(unittest.TestCase):
    def run_mocked(self, client):
        with patch.object(probe, "run_table", return_value={"mock_only": True}), \
                patch.object(probe, "verify_legacy_catalog"):
            return probe.run_probe(client, "legacy", "0123456789abcdef")

    def test_owned_database_cleanup_and_collision_safety(self):
        client = RecordingClient()
        report = self.run_mocked(client)
        self.assertEqual(report["status"], "SCOPED_PASS")
        self.assertEqual(client.sql[-1],
                         "DROP DATABASE `fts_direct_pk_probe_0123456789abcdef`")
        collision = RecordingClient(fail_create=True)
        report = self.run_mocked(collision)
        self.assertFalse(report["cleanup"]["attempted"])
        self.assertFalse(any(sql.startswith("DROP") for sql in collision.sql))

    def test_cleanup_failure_and_unsupported_are_fail_closed(self):
        self.assertEqual(self.run_mocked(RecordingClient(fail_drop=True))["status"], "FAIL")
        with patch.object(probe, "run_table",
                          side_effect=probe.CalibrationUnsupported("bad plan; sql=SELECT x")):
            report = probe.run_probe(RecordingClient(), "legacy", "0123456789abcdef")
        self.assertEqual(report["status"], "COVERAGE_BOUNDARY")
        self.assertIn("sql=SELECT x", report["error"])

    def test_partial_case_evidence_survives_failure_and_cleanup_failure(self):
        client = RecordingClient(fail_drop=True)
        def fail(_runner, _db, _scenario, cases):
            cases.append({"sql": "SELECT failing", "stage": "runtime",
                          "runtime": {"raw_rows": [["raw"]]}})
            raise probe.base.ProbeFailure("engine internal error")
        with patch.object(probe, "run_table", side_effect=fail):
            report = probe.run_probe(client, "legacy", "0123456789abcdef")
        self.assertEqual(report["status"], "FAIL")
        self.assertEqual(report["tables"][0]["cases"][0]["sql"], "SELECT failing")
        self.assertFalse(report["cleanup"]["passed"])

    def test_create_deadline_without_ack_never_drops_database(self):
        client = RecordingClient()
        times = iter((0.0, 2.0))
        report = probe.run_probe(
            client, "legacy", "0123456789abcdef", overall_timeout=1,
            clock=lambda: next(times))
        self.assertEqual(report["status"], "FAIL")
        self.assertFalse(report["cleanup"]["attempted"])
        self.assertTrue(report["cleanup"]["passed"])
        self.assertEqual(report["cleanup"]["state"], "not_created")
        self.assertEqual(client.sql, [])

    def test_dispatched_create_timeout_has_unknown_cleanup_without_drop(self):
        class TimedOut(RecordingClient):
            def run(self, sql):
                self.sql.append(sql)
                raise probe.base.ProbeFailure("obclient command timed out")
        client = TimedOut()
        report = probe.run_probe(client, "legacy", "0123456789abcdef")
        self.assertEqual(report["status"], "FAIL")
        self.assertFalse(report["cleanup"]["attempted"])
        self.assertIsNone(report["cleanup"]["passed"])
        self.assertEqual(report["cleanup"]["state"], "unknown")
        self.assertEqual(len(client.sql), 1)
        self.assertTrue(client.sql[0].startswith("CREATE DATABASE"))

    def test_nonlegacy_mode_has_no_side_effect(self):
        client = RecordingClient()
        with self.assertRaises(ValueError):
            probe.run_probe(client, "direct")
        self.assertEqual(client.sql, [])

    def test_catalog_failure_keeps_completed_query_evidence_and_cleans_owned_db(self):
        def fail_catalog(_runner, _db, _table, evidence):
            evidence.update(status="FAIL", queries=[{"sql": "SELECT catalog", "rows": []}])
            raise probe.base.ProbeFailure("wrong generated source")
        client = RecordingClient()
        with patch.object(probe, "run_table", return_value={"ordinary": {"mock_only": True}}), \
                patch.object(probe, "verify_legacy_catalog", side_effect=fail_catalog):
            report = probe.run_probe(client, "legacy", "0123456789abcdef")
        self.assertEqual(report["status"], "FAIL")
        self.assertTrue(report["tables"][0]["ordinary"]["mock_only"])
        self.assertEqual(report["tables"][0]["catalog"]["queries"][0]["rows"], [])
        self.assertTrue(report["cleanup"]["passed"])


class CatalogIntegrationTests(unittest.TestCase):
    @staticmethod
    def answers(swap_words=False):
        # Reuse the explicitly synthetic SS fixture, never an invented live result.
        fixtures = probe._load_sibling(
            "test_multi_fts_family_catalog", HERE / "test_multi_fts_family_catalog.py")
        base_row, columns, auxiliaries, _show, _expected = fixtures.fixture("SS")
        table = probe.SIGNED.table
        names = {"body_s": "a", "body_n": "b"}
        for column in columns:
            column["name"] = names.get(column["name"], column["name"])
            if "cur_default_value_hex" in column:
                expr = bytes.fromhex(column["cur_default_value_hex"]).decode()
                for old, new in names.items():
                    expr = expr.replace(f"`{old}`", f"`{new}`")
                column["cur_default_value_hex"] = expr.encode().hex()
        aux_rows = []
        for auxiliary in auxiliaries:
            auxiliary["name"] = auxiliary["name"].replace("_s1", "_fta").replace("_s2", "_ftb")
            if swap_words and auxiliary["index_type"] in {13, 14}:
                word = next(col for col in auxiliary["columns"] if col["flags"] & probe.base.WORD_FLAG)
                word["id"] = 41 - word["id"]
            prefix = [str(auxiliary[key]) for key in
                      ("id", "name", "database_id", "data_table_id", "table_type",
                       "status", "index_type", "rowkey_column_num", "schema_version")]
            aux_rows.extend(prefix + fixtures.ReaderTests.column_row(col)
                            for col in auxiliary["columns"])
            if not auxiliary["columns"]:
                aux_rows.append(prefix + ["NULL"] * 11)
        return [
            [[str(base_row["id"]), str(base_row["database_id"]), table, "0", "1"]],
            [fixtures.ReaderTests.column_row(col) + [col.get("cur_default_value_hex", "NULL")]
             for col in columns],
            aux_rows,
            [list(fixtures.show_row(table, "fta", 1, "a")),
             list(fixtures.show_row(table, "ftb", 1, "b"))],
        ]

    def test_real_reader_and_resolver_bind_both_mock_sequence_families(self):
        client = RecordingClient(self.answers())
        evidence = {}
        probe.verify_legacy_catalog(client, "probe_db", probe.SIGNED.table, evidence)
        self.assertEqual(evidence["status"], "PASS")
        self.assertEqual(len(evidence["queries"]), 4)
        families = evidence["resolution"]["families"]
        self.assertEqual([(f["logical_name"], f["kind"], f["user_source_columns"]) for f in families],
                         [("fta", "sequence", ("a",)), ("ftb", "sequence", ("b",))])
        self.assertIn("cur_default_value_hex", evidence["snapshot"]["base_columns"][-1])

    def test_swapped_words_fail_and_preserve_raw_catalog(self):
        evidence = {}
        with self.assertRaises(probe.base.ProbeFailure):
            probe.verify_legacy_catalog(RecordingClient(self.answers(True)),
                                        "probe_db", probe.SIGNED.table, evidence)
        self.assertEqual(evidence["status"], "FAIL")
        self.assertEqual(len(evidence["queries"]), 4)
        self.assertIn("snapshot", evidence)
        self.assertNotIn("resolution", evidence)

    def test_catalog_timeout_is_failure_and_retains_dispatched_sql(self):
        class TimeoutClient:
            def run(self, _sql):
                raise probe.base.ProbeFailure("overall deadline exhausted")
        evidence = {}
        with self.assertRaises(probe.base.ProbeFailure):
            probe.verify_legacy_catalog(TimeoutClient(), "probe_db", probe.SIGNED.table, evidence)
        self.assertEqual(evidence["status"], "FAIL")
        self.assertEqual(len(evidence["queries"]), 1)
        self.assertIn("SELECT", evidence["queries"][0]["sql"])


if __name__ == "__main__":
    unittest.main()
