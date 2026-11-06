"""Synthetic observer contract tests, never real kernel/database evidence."""

import hashlib
import importlib.util
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location(
    "task_message_observer", Path(__file__).with_name("task_message_observer.py"))
observer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(observer)


def row():
    return ["41", "7", "101", "102", "3", "0", "2", "-1", "Y1-2-3-4", "AABB"]


def decoded():
    value = {"format_version": 1, "message_bytes": 2, "doc_id_type": 3,
             "doc_id_source_col_id": 16, "use_doc_id": False,
             "rowkey_doc_schema_owned_by_parent": False,
             "doc_rowkey_schema_owned_by_parent": False,
             "drop_index_task_id": -1, "drop_index_task_submitted": False,
             "dependency_count": 0, "dependency_set_exact": True, "roundtrip_exact": True}
    for table in observer.TABLE_FIELDS:
        value[table] = observer.UINT64_MAX
    for prefix in observer.PREFIXES:
        value.update({prefix + "_task_id": 0, prefix + "_task_submitted": False,
                      prefix + "_succeeded": False, prefix + "_dependency_exact": True})
    return value


def copying_parent():
    raw = row()
    raw[4] = "28"
    value = decoded()
    value.update(rowkey_doc_task_submitted=True, doc_rowkey_task_submitted=True,
                 domain_index_aux_table_id=102, fts_doc_word_aux_table_id=103,
                 domain_index_aux_task_submitted=True, fts_doc_word_task_submitted=True,
                 domain_index_aux_task_id=90, fts_doc_word_task_id=91, dependency_count=2)
    return {"status": "OBSERVED", "captured": observer.parse_parent([raw], 41, 101, 102),
            "decoded": value}


def copying_child():
    return ["91", "41", "101", "103", "123456", "3", "1", "1", "Y1-2-3-4", "5"]


class ObserverTests(unittest.TestCase):
    def test_captures_existing_hex_without_double_encoding(self):
        sql = observer.parent_sql(41)
        self.assertIn("SUBSTRING(message,1,2097153)", sql)
        self.assertNotIn("HEX(", sql)
        self.assertIn("WHERE task_id=41 LIMIT 2", sql)
        result = observer.parse_parent([row()], 41, 101, 102)
        self.assertEqual(result["message_bytes"], 2)
        self.assertEqual(result["message_sha256"], hashlib.sha256(b"\xaa\xbb").hexdigest())
        self.assertEqual(result["metadata"]["object_id"], 101)
        self.assertEqual(result["metadata"]["execution_id"], -1)

    def test_execution_id_accepts_real_sentinel_and_signed_range(self):
        for execution in ("-1", "0", "1", str(observer.INT64_MAX)):
            changed = row()
            changed[7] = execution
            result = observer.parse_parent([changed], 41, 101, 102)
            self.assertEqual(result["metadata"]["execution_id"], int(execution))
        for execution in ("-2", "-0", "+1", "01", "-01", str(observer.INT64_MAX + 1)):
            changed = row()
            changed[7] = execution
            with self.subTest(execution=execution), self.assertRaises(observer.ObservationFailure):
                observer.parse_parent([changed], 41, 101, 102)

    def test_identity_type_trace_and_row_shape_are_required(self):
        for column, replacement in ((0, "42"), (1, "5"), (2, "999"), (3, "999"),
                                    (4, "03"), (7, "-2"), (8, "unknown")):
            changed = row()
            changed[column] = replacement
            with self.subTest(column=column), self.assertRaises(observer.ObservationFailure):
                observer.parse_parent([changed], 41, 101, 102)
        for rows in ([row(), row()], [row()[:-1]]):
            with self.assertRaises(observer.ObservationFailure):
                observer.parse_parent(rows, 41, 101, 102)
        with self.assertRaises(observer.ObservationUnavailable):
            observer.parse_parent([], 41, 101, 102)

    def test_hex_and_exact_ids_are_bounded_before_dispatch(self):
        for value in ("", "A", "GG", "AA\n", "AA" * (observer.MAX_MESSAGE_BYTES + 1)):
            with self.subTest(length=len(value)), self.assertRaises(observer.ObservationFailure):
                observer.validate_hex(value)
        for identity in (True, 0, -1, "41", 1.0, observer.UINT64_MAX):
            with self.assertRaises(ValueError):
                observer.parent_sql(identity)

    def test_decoder_field_types_full_width_ids_and_dependencies(self):
        self.assertEqual(observer.validate_decoded(decoded(), 2), decoded())
        value = decoded()
        value.update(domain_index_aux_table_id=102, domain_index_aux_task_id=90, dependency_count=1)
        self.assertEqual(observer.validate_decoded(value, 2)["domain_index_aux_task_id"], 90)
        for key, bad in (("format_version", True), ("message_bytes", 3), ("doc_id_type", 5),
                         ("use_doc_id", 0), ("dependency_count", 2),
                         ("domain_index_aux_dependency_exact", False), ("roundtrip_exact", False),
                         ("dependency_set_exact", False), ("drop_index_task_id", 2**63)):
            changed = dict(value, **{key: bad})
            with self.subTest(key=key), self.assertRaises(observer.ObservationFailure):
                observer.validate_decoded(changed, 2)
        for changed in ({}, dict(value, unexpected=1)):
            with self.assertRaises(observer.ObservationFailure):
                observer.validate_decoded(changed, 2)

    def test_observation_retains_partial_rows_on_failure(self):
        evidence = {}
        with self.assertRaises(observer.ObservationUnavailable):
            observer.capture_parent(SimpleNamespace(run=lambda sql: []), Path("unused"), "0" * 64,
                                    41, 101, 102, evidence)
        self.assertEqual(evidence["status"], "UNAVAILABLE")
        self.assertEqual(evidence["rows"], [])
        with patch.object(observer, "decode_message", side_effect=observer.ObservationFailure("bad message")):
            with self.assertRaises(observer.ObservationFailure):
                observer.capture_parent(SimpleNamespace(run=lambda sql: [row()]), Path("unused"), "0" * 64,
                                        41, 101, 102, evidence)
        self.assertEqual(evidence["status"], "FAIL")
        self.assertEqual(evidence["captured"]["message_hex"], "AABB")

    def test_observation_success_has_explicit_scope_limit(self):
        evidence = {}
        with patch.object(observer, "decode_message", return_value=decoded()):
            observer.capture_parent(SimpleNamespace(run=lambda sql: [row()]), Path("unused"), "0" * 64,
                                    41, 101, 102, evidence)
        self.assertEqual(evidence["status"], "OBSERVED")
        self.assertIn("restart or recovery", evidence["not_proven"])

    def test_process_wrapper_verifies_hash_and_removes_owned_input(self):
        import json
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "synthetic-decoder"
            executable.write_bytes(b"fixture")
            executable.chmod(0o700)
            digest = hashlib.sha256(b"fixture").hexdigest()
            observed_paths = []

            def fake_run(command, **kwargs):
                self.assertEqual(command[:2], [str(executable), "--decode-task-message"])
                source = Path(command[2])
                observed_paths.append(source)
                self.assertEqual(source.read_text(), "AABB\n")
                kwargs["stdout"].write(json.dumps(decoded()).encode())
                return SimpleNamespace(returncode=0)

            with patch.object(observer.subprocess, "run", side_effect=fake_run) as process:
                with self.assertRaises(observer.ObservationFailure):
                    observer.decode_message(executable, "0" * 64, "AABB", {})
                process.assert_not_called()
                result = observer.decode_message(executable, digest, "AABB", {})
            self.assertEqual(result, decoded())
            self.assertFalse(observed_paths[0].exists())

    def test_process_errors_and_output_overflow_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "synthetic-decoder"
            executable.write_bytes(b"fixture")
            executable.chmod(0o700)
            digest = hashlib.sha256(b"fixture").hexdigest()
            for code, output in ((1, b"{}"), (0, b"not json"),
                                 (0, b"x" * (observer.MAX_DECODER_OUTPUT + 1))):
                def fake_run(command, **kwargs):
                    kwargs["stdout"].write(output)
                    return SimpleNamespace(returncode=code)
                with patch.object(observer.subprocess, "run", side_effect=fake_run):
                    with self.assertRaises(observer.ObservationFailure):
                        observer.decode_message(executable, digest, "AABB", {})
            with patch.object(observer.subprocess, "run", side_effect=observer.subprocess.TimeoutExpired("decoder", 1)):
                with self.assertRaises(observer.ObservationFailure):
                    observer.decode_message(executable, digest, "AABB", {})


class CopyWindowBindingTests(unittest.TestCase):
    def test_native_kinds_bind_exact_positive_copy_child(self):
        for kind, type_id, source_id in (("native_signed", 3, 16),
                                         ("native_unsigned", 4, 16), ("hidden_increment", 2, 1)):
            parent = copying_parent()
            parent["decoded"].update(doc_id_type=type_id, doc_id_source_col_id=source_id)
            binding = observer.bind_native_copy_task(parent, [copying_child()], kind)
            self.assertEqual(binding["parent_task_id"], 41)
            self.assertEqual(binding["base_table_id"], 101)
            self.assertEqual(binding["inverse_table_id"], 102)
            self.assertEqual(binding["docword_table_id"], 103)
            self.assertEqual(binding["doc_id_source_col_id"], source_id)
            self.assertEqual(binding["snapshot_version"], 123456)
        self.assertIn("WHERE task_id=91 LIMIT 2", observer.native_copy_child_sql(91))

    def test_native_mapping_absence_noops_and_expected_type_are_required(self):
        changes = ({"use_doc_id": True}, {"doc_id_type": 1},
                   {"rowkey_doc_aux_table_id": 999}, {"doc_rowkey_aux_table_id": 999},
                   {"rowkey_doc_schema_owned_by_parent": True},
                   {"doc_rowkey_schema_owned_by_parent": True},
                   {"rowkey_doc_task_submitted": False}, {"doc_rowkey_task_submitted": False},
                   {"domain_index_aux_table_id": 103}, {"fts_doc_word_task_submitted": False})
        for change in changes:
            parent = copying_parent()
            parent["decoded"].update(change)
            with self.subTest(change=change), self.assertRaises(observer.ObservationFailure):
                observer.bind_native_copy_task(parent, [copying_child()], "native_signed")

    def test_window_miss_is_distinct_from_actual_failed_tasks(self):
        for status in (27, 100):
            parent = copying_parent()
            parent["captured"]["metadata"]["status"] = status
            with self.assertRaises(observer.ObservationUnavailable):
                observer.bind_native_copy_task(parent, [copying_child()], "native_signed")
        parent = copying_parent()
        parent["captured"]["metadata"]["status"] = 99
        with self.assertRaises(observer.ObservationFailure):
            observer.bind_native_copy_task(parent, [copying_child()], "native_signed")
        for column, value in ((5, "28"), (4, "0")):
            child = copying_child()
            child[column] = value
            with self.assertRaises(observer.ObservationUnavailable):
                observer.bind_native_copy_task(copying_parent(), [child], "native_signed")
        child = copying_child()
        child[5] = "99"
        with self.assertRaises(observer.ObservationFailure):
            observer.bind_native_copy_task(copying_parent(), [child], "native_signed")
        with self.assertRaises(observer.ObservationUnavailable):
            observer.bind_native_copy_task(copying_parent(), [], "native_signed")

    def test_wrong_child_parent_source_snapshot_or_metadata_fail(self):
        for column, value in ((0, "92"), (1, "42"), (2, "104"), (3, "105"),
                              (4, "-1"), (6, "2"), (7, "0"), (8, "bad"), (9, "7")):
            child = copying_child()
            child[column] = value
            with self.subTest(column=column), self.assertRaises(observer.ObservationFailure):
                observer.bind_native_copy_task(copying_parent(), [child], "native_signed")
        for children in ([copying_child()[:-1]], [copying_child(), copying_child()]):
            with self.assertRaises(observer.ObservationFailure):
                observer.bind_native_copy_task(copying_parent(), children, "native_signed")


if __name__ == "__main__":
    unittest.main()
