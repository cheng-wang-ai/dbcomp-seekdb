#!/usr/bin/env python3

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1] / "collect-fts-markers.py"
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


class CollectorTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "log").mkdir()
        self.output = self.root / "coverage.json"
        self.state = self.root / "state.json"

    def tearDown(self):
        self.temp.cleanup()

    def run_tool(self, probe="probe-1", initialize=False):
        command = ["python3", str(TOOL), "--base-dir", str(self.root),
                   "--output", str(self.output), "--state", str(self.state),
                   "--probe", probe]
        if initialize:
            command.append("--initialize")
        subprocess.run(command, check=True)
        return json.loads(self.output.read_text(encoding="utf-8"))

    def test_reads_marker_before_two_megabyte_tail_and_sanitizes(self):
        log = self.root / "log/seekdb.log"
        malicious = ('SELECT "PENDING_DDL_SCHEMA_RETRY requested_schema_version=999 '
                     'secret raw SQL"\n')
        log.write_text(PENDING + "\n" + malicious + "x" * (3 * 1024 * 1024),
                       encoding="utf-8")
        result = self.run_tool()
        self.assertEqual("complete", result["coverage"])
        self.assertEqual(["PENDING_DDL_SCHEMA_RETRY"],
                         [item["tag"] for item in result["records"]])
        serialized = json.dumps(result)
        self.assertNotIn("secret raw SQL", serialized)
        self.assertNotIn("999", serialized)
        self.assertNotIn("PENDING_DDL_SCHEMA_RETRY", log.read_bytes()[-2097152:].decode())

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

    def test_byte_bound_is_explicit_and_partial(self):
        (self.root / "log/seekdb.log").write_bytes(b"z" * (17 * 1024 * 1024))
        result = self.run_tool()
        self.assertEqual("partial", result["coverage"])
        self.assertEqual(16 * 1024 * 1024, result["bytes_scanned"])
        self.assertIn("byte_limit", {item["reason"] for item in result["skips"]})

    def test_missing_initialized_rotation_makes_absence_inconclusive(self):
        log = self.root / "log/seekdb.log"
        log.write_text("startup\n", encoding="utf-8")
        self.run_tool(initialize=True)
        log.rename(self.root / "gone")
        log.write_text("replacement\n", encoding="utf-8")
        result = self.run_tool()
        self.assertEqual("partial", result["coverage"])
        self.assertIn("tracked_file_missing", {item["reason"] for item in result["skips"]})


if __name__ == "__main__":
    unittest.main()
