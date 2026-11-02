#!/usr/bin/env python3
"""Compare same-runner base/candidate/base FTS benchmark reports."""

import argparse
import json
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


def load_report(path):
    result = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = METRIC_RE.match(line)
        if match:
            result[match.group(1)] = float(match.group(2))
    return result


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
        for name, report in reports.items():
            for metric in (*CONFIG, *HITS, "select1_avg_ms", *PERFORMANCE):
                if metric not in report or report[metric] < 0:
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
        result.update({
            "valid": True, "accepted": stable and beneficial, "config": config, "hits": hits,
            "stability": {"passed": stable, "maximum_metric_drift": max(drift.values()),
                          "select1_drift": select_drift, "measured_equal_category_drift": category_drift},
            "benefit": {"passed": beneficial, "equal_category_improvement": category_gain,
                        "required_minimum": 0.05, "required_over_drift": 2 * category_drift,
                        "select1_improvement": select_gain},
            "categories": categories, "material_regressions_over_5_percent": regressions,
        })
    except (KeyError, OSError, ValueError) as exc:
        result["errors"].append(str(exc))
        status = 2
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return status


if __name__ == "__main__":
    sys.exit(main())
