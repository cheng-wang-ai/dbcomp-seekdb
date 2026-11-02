#!/usr/bin/env python3

import argparse
import importlib.util
import unittest
from pathlib import Path


SDB_PATH = Path(__file__).resolve().with_name("sdb.py")
SPEC = importlib.util.spec_from_file_location("seekdb_sdb", SDB_PATH)
sdb = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sdb)


class StartLogLevelTest(unittest.TestCase):
    def test_default_does_not_change_start_command(self):
        args = argparse.Namespace(
            binary="/tmp/seekdb",
            port=2881,
            nodaemon=False,
            log_level=None,
            parameter=["memory_budget=2G"],
        )
        self.assertEqual(
            sdb.build_start_command(args, Path("/tmp/instance")),
            [
                "/tmp/seekdb",
                "--base-dir=/tmp/instance",
                "--port=2881",
                "--parameter",
                "memory_budget=2G",
            ],
        )

    def test_log_level_is_forwarded_to_seekdb(self):
        args = argparse.Namespace(
            binary="/tmp/seekdb",
            port=2881,
            nodaemon=True,
            log_level="WARN",
            parameter=[],
        )
        self.assertEqual(
            sdb.build_start_command(args, Path("/tmp/instance")),
            [
                "/tmp/seekdb",
                "--base-dir=/tmp/instance",
                "--port=2881",
                "--nodaemon",
                "--log-level",
                "WARN",
            ],
        )

    def test_parser_rejects_unknown_log_level(self):
        parser = sdb.create_parser()
        with self.assertRaises(SystemExit):
            parser.parse_args(
                [
                    "start",
                    "--binary",
                    "/tmp/seekdb",
                    "--base-dir",
                    "/tmp/instance",
                    "--log-level",
                    "DBA_WARN",
                ]
            )

    def test_stop_parser_requires_explicit_strict_match(self):
        parser = sdb.create_parser()
        default = parser.parse_args(["stop", "--base-dir", "/tmp/instance"])
        strict = parser.parse_args(
            ["stop", "--base-dir", "/tmp/instance", "--require-match"])
        self.assertFalse(default.require_match)
        self.assertTrue(strict.require_match)


if __name__ == "__main__":
    unittest.main()
