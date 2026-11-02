#!/usr/bin/env python3

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "compare-paired-fts.py"
CONFIG = ("rows", "batch", "rounds", "query_rounds", "samples", "warmup", "skip_load")
HITS = ("query_cn_hits", "query_beng_hits", "query_mixed_hits", "query_limit_hits")
PERFORMANCE = (
    "raw_load_sec",
    "build_total_sec",
    "build_ik_all_sec",
    "build_ik_content_sec",
    "build_beng_en_sec",
    "tokenize_ik_avg_ms",
    "tokenize_beng_avg_ms",
    "query_cn_avg_ms",
    "query_beng_avg_ms",
    "query_mixed_avg_ms",
    "query_limit_avg_ms",
)


def report(candidate=False, regression=False, nonfinite=False):
    values = {metric: 1 for metric in CONFIG}
    values.update({metric: 3 for metric in HITS})
    values["select1_avg_ms"] = 1
    values.update({metric: 8 if candidate else 10 for metric in PERFORMANCE})
    if regression:
        values["raw_load_sec"] = 11
    lines = ["{}: {}".format(metric, value) for metric, value in values.items()]
    if nonfinite:
        lines = [line for line in lines if not line.startswith("raw_load_sec:")]
        lines.append("raw_load_sec: " + "9" * 400)
    return "\n".join(lines) + "\n"


def outcome(rows):
    return {"ok": True, "rows": rows}


def probe(label, score="1.0"):
    ordering = outcome([["1"], ["2"]])
    invalid = {"ok": False, "error": {"code": 1300, "message_sha256": "same"}}
    return {
        "schema_version": 1,
        "label": label,
        "seed": "fts-sort-correctness-v1",
        "status": "passed",
        "cleanup": {"dropped": True},
        "ordering": {
            "utf8mb4_general_ci": {"legacy": ordering, "encoded": ordering, "equal": True},
            "utf8mb4_bin": {"legacy": ordering, "encoded": ordering, "equal": True},
        },
        "invalid_utf8": {"false": invalid, "true": invalid, "equal": True},
        "fts": {
            "initial": {"database": outcome([["1", score], ["2", "0.5"]])},
            "post_update": {"database": outcome([["6", "1.2"]])},
            "post_delete": {"repeated": outcome([["3", "0.7"]])},
        },
    }


class ComparatorTest(unittest.TestCase):
    def run_comparator(self, *, candidate_report=None, candidate_probe=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reports = {
                "base-before": report(),
                "candidate": candidate_report or report(candidate=True),
                "base-after": report(),
            }
            probes = {
                "base-before": probe("base-before"),
                "candidate": candidate_probe or probe("candidate", "1.0000005"),
                "base-after": probe("base-after"),
            }
            command = [sys.executable, str(SCRIPT)]
            for name, content in reports.items():
                path = root / (name + ".txt")
                path.write_text(content, encoding="utf-8")
                command.extend(("--" + name, str(path)))
            for name, content in probes.items():
                path = root / (name + ".json")
                path.write_text(json.dumps(content), encoding="utf-8")
                command.extend(("--" + name + "-correctness", str(path)))
            output = root / "comparison.json"
            command.extend(("--output", str(output)))
            result = subprocess.run(command, text=True, capture_output=True, check=False)
            return result, json.loads(output.read_text(encoding="utf-8"))

    def test_accepts_matching_probe_and_improvement(self):
        result, comparison = self.run_comparator()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(comparison["valid"])
        self.assertTrue(comparison["accepted"])
        self.assertTrue(comparison["correctness"]["passed"])
        self.assertEqual(
            comparison["correctness"]["not_verified"],
            ["low_memory_spill", "mvcc_concurrency"],
        )

    def test_rejects_probe_hit_mismatch(self):
        changed = probe("candidate")
        changed["fts"]["post_delete"]["repeated"]["rows"][0][0] = "4"
        result, comparison = self.run_comparator(candidate_probe=changed)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(comparison["valid"])
        self.assertIn("FTS hit IDs mismatch", comparison["errors"][0])

    def test_rejects_nonfinite_benchmark_metric(self):
        result, comparison = self.run_comparator(candidate_report=report(nonfinite=True))
        self.assertEqual(result.returncode, 2)
        self.assertFalse(comparison["valid"])
        self.assertIn("non-finite metric", comparison["errors"][0])

    def test_rejects_nonfinite_probe_rank(self):
        changed = probe("candidate", "nan")
        result, comparison = self.run_comparator(candidate_probe=changed)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(comparison["valid"])
        self.assertIn("duplicate or non-finite", comparison["errors"][0])

    def test_material_regression_fails_acceptance_gate(self):
        result, comparison = self.run_comparator(
            candidate_report=report(candidate=True, regression=True)
        )
        self.assertEqual(result.returncode, 1)
        self.assertTrue(comparison["valid"])
        self.assertFalse(comparison["accepted"])
        self.assertFalse(comparison["material_regression_gate"]["passed"])
        self.assertTrue(comparison["material_regressions_over_5_percent"])


if __name__ == "__main__":
    unittest.main()
