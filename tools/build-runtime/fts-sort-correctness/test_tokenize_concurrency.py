import importlib.util
from pathlib import Path
import threading
import unittest
from unittest import mock


spec = importlib.util.spec_from_file_location(
    "tokenize_probe", Path(__file__).with_name("fts_sort_correctness.py"))
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class IsolationClient:
    def __init__(self, failure=None):
        self.failure = failure
        self.serial_thread = threading.get_ident()

    def run(self, sql, check=False):
        concurrent = threading.get_ident() != self.serial_thread
        if self.failure == "serial":
            return {"ok": False, "rows": []}
        if concurrent and self.failure == "error":
            return {"ok": False, "rows": []}
        return {"ok": True, "rows": [["corrupted" if concurrent and
                                         self.failure == "mismatch" else sql]]}


class TokenizeConcurrencyTests(unittest.TestCase):
    def test_corpus_covers_modes_outputs_and_multiple_ik_batches(self):
        sql = probe.tokenize_concurrency_sql()
        self.assertEqual(len(sql), 24)
        self.assertTrue(all("'ik'" in value for value in sql))
        self.assertTrue(any('"ik_mode": "smart"' in value for value in sql))
        self.assertTrue(any('"ik_mode": "max_word"' in value for value in sql))
        self.assertTrue(any('"output": "all"' in value for value in sql))
        self.assertTrue(any('"output": "default"' in value for value in sql))
        self.assertGreater(max(len(value) for value in sql), 6000)
        self.assertTrue(any("UNHEX('')" in value for value in sql))

    def test_independent_sessions_match_all_serial_results(self):
        result = probe.tokenize_concurrency_probe(IsolationClient())
        self.assertTrue(result["passed"])
        self.assertEqual(sum(row["checked"] for row in result["sessions"]), 192)

    def test_mismatch_or_query_error_fails_closed(self):
        for failure in ("mismatch", "error"):
            with self.subTest(failure=failure):
                result = probe.tokenize_concurrency_probe(IsolationClient(failure))
                self.assertFalse(result["passed"])

    def test_serial_error_prevents_parallel_comparison(self):
        with mock.patch.object(probe, "ThreadPoolExecutor") as pool:
            result = probe.tokenize_concurrency_probe(IsolationClient("serial"))
        self.assertFalse(result["passed"])
        pool.assert_not_called()


if __name__ == "__main__":
    unittest.main()
