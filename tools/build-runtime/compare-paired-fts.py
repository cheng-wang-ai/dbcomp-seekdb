#!/usr/bin/env python3
"""Compare same-runner base/candidate/base FTS benchmark reports."""

import argparse
import json
import math
import re
import sys
from pathlib import Path
from statistics import mean

METRIC_RE = re.compile(r"^\s*([A-Za-z0-9_]+):\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+))\s*$")
CONFIG = ("rows", "batch", "rounds", "query_rounds", "samples", "warmup", "skip_load")
HITS = ("query_cn_hits", "query_beng_hits", "query_mixed_hits", "query_limit_hits")
CATEGORIES = {
    "build": ("build_ik_all_sec", "build_ik_content_sec", "build_beng_en_sec"),
    "tokenize": ("tokenize_ik_avg_ms", "tokenize_beng_avg_ms"),
    "query": ("query_cn_avg_ms", "query_beng_avg_ms", "query_mixed_avg_ms", "query_limit_avg_ms"),
}
PERFORMANCE = ("raw_load_sec", "build_total_sec", *(m for values in CATEGORIES.values() for m in values))
PROBE_SCORE_TOLERANCE = 1e-6


def load_report(path):
    result = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = METRIC_RE.match(line)
        if match:
            metric = match.group(1)
            if metric in result:
                raise ValueError("duplicate metric {} in {}".format(metric, path))
            value = float(match.group(2))
            if not math.isfinite(value):
                raise ValueError("non-finite metric {} in {}".format(metric, path))
            result[metric] = value
    return result


def load_probe(path):
    with path.open(encoding="utf-8") as input_file:
        probe = json.load(input_file)
    if not isinstance(probe, dict):
        raise ValueError("correctness probe is not an object: {}".format(path))
    if probe.get("schema_version") != 1 or probe.get("seed") != "fts-sort-correctness-v1":
        raise ValueError("unexpected correctness probe schema: {}".format(path))
    if probe.get("status") != "passed":
        raise ValueError("correctness probe did not pass: {}".format(path))
    cleanup = probe.get("cleanup")
    if not isinstance(cleanup, dict) or cleanup.get("dropped") is not True:
        raise ValueError("correctness probe cleanup did not succeed: {}".format(path))
    return probe


def comparable_ordering(probe, name):
    ordering = probe.get("ordering")
    if not isinstance(ordering, dict) or not ordering:
        raise ValueError("{} has no ordering results".format(name))
    comparable = {}
    for collation, result in ordering.items():
        if not isinstance(result, dict) or result.get("equal") is not True:
            raise ValueError("{} ordering paths differ for {}".format(name, collation))
        legacy, encoded = result.get("legacy"), result.get("encoded")
        if not isinstance(legacy, dict) or legacy.get("ok") is not True:
            raise ValueError("{} legacy ordering failed for {}".format(name, collation))
        if legacy != encoded or not isinstance(legacy.get("rows"), list):
            raise ValueError("{} encoded ordering differs for {}".format(name, collation))
        comparable[collation] = legacy["rows"]
    return comparable


def comparable_invalid_utf8(probe, name):
    result = probe.get("invalid_utf8")
    if not isinstance(result, dict) or result.get("equal") is not True:
        raise ValueError("{} invalid UTF-8 paths differ".format(name))
    before, after = result.get("false"), result.get("true")
    if not isinstance(before, dict) or before != after:
        raise ValueError("{} invalid UTF-8 outcomes differ".format(name))
    return before


def comparable_fts(probe, name):
    fts = probe.get("fts")
    if not isinstance(fts, dict) or not fts:
        raise ValueError("{} has no FTS results".format(name))
    comparable = {}
    for stage, queries in fts.items():
        if not isinstance(queries, dict) or not queries:
            raise ValueError("{} has invalid FTS stage {}".format(name, stage))
        comparable[stage] = {}
        for query, result in queries.items():
            if not isinstance(result, dict) or result.get("ok") is not True:
                raise ValueError("{} FTS query failed: {}/{}".format(name, stage, query))
            rows = result.get("rows")
            if not isinstance(rows, list):
                raise ValueError("{} FTS query has no rows: {}/{}".format(name, stage, query))
            parsed = []
            seen_ids = set()
            for row in rows:
                if not isinstance(row, list) or len(row) != 2:
                    raise ValueError("{} FTS row is malformed: {}/{}".format(name, stage, query))
                try:
                    ident, score = int(row[0]), float(row[1])
                except (TypeError, ValueError):
                    raise ValueError("{} FTS row is non-numeric: {}/{}".format(name, stage, query))
                if ident in seen_ids or not math.isfinite(score):
                    raise ValueError("{} FTS row is duplicate or non-finite: {}/{}".format(name, stage, query))
                seen_ids.add(ident)
                parsed.append((ident, score))
            comparable[stage][query] = parsed
    return comparable


def compare_probe_results(probes):
    normalized = {}
    expected_labels = {
        "base_before": "base-before",
        "candidate": "candidate",
        "base_after": "base-after",
    }
    for name, probe in probes.items():
        if probe.get("label") != expected_labels[name]:
            raise ValueError("unexpected correctness probe label for {}".format(name))
        normalized[name] = {
            "ordering": comparable_ordering(probe, name),
            "invalid_utf8": comparable_invalid_utf8(probe, name),
            "fts": comparable_fts(probe, name),
        }
    baseline = normalized["base_before"]
    expected_stages = {"initial", "post_update", "post_delete"}
    if set(baseline["fts"]) != expected_stages:
        raise ValueError("correctness probe does not cover initial/update/delete FTS stages")
    for name in ("candidate", "base_after"):
        current = normalized[name]
        if current["ordering"] != baseline["ordering"]:
            raise ValueError("ordering mismatch between base_before and {}".format(name))
        if current["invalid_utf8"] != baseline["invalid_utf8"]:
            raise ValueError("invalid UTF-8 mismatch between base_before and {}".format(name))
        if current["fts"].keys() != baseline["fts"].keys():
            raise ValueError("FTS stages mismatch between base_before and {}".format(name))
        for stage, baseline_queries in baseline["fts"].items():
            current_queries = current["fts"][stage]
            if current_queries.keys() != baseline_queries.keys():
                raise ValueError("FTS queries mismatch for {} in {}".format(stage, name))
            for query, baseline_rows in baseline_queries.items():
                current_rows = current_queries[query]
                if [row[0] for row in current_rows] != [row[0] for row in baseline_rows]:
                    raise ValueError("FTS hit IDs mismatch for {}/{} in {}".format(stage, query, name))
                for (_, baseline_score), (_, current_score) in zip(baseline_rows, current_rows):
                    if not math.isclose(
                        baseline_score,
                        current_score,
                        rel_tol=PROBE_SCORE_TOLERANCE,
                        abs_tol=PROBE_SCORE_TOLERANCE,
                    ):
                        raise ValueError("FTS rank mismatch for {}/{} in {}".format(stage, query, name))
    return {
        "passed": True,
        "score_tolerance": PROBE_SCORE_TOLERANCE,
        "stages": sorted(baseline["fts"]),
        "not_verified": ["low_memory_spill", "mvcc_concurrency"],
    }


def delta(first, second):
    midpoint = mean((first, second))
    if midpoint <= 0:
        raise ValueError("cannot compare non-positive values")
    return abs(first - second) / midpoint


def equal_values(reports, metric, kind):
    values = {name: report[metric] for name, report in reports.items()}
    if len(set(values.values())) != 1:
        raise ValueError("{} mismatch for {}: {}".format(kind, metric, values))
    return next(iter(values.values()))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-before", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--base-after", type=Path, required=True)
    parser.add_argument("--base-before-correctness", type=Path, required=True)
    parser.add_argument("--candidate-correctness", type=Path, required=True)
    parser.add_argument("--base-after-correctness", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = {"valid": False, "accepted": False, "errors": []}
    status = 0
    try:
        reports = {
            "base_before": load_report(args.base_before),
            "candidate": load_report(args.candidate),
            "base_after": load_report(args.base_after),
        }
        probes = {
            "base_before": load_probe(args.base_before_correctness),
            "candidate": load_probe(args.candidate_correctness),
            "base_after": load_probe(args.base_after_correctness),
        }
        correctness = compare_probe_results(probes)
        for name, report in reports.items():
            for metric in (*CONFIG, *HITS, "select1_avg_ms", *PERFORMANCE):
                if metric not in report or not math.isfinite(report[metric]) or report[metric] < 0:
                    raise ValueError("{} missing non-negative metric {}".format(name, metric))
            for metric in (*HITS, "select1_avg_ms", *PERFORMANCE):
                if report[metric] == 0:
                    raise ValueError("{} has zero metric {}".format(name, metric))

        config = {metric: equal_values(reports, metric, "config") for metric in CONFIG}
        hits = {metric: equal_values(reports, metric, "query result") for metric in HITS}
        drift, improvement, regressions = {}, {}, []
        for metric in PERFORMANCE:
            before, after = reports["base_before"][metric], reports["base_after"][metric]
            baseline, candidate = mean((before, after)), reports["candidate"][metric]
            drift[metric] = delta(before, after)
            improvement[metric] = (baseline - candidate) / baseline
            if improvement[metric] < -0.05:
                regressions.append({"metric": metric, "regression": -improvement[metric]})

        categories = {}
        for category, metrics in CATEGORIES.items():
            categories[category] = {
                "baseline_drift": mean(drift[m] for m in metrics),
                "candidate_improvement": mean(improvement[m] for m in metrics),
                "metrics": {m: {"baseline_drift": drift[m], "candidate_improvement": improvement[m]} for m in metrics},
            }
        category_gain = mean(value["candidate_improvement"] for value in categories.values())
        category_drift = mean(value["baseline_drift"] for value in categories.values())
        before = reports["base_before"]["select1_avg_ms"]
        after = reports["base_after"]["select1_avg_ms"]
        select_drift = delta(before, after)
        select_gain = (mean((before, after)) - reports["candidate"]["select1_avg_ms"]) / mean((before, after))
        stable = max(drift.values()) <= 0.10 and select_drift <= 0.15
        beneficial = category_gain >= 0.05 and category_gain > 2 * category_drift
        no_material_regressions = not regressions
        accepted = stable and beneficial and no_material_regressions
        result.update({
            "valid": True, "accepted": accepted, "config": config, "hits": hits,
            "correctness": correctness,
            "stability": {"passed": stable, "maximum_metric_drift": max(drift.values()),
                          "select1_drift": select_drift, "measured_equal_category_drift": category_drift},
            "benefit": {"passed": beneficial, "equal_category_improvement": category_gain,
                        "required_minimum": 0.05, "required_over_drift": 2 * category_drift,
                        "select1_improvement": select_gain},
            "categories": categories, "material_regressions_over_5_percent": regressions,
            "material_regression_gate": {"passed": no_material_regressions},
        })
        if not accepted:
            status = 1
    except (json.JSONDecodeError, KeyError, OSError, ValueError) as exc:
        result["errors"].append(str(exc))
        status = 2
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return status


if __name__ == "__main__":
    sys.exit(main())
