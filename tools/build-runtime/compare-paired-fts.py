#!/usr/bin/env python3
"""Compare same-runner base/candidate/base FTS benchmark reports."""

import argparse
import copy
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
EXPECTED_COUNT_STAGES = {"initial", "post_update", "post_delete"}
EXPECTED_COUNT_QUERIES = {
    "single_token", "two_token_overlap", "repeated_token", "empty", "no_hit",
    "null_search", "stopword", "ordinary_and", "count_argument", "scalar_subquery",
    "any_subquery", "prepared_terms", "long_taat_fallback",
    "derived_limit_zero", "derived_limit_two", "derived_limit_three",
    "derived_limit_twenty", "derived_limit_no_hit", "derived_limit_empty",
    "derived_prepared_limits",
}
POSITIVE_COUNT_QUERIES = {
    "single_token", "two_token_overlap", "repeated_token", "empty", "no_hit",
    "ordinary_and",
    "count_argument", "scalar_subquery", "any_subquery", "prepared_terms",
    "long_taat_fallback", "derived_limit_zero", "derived_limit_two",
    "derived_limit_three", "derived_limit_twenty", "derived_limit_no_hit",
    "derived_limit_empty", "derived_prepared_limits",
}
DIRECT_COUNT_EXPLAINS = {
    "eligible_single", "eligible_multi", "eligible_ordinary_and",
}
NESTED_LIMIT_EXPLAINS = {
    "nested_count_limit_two", "nested_count_limit_twenty",
}
OLD_INELIGIBLE_COUNT_EXPLAINS = {
    "ineligible_or", "ineligible_not", "ineligible_boolean",
    "ineligible_score_observing",
    "ineligible_scalar_subquery", "ineligible_any_subquery",
    "ineligible_count_argument",
}
NEW_INELIGIBLE_COUNT_EXPLAINS = {
    "ineligible_outer_where_score", "ineligible_outer_sum_score",
    "ineligible_outer_count_argument", "ineligible_inner_order_match",
    "ineligible_inner_offset", "ineligible_inner_ordinary_filter",
    "ineligible_named_view", "ineligible_sampled_view", "ineligible_shared_cte",
}
INELIGIBLE_COUNT_EXPLAINS = (
    OLD_INELIGIBLE_COUNT_EXPLAINS | NEW_INELIGIBLE_COUNT_EXPLAINS
)
EXPECTED_COUNT_EXPLAINS = (
    DIRECT_COUNT_EXPLAINS | NESTED_LIMIT_EXPLAINS | INELIGIBLE_COUNT_EXPLAINS
)
TYPED_UNSUPPORTED_EXPLAIN_CODES = {1064, 1235}
DERIVED_PREPARED_LIMITS = (0, 1, 20)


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


def load_probe(path, name):
    with path.open(encoding="utf-8") as input_file:
        probe = json.load(input_file)
    if not isinstance(probe, dict):
        raise ValueError("correctness probe is not an object: {}".format(path))
    if probe.get("schema_version") != 2 or probe.get("seed") != "fts-sort-correctness-v2":
        raise ValueError("unexpected correctness probe schema: {}".format(path))
    if probe.get("extended") is not True:
        raise ValueError("correctness probe did not run extended QA: {}".format(path))
    if probe.get("status") != "passed":
        stability = probe.get("fts_stability")
        if isinstance(stability, dict) and any(
            not isinstance(stage, dict) or stage.get("passed") is not True
            for stage in stability.values()
        ):
            reason = "{} scored-query stability failed".format(name)
            if name in {"base_before", "base_after"}:
                reason = "baseline_oracle_unstable: " + reason
            raise ValueError(reason)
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


def comparable_fts_stability(probe, normalized_fts, name):
    stability = probe.get("fts_stability")
    expected_counts = {"initial": 6, "post_update": 6, "post_delete": 5}
    if not isinstance(stability, dict) or set(stability) != set(expected_counts):
        raise ValueError("{} scored-query stability stages are incomplete".format(name))
    normalized = {}
    for stage, expected_count in expected_counts.items():
        evidence = stability[stage]
        if not isinstance(evidence, dict):
            raise ValueError("{} scored-query stability is invalid for {}".format(
                name, stage))
        if evidence.get("score_tolerance") != PROBE_SCORE_TOLERANCE:
            raise ValueError("{} {} scored-query tolerance is not {}".format(
                name, stage, PROBE_SCORE_TOLERANCE))
        actual_count = evidence.get("actual_row_count")
        if evidence.get("expected_row_count") != expected_count \
                or actual_count != expected_count:
            raise ValueError("{} {} actual COUNT is {}, expected {}".format(
                name, stage, actual_count, expected_count))
        synchronization = evidence.get("synchronization")
        expected_sync = {"analyze", "plan_cache_flush", "row_count"}
        if not isinstance(synchronization, dict) \
                or set(synchronization) != expected_sync:
            raise ValueError("{} {} synchronization evidence is incomplete".format(
                name, stage))
        for operation, outcome in synchronization.items():
            if not isinstance(outcome, dict) or outcome.get("ok") is not True \
                    or outcome.get("returncode") != 0 \
                    or not isinstance(outcome.get("raw_rows"), list):
                raise ValueError("{} {} synchronization failed for {}".format(
                    name, stage, operation))
        if synchronization["row_count"]["raw_rows"] != [[str(expected_count)]]:
            raise ValueError("{} {} COUNT evidence does not match {}".format(
                name, stage, expected_count))
        queries = evidence.get("queries")
        if not isinstance(queries, dict) or set(queries) != set(normalized_fts[stage]):
            raise ValueError("{} {} repeated scored queries are incomplete".format(
                name, stage))
        first_results = {}
        repeat_results = {}
        for query, query_evidence in queries.items():
            if not isinstance(query_evidence, dict) \
                    or query_evidence.get("passed") is not True:
                raise ValueError("{} scored-query stability failed for {}/{}".format(
                    name, stage, query))
            first_results[query] = query_evidence.get("first")
            repeat_results[query] = query_evidence.get("repeat")
        first = comparable_queries(first_results, name, "FTS stability first/{}".format(stage))
        repeat = comparable_queries(
            repeat_results, name, "FTS stability repeat/{}".format(stage))
        try:
            compare_query_maps(first, repeat, "FTS stability/{}".format(stage), name)
            compare_query_maps(
                normalized_fts[stage], first, "FTS stability primary/{}".format(stage), name)
        except ValueError as exc:
            raise ValueError("{} scored-query stability failed: {}".format(name, exc))
        if evidence.get("passed") is not True:
            raise ValueError("{} scored-query stability failed for {}".format(name, stage))
        normalized[stage] = {"actual_row_count": actual_count, "queries": first}
    return normalized


def comparable_count_outcome(result, name, scope, positive=False, expected_rows=1):
    if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
        raise ValueError("{} has invalid COUNT outcome for {}".format(name, scope))
    raw_rows = result.get("raw_rows")
    if not isinstance(raw_rows, list):
        raise ValueError("{} COUNT raw rows are missing for {}".format(name, scope))
    returncode = result.get("returncode")
    if not isinstance(returncode, int) or (result["ok"] and returncode != 0) \
            or (not result["ok"] and returncode == 0):
        raise ValueError("{} COUNT return code is inconsistent for {}".format(name, scope))
    if result["ok"]:
        parsed = []
        for row in raw_rows:
            if not isinstance(row, list) or len(row) != 1:
                raise ValueError("{} COUNT row is malformed for {}".format(name, scope))
            try:
                value = int(row[0])
            except (TypeError, ValueError):
                raise ValueError("{} COUNT row is non-integer for {}".format(name, scope))
            if value < 0:
                raise ValueError("{} COUNT row is negative for {}".format(name, scope))
            parsed.append(value)
        if len(parsed) != expected_rows:
            raise ValueError("{} COUNT row count is not {} for {}".format(
                name, expected_rows, scope))
        return {"ok": True, "returncode": returncode,
                "counts": parsed, "raw_rows": raw_rows}
    error_code = result.get("error_code")
    if positive:
        raise ValueError("{} positive COUNT failed for {}".format(name, scope))
    if not isinstance(error_code, int):
        raise ValueError("{} failed COUNT has no error code for {}".format(name, scope))
    return {"ok": False, "returncode": returncode,
            "error_code": error_code, "raw_rows": raw_rows}


def comparable_count_queries(probe, name):
    stages = probe.get("count_queries")
    if not isinstance(stages, dict) or set(stages) != EXPECTED_COUNT_STAGES:
        raise ValueError("{} COUNT stages are incomplete".format(name))
    normalized = {}
    for stage, queries in stages.items():
        if not isinstance(queries, dict) or set(queries) != EXPECTED_COUNT_QUERIES:
            raise ValueError("{} COUNT queries are incomplete for {}".format(name, stage))
        normalized_stage = {
            query: comparable_count_outcome(
                result, name, "{}/{}".format(stage, query),
                query in POSITIVE_COUNT_QUERIES,
                (2 if query == "prepared_terms" else
                 3 if query == "derived_prepared_limits" else 1))
            for query, result in queries.items()
        }
        if normalized_stage["long_taat_fallback"]["counts"][0] <= 0:
            raise ValueError("{} long-query COUNT did not hit a row for {}".format(
                name, stage))
        single = normalized_stage["single_token"]["counts"][0]
        no_hit = normalized_stage["no_hit"]["counts"][0]
        empty = normalized_stage["empty"]["counts"][0]
        expected_derived = {
            "derived_limit_zero": [min(single, 0)],
            "derived_limit_two": [min(single, 2)],
            "derived_limit_three": [min(single, 3)],
            "derived_limit_twenty": [min(single, 20)],
            "derived_limit_no_hit": [min(no_hit, 20)],
            "derived_limit_empty": [min(empty, 20)],
            "derived_prepared_limits": [
                min(single, limit) for limit in DERIVED_PREPARED_LIMITS],
        }
        for query, expected in expected_derived.items():
            if normalized_stage[query]["counts"] != expected:
                raise ValueError(
                    "{} derived COUNT min-cardinality mismatch for {}/{}".format(
                        name, stage, query))
        normalized[stage] = normalized_stage
    return normalized


def comparable_count_explain(probe, name):
    explains = probe.get("count_explain")
    if not isinstance(explains, dict) or set(explains) != EXPECTED_COUNT_EXPLAINS:
        raise ValueError("{} COUNT EXPLAIN evidence is incomplete".format(name))
    normalized = {}
    for query, result in explains.items():
        if not isinstance(result, dict):
            raise ValueError("{} COUNT EXPLAIN failed for {}".format(name, query))
        if result.get("ok") is not True:
            code = result.get("error_code")
            boundary = result.get("coverage_boundary")
            if query not in NEW_INELIGIBLE_COUNT_EXPLAINS \
                    or code not in TYPED_UNSUPPORTED_EXPLAIN_CODES \
                    or boundary != "typed_sql_unsupported_{}".format(code) \
                    or not isinstance(result.get("returncode"), int) \
                    or result["returncode"] == 0 \
                    or not isinstance(result.get("raw_rows"), list) \
                    or result.get("activation") != "unsupported" \
                    or result.get("calc_relevance_values") != []:
                raise ValueError("{} COUNT EXPLAIN failed for {}".format(name, query))
            normalized[query] = boundary
            continue
        activation = result.get("activation")
        values = result.get("calc_relevance_values")
        if activation not in {"true", "false"} or values != [activation]:
            raise ValueError("{} COUNT EXPLAIN lacks a unique calc_relevance for {}".format(
                name, query))
        normalized[query] = activation
    return normalized


def comparable_long_query_tokenization(probe, name):
    result = probe.get("long_query_tokenization")
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise ValueError("{} long-query TOKENIZE failed".format(name))
    raw_rows = result.get("raw_rows")
    if not isinstance(raw_rows, list) or len(raw_rows) != 1 \
            or not isinstance(raw_rows[0], list) or len(raw_rows[0]) != 1 \
            or not isinstance(raw_rows[0][0], str):
        raise ValueError("{} long-query TOKENIZE must return one JSON row".format(name))
    try:
        detail = json.loads(raw_rows[0][0])
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError("{} long-query TOKENIZE JSON is invalid".format(name)) from exc
    if not isinstance(detail, dict) or set(detail) != {"tokens", "doc_len"}:
        raise ValueError("{} long-query TOKENIZE JSON shape is invalid".format(name))
    tokens, doc_len = detail["tokens"], detail["doc_len"]
    if not isinstance(tokens, list) or not isinstance(doc_len, int) or doc_len < 0:
        raise ValueError("{} long-query TOKENIZE detail is invalid".format(name))
    canonical = []
    for token in tokens:
        if not isinstance(token, dict) or len(token) != 1:
            raise ValueError("{} long-query TOKENIZE token is invalid".format(name))
        term, frequency = next(iter(token.items()))
        if not isinstance(term, str) or not isinstance(frequency, int) or frequency <= 0:
            raise ValueError("{} long-query TOKENIZE token is invalid".format(name))
        canonical.append((term, frequency))
    token_count = len(tokens)
    if token_count <= 256:
        raise ValueError("{} long-query TOKENIZE observed only {} tokens".format(
            name, token_count))
    if result.get("token_count") != token_count or result.get("doc_len") != doc_len:
        raise ValueError("{} long-query TOKENIZE parsed metadata is inconsistent".format(name))
    return {"token_count": token_count, "doc_len": doc_len,
            "tokens": sorted(canonical)}


def comparable_partitioned_count(probe, name):
    result = probe.get("partitioned_count")
    if not isinstance(result, dict):
        raise ValueError("{} partitioned COUNT evidence is missing".format(name))
    if result.get("supported") is True:
        return {"supported": True, "query": comparable_count_outcome(
            result.get("query"), name, "partitioned_count", positive=True,
            expected_rows=1)}
    if result.get("boundary") != "explicit_error_1235_not_supported":
        raise ValueError("{} partitioned COUNT has an unexpected boundary".format(name))
    index = result.get("index")
    if not isinstance(index, dict) or index.get("error_code") != 1235:
        raise ValueError("{} partitioned COUNT boundary is not explicit error 1235".format(name))
    return {"supported": False, "boundary": "explicit_error_1235_not_supported"}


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


def compare_probe_results(probes, strategy, baseline_only=False):
    normalized = {}
    expected_labels = {
        "base_before": "base-before",
        "candidate": "candidate",
        "base_after": "base-after",
    }
    count_evidence_present = ["count_queries" in probe for probe in probes.values()]
    strict_count_strategy = strategy in {
        "boolean_count_taat", "boolean_count_daat", "cardinality_count_limit"}
    if strict_count_strategy and not all(count_evidence_present):
        raise ValueError("{} requires COUNT evidence in all probes".format(strategy))
    if any(count_evidence_present) and not all(count_evidence_present):
        raise ValueError("COUNT evidence is present in only some probes")
    tokenize_evidence_present = [
        "long_query_tokenization" in probe for probe in probes.values()]
    if strategy == "boolean_count_daat" and not all(tokenize_evidence_present):
        raise ValueError("boolean_count_daat requires long-query TOKENIZE evidence in all probes")
    if any(tokenize_evidence_present) and not all(tokenize_evidence_present):
        raise ValueError("long-query TOKENIZE evidence is present in only some probes")
    def normalize(name):
        probe = probes[name]
        if probe.get("label") != expected_labels[name]:
            raise ValueError("unexpected correctness probe label for {}".format(name))
        validate_extended_parameters(probe, name)
        fts = comparable_fts(probe, name)
        normalized[name] = {
            "ordering": comparable_ordering(probe, name),
            "invalid_utf8": comparable_invalid_utf8(probe, name),
            "fts": fts,
            "fts_stability": comparable_fts_stability(probe, fts, name),
            "spill": comparable_spill(probe, name),
            "concurrent_fts": comparable_concurrent_fts(probe, name),
        }
        if all(count_evidence_present):
            normalized[name]["count_queries"] = comparable_count_queries(probe, name)
            normalized[name]["count_explain"] = comparable_count_explain(probe, name)
            normalized[name]["partitioned_count"] = comparable_partitioned_count(probe, name)
        if all(tokenize_evidence_present):
            normalized[name]["long_query_tokenization"] = \
                comparable_long_query_tokenization(probe, name)

    for name in ("base_before", "base_after"):
        try:
            normalize(name)
        except ValueError as exc:
            raise ValueError("baseline_oracle_unstable: {}".format(exc))
    baseline = normalized["base_before"]
    expected_stages = {"initial", "post_update", "post_delete"}
    if set(baseline["fts"]) != expected_stages:
        raise ValueError(
            "baseline_oracle_unstable: correctness probe does not cover "
            "initial/update/delete FTS stages")
    def compare_to_baseline(name):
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
        if all(count_evidence_present):
            if current["count_queries"] != baseline["count_queries"]:
                raise ValueError("COUNT outcomes mismatch between base_before and {}".format(name))
            if current["partitioned_count"] != baseline["partitioned_count"]:
                raise ValueError("partitioned COUNT mismatch between base_before and {}".format(name))
        if all(tokenize_evidence_present) \
                and current["long_query_tokenization"] != baseline["long_query_tokenization"]:
            raise ValueError("long-query TOKENIZE mismatch between base_before and {}".format(name))

    try:
        compare_to_baseline("base_after")
    except ValueError as exc:
        raise ValueError("baseline_oracle_unstable: {}".format(exc))
    if baseline_only:
        return {"passed": True}
    normalize("candidate")
    compare_to_baseline("candidate")
    unsupported_explain_values = {}
    if all(count_evidence_present):
        for query in NEW_INELIGIBLE_COUNT_EXPLAINS:
            observed = [normalized[name]["count_explain"][query]
                        for name in ("base_before", "candidate", "base_after")]
            unsupported = [value.startswith("typed_sql_unsupported_")
                           for value in observed]
            if any(unsupported):
                if not all(unsupported) or len(set(observed)) != 1:
                    raise ValueError(
                        "COUNT EXPLAIN unsupported boundary drift for {}".format(query))
                unsupported_explain_values[query] = observed[0]
    if strict_count_strategy:
        expected_activation = {}
        for name in ("base_before", "candidate", "base_after"):
            if strategy == "cardinality_count_limit":
                false_queries = set(DIRECT_COUNT_EXPLAINS)
                if name == "candidate":
                    false_queries |= NESTED_LIMIT_EXPLAINS
            else:
                false_queries = DIRECT_COUNT_EXPLAINS if name == "candidate" else set()
            expected_activation[name] = {
                query: ("false" if query in false_queries else "true")
                for query in EXPECTED_COUNT_EXPLAINS
            }
        for query, boundary in unsupported_explain_values.items():
            for expected in expected_activation.values():
                expected[query] = boundary
        for name, expected in expected_activation.items():
            if normalized[name]["count_explain"] != expected:
                raise ValueError("COUNT calc_relevance activation mismatch for {}".format(name))
        if strategy == "cardinality_count_limit":
            for query in NESTED_LIMIT_EXPLAINS:
                evidence = probes["candidate"]["count_explain"][query]
                if evidence.get("match_order_operator_observed") is not False \
                        or evidence.get("match_order_operator_markers") != []:
                    raise ValueError(
                        "candidate retained MATCH sort/top-k for {}".format(query))
    count_verified = all(count_evidence_present)
    partitioned_supported = count_verified and baseline["partitioned_count"]["supported"]
    unsupported_explains = {
        query: baseline["count_explain"][query]
        for query in NEW_INELIGIBLE_COUNT_EXPLAINS
        if baseline["count_explain"][query].startswith("typed_sql_unsupported_")
    } if count_verified else {}
    return {
        "passed": True,
        "score_tolerance": PROBE_SCORE_TOLERANCE,
        "stages": sorted(baseline["fts"]),
        "verified": {"low_memory_spill": True, "mvcc_concurrency": True,
                     "repeated_scored_queries": True,
                     "statistics_and_plan_cache_synchronized": True,
                     "utf8mb4_unicode_ci_legacy_ordering": True,
                     "utf8mb4_unicode_ci_encoded_unsupported_1235": True,
                     "utf8mb4_unicode_ci_equal_values_both_paths": True,
                     "count_differential": count_verified,
                     "count_calc_relevance_activation": strict_count_strategy,
                     "derived_limit_cardinality": strategy == "cardinality_count_limit",
                     "long_query_taat_fallback": strategy == "boolean_count_daat"
                     and all(tokenize_evidence_present),
                     "partitioned_fts_count": partitioned_supported},
        "coverage_boundaries": {
            "utf8mb4_unicode_ci_encoded_sort": "not_supported_error_1235",
            "prepared_limit_explain_activation": "not_probed",
            "independent_outer_inner_sample_mutation": "not_covered",
            **unsupported_explains,
        },
        "not_verified": ["utf8mb4_unicode_ci_encoded_sort",
                         "prepared_limit_explain_activation",
                         "independent_outer_inner_sample_mutation"] +
                        ([] if partitioned_supported else ["partitioned_fts_count"]) +
                        sorted(unsupported_explains),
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


def calibrate_baseline_correctness(paths, strategy):
    if len(paths) not in {2, 3}:
        raise ValueError("baseline calibration requires preflight, A1, and optional A2")
    probes = [load_probe(path, "base_before" if index < 2 else "base_after")
              for index, path in enumerate(paths)]
    expected_labels = ["base-before", "base-before", "base-after"][:len(probes)]
    for index, (probe, expected) in enumerate(zip(probes, expected_labels)):
        if probe.get("label") != expected:
            raise ValueError(
                "baseline_oracle_unstable: baseline probe {} label is {}, expected {}".format(
                    index, probe.get("label"), expected))
    comparisons = []
    for index, current in enumerate(probes[1:], start=1):
        logical_before = copy.deepcopy(probes[0])
        logical_after = copy.deepcopy(current)
        logical_before["label"] = "base-before"
        logical_after["label"] = "base-after"
        compare_probe_results(
            {"base_before": logical_before, "base_after": logical_after},
            strategy, baseline_only=True)
        comparisons.append({"left": 0, "right": index, "passed": True})
    return {
        "passed": True,
        "probe_count": len(probes),
        "labels": expected_labels,
        "comparisons": comparisons,
        "timing_included": False,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-before", type=Path)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--base-after", type=Path)
    parser.add_argument("--base-before-correctness", type=Path)
    parser.add_argument("--candidate-correctness", type=Path)
    parser.add_argument("--base-after-correctness", type=Path)
    parser.add_argument("--baseline-correctness", type=Path, nargs="+")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--strategy", choices=("encoded_sort", "byte_equal",
                        "charset_handler_cache", "boolean_count_taat",
                        "boolean_count_daat", "cardinality_count_limit"),
                        default="encoded_sort")
    args = parser.parse_args()
    if args.baseline_correctness:
        calibration = {"valid": False, "errors": []}
        status = 0
        try:
            calibration.update(calibrate_baseline_correctness(
                args.baseline_correctness, args.strategy))
            calibration["valid"] = True
        except (json.JSONDecodeError, KeyError, OSError, ValueError) as exc:
            calibration["errors"].append(str(exc))
            status = 2
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(calibration, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return status
    required = {
        "base_before": args.base_before,
        "candidate": args.candidate,
        "base_after": args.base_after,
        "base_before_correctness": args.base_before_correctness,
        "candidate_correctness": args.candidate_correctness,
        "base_after_correctness": args.base_after_correctness,
    }
    missing = [name for name, value in required.items() if value is None]
    if missing:
        parser.error("normal comparison requires: {}".format(", ".join(missing)))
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
            "base_after": load_report(args.base_after),
        }
        probes = {
            "base_before": load_probe(args.base_before_correctness, "base_before"),
            "base_after": load_probe(args.base_after_correctness, "base_after"),
        }
        compare_probe_results(probes, args.strategy, baseline_only=True)
        reports["candidate"] = load_report(args.candidate)
        probes["candidate"] = load_probe(args.candidate_correctness, "candidate")
        correctness = compare_probe_results(probes, args.strategy)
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
        rejection_reasons = []
        if not stable:
            rejection_reasons.append("baseline_oracle_unstable")
        if not beneficial:
            rejection_reasons.append("candidate_benefit_insufficient")
        if not no_material_regressions:
            rejection_reasons.append("candidate_material_regression")
        result.update({
            "valid": True, "accepted": accepted, "config": config, "hits": hits,
            "correctness": correctness,
            "stability": {"passed": stable, "maximum_metric_drift": max(drift.values()),
                          "reason": None if stable else "baseline_oracle_unstable",
                          "select1_drift": select_drift,
                          "measured_equal_category_drift": category_drift},
            "benefit": {"passed": beneficial, "equal_category_improvement": category_gain,
                        "required_minimum": 0.05, "required_over_drift": 2 * category_drift,
                        "select1_improvement": select_gain},
            "categories": categories, "material_regressions_over_5_percent": regressions,
            "material_regression_gate": {"passed": no_material_regressions},
            "rejection_reasons": rejection_reasons,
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
