"""Harness tests only: mocks never establish real seekdb correctness."""

import importlib.util
from copy import deepcopy
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("direct_pk_probe", HERE / "direct_pk_correctness_probe.py")
probe = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = probe
SPEC.loader.exec_module(probe)


class Answers:
    def __init__(self, answers):
        self.answers = iter(answers)

    def execute(self, _sql):
        return next(self.answers)


class RecordingClient:
    def __init__(self, fail_create=False, fail_drop=False):
        self.events = []
        self.fail_create = fail_create
        self.fail_drop = fail_drop
        self.sessions = []

    def run(self, sql):
        self.events.append(("fresh", sql))
        if self.fail_create and sql.startswith("CREATE DATABASE"):
            raise probe.ProbeFailure("already exists")
        if self.fail_drop and sql.startswith("DROP DATABASE"):
            raise probe.ProbeFailure("cleanup failed")
        return []

    def session(self):
        owner = self
        label = "session" + str(len(self.sessions))

        class RecordedSession:
            def execute(self, sql):
                owner.events.append((label, sql))
                return []

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                owner.events.append((label, "CLOSE"))

        session = RecordedSession()
        self.sessions.append(session)
        return session


class OracleTests(unittest.TestCase):
    def test_boundary_ids_are_exact_and_numerically_ordered(self):
        signed = probe.rows_sql(probe.initial_state(probe.SIGNED))
        unsigned = probe.rows_sql(probe.initial_state(probe.UNSIGNED))
        self.assertEqual([r[0] for r in signed], ["-9223372036854775808", "-1", "0", "9223372036854775807"])
        self.assertEqual([r[0] for r in unsigned], ["0", "9223372036854775807", "9223372036854775808", "18446744073709551615"])

    def test_replace_can_remove_two_distinct_conflicting_rows(self):
        state = {1: probe.Row(1, 11, "alpha"), 2: probe.Row(2, 22, "bravo"), 3: probe.Row(3, 33, "charlie")}
        probe.replace_row(state, probe.Row(1, 22, "delta"))
        self.assertEqual(probe.rows_sql(state), [["1", "22", "delta"], ["3", "33", "charlie"]])
        self.assertEqual(probe.expected_matches(state, "alpha"), [])
        self.assertEqual(probe.expected_matches(state, "bravo"), [])

    def test_odku_moves_key_without_leaving_old_posting(self):
        state = {0: probe.Row(0, 11, "alpha"), 2: probe.Row(2, 22, "bravo")}
        probe.odku_change_key(state, 22, probe.Row(2**64 - 1, 22, "charlie"))
        self.assertEqual(probe.rows_sql(state), [["0", "11", "alpha"], ["18446744073709551615", "22", "charlie"]])
        self.assertEqual(probe.expected_matches(state, "bravo"), [])

    def test_odku_invalid_setup_is_rejected(self):
        for conflict, newkey in [(99, 3), (11, 2)]:
            with self.subTest(conflict=conflict, newkey=newkey):
                with self.assertRaises(AssertionError):
                    probe.odku_change_key({1: probe.Row(1, 11, "alpha"), 2: probe.Row(2, 22, "bravo")}, conflict, probe.Row(newkey, conflict, "charlie"))

    def test_tokens_are_words_not_substrings(self):
        state = {0: probe.Row(0, 1, "alpha alphabeta"), -1: probe.Row(-1, 2, "alpha")}
        self.assertEqual(probe.expected_matches(state, "alpha"), ["-1", "0"])
        self.assertEqual(probe.expected_matches(state, "beta"), [])


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.state = {0: probe.Row(0, 11, "alpha")}
        self.base = [["0", "11", "alpha"]]
        self.db = probe.database_name("1234567890abcdef")

    def validate(self, answers, tokens=None):
        return probe.validate_state(Answers(answers), self.db, probe.SIGNED, self.state, tokens or {"alpha"})

    def test_positive_and_deleted_token(self):
        result = self.validate([self.base, [["0", "0.25"]], []], {"alpha", "ghost"})
        self.assertEqual(result["row_count"], 1)
        self.assertEqual(result["tokens"]["ghost"], [])

    def test_base_rows_must_match_independent_state(self):
        for actual in [[], [["1", "11", "alpha"]], [["0", "11", "changed"]], self.base * 2]:
            with self.subTest(actual=actual), self.assertRaises(probe.ProbeFailure):
                self.validate([actual])

    def test_match_duplicates_wrong_ids_and_missing_rows_rejected(self):
        for actual in [[], [["1", "0.25"]], [["0", "0.25"], ["0", "0.25"]], [["+0", "0.25"]]]:
            with self.subTest(actual=actual), self.assertRaises(probe.ProbeFailure):
                self.validate([self.base, actual])

    def test_stale_postings_are_rejected(self):
        with self.assertRaises(probe.ProbeFailure):
            self.validate([self.base, [["0", "0.25"]], [["9", "0.25"]]], {"alpha", "ghost"})

    def test_malformed_rows_and_nonfinite_scores_rejected(self):
        for actual in [[[]], [["0"]], [["0", "1", "extra"]]]:
            with self.subTest(actual=actual), self.assertRaises(probe.ProbeFailure):
                self.validate([self.base, actual])
        for score in ["NaN", "Infinity", "-Infinity", "0", "-1", "notnumber"]:
            with self.subTest(score=score), self.assertRaises(probe.ProbeFailure):
                self.validate([self.base, [["0", score]]])


class SqlAndOwnershipTests(unittest.TestCase):
    def test_identifier_and_owned_database_validation(self):
        for token in ["", "a" * 15, "a" * 17, "../1234567890abc", "1234567890abcde'", "A" * 16]:
            with self.subTest(token=token), self.assertRaises(ValueError):
                probe.database_name(token)
        for identifier in ["a;b", "a`b", "a.b", "a b", "a\n"]:
            with self.subTest(identifier=identifier), self.assertRaises(ValueError):
                probe.ident(identifier)

    def test_sql_text_quotes_cannot_escape_literal(self):
        sql = probe.sql_text("'; DROP DATABASE forbidden; --\n中文")
        self.assertNotIn("DROP", sql)
        self.assertNotIn("\n", sql)
        self.assertIn("UNHEX('", sql)

    def run_mocked(self, client, mode="legacy"):
        # These tests isolate lifecycle ownership; catalog rejection has separate tests.
        with patch.object(probe, "run_scenario", return_value={"mock_only": True}), patch.object(
                probe, "verify_aux_structure", return_value={
                    "verified": False, "query_routing_verified": False,
                    "reason": "catalog not exercised by ownership test"}):
            return probe.run_probe(client, mode, "0123456789abcdef")

    def test_foreign_database_collision_never_triggers_drop(self):
        client = RecordingClient(fail_create=True)
        report = self.run_mocked(client)
        self.assertEqual(report["status"], "FAIL")
        self.assertFalse(report["cleanup"]["attempted"])
        self.assertFalse(any(sql.startswith("DROP") for _, sql in client.events))

    def test_only_exact_created_database_is_removed(self):
        client = RecordingClient()
        report = self.run_mocked(client)
        drops = [sql for _, sql in client.events if sql.startswith("DROP")]
        self.assertEqual(drops, ["DROP DATABASE `fts_direct_pk_probe_0123456789abcdef`"])
        self.assertTrue(report["cleanup"]["passed"])
        self.assertEqual(report["status"], "SCOPED_PASS")

    def test_cleanup_failure_overrides_semantic_success(self):
        report = self.run_mocked(RecordingClient(fail_drop=True))
        self.assertEqual(report["status"], "FAIL")
        self.assertFalse(report["cleanup"]["passed"])

    def test_direct_cannot_pass_without_positive_structure_proof(self):
        report = self.run_mocked(RecordingClient(), "direct")
        self.assertEqual(report["status"], "COVERAGE_BOUNDARY")
        self.assertFalse(report["aux_structure"]["verified"])
        self.assertTrue(report["semantic_only"])

    def test_invalid_mode_never_creates_database(self):
        client = RecordingClient()
        with self.assertRaises(ValueError):
            self.run_mocked(client, "guess")
        self.assertEqual(client.events, [])


class ScenarioTests(unittest.TestCase):
    def test_every_mutation_checked_and_snapshot_connection_retained(self):
        for scenario in (probe.SIGNED, probe.UNSIGNED):
            client = RecordingClient()
            observations = []

            def inspect(connection, _db, _scenario, state, tokens):
                observations.append((connection, dict(state), set(tokens)))
                client.events.append(("check", id(connection)))
                self.assertTrue(all(token.isalpha() and token.isascii() for token in tokens))
                return {"row_count": len(state), "tokens": {}}

            with self.subTest(scenario=scenario.table), patch.object(probe, "validate_state", side_effect=inspect):
                probe.run_scenario(client, probe.database_name("0123456789abcdef"), scenario)
            self.assertGreaterEqual(len(observations), 11)
            self.assertTrue(any(scenario.pk_new in state for _, state, _ in observations))
            self.assertTrue(any(scenario.conflict_key in state for _, state, _ in observations))
            self.assertTrue(any(scenario.odku_key in state for _, state, _ in observations))
            self.assertTrue(any(scenario.reinsert_key not in state for _, state, _ in observations),
                            "Deletion must be checked before a later reinsert can hide a defect")
            inside = [(conn, state) for conn, state, _ in observations
                      if scenario.rollback_key in state and state[scenario.rollback_key].slot == 999]
            self.assertTrue(inside, "Rollback must first prove the pending write is visible inside its transaction")
            self.assertTrue(all(conn is not client for conn, _ in inside))
            first_inside = next(i for i, (_, state, _) in enumerate(observations)
                                if scenario.rollback_key in state and state[scenario.rollback_key].slot == 999)
            outside = observations[first_inside + 1]
            self.assertIs(outside[0], client)
            self.assertNotIn(scenario.rollback_key, outside[1],
                             "Uncommitted insert must be invisible to a separate connection")
            final = observations[-1][1]
            self.assertNotIn(scenario.pk_old, final)
            self.assertNotIn(scenario.pk_new, final)
            self.assertNotIn(scenario.conflict_key, final)
            self.assertIn(scenario.odku_key, final)
            # Snapshot writer must change identity as well as content.
            self.assertNotIn(scenario.text_key, final)
            self.assertIn(scenario.rollback_key, final)
            persistent = [(conn, state) for conn, state, _ in observations if conn is not client]
            old_snapshot = [(conn, state) for conn, state in persistent if scenario.text_key in state and scenario.rollback_key not in state]
            self.assertGreaterEqual(len(old_snapshot), 2)
            self.assertIs(old_snapshot[-1][0], old_snapshot[-2][0])
            self.assertEqual(old_snapshot[-1][1], old_snapshot[-2][1])
            self.assertTrue(any("COMMIT" in str(sql) for _, sql in client.events))


class PersistedSchemaTests(unittest.TestCase):
    @staticmethod
    def column(column_id, name, position, obj_type, flags=0, length=8, collation=63,
               nullable=0):
        return {"id": column_id, "name": name, "position": position, "type": obj_type,
                "length": length, "nullable": nullable, "collation": collation, "flags": flags}

    def fixture(self, mode="direct", unsigned=False):
        obj_type = probe.UINT_TYPE if unsigned else probe.INT_TYPE
        base = [self.column(16, "id", 1, obj_type)]
        doc_id, doc_type, doc_flag, doc_len = 16, obj_type, probe.DIRECT_FLAG, 8
        if mode == "legacy":
            doc_id, doc_type, doc_flag, doc_len = 20, probe.VARCHAR_TYPE, probe.DOC_ID_FLAG, 16
            base.append(self.column(doc_id, "__doc_id", 0, doc_type, doc_flag, doc_len))
        inverse = {"id": 101, "index_type": 13, "status": 2, "name": "__idx_100_fti",
                   "columns": [self.column(21, "word", 1, probe.VARCHAR_TYPE, probe.WORD_FLAG, 128, nullable=1),
                               self.column(doc_id, "doc", 2, doc_type, doc_flag, doc_len)]}
        forward = {"id": 102, "index_type": 14, "status": 2, "name": "__idx_100_fti_fts_doc_word",
                   "columns": [self.column(doc_id, "doc", 1, doc_type, doc_flag, doc_len),
                               self.column(21, "word", 2, probe.VARCHAR_TYPE, probe.WORD_FLAG, 128, nullable=1)]}
        aux = [inverse, forward]
        if mode == "legacy":
            aux += [{"id": 103, "index_type": 11, "status": 2, "name": "rowkey_doc"},
                    {"id": 104, "index_type": 12, "status": 2, "name": "doc_rowkey"}]
        return obj_type, base, aux

    def test_positive_native_and_generated_shapes(self):
        for mode in ("legacy", "direct"):
            for unsigned in (False, True):
                with self.subTest(mode=mode, unsigned=unsigned):
                    obj_type, base, aux = self.fixture(mode, unsigned)
                    result = probe.check_persisted_family(mode, obj_type, base, aux)
                    self.assertTrue(result["verified"])
                    self.assertEqual(len(result["mapping_table_ids"]), 0 if mode == "direct" else 2)

    def test_wrong_native_metadata_or_role_is_rejected(self):
        obj_type, base, original = self.fixture()
        mutations = [
            lambda aux: aux[0]["columns"][1].update(type=probe.UINT_TYPE),
            lambda aux: aux[0]["columns"][1].update(position=1),
            lambda aux: aux[1]["columns"][0].update(id=17),
            lambda aux: aux[1]["columns"][1].update(id=22),
            lambda aux: aux[0]["columns"][1].update(nullable=1),
            lambda aux: aux[1]["columns"][0].update(flags=probe.DIRECT_FLAG | probe.DOC_ID_FLAG),
            lambda aux: aux[1]["columns"][0].update(flags=0),
            lambda aux: aux[1].update(name="__idx_100_fti_extra_fts_doc_word"),
            lambda aux: aux[0].update(status=1),
            lambda aux: aux[0]["columns"].append(self.column(30, "duplicate", 0, obj_type, probe.DIRECT_FLAG)),
        ]
        for mutate in mutations:
            aux = deepcopy(original)
            mutate(aux)
            with self.assertRaises(probe.ProbeFailure):
                probe.check_persisted_family("direct", obj_type, base, aux)

    def test_every_mapping_variant_prevents_native_absence_claim(self):
        for index_type in probe.MAPPING_TYPES:
            obj_type, base, aux = self.fixture()
            aux.append({"id": 999, "index_type": index_type, "status": 2, "name": "mapping"})
            with self.subTest(index_type=index_type), self.assertRaises(probe.ProbeFailure):
                probe.check_persisted_family("direct", obj_type, base, aux)

    def test_generated_requires_both_mapping_tables_and_binary_length(self):
        obj_type, base, original = self.fixture("legacy")
        for remove in (2, 3):
            aux = deepcopy(original)
            del aux[remove]
            with self.assertRaises(probe.ProbeFailure):
                probe.check_persisted_family("legacy", obj_type, base, aux)
        for field, value in (("length", 8), ("collation", 46), ("type", probe.INT_TYPE)):
            aux = deepcopy(original)
            aux[0]["columns"][1][field] = value
            with self.subTest(field=field), self.assertRaises(probe.ProbeFailure):
                probe.check_persisted_family("legacy", obj_type, base, aux)

    def test_base_marker_never_substitutes_for_aux_provenance(self):
        obj_type, base, aux = self.fixture()
        base[0]["flags"] = probe.DIRECT_FLAG
        with self.assertRaises(probe.ProbeFailure):
            probe.check_persisted_family("direct", obj_type, base, aux)

    def test_base_producer_metadata_must_match_this_fresh_fixture(self):
        obj_type, base, aux = self.fixture()
        base.append(self.column(20, "unexpected_doc", 0, probe.VARCHAR_TYPE, probe.DOC_ID_FLAG, 16))
        with self.assertRaises(probe.ProbeFailure):
            probe.check_persisted_family("direct", obj_type, base, aux)
        for field, value in (("type", probe.INT_TYPE), ("length", 8), ("collation", 0),
                             ("nullable", 1), ("flags", probe.DOC_ID_FLAG | probe.WORD_FLAG)):
            obj_type, base, aux = self.fixture("legacy")
            base[1][field] = value
            with self.subTest(field=field), self.assertRaises(probe.ProbeFailure):
                probe.check_persisted_family("legacy", obj_type, base, aux)

    def test_word_type_and_pair_metadata_are_validated(self):
        obj_type, base, aux = self.fixture()
        aux[0]["columns"][0]["type"] = probe.INT_TYPE
        aux[1]["columns"][1]["type"] = probe.INT_TYPE
        with self.assertRaises(probe.ProbeFailure):
            probe.check_persisted_family("direct", obj_type, base, aux)
        for field, value in (("length", 64), ("collation", 46), ("nullable", 0), ("nullable", 2)):
            obj_type, base, aux = self.fixture()
            aux[1]["columns"][1][field] = value
            with self.subTest(field=field), self.assertRaises(probe.ProbeFailure):
                probe.check_persisted_family("direct", obj_type, base, aux)

    def test_successful_but_empty_or_malformed_catalogs_fail(self):
        _, base, _ = self.fixture()
        keys = ("id", "name", "position", "type", "length", "nullable", "collation", "flags")
        columns = [[str(column[key]) for key in keys] for column in base]
        responses = [
            [[]],                                      # empty base
            [[["100"], ["101"]]],                    # ambiguous base
            [[["100", "extra"]]],                   # malformed base
            [[["100"]], []],                          # empty columns
            [[["100"]], [["16", "id"]]],           # malformed columns
            [[["100"]], columns, []],                 # empty auxiliaries
            [[["100"]], columns, [["101", "13"]]], # malformed auxiliaries
        ]
        for answer in responses:
            client = RecordingClient()
            with self.subTest(answer=answer), patch.object(client, "run", side_effect=answer):
                with self.assertRaises(probe.ProbeFailure):
                    probe.verify_aux_structure(client, "fts_direct_pk_probe_0123456789abcdef", "direct")
        with patch.object(probe, "run_scenario", return_value={}):
            report = probe.run_probe(RecordingClient(), "legacy", "0123456789abcdef")
        self.assertEqual(report["status"], "FAIL")
        self.assertTrue(report["cleanup"]["passed"])

    def test_unavailable_catalog_is_not_positive_absence(self):
        client = RecordingClient()
        with patch.object(client, "run", side_effect=probe.ProbeFailure("catalog denied")):
            result = probe.verify_aux_structure(client, "fts_direct_pk_probe_0123456789abcdef", "direct")
        self.assertFalse(result["verified"])
        self.assertFalse(result["query_routing_verified"])
        self.assertIn("unavailable", result["reason"])

    def test_schema_proof_alone_cannot_make_direct_mode_pass(self):
        with patch.object(probe, "run_scenario", return_value={}), patch.object(
                probe, "verify_aux_structure", return_value={
                    "verified": True, "query_routing_verified": False,
                    "reason": "schema verified; query routing unverified"}):
            result = probe.run_probe(RecordingClient(), "direct", "0123456789abcdef")
        self.assertEqual(result["status"], "COVERAGE_BOUNDARY")
        self.assertTrue(result["aux_structure"]["verified"])


FAKE_CLIENT = r'''#!/usr/bin/env python3
import re
import sys
import time
value = 0
for line in sys.stdin:
    line = line.strip().rstrip(';')
    if line == 'INC':
        value += 1
    elif line == 'READ':
        print(value, flush=True)
    elif line == 'FAIL':
        print('ERROR 9999: deliberate test failure', file=sys.stderr, flush=True)
        sys.exit(1)
    elif line == 'STALL':
        time.sleep(60)
    else:
        marker = re.fullmatch(r"SELECT '(probeend[0-9a-f]+)'", line)
        if marker:
            print(marker[1], flush=True)
'''


class SessionProtocolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.executable = Path(self.tmp.name) / "fake-client.py"
        self.executable.write_text(FAKE_CLIENT)
        self.executable.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)

    def tearDown(self):
        self.tmp.cleanup()

    def test_persistent_protocol_reuses_process_and_returns_exact_rows(self):
        with probe.Session([str(self.executable)], 2) as session:
            pid = session.proc.pid
            self.assertEqual(session.execute("INC"), [])
            self.assertEqual(session.execute("READ"), [["1"]])
            session.execute("INC")
            self.assertEqual(session.execute("READ"), [["2"]])
            self.assertEqual(session.proc.pid, pid)
        self.assertIsNotNone(session.proc.poll())

    def test_sql_process_failure_is_not_empty_success(self):
        with probe.Session([str(self.executable)], 2) as session:
            with self.assertRaises(probe.ProbeFailure):
                session.execute("FAIL")

    def test_timeout_reaps_owned_process(self):
        with probe.Session([str(self.executable)], 0.1) as session:
            with self.assertRaises(probe.ProbeFailure):
                session.execute("STALL")
            self.assertIsNotNone(session.proc.poll())

    def test_client_is_explicit_localhost_tcp_without_defaults(self):
        client = probe.Client(self.executable, "localhost", 2881, "root", 1)
        self.assertEqual(client.command[1], "--no-defaults")
        self.assertIn("--protocol=TCP", client.command)
        for host, port, user in [("example.com", 2881, "root"), ("127.0.0.1", 0, "root"), ("127.0.0.1", 65536, "root"), ("127.0.0.1", 2881, "root\npassword=x")]:
            with self.subTest(host=host, port=port, user=user), self.assertRaises(ValueError):
                probe.Client(self.executable, host, port, user, 1)


if __name__ == "__main__":
    unittest.main()
