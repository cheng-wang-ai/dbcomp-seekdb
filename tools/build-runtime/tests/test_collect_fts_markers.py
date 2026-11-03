#!/usr/bin/env python3

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1] / "collect-fts-markers.py"
SPEC = importlib.util.spec_from_file_location("fts_marker_collector", TOOL)
COLLECTOR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(COLLECTOR)
DOMAIN = ('[2026-11-02 18:21:07.641993] WARN [SQL_DAS] concat_rows '
          '(ob_das_domain_id_merge_iter.cpp:643) [1][PX_G0]'
          '[Y200B427F000001-00065F4F32981B56-0-0] [lt=68] '
          'Internal error(marker="DBCOMP_DOMAIN_ID_MERGE_INVARIANT", '
          'branch="row_count_mismatch", data_row_cnt=16, domain_ids.count()=15, '
          'rowkey_domain_row_cnt=15, expect_iter_end=false, i=0, capacity=16, '
          'real_cap=1, data_ref_table_id=500024, data_tablet_id={id:200021}, '
          'data_effective_read_snapshot_scn=1793643658374948047, '
          'domain_ref_table_id=500025, domain_tablet_id={id:200022}, '
          'domain_effective_read_snapshot_scn=1793643658374948047)')
PENDING = ('[2026-11-02 18:22:00.000001] WARN [STORAGE] '
           'check_schema_version_with_cache (ob_tablet.cpp:5371) [2][T]'
           '[Y300B427F000001-00065F4F32981B56-0-0] [lt=2] '
           'Schema retry(marker="PENDING_DDL_SCHEMA_RETRY", '
           'requested_schema_version=21, pending_schema_version=22, '
           'tablet_id=200021, trans_stat=1)')
RELEVANCE_OUTER = (
    '[2026-11-03 06:10:00.000001] WDIAG [OPT] '
    'can_skip_text_retrieval_relevance (ob_log_plan.cpp:173) [3][T]'
    '[Y400B427F000001-00065F4F32981B56-0-0] [lt=4] '
    'Internal error(marker="DBCOMP_FTS_RELEVANCE_GATE_OUTER", section="outer", '
    'can_skip=false, stmt_not_null=true, is_select_stmt=true, '
    'match_pred_not_null=true, match_expr_not_null=true, natural_language=true, '
    'non_shared_match=true, scan_match_filter_cnt=1, all_match_filter_cnt=1, '
    'one_scan_match_filter=true, one_all_match_filter=true, match_pred_type=103, '
    'bool_match_pred=true, one_match_pred_param=true, same_match_child=true)')
RELEVANCE_SELECT = (
    '[2026-11-03 06:10:00.000002] WDIAG [OPT] '
    'can_skip_text_retrieval_relevance (ob_log_plan.cpp:184) [3][T]'
    '[Y400B427F000001-00065F4F32981B56-0-0] [lt=5] '
    'Internal error(marker="DBCOMP_FTS_RELEVANCE_GATE_SELECT", section="select", '
    'can_skip=false, is_top_level_where_condition=false, is_single_table_stmt=true, '
    'is_scalar_group_by=true, one_select_item=true, one_aggr_item=true, '
    'no_order_by=true, no_having=true, no_distinct=true, no_window_function=true, '
    'no_set_stmt=true, no_select_into=true, select_expr_not_null=true, '
    'select_expr_same_aggr=true, select_expr_type=104, select_expr_is_count=true, '
    'count_has_no_match=true)')


class CollectorTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "log").mkdir()
        self.output = self.root / "coverage.json"
        self.state = self.root / "state.json"

    def tearDown(self):
        self.temp.cleanup()

    def run_tool(self, probe="probe-1", initialize=False, max_chunks=1):
        command = ["python3", str(TOOL), "--base-dir", str(self.root),
                   "--output", str(self.output), "--state", str(self.state),
                   "--probe", probe, "--max-chunks", str(max_chunks)]
        if initialize:
            command.append("--initialize")
        subprocess.run(command, check=True)
        return json.loads(self.output.read_text(encoding="utf-8"))

    def run_in_process(self, probe="probe-1", require_complete=False, max_chunks=1):
        argv = [str(TOOL), "--base-dir", str(self.root), "--output", str(self.output),
                "--state", str(self.state), "--probe", probe,
                "--max-chunks", str(max_chunks)]
        if require_complete:
            argv.append("--require-complete")
        with mock.patch.object(sys, "argv", argv):
            COLLECTOR.main()
        return json.loads(self.output.read_text(encoding="utf-8"))

    def test_reads_marker_before_two_megabyte_tail_and_sanitizes(self):
        log = self.root / "log/seekdb.log"
        malicious = ('SELECT "PENDING_DDL_SCHEMA_RETRY requested_schema_version=999 '
                     'secret raw SQL"\n')
        log.write_text(PENDING + "\n" + malicious + "x" * (3 * 1024 * 1024) + "\n",
                       encoding="utf-8")
        result = self.run_tool()
        self.assertEqual("complete", result["coverage"])
        self.assertEqual(["PENDING_DDL_SCHEMA_RETRY"],
                         [item["tag"] for item in result["records"]])
        serialized = json.dumps(result)
        self.assertNotIn("secret raw SQL", serialized)
        self.assertNotIn("999", serialized)
        self.assertNotIn("PENDING_DDL_SCHEMA_RETRY", log.read_bytes()[-2097152:].decode())

    def test_collects_typed_relevance_gate_markers_without_raw_text(self):
        malicious = 'sql="SELECT secret FROM private_table", address="0xdeadbeef"'
        content = RELEVANCE_OUTER[:-1] + ", " + malicious + ")\n" + RELEVANCE_SELECT + "\n"
        (self.root / "log/seekdb.log").write_text(content, encoding="utf-8")
        result = self.run_tool()
        self.assertEqual("complete", result["coverage"])
        self.assertEqual(
            ["DBCOMP_FTS_RELEVANCE_GATE_OUTER", "DBCOMP_FTS_RELEVANCE_GATE_SELECT"],
            [item["tag"] for item in result["records"]])
        outer, select = result["records"]
        self.assertEqual(1, outer["scan_match_filter_cnt"])
        self.assertTrue(outer["same_match_child"])
        self.assertFalse(select["is_top_level_where_condition"])
        self.assertTrue(select["select_expr_is_count"])
        serialized = json.dumps(result)
        self.assertNotIn("private_table", serialized)
        self.assertNotIn("0xdeadbeef", serialized)
        self.assertNotIn("section", serialized)

    def test_relevance_gate_missing_required_field_is_partial(self):
        malformed = RELEVANCE_SELECT.replace(", count_has_no_match=true", "")
        (self.root / "log/seekdb.log").write_text(malformed + "\n", encoding="utf-8")
        result = self.run_tool(max_chunks=4)
        self.assertEqual("partial", result["coverage"])
        self.assertEqual([], result["records"])
        self.assertIn("marker_parse_error", {item["reason"] for item in result["skips"]})

    def test_existing_marker_types_are_unchanged_with_relevance_markers(self):
        content = "\n".join((PENDING, DOMAIN, RELEVANCE_OUTER, RELEVANCE_SELECT)) + "\n"
        (self.root / "log/seekdb.log").write_text(content, encoding="utf-8")
        result = self.run_tool()
        self.assertEqual(
            ["PENDING_DDL_SCHEMA_RETRY", "DBCOMP_DOMAIN_ID_MERGE_INVARIANT",
             "DBCOMP_FTS_RELEVANCE_GATE_OUTER", "DBCOMP_FTS_RELEVANCE_GATE_SELECT"],
            [item["tag"] for item in result["records"]])
        self.assertEqual(21, result["records"][0]["requested_schema_version"])
        self.assertEqual(15, result["records"][1]["domain_id_count"])

    def test_offsets_separate_probe_records_and_ignore_symlinks(self):
        log = self.root / "log/seekdb.log"
        log.write_text("startup\n", encoding="utf-8")
        (self.root / "outside").write_text(PENDING, encoding="utf-8")
        (self.root / "log/seekdb.log.bad").symlink_to(self.root / "outside")
        self.run_tool(initialize=True)
        with log.open("a", encoding="utf-8") as stream:
            stream.write(DOMAIN + "\n")
        first = self.run_tool("probe-1")
        second = self.run_tool("probe-2")
        self.assertEqual(1, len(first["records"]))
        self.assertEqual("probe-1", first["records"][0]["probe"])
        self.assertEqual([], second["records"])

    def test_append_during_scan_completes_only_snapshot_prefix(self):
        log = self.root / "log/seekdb.log"
        log.write_text("startup\n", encoding="utf-8")
        self.run_tool(initialize=True)
        with log.open("a", encoding="utf-8") as stream:
            stream.write(DOMAIN + "\n")
        capture_start_size = log.stat().st_size
        original_marker = COLLECTOR.marker
        appended = False

        def append_after_first_read(line, probe):
            nonlocal appended
            parsed = original_marker(line, probe)
            if not appended:
                with log.open("a", encoding="utf-8") as stream:
                    stream.write(PENDING + "\n")
                appended = True
            return parsed

        with mock.patch.object(COLLECTOR, "marker", side_effect=append_after_first_read):
            first = self.run_in_process("probe-1", require_complete=True, max_chunks=4)
        info = log.stat()
        identity = f"{info.st_dev}:{info.st_ino}"
        self.assertEqual("complete", first["coverage"])
        self.assertTrue(first["complete_through_capture_start"])
        self.assertTrue(first["complete_through_initial_capture_start"])
        self.assertEqual(1, first["late_appends_deferred"])
        self.assertEqual(1, len(first["chunks"]))
        self.assertEqual(capture_start_size, json.loads(self.state.read_text())[identity])
        self.assertEqual(["DBCOMP_DOMAIN_ID_MERGE_INVARIANT"],
                         [item["tag"] for item in first["records"]])

        second = self.run_tool("probe-2")
        third = self.run_tool("probe-3")
        self.assertEqual(["PENDING_DDL_SCHEMA_RETRY"],
                         [item["tag"] for item in second["records"]])
        self.assertEqual([], third["records"])

    def test_same_inode_prefix_overwrite_is_partial_and_keeps_cursor(self):
        log = self.root / "log/seekdb.log"
        log.write_text("startup\n", encoding="utf-8")
        self.run_tool(initialize=True)
        initial = json.loads(self.state.read_text())
        start = log.stat().st_size
        with log.open("a", encoding="utf-8") as stream:
            stream.write(DOMAIN + "\n")
        original_marker = COLLECTOR.marker
        overwritten = False

        def overwrite_after_first_read(line, probe):
            nonlocal overwritten
            parsed = original_marker(line, probe)
            if not overwritten:
                with log.open("r+b") as stream:
                    stream.seek(start)
                    stream.write(b"X")
                overwritten = True
            return parsed

        with mock.patch.object(COLLECTOR, "marker", side_effect=overwrite_after_first_read):
            result = self.run_in_process("probe-1", max_chunks=4)
        self.assertEqual("partial", result["coverage"])
        self.assertFalse(result["complete_through_capture_start"])
        self.assertIn("prefix_changed_during_scan",
                      {item["reason"] for item in result["skips"]})
        self.assertEqual([], result["records"])
        self.assertEqual(initial, json.loads(self.state.read_text()))

    def test_rotation_after_marker_parse_discards_staged_record(self):
        log = self.root / "log/seekdb.log"
        log.write_text("startup\n", encoding="utf-8")
        self.run_tool(initialize=True)
        initial = json.loads(self.state.read_text())
        with log.open("a", encoding="utf-8") as stream:
            stream.write(DOMAIN + "\n")
        original_marker = COLLECTOR.marker

        def rotate_after_first_read(line, probe):
            parsed = original_marker(line, probe)
            log.rename(self.root / "rotated.log")
            log.write_text("replacement\n", encoding="utf-8")
            return parsed

        with mock.patch.object(COLLECTOR, "marker", side_effect=rotate_after_first_read):
            result = self.run_in_process("probe-1", max_chunks=4)
        self.assertEqual("partial", result["coverage"])
        self.assertEqual([], result["records"])
        self.assertIn("rotated_during_scan",
                      {item["reason"] for item in result["skips"]})
        self.assertEqual(initial, json.loads(self.state.read_text()))

    def test_truncate_after_marker_parse_discards_staged_record(self):
        log = self.root / "log/seekdb.log"
        log.write_text("startup\n", encoding="utf-8")
        self.run_tool(initialize=True)
        initial = json.loads(self.state.read_text())
        start = log.stat().st_size
        with log.open("a", encoding="utf-8") as stream:
            stream.write(DOMAIN + "\n")
        original_marker = COLLECTOR.marker

        def truncate_after_first_read(line, probe):
            parsed = original_marker(line, probe)
            with log.open("r+b") as stream:
                stream.truncate(start)
            return parsed

        with mock.patch.object(COLLECTOR, "marker", side_effect=truncate_after_first_read):
            result = self.run_in_process("probe-1", max_chunks=4)
        self.assertEqual("partial", result["coverage"])
        self.assertEqual([], result["records"])
        self.assertIn("truncated_during_scan",
                      {item["reason"] for item in result["skips"]})
        self.assertEqual(initial, json.loads(self.state.read_text()))

    def test_timeout_during_prefix_verification_discards_staged_record(self):
        log = self.root / "log/seekdb.log"
        log.write_text("startup\n", encoding="utf-8")
        self.run_tool(initialize=True)
        initial = json.loads(self.state.read_text())
        with log.open("a", encoding="utf-8") as stream:
            stream.write(DOMAIN + "\n")
        original_seconds = COLLECTOR.LIMITS["seconds"]
        COLLECTOR.LIMITS["seconds"] = 0.02
        try:
            with mock.patch.object(
                    COLLECTOR, "prefix_digest", side_effect=lambda *_: time.sleep(0.1)):
                result = self.run_in_process("probe-1", max_chunks=4)
        finally:
            COLLECTOR.LIMITS["seconds"] = original_seconds
        self.assertEqual("partial", result["coverage"])
        self.assertEqual([], result["records"])
        self.assertIn("time_limit", {item["reason"] for item in result["skips"]})
        self.assertEqual(4, len(result["chunks"]))
        self.assertEqual(initial, json.loads(self.state.read_text()))

    def test_byte_bound_is_explicit_and_partial(self):
        (self.root / "log/seekdb.log").write_bytes(b"z" * (17 * 1024 * 1024))
        result = self.run_tool()
        self.assertEqual("partial", result["coverage"])
        self.assertEqual(16 * 1024 * 1024, result["bytes_scanned"])
        self.assertIn("byte_limit", {item["reason"] for item in result["skips"]})

    def test_bounded_chunks_drain_fixed_initial_target_without_record_gaps(self):
        log = self.root / "log/seekdb.log"
        log.write_text("startup\n", encoding="utf-8")
        self.run_tool(initialize=True)
        filler_line = b"x" * (256 * 1024 - 1) + b"\n"
        with log.open("ab") as stream:
            stream.write((DOMAIN + "\n").encode())
            stream.write(filler_line * 68)
            stream.write((PENDING + "\n").encode())
        result = self.run_tool("probe-1", max_chunks=4)
        self.assertEqual("complete", result["coverage"])
        self.assertTrue(result["complete_through_capture_start"])
        self.assertEqual([], result["skips"])
        self.assertEqual(["DBCOMP_DOMAIN_ID_MERGE_INVARIANT", "PENDING_DDL_SCHEMA_RETRY"],
                         [item["tag"] for item in result["records"]])
        self.assertGreaterEqual(len(result["chunks"]), 2)
        self.assertLessEqual(len(result["chunks"]), 4)
        self.assertIn("byte_limit",
                      {reason["reason"] for reason in result["chunks"][0]["partial_reasons"]})
        windows = [window for chunk in result["chunks"]
                   for window in chunk["verified_windows"]]
        self.assertTrue(windows)
        self.assertTrue(all(window["end"] - window["start"]
                            <= result["limits"]["bytes"] for window in windows))
        self.assertTrue(all(chunk["bytes_scanned"] <= result["limits"]["bytes"]
                            for chunk in result["chunks"]))
        self.assertLessEqual(result["io_bounds"]["first_pass_bytes"],
                             result["io_bounds"]["maximum_bytes_per_pass"])
        self.assertLessEqual(result["io_bounds"]["chunk_verify_byte_upper_bound"],
                             result["io_bounds"]["maximum_bytes_per_pass"])
        self.assertLessEqual(result["io_bounds"]["final_verify_byte_upper_bound"],
                             result["io_bounds"]["maximum_bytes_per_pass"])
        self.assertEqual(3 * result["io_bounds"]["maximum_bytes_per_pass"],
                         result["io_bounds"]["maximum_total_read_bytes"])
        self.assertEqual(result["target_manifest"][0]["start"], windows[0]["start"])
        self.assertEqual(result["target_manifest"][0]["end"], windows[-1]["end"])
        self.assertTrue(all(left["end"] == right["start"]
                            for left, right in zip(windows, windows[1:])))
        self.assertLessEqual(result["bytes_scanned"], 4 * result["limits"]["bytes"])

    def test_cross_chunk_same_inode_overwrite_discards_earlier_file_evidence(self):
        older = self.root / "log/seekdb.log.1"
        current = self.root / "log/seekdb.log"
        older.write_text("old\n", encoding="utf-8")
        current.write_text("current\n", encoding="utf-8")
        os.utime(older, ns=(1_000_000_000, 1_000_000_000))
        os.utime(current, ns=(2_000_000_000, 2_000_000_000))
        self.run_tool(initialize=True)
        initial = json.loads(self.state.read_text())
        older_start = older.stat().st_size
        with older.open("a", encoding="utf-8") as stream:
            stream.write(DOMAIN + "\n")
        with current.open("a", encoding="utf-8") as stream:
            stream.write(PENDING + "\n")
        os.utime(older, ns=(1_000_000_000, 1_000_000_000))
        os.utime(current, ns=(2_000_000_000, 2_000_000_000))
        original_marker = COLLECTOR.marker
        original_bytes = COLLECTOR.LIMITS["bytes"]
        COLLECTOR.LIMITS["bytes"] = len((DOMAIN + "\n").encode()) + 1

        def overwrite_earlier_window(line, probe):
            parsed = original_marker(line, probe)
            if parsed[0] and parsed[0]["tag"] == "PENDING_DDL_SCHEMA_RETRY":
                with older.open("r+b") as stream:
                    stream.seek(older_start)
                    stream.write(b"X")
            return parsed

        try:
            with mock.patch.object(COLLECTOR, "marker",
                                   side_effect=overwrite_earlier_window), \
                    self.assertRaises(SystemExit) as raised:
                self.run_in_process("probe-1", require_complete=True, max_chunks=4)
        finally:
            COLLECTOR.LIMITS["bytes"] = original_bytes
        self.assertEqual(3, raised.exception.code)
        result = json.loads(self.output.read_text())
        self.assertEqual("partial", result["coverage"])
        self.assertNotIn("DBCOMP_DOMAIN_ID_MERGE_INVARIANT",
                         [item["tag"] for item in result["records"]])
        self.assertIn("prefix_changed_after_chunk",
                      {item["reason"] for item in result["skips"]})
        older_info = older.stat()
        older_id = f"{older_info.st_dev}:{older_info.st_ino}"
        self.assertEqual(initial[older_id], json.loads(self.state.read_text())[older_id])
        self.assertGreaterEqual(len(result["chunks"]), 2)

    def test_missing_initialized_rotation_makes_absence_inconclusive(self):
        log = self.root / "log/seekdb.log"
        log.write_text("startup\n", encoding="utf-8")
        self.run_tool(initialize=True)
        log.rename(self.root / "gone")
        log.write_text("replacement\n", encoding="utf-8")
        result = self.run_tool()
        self.assertEqual("partial", result["coverage"])
        self.assertIn("tracked_file_missing", {item["reason"] for item in result["skips"]})

    def test_incomplete_marker_line_is_replayed_after_next_append(self):
        log = self.root / "log/seekdb.log"
        log.write_text("startup\n", encoding="utf-8")
        self.run_tool(initialize=True)
        split = len(PENDING) // 2
        with log.open("a", encoding="utf-8") as stream:
            stream.write(PENDING[:split])
        first = self.run_tool("probe-1", max_chunks=4)
        self.assertEqual("partial", first["coverage"])
        self.assertEqual([], first["records"])
        with log.open("a", encoding="utf-8") as stream:
            stream.write(PENDING[split:] + "\n")
        second = self.run_tool("probe-2")
        self.assertEqual("complete", second["coverage"])
        self.assertEqual(["PENDING_DDL_SCHEMA_RETRY"],
                         [item["tag"] for item in second["records"]])

    def test_partial_tail_keeps_only_verified_complete_line_prefix(self):
        log = self.root / "log/seekdb.log"
        log.write_text("startup\n", encoding="utf-8")
        self.run_tool(initialize=True)
        start = log.stat().st_size
        with log.open("a", encoding="utf-8") as stream:
            stream.write(DOMAIN + "\nunfinished")
        result = self.run_tool("probe-1")
        info = log.stat()
        identity = f"{info.st_dev}:{info.st_ino}"
        self.assertEqual("partial", result["coverage"])
        self.assertEqual(["DBCOMP_DOMAIN_ID_MERGE_INVARIANT"],
                         [item["tag"] for item in result["records"]])
        self.assertEqual(start + len((DOMAIN + "\n").encode()),
                         json.loads(self.state.read_text())[identity])
        self.assertIn("incomplete_line", {item["reason"] for item in result["skips"]})

    def test_marker_missing_required_field_is_partial_without_record(self):
        malformed = PENDING.replace(", trans_stat=1", "")
        (self.root / "log/seekdb.log").write_text(malformed + "\n", encoding="utf-8")
        result = self.run_tool(max_chunks=4)
        self.assertEqual("partial", result["coverage"])
        self.assertEqual([], result["records"])
        self.assertIn("marker_parse_error", {item["reason"] for item in result["skips"]})

    def test_hard_time_limit_writes_partial_json(self):
        (self.root / "log/seekdb.log").write_text("line\n" * 100, encoding="utf-8")
        original_marker = COLLECTOR.marker
        original_seconds = COLLECTOR.LIMITS["seconds"]
        COLLECTOR.LIMITS["seconds"] = 0.02
        COLLECTOR.marker = lambda *_: (time.sleep(0.01), False)
        argv = [str(TOOL), "--base-dir", str(self.root), "--output", str(self.output),
                "--state", str(self.state), "--probe", "probe-1"]
        try:
            with mock.patch.object(sys, "argv", argv):
                COLLECTOR.main()
        finally:
            COLLECTOR.marker = original_marker
            COLLECTOR.LIMITS["seconds"] = original_seconds
        result = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual("partial", result["coverage"])
        self.assertIn("time_limit", {item["reason"] for item in result["skips"]})
        info = (self.root / "log/seekdb.log").stat()
        self.assertLess(json.loads(self.state.read_text())[f"{info.st_dev}:{info.st_ino}"],
                        info.st_size)

    def test_require_complete_fails_after_writing_partial_json(self):
        (self.root / "log/seekdb.log").write_text(PENDING, encoding="utf-8")
        command = ["python3", str(TOOL), "--base-dir", str(self.root),
                   "--output", str(self.output), "--state", str(self.state),
                   "--probe", "probe-1", "--require-complete"]
        result = subprocess.run(command, check=False)
        self.assertEqual(3, result.returncode)
        self.assertEqual("partial", json.loads(self.output.read_text())["coverage"])

    def test_timeout_preserves_unvisited_file_offset(self):
        older = self.root / "log/seekdb.log.1"
        current = self.root / "log/seekdb.log"
        older.write_text("old\n", encoding="utf-8")
        current.write_text("current\n", encoding="utf-8")
        self.run_tool(initialize=True)
        initial = json.loads(self.state.read_text())
        with older.open("a", encoding="utf-8") as stream:
            stream.write("line\n" * 100)
        with current.open("a", encoding="utf-8") as stream:
            stream.write("new\n")
        os.utime(older, ns=(1_000_000_000, 1_000_000_000))
        os.utime(current, ns=(2_000_000_000, 2_000_000_000))
        original_marker = COLLECTOR.marker
        original_seconds = COLLECTOR.LIMITS["seconds"]
        COLLECTOR.LIMITS["seconds"] = 0.02
        COLLECTOR.marker = lambda *_: (time.sleep(0.01), False)
        argv = [str(TOOL), "--base-dir", str(self.root), "--output", str(self.output),
                "--state", str(self.state), "--probe", "probe-1"]
        try:
            with mock.patch.object(sys, "argv", argv):
                COLLECTOR.main()
        finally:
            COLLECTOR.marker = original_marker
            COLLECTOR.LIMITS["seconds"] = original_seconds
        after = json.loads(self.state.read_text())
        current_info = current.stat()
        current_id = f"{current_info.st_dev}:{current_info.st_ino}"
        self.assertEqual(initial[current_id], after[current_id])

    def test_record_limit_is_global_across_files(self):
        content = (PENDING + "\n") * 200
        (self.root / "log/seekdb.log.1").write_text(content, encoding="utf-8")
        (self.root / "log/seekdb.log").write_text(content, encoding="utf-8")
        result = self.run_tool(max_chunks=4)
        self.assertEqual(256, len(result["records"]))
        self.assertEqual("partial", result["coverage"])
        self.assertIn("record_limit", {item["reason"] for item in result["skips"]})

    def test_rotation_read_failure_does_not_advance_offset(self):
        log = self.root / "log/seekdb.log"
        log.write_text("old\n", encoding="utf-8")
        self.run_tool(initialize=True)
        initial = json.loads(self.state.read_text())
        with log.open("a", encoding="utf-8") as stream:
            stream.write(PENDING + "\n")
        argv = [str(TOOL), "--base-dir", str(self.root), "--output", str(self.output),
                "--state", str(self.state), "--probe", "probe-1"]
        fake_stat = types.SimpleNamespace(st_dev=-1, st_ino=-1)
        with mock.patch.object(sys, "argv", argv), mock.patch.object(
                COLLECTOR.os, "fstat", return_value=fake_stat):
            COLLECTOR.main()
        self.assertEqual(initial, json.loads(self.state.read_text()))
        result = json.loads(self.output.read_text())
        self.assertEqual("partial", result["coverage"])
        self.assertIn("rotated_during_scan", {item["reason"] for item in result["skips"]})

    def test_copytruncate_restarts_at_zero_and_extracts_new_marker(self):
        log = self.root / "log/seekdb.log"
        log.write_text("x" * 4096 + "\n", encoding="utf-8")
        self.run_tool(initialize=True)
        log.write_text(PENDING + "\n", encoding="utf-8")
        result = self.run_tool()
        self.assertEqual("partial", result["coverage"])
        self.assertEqual(["PENDING_DDL_SCHEMA_RETRY"],
                         [item["tag"] for item in result["records"]])
        self.assertIn("file_truncated", {item["reason"] for item in result["skips"]})


if __name__ == "__main__":
    unittest.main()
