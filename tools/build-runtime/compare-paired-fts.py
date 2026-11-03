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
EXPECTED_CONCURRENT_IDS = {
    "concurrentmarker": ["1", "900001"],
    "insertedmarker": ["900001"],
    "updatedmarker": ["1"],
    "deletemarker": [],
}
EXPECTED_SORT_IDS = {str(ident) for ident in range(1, 29)}
EXPECTED_ORDERING_MODES = {
    "utf8mb4_general_ci": "legacy_encoded_equal",
    "equal_values_utf8mb4_general_ci": "legacy_encoded_equal",
    "utf8mb4_bin": "legacy_encoded_equal",
    "equal_values_utf8mb4_bin": "legacy_encoded_equal",
    "utf8mb4_unicode_ci": "legacy_only_unsupported_encoded",
    "equal_values_utf8mb4_unicode_ci": "legacy_encoded_equal",
    "binary": "legacy_encoded_equal",
    "equal_values_binary": "legacy_encoded_equal",
}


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
    if probe.get("schema_version") != 2 or probe.get("seed") != "fts-sort-correctness-v2":
        raise ValueError("unexpected correctness probe schema: {}".format(path))
    if probe.get("extended") is not True:
        raise ValueError("correctness probe did not run extended QA: {}".format(path))
    if probe.get("status") != "passed":
        raise ValueError("correctness probe did not pass: {}".format(path))
    cleanup = probe.get("cleanup")
    if not isinstance(cleanup, dict) or cleanup.get("dropped") is not True:
        raise ValueError("correctness probe cleanup did not succeed: {}".format(path))
    return probe


def complete_order_rows(outcome, name, collation, path, equal_values):
    if not isinstance(outcome, dict) or outcome.get("ok") is not True:
        raise ValueError("{} {} ordering failed for {}".format(name, path, collation))
    rows = outcome.get("rows")
    expected_columns = 2 if equal_values else 1
    if not isinstance(rows, list) or any(
        not isinstance(row, list) or len(row) != expected_columns
        or (equal_values and str(row[1]) != "1") for row in rows
    ):
        raise ValueError("{} {} ordering rows are malformed for {}".format(
            name, path, collation))
    ids = [str(row[0]) for row in rows]
    if len(ids) != len(EXPECTED_SORT_IDS) or set(ids) != EXPECTED_SORT_IDS:
        raise ValueError("{} {} ordering rows are incomplete for {}".format(
            name, path, collation))
    return ids


def comparable_ordering(probe, name):
    ordering = probe.get("ordering")
    if not isinstance(ordering, dict) or set(ordering) != set(EXPECTED_ORDERING_MODES):
        raise ValueError("{} ordering matrix is incomplete".format(name))
    comparable = {}
    for collation, result in ordering.items():
        expected_mode = EXPECTED_ORDERING_MODES[collation]
        if not isinstance(result, dict) or result.get("mode") != expected_mode:
            raise ValueError("{} has invalid ordering mode for {}".format(name, collation))
        legacy, encoded = result.get("legacy"), result.get("encoded")
        equal_values = collation.startswith("equal_values_")
        legacy_ids = complete_order_rows(legacy, name, collation, "legacy", equal_values)
        if expected_mode == "legacy_encoded_equal":
            encoded_ids = complete_order_rows(
                encoded, name, collation, "encoded", equal_values)
            if result.get("equal") is not True or result.get("passed") is not True \
                    or encoded != legacy or encoded_ids != legacy_ids:
                raise ValueError("{} encoded ordering differs for {}".format(name, collation))
            comparable[collation] = {"mode": expected_mode, "rows": legacy_ids}
        else:
            error = encoded.get("error") if isinstance(encoded, dict) else None
            if result.get("passed") is not True or result.get("equal") is not False \
                    or result.get("encoded_supported") is not False \
                    or result.get("encoded_boundary") != "explicit_error_1235_not_supported" \
                    or not isinstance(encoded, dict) or encoded.get("ok") is not False \
                    or not isinstance(error, dict) or error.get("code") != 1235:
                raise ValueError("{} encoded unicode ordering is not explicit error 1235 for {}".format(
                    name, collation))
            comparable[collation] = {
                "mode": expected_mode,
                "legacy_rows": legacy_ids,
                "encoded_error_code": 1235,
            }
    return comparable


def comparable_invalid_utf8(probe, name):
    result = probe.get("invalid_utf8")
    if not isinstance(result, dict) or result.get("equal") is not True:
        raise ValueError("{} invalid UTF-8 paths differ".format(name))
    before, after = result.get("false"), result.get("true")
    if not isinstance(before, dict) or before != after:
        raise ValueError("{} invalid UTF-8 outcomes differ".format(name))
    return before


def comparable_queries(queries, name, scope, allow_empty=False):
    if not isinstance(queries, dict) or (not queries and not allow_empty):
        raise ValueError("{} has invalid query results for {}".format(name, scope))
    comparable = {}
    for query, result in queries.items():
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise ValueError("{} query failed: {}/{}".format(name, scope, query))
        rows = result.get("rows")
        if not isinstance(rows, list):
            raise ValueError("{} query has no rows: {}/{}".format(name, scope, query))
        parsed = []
        seen_ids = set()
        for row in rows:
            if not isinstance(row, list) or len(row) != 2:
                raise ValueError("{} row is malformed: {}/{}".format(name, scope, query))
            try:
                ident, score = int(row[0]), float(row[1])
            except (TypeError, ValueError):
                raise ValueError("{} row is non-numeric: {}/{}".format(name, scope, query))
            if ident in seen_ids or not math.isfinite(score):
                raise ValueError("{} row is duplicate or non-finite: {}/{}".format(name, scope, query))
            seen_ids.add(ident)
            parsed.append((ident, score))
        comparable[query] = parsed
    return comparable


def comparable_fts(probe, name):
    fts = probe.get("fts")
    if not isinstance(fts, dict) or not fts:
        raise ValueError("{} has no FTS results".format(name))
    return {
        stage: comparable_queries(queries, name, "FTS/{}".format(stage))
        for stage, queries in fts.items()
    }


def comparable_spill(probe, name):
    spill = probe.get("spill")
    if not isinstance(spill, dict) or spill.get("passed") is not True:
        raise ValueError("{} extended spill probe did not pass".format(name))
    if spill.get("ordering_equal") is not True or spill.get("both_paths_spilled") is not True:
        raise ValueError("{} spill paths lack equal ordering or spill evidence".format(name))
    data = spill.get("data")
    if not isinstance(data, dict) or data.get("at_least_32_mib") is not True:
        raise ValueError("{} spill data is smaller than 32 MiB".format(name))
    try:
        rows, byte_count = int(data["rows"]), int(data["bytes"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("{} spill data counts are invalid".format(name))
    if rows <= 0 or byte_count < 32 * 1024 * 1024:
        raise ValueError("{} spill data counts are insufficient".format(name))
    normalized = {"rows": rows}
    path_ordering = {}
    for path_name in ("legacy", "encoded"):
        path = spill.get(path_name)
        if not isinstance(path, dict):
            raise ValueError("{} has no {} spill path".format(name, path_name))
        ordering, workarea = path.get("ordering"), path.get("workarea")
        if not isinstance(ordering, dict) or ordering.get("ok") is not True:
            raise ValueError("{} {} spill ordering failed".format(name, path_name))
        if ordering.get("count") != rows or not re.fullmatch(r"[0-9a-f]{64}", str(ordering.get("sha256", ""))):
            raise ValueError("{} {} spill ordering summary is invalid".format(name, path_name))
        if not isinstance(workarea, dict) or workarea.get("available") is not True \
                or workarea.get("spill_observed") is not True:
            raise ValueError("{} {} path has no actual spill evidence".format(name, path_name))
        changed = workarea.get("changed")
        if not isinstance(changed, list) or not any(
            isinstance(item, dict)
            and (item.get("onepass_delta", 0) > 0 or item.get("multipass_delta", 0) > 0)
            for item in changed
        ):
            raise ValueError("{} {} path has no spill counter delta".format(name, path_name))
        path_ordering[path_name] = {
            "count": ordering["count"],
            "sha256": ordering["sha256"],
        }
    if path_ordering["legacy"] != path_ordering["encoded"]:
        raise ValueError("{} spill path ordering summaries differ".format(name))
    normalized["ordering"] = path_ordering["legacy"]
    return normalized


def comparable_concurrent_fts(probe, name):
    concurrent = probe.get("concurrent_fts")
    if not isinstance(concurrent, dict) or concurrent.get("passed") is not True:
        raise ValueError("{} concurrent FTS probe did not pass".format(name))
    if concurrent.get("mvcc_evidence") is not True:
        raise ValueError("{} concurrent FTS probe has no MVCC evidence".format(name))
    if concurrent.get("expected_ids") != EXPECTED_CONCURRENT_IDS:
        raise ValueError("{} concurrent FTS expected IDs are invalid".format(name))
    if concurrent.get("actual_ids") != EXPECTED_CONCURRENT_IDS \
            or concurrent.get("final_ids_match") is not True:
        raise ValueError("{} concurrent FTS final IDs differ".format(name))
    queries = comparable_queries(concurrent.get("queries"), name, "concurrent FTS")
    if set(queries) != set(EXPECTED_CONCURRENT_IDS):
        raise ValueError("{} concurrent FTS query set differs".format(name))
    for term, expected in EXPECTED_CONCURRENT_IDS.items():
        actual = sorted((str(row[0]) for row in queries[term]), key=int)
        if actual != expected:
            raise ValueError("{} concurrent FTS hit IDs differ for {}".format(name, term))
    return {"queries": queries, "mvcc_evidence": concurrent.get("mvcc_evidence") is True}


def validate_extended_parameters(probe, name):
    before = probe.get("extended_parameters_before")
    changed = probe.get("extended_parameters_set")
    restored = probe.get("extended_parameters_restore")
    required = {"_sort_area_size", "workarea_size_policy"}
    saved_values = before.get("values") if isinstance(before, dict) else None
    if not isinstance(before, dict) or before.get("ok") is not True \
            or not isinstance(saved_values, dict) or set(saved_values) != required:
        raise ValueError("{} did not save all global parameters".format(name))
    if not isinstance(changed, dict) or changed.get("ok") is not True \
            or changed.get("alter_issued") is not True:
        raise ValueError("{} did not apply extended parameters".format(name))
    if not isinstance(restored, dict) or restored.get("ok") is not True:
        raise ValueError("{} did not restore global parameters".format(name))


def compare_query_maps(baseline, current, scope, name):
    if current.keys() != baseline.keys():
        raise ValueError("{} queries mismatch for {}".format(scope, name))
    for query, baseline_rows in baseline.items():
        current_rows = current[query]
        if [row[0] for row in current_rows] != [row[0] for row in baseline_rows]:
            raise ValueError("{} hit IDs mismatch for {} in {}".format(scope, query, name))
        for (_, baseline_score), (_, current_score) in zip(baseline_rows, current_rows):
            if not math.isclose(
                baseline_score,
                current_score,
                rel_tol=PROBE_SCORE_TOLERANCE,
                abs_tol=PROBE_SCORE_TOLERANCE,
            ):
                raise ValueError("{} rank mismatch for {} in {}".format(scope, query, name))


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
        validate_extended_parameters(probe, name)
        normalized[name] = {
            "ordering": comparable_ordering(probe, name),
            "invalid_utf8": comparable_invalid_utf8(probe, name),
            "fts": comparable_fts(probe, name),
            "spill": comparable_spill(probe, name),
            "concurrent_fts": comparable_concurrent_fts(probe, name),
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
            compare_query_maps(
                baseline_queries,
                current["fts"][stage],
                "FTS/{}".format(stage),
                name,
            )
        if current["spill"] != baseline["spill"]:
            raise ValueError("spill ordering or row counts mismatch for {}".format(name))
        compare_query_maps(
            baseline["concurrent_fts"]["queries"],
            current["concurrent_fts"]["queries"],
            "concurrent FTS",
            name,
        )
    return {
        "passed": True,
        "score_tolerance": PROBE_SCORE_TOLERANCE,
        "stages": sorted(baseline["fts"]),
        "verified": {"low_memory_spill": True, "mvcc_concurrency": True,
                     "utf8mb4_unicode_ci_legacy_ordering": True,
                     "utf8mb4_unicode_ci_encoded_unsupported_1235": True,
                     "utf8mb4_unicode_ci_equal_values_both_paths": True},
        "coverage_boundaries": {
            "utf8mb4_unicode_ci_encoded_sort": "not_supported_error_1235",
        },
        "not_verified": ["utf8mb4_unicode_ci_encoded_sort"],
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
    result = {
        "valid": False,
        "accepted": False,
        "errors": [],
        "gate_policy": {
            "valid_but_unaccepted_exit": 1,
            "effect": "candidate_ready remains false and downstream AI suites are skipped",
        },
    }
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
