#!/usr/bin/env bash

set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
paired="$script_dir/run-paired-fts.sh"
comparator="$script_dir/compare-paired-fts.py"
grep -Fq -- '--output "$output_dir/fts-correctness.json" --timeout 180 --extended' \
  "$script_dir/run-seekdb-diagnostics.sh"
fixture_root="$(mktemp -d "${TMPDIR:-/tmp}/paired-fts-fixture.XXXXXX")"
trap 'rm -rf "$fixture_root"' EXIT
repo="$fixture_root/repo"
fake_bin="$fixture_root/bin"
runner_temp="$fixture_root/runner"
runtime_helper="$fixture_root/fake-runtime.sh"
mkdir -p "$repo" "$fake_bin" "$runner_temp"

git -C "$repo" init -q
git -C "$repo" config user.email fixture@example.invalid
git -C "$repo" config user.name fixture
mkdir -p \
  "$repo/src/oblib/lib/charset" \
  "$repo/src/share/datum" \
  "$repo/src/rootserver/ddl_task" \
  "$repo/src/sql/optimizer" \
  "$repo/src/sql/rewrite" \
  "$repo/src/sql/das/iter" \
  "$repo/src/storage/retrieval" \
  "$repo/src/observer/composition/retrieval" \
  "$repo/src/observer/ai_service" \
  "$repo/.github/script/seekdb"
for path in \
  src/oblib/lib/charset/ob_charset.cpp \
  src/share/datum/ob_datum_cmp_func_def.h \
  src/rootserver/ddl_task/ob_ddl_common_rs_impl.cpp \
  src/sql/optimizer/ob_optimizer_util.cpp \
  src/sql/optimizer/ob_log_plan.cpp \
  src/sql/rewrite/ob_transform_utils.h \
  src/sql/rewrite/ob_transform_utils.cpp \
  src/sql/rewrite/ob_transform_pre_process.h \
  src/sql/rewrite/ob_transform_pre_process.cpp \
  src/sql/das/iter/ob_das_iter_utils.cpp \
  src/storage/retrieval/ob_text_retrieval_token_iter.cpp \
  src/observer/composition/retrieval/ob_das_legacy_tr_merge_iter.cpp \
  src/storage/retrieval/ob_text_taat_iter.cpp \
  src/storage/retrieval/ob_sparse_taat_iter.cpp \
  src/storage/retrieval/ob_text_daat_iter.cpp \
  src/storage/retrieval/ob_sparse_daat_iter.cpp \
  src/observer/ai_service/ob_ai_column_worker.cpp \
  src/observer/ai_service/ob_ai_column_worker.h; do
  echo source > "$repo/$path"
done
echo build_release/ > "$repo/.gitignore"
cat > "$repo/build.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
head="$(git rev-parse HEAD)"
if [[ -n "${PAIRED_FIXTURE_EVENT_TRACE:-}" ]]; then
  printf 'build-start:%s\n' "$head" >> "$PAIRED_FIXTURE_EVENT_TRACE"
fi
if [[ "${PAIRED_FIXTURE_FAIL_BUILD:-0}" == 1 ]]; then
  exit 42
fi
mkdir -p build_release/src/observer
cat > build_release/src/observer/seekdb <<SCRIPT
#!/usr/bin/env bash
echo "fixture seekdb revision $head"
SCRIPT
chmod +x build_release/src/observer/seekdb
if [[ -n "${PAIRED_FIXTURE_EVENT_TRACE:-}" ]]; then
  printf 'build-complete:%s\n' "$head" >> "$PAIRED_FIXTURE_EVENT_TRACE"
fi
EOF
chmod +x "$repo/build.sh"
cat > "$repo/.github/script/seekdb/sdb.py" <<'EOF'
#!/usr/bin/env python3
raise SystemExit(0)
EOF
git -C "$repo" add .
git -C "$repo" commit -qm source
source_ref="$(git -C "$repo" rev-parse HEAD)"

git -C "$repo" switch -qc valid-candidate
echo candidate >> "$repo/src/rootserver/ddl_task/ob_ddl_common_rs_impl.cpp"
echo candidate >> "$repo/src/sql/optimizer/ob_optimizer_util.cpp"
git -C "$repo" commit -qam valid
candidate_ref="$(git -C "$repo" rev-parse HEAD)"

git -C "$repo" switch -q --detach "$source_ref"
git -C "$repo" switch -qc byte-equal-candidate
echo candidate >> "$repo/src/oblib/lib/charset/ob_charset.cpp"
git -C "$repo" commit -qam byte-equal
byte_equal_candidate_ref="$(git -C "$repo" rev-parse HEAD)"

git -C "$repo" switch -q --detach "$source_ref"
git -C "$repo" switch -qc charset-handler-cache-candidate
echo candidate >> "$repo/src/share/datum/ob_datum_cmp_func_def.h"
git -C "$repo" commit -qam charset-handler-cache
charset_handler_cache_candidate_ref="$(git -C "$repo" rev-parse HEAD)"

git -C "$repo" switch -q --detach "$source_ref"
git -C "$repo" switch -qc boolean-count-taat-candidate
for path in \
  src/sql/optimizer/ob_log_plan.cpp \
  src/sql/das/iter/ob_das_iter_utils.cpp \
  src/storage/retrieval/ob_text_retrieval_token_iter.cpp \
  src/observer/composition/retrieval/ob_das_legacy_tr_merge_iter.cpp \
  src/storage/retrieval/ob_text_taat_iter.cpp \
  src/storage/retrieval/ob_sparse_taat_iter.cpp; do
  echo candidate >> "$repo/$path"
done
git -C "$repo" commit -qam boolean-count-taat
boolean_count_taat_candidate_ref="$(git -C "$repo" rev-parse HEAD)"

git -C "$repo" switch -q --detach "$source_ref"
git -C "$repo" switch -qc boolean-count-daat-candidate
for path in \
  src/sql/optimizer/ob_log_plan.cpp \
  src/sql/das/iter/ob_das_iter_utils.cpp \
  src/storage/retrieval/ob_text_retrieval_token_iter.cpp \
  src/observer/composition/retrieval/ob_das_legacy_tr_merge_iter.cpp \
  src/storage/retrieval/ob_text_taat_iter.cpp \
  src/storage/retrieval/ob_sparse_taat_iter.cpp \
  src/storage/retrieval/ob_text_daat_iter.cpp \
  src/storage/retrieval/ob_sparse_daat_iter.cpp; do
  echo candidate >> "$repo/$path"
done
git -C "$repo" commit -qam boolean-count-daat
boolean_count_daat_candidate_ref="$(git -C "$repo" rev-parse HEAD)"

git -C "$repo" switch -q --detach "$source_ref"
git -C "$repo" switch -qc cardinality-count-limit-candidate
for path in \
  src/sql/optimizer/ob_log_plan.cpp \
  src/sql/rewrite/ob_transform_utils.h \
  src/sql/rewrite/ob_transform_utils.cpp \
  src/sql/rewrite/ob_transform_pre_process.h \
  src/sql/rewrite/ob_transform_pre_process.cpp; do
  echo candidate >> "$repo/$path"
done
git -C "$repo" commit -qam cardinality-count-limit
cardinality_count_limit_candidate_ref="$(git -C "$repo" rev-parse HEAD)"

git -C "$repo" switch -q --detach "$source_ref"
git -C "$repo" switch -qc charset-handler-cache-extra-candidate
echo candidate >> "$repo/src/share/datum/ob_datum_cmp_func_def.h"
echo extra >> "$repo/src/observer/ai_service/ob_ai_column_worker.cpp"
git -C "$repo" commit -qam charset-handler-cache-extra
charset_handler_cache_extra_candidate_ref="$(git -C "$repo" rev-parse HEAD)"

git -C "$repo" switch -q --detach "$source_ref"
git -C "$repo" switch -qc charset-handler-cache-mixed-candidate
echo mixed >> "$repo/src/share/datum/ob_datum_cmp_func_def.h"
echo mixed >> "$repo/src/oblib/lib/charset/ob_charset.cpp"
git -C "$repo" commit -qam charset-handler-cache-mixed
charset_handler_cache_mixed_candidate_ref="$(git -C "$repo" rev-parse HEAD)"

git -C "$repo" switch -q --detach "$source_ref"
git -C "$repo" switch -qc mixed-candidate
echo mixed >> "$repo/src/oblib/lib/charset/ob_charset.cpp"
echo mixed >> "$repo/src/sql/optimizer/ob_optimizer_util.cpp"
git -C "$repo" commit -qam mixed
mixed_candidate_ref="$(git -C "$repo" rev-parse HEAD)"

git -C "$repo" switch -q --detach "$candidate_ref"
git -C "$repo" switch -qc invalid-parent-candidate
echo child >> "$repo/src/oblib/lib/charset/ob_charset.cpp"
git -C "$repo" commit -qam invalid-parent
invalid_parent_candidate_ref="$(git -C "$repo" rev-parse HEAD)"

git -C "$repo" switch -q --detach "$source_ref"
git -C "$repo" switch -qc old-worker-candidate
echo old >> "$repo/src/observer/ai_service/ob_ai_column_worker.cpp"
echo old >> "$repo/src/observer/ai_service/ob_ai_column_worker.h"
git -C "$repo" commit -qam old-worker
old_candidate_ref="$(git -C "$repo" rev-parse HEAD)"
git -C "$repo" switch -q --detach "$source_ref"
(cd "$repo" && bash build.sh)

cat > "$fake_bin/df" <<'EOF'
#!/usr/bin/env bash
echo 'Filesystem 1-blocks Used Available Capacity Mounted on'
echo '/dev/fake 30000000000 1000000000 29000000000 4% /'
EOF
cat > "$fake_bin/cmake" <<'EOF'
#!/usr/bin/env bash
exit 0
EOF
cat > "$fake_bin/sudo" <<'EOF'
#!/usr/bin/env bash
if [[ "${1:-}" == "tee" ]]; then
  cat >/dev/null
fi
exit 0
EOF
chmod +x "$fake_bin/df" "$fake_bin/cmake" "$fake_bin/sudo"

cat > "$runtime_helper" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
repo="$1"
destination="$2"
test "${RUN_FTS:-}" = 1
test "${PROFILE_FTS:-}" = 0
test "${RUN_FTS_CORRECTNESS:-}" = 1
test "${DIAGNOSTIC_PHASE:-}" = fts
mkdir -p "$destination"
if [[ -n "${PAIRED_FIXTURE_TRACE:-}" ]]; then
  printf '%s\n' "$FTS_CORRECTNESS_LABEL" >> "$PAIRED_FIXTURE_TRACE"
fi
if [[ -n "${PAIRED_FIXTURE_EVENT_TRACE:-}" ]]; then
  printf 'run:%s\n' "$FTS_CORRECTNESS_LABEL" >> "$PAIRED_FIXTURE_EVENT_TRACE"
fi
if [[ "${FTS_CORRECTNESS_LABEL:-}" == candidate ]]; then
  value=8
else
  value=10
fi
cat > "$destination/fts-report.txt" <<REPORT
rows: 1
batch: 1
rounds: 1
query_rounds: 1
samples: 1
warmup: 1
skip_load: 1
query_cn_hits: 3
query_beng_hits: 3
query_mixed_hits: 3
query_limit_hits: 3
select1_avg_ms: 1
raw_load_sec: $value
build_total_sec: $value
build_ik_all_sec: $value
build_ik_content_sec: $value
build_beng_en_sec: $value
tokenize_ik_avg_ms: $value
tokenize_beng_avg_ms: $value
query_cn_avg_ms: $value
query_beng_avg_ms: $value
query_mixed_avg_ms: $value
query_limit_avg_ms: $value
REPORT
echo fixture > "$destination/fts-console.log"
ordering_rows='[["1"],["2"],["3"],["4"],["5"],["6"],["7"],["8"],["9"],["10"],["11"],["12"],["13"],["14"],["15"],["16"],["17"],["18"],["19"],["20"],["21"],["22"],["23"],["24"],["25"],["26"],["27"],["28"]]'
equal_value_rows='[["1","1"],["2","1"],["3","1"],["4","1"],["5","1"],["6","1"],["7","1"],["8","1"],["9","1"],["10","1"],["11","1"],["12","1"],["13","1"],["14","1"],["15","1"],["16","1"],["17","1"],["18","1"],["19","1"],["20","1"],["21","1"],["22","1"],["23","1"],["24","1"],["25","1"],["26","1"],["27","1"],["28","1"]]'
count_query='{"ok":true,"returncode":0,"error_code":null,"raw_rows":[["2"]]}'
prepared_count_query='{"ok":true,"returncode":0,"error_code":null,"raw_rows":[["2"],["1"]]}'
derived_zero_query='{"ok":true,"returncode":0,"error_code":null,"raw_rows":[["0"]]}'
derived_prepared_query='{"ok":true,"returncode":0,"error_code":null,"raw_rows":[["0"],["1"],["2"]]}'
count_stage="{\"single_token\":$count_query,\"two_token_overlap\":$count_query,\"repeated_token\":$count_query,\"empty\":$count_query,\"no_hit\":$count_query,\"null_search\":$count_query,\"stopword\":$count_query,\"ordinary_and\":$count_query,\"count_argument\":$count_query,\"scalar_subquery\":$count_query,\"any_subquery\":$count_query,\"prepared_terms\":$prepared_count_query,\"long_taat_fallback\":$count_query,\"derived_limit_zero\":$derived_zero_query,\"derived_limit_two\":$count_query,\"derived_limit_three\":$count_query,\"derived_limit_twenty\":$count_query,\"derived_limit_no_hit\":$count_query,\"derived_limit_empty\":$count_query,\"derived_prepared_limits\":$derived_prepared_query}"
long_tokenize="$(python3 - <<'PY'
import json
detail = {"tokens": [{"token%03d" % index: 1} for index in range(257)], "doc_len": 257}
print(json.dumps({"ok": True, "returncode": 0, "error_code": None,
                  "raw_rows": [[json.dumps(detail, separators=(",", ":"))]],
                  "token_count": 257, "doc_len": 257}, separators=(",", ":")))
PY
)"
if [[ "${FTS_CORRECTNESS_LABEL}" == candidate ]]; then
  eligible_calc_relevance=false
else
  eligible_calc_relevance=true
fi
ineligible_calc_relevance=true
cat > "$destination/fts-correctness.json" <<JSON
{
  "schema_version": 2,
  "label": "${FTS_CORRECTNESS_LABEL}",
  "seed": "fts-sort-correctness-v2",
  "status": "passed",
  "extended": true,
  "cleanup": {"dropped": true},
  "extended_parameters_before": {"ok": true, "values": {"_sort_area_size": "32M", "workarea_size_policy": "AUTO"}},
  "extended_parameters_set": {"ok": true, "alter_issued": true, "effective": true},
  "extended_parameters_restore": {"ok": true, "alter_issued": true, "effective": true},
  "ordering": {
    "utf8mb4_general_ci": {"mode": "legacy_encoded_equal", "legacy": {"ok": true, "rows": $ordering_rows}, "encoded": {"ok": true, "rows": $ordering_rows}, "equal": true, "passed": true},
    "equal_values_utf8mb4_general_ci": {"mode": "legacy_encoded_equal", "legacy": {"ok": true, "rows": $equal_value_rows}, "encoded": {"ok": true, "rows": $equal_value_rows}, "equal": true, "passed": true},
    "utf8mb4_bin": {"mode": "legacy_encoded_equal", "legacy": {"ok": true, "rows": $ordering_rows}, "encoded": {"ok": true, "rows": $ordering_rows}, "equal": true, "passed": true},
    "equal_values_utf8mb4_bin": {"mode": "legacy_encoded_equal", "legacy": {"ok": true, "rows": $equal_value_rows}, "encoded": {"ok": true, "rows": $equal_value_rows}, "equal": true, "passed": true},
    "utf8mb4_unicode_ci": {"mode": "legacy_only_unsupported_encoded", "legacy": {"ok": true, "rows": $ordering_rows}, "encoded": {"ok": false, "error": {"code": 1235}}, "equal": false, "passed": true, "encoded_supported": false, "encoded_boundary": "explicit_error_1235_not_supported"},
    "equal_values_utf8mb4_unicode_ci": {"mode": "legacy_encoded_equal", "legacy": {"ok": true, "rows": $equal_value_rows}, "encoded": {"ok": true, "rows": $equal_value_rows}, "equal": true, "passed": true},
    "binary": {"mode": "legacy_encoded_equal", "legacy": {"ok": true, "rows": $ordering_rows}, "encoded": {"ok": true, "rows": $ordering_rows}, "equal": true, "passed": true},
    "equal_values_binary": {"mode": "legacy_encoded_equal", "legacy": {"ok": true, "rows": $equal_value_rows}, "encoded": {"ok": true, "rows": $equal_value_rows}, "equal": true, "passed": true}
  },
  "invalid_utf8": {"false": {"ok": false, "error": {"code": 1300}}, "true": {"ok": false, "error": {"code": 1300}}, "equal": true},
  "fts": {
    "initial": {"database": {"ok": true, "rows": [["1", "1.0"]]}},
    "post_update": {"database": {"ok": true, "rows": [["6", "1.2"]]}},
    "post_delete": {"repeated": {"ok": true, "rows": [["3", "0.7"]]}}
  },
  "fts_stability": {
    "initial": {"passed": true, "expected_row_count": 6, "actual_row_count": 6, "score_tolerance": 0.000001, "synchronization": {"analyze": {"ok": true, "returncode": 0, "error_code": null, "raw_rows": []}, "plan_cache_flush": {"ok": true, "returncode": 0, "error_code": null, "raw_rows": []}, "row_count": {"ok": true, "returncode": 0, "error_code": null, "raw_rows": [["6"]]}}, "queries": {"database": {"passed": true, "first": {"ok": true, "rows": [["1", "1.0"]]}, "repeat": {"ok": true, "rows": [["1", "1.0"]]}}}},
    "post_update": {"passed": true, "expected_row_count": 6, "actual_row_count": 6, "score_tolerance": 0.000001, "synchronization": {"analyze": {"ok": true, "returncode": 0, "error_code": null, "raw_rows": []}, "plan_cache_flush": {"ok": true, "returncode": 0, "error_code": null, "raw_rows": []}, "row_count": {"ok": true, "returncode": 0, "error_code": null, "raw_rows": [["6"]]}}, "queries": {"database": {"passed": true, "first": {"ok": true, "rows": [["6", "1.2"]]}, "repeat": {"ok": true, "rows": [["6", "1.2"]]}}}},
    "post_delete": {"passed": true, "expected_row_count": 5, "actual_row_count": 5, "score_tolerance": 0.000001, "synchronization": {"analyze": {"ok": true, "returncode": 0, "error_code": null, "raw_rows": []}, "plan_cache_flush": {"ok": true, "returncode": 0, "error_code": null, "raw_rows": []}, "row_count": {"ok": true, "returncode": 0, "error_code": null, "raw_rows": [["5"]]}}, "queries": {"repeated": {"passed": true, "first": {"ok": true, "rows": [["3", "0.7"]]}, "repeat": {"ok": true, "rows": [["3", "0.7"]]}}}}
  },
  "count_queries": {
    "initial": $count_stage,
    "post_update": $count_stage,
    "post_delete": $count_stage
  },
  "long_query_tokenization": $long_tokenize,
  "count_explain": {
    "eligible_single": {"ok": true, "activation": "$eligible_calc_relevance", "calc_relevance_values": ["$eligible_calc_relevance"], "match_order_operator_observed": false, "match_order_operator_markers": [], "raw_rows": [["calc_relevance=$eligible_calc_relevance"]]},
    "eligible_multi": {"ok": true, "activation": "$eligible_calc_relevance", "calc_relevance_values": ["$eligible_calc_relevance"], "match_order_operator_observed": false, "match_order_operator_markers": [], "raw_rows": [["calc_relevance=$eligible_calc_relevance"]]},
    "eligible_ordinary_and": {"ok": true, "activation": "$eligible_calc_relevance", "calc_relevance_values": ["$eligible_calc_relevance"], "match_order_operator_observed": false, "match_order_operator_markers": [], "raw_rows": [["calc_relevance=$eligible_calc_relevance"]]},
    "ineligible_count_argument": {"ok": true, "activation": "$ineligible_calc_relevance", "calc_relevance_values": ["$ineligible_calc_relevance"], "raw_rows": [["calc_relevance=$ineligible_calc_relevance"]]},
    "ineligible_or": {"ok": true, "activation": "$ineligible_calc_relevance", "calc_relevance_values": ["$ineligible_calc_relevance"], "raw_rows": [["calc_relevance=$ineligible_calc_relevance"]]},
    "ineligible_not": {"ok": true, "activation": "$ineligible_calc_relevance", "calc_relevance_values": ["$ineligible_calc_relevance"], "raw_rows": [["calc_relevance=$ineligible_calc_relevance"]]},
    "ineligible_boolean": {"ok": true, "activation": "$ineligible_calc_relevance", "calc_relevance_values": ["$ineligible_calc_relevance"], "raw_rows": [["calc_relevance=$ineligible_calc_relevance"]]},
    "ineligible_score_observing": {"ok": true, "activation": "$ineligible_calc_relevance", "calc_relevance_values": ["$ineligible_calc_relevance"], "raw_rows": [["calc_relevance=$ineligible_calc_relevance"]]},
    "nested_count_limit_two": {"ok": true, "activation": "$ineligible_calc_relevance", "calc_relevance_values": ["$ineligible_calc_relevance"], "match_order_operator_observed": false, "match_order_operator_markers": [], "raw_rows": [["calc_relevance=$ineligible_calc_relevance"]]},
    "nested_count_limit_twenty": {"ok": true, "activation": "$ineligible_calc_relevance", "calc_relevance_values": ["$ineligible_calc_relevance"], "match_order_operator_observed": false, "match_order_operator_markers": [], "raw_rows": [["calc_relevance=$ineligible_calc_relevance"]]},
    "ineligible_scalar_subquery": {"ok": true, "activation": "$ineligible_calc_relevance", "calc_relevance_values": ["$ineligible_calc_relevance"], "raw_rows": [["calc_relevance=$ineligible_calc_relevance"]]},
    "ineligible_any_subquery": {"ok": true, "activation": "$ineligible_calc_relevance", "calc_relevance_values": ["$ineligible_calc_relevance"], "raw_rows": [["calc_relevance=$ineligible_calc_relevance"]]},
    "ineligible_outer_where_score": {"ok": true, "activation": "$ineligible_calc_relevance", "calc_relevance_values": ["$ineligible_calc_relevance"], "raw_rows": [["calc_relevance=$ineligible_calc_relevance"]]},
    "ineligible_outer_sum_score": {"ok": true, "activation": "$ineligible_calc_relevance", "calc_relevance_values": ["$ineligible_calc_relevance"], "raw_rows": [["calc_relevance=$ineligible_calc_relevance"]]},
    "ineligible_outer_count_argument": {"ok": true, "activation": "$ineligible_calc_relevance", "calc_relevance_values": ["$ineligible_calc_relevance"], "raw_rows": [["calc_relevance=$ineligible_calc_relevance"]]},
    "ineligible_inner_order_match": {"ok": true, "activation": "$ineligible_calc_relevance", "calc_relevance_values": ["$ineligible_calc_relevance"], "raw_rows": [["calc_relevance=$ineligible_calc_relevance"]]},
    "ineligible_inner_offset": {"ok": true, "activation": "$ineligible_calc_relevance", "calc_relevance_values": ["$ineligible_calc_relevance"], "raw_rows": [["calc_relevance=$ineligible_calc_relevance"]]},
    "ineligible_inner_ordinary_filter": {"ok": true, "activation": "$ineligible_calc_relevance", "calc_relevance_values": ["$ineligible_calc_relevance"], "raw_rows": [["calc_relevance=$ineligible_calc_relevance"]]},
    "ineligible_named_view": {"ok": true, "activation": "$ineligible_calc_relevance", "calc_relevance_values": ["$ineligible_calc_relevance"], "raw_rows": [["calc_relevance=$ineligible_calc_relevance"]]},
    "ineligible_sampled_view": {"ok": true, "activation": "$ineligible_calc_relevance", "calc_relevance_values": ["$ineligible_calc_relevance"], "raw_rows": [["calc_relevance=$ineligible_calc_relevance"]]},
    "ineligible_shared_cte": {"ok": true, "activation": "$ineligible_calc_relevance", "calc_relevance_values": ["$ineligible_calc_relevance"], "raw_rows": [["calc_relevance=$ineligible_calc_relevance"]]}
  },
  "partitioned_count": {"supported": true, "query": $count_query},
  "spill": {
    "data": {"rows": 3000, "bytes": 40000000, "at_least_32_mib": true},
    "legacy": {"ordering": {"ok": true, "count": 3000, "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}, "workarea": {"available": true, "spill_observed": true, "changed": [{"onepass_delta": 1, "multipass_delta": 0}]}},
    "encoded": {"ordering": {"ok": true, "count": 3000, "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}, "workarea": {"available": true, "spill_observed": true, "changed": [{"onepass_delta": 1, "multipass_delta": 0}]}},
    "ordering_equal": true,
    "spill_observed": true,
    "both_paths_spilled": true,
    "passed": true
  },
  "concurrent_fts": {
    "passed": true,
    "queries": {
      "concurrentmarker": {"ok": true, "rows": [["1", "2.0"], ["900001", "1.0"]]},
      "insertedmarker": {"ok": true, "rows": [["900001", "1.5"]]},
      "updatedmarker": {"ok": true, "rows": [["1", "1.25"]]},
      "deletemarker": {"ok": true, "rows": []}
    },
    "expected_ids": {"concurrentmarker": ["1", "900001"], "insertedmarker": ["900001"], "updatedmarker": ["1"], "deletemarker": []},
    "actual_ids": {"concurrentmarker": ["1", "900001"], "insertedmarker": ["900001"], "updatedmarker": ["1"], "deletemarker": []},
    "final_ids_match": true,
    "mvcc_evidence": true
  }
}
JSON
EOF
chmod +x "$runtime_helper"

base_before="$fixture_root/base-before"
RUN_FTS=1 PROFILE_FTS=0 RUN_FTS_CORRECTNESS=1 \
  FTS_CORRECTNESS_LABEL=base-before DIAGNOSTIC_PHASE=fts \
  bash "$runtime_helper" "$repo" "$base_before"
test -x "$repo/build_release/src/observer/seekdb"
test -f "$runtime_helper"
test -f "$comparator"

expect_rejected() {
  local candidate="$1" label="$2" expected="$3"
  local log="$fixture_root/$label.log"
  git -C "$repo" switch -q --detach "$source_ref"
  set +e
  PATH="$fake_bin:$PATH" RUNNER_TEMP="$runner_temp" \
    PAIRED_RUNTIME_HELPER="$runtime_helper" PAIRED_COMPARATOR="$comparator" \
    bash "$paired" "$repo" "$source_ref" "$candidate" \
      "$base_before" "$fixture_root/$label-output" > "$log" 2>&1
  local status=$?
  set -e
  test "$status" -eq 2
  if ! grep -q "$expected" "$log"; then
    cat "$log" >&2
    exit 1
  fi
}

run_valid_candidate() {
  local candidate="$1" label="$2" strategy="$3"
  local output="$fixture_root/$label-output"
  local github_output="$fixture_root/$label-github-output.txt"
  local runtime_trace="$fixture_root/$label-runtime-trace.txt"
  local event_trace="$fixture_root/$label-event-trace.txt"
  git -C "$repo" switch -q --detach "$source_ref"
  (cd "$repo" && bash build.sh)
  PATH="$fake_bin:$PATH" RUNNER_TEMP="$runner_temp" \
    GITHUB_OUTPUT="$github_output" \
    PAIRED_FIXTURE_TRACE="$runtime_trace" \
    PAIRED_FIXTURE_EVENT_TRACE="$event_trace" \
    PAIRED_RUNTIME_HELPER="$runtime_helper" PAIRED_COMPARATOR="$comparator" \
    bash "$paired" "$repo" "$source_ref" "$candidate" "$base_before" "$output"

  grep -q '^candidate_ready=true$' "$github_output"
  grep -q "^candidate_strategy=$strategy$" "$output/lifecycle.log"
  python3 - "$runtime_trace" <<'PY'
import pathlib
import sys

assert pathlib.Path(sys.argv[1]).read_text().splitlines() == [
    "base-before", "candidate", "base-after",
], "all three comparison phases must use the same fresh-runtime path"
PY
  python3 - "$event_trace" "$candidate" <<'PY'
import pathlib
import sys

events = pathlib.Path(sys.argv[1]).read_text().splitlines()
assert events == [
    "build-start:" + sys.argv[2],
    "build-complete:" + sys.argv[2],
    "run:base-before",
    "run:candidate",
    "run:base-after",
], "candidate build must finish before every measured comparison phase"
PY
  python3 - "$output/comparison.json" <<'PY'
import json
import sys

result = json.load(open(sys.argv[1], encoding="utf-8"))
assert result["valid"] is True
assert result["accepted"] is True
assert result["correctness"]["passed"] is True
PY
  python3 - "$output/baseline-calibration-before-candidate.json" \
    "$output/baseline-calibration-final.json" <<'PY'
import json
import pathlib
import sys

first = json.loads(pathlib.Path(sys.argv[1]).read_text())
final = json.loads(pathlib.Path(sys.argv[2]).read_text())
assert first["valid"] is True and first["probe_count"] == 2
assert final["valid"] is True and final["probe_count"] == 3
assert first["timing_included"] is False and final["timing_included"] is False
PY
  test "$(git -C "$repo" rev-parse HEAD)" = "$candidate"
}

expect_preflight_drift_without_candidate_measurement() {
  local candidate="$1" label="$2"
  local drifted_preflight="$fixture_root/$label-preflight"
  local output="$fixture_root/$label-output"
  local runtime_trace="$fixture_root/$label-runtime-trace.txt"
  local event_trace="$fixture_root/$label-event-trace.txt"
  cp -a "$base_before" "$drifted_preflight"
  python3 - "$drifted_preflight/fts-correctness.json" <<'PY'
import json
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
probe = json.loads(path.read_text())
probe["fts"]["initial"]["database"]["rows"][0][1] = "1.1"
query = probe["fts_stability"]["initial"]["queries"]["database"]
query["first"]["rows"][0][1] = "1.1"
query["repeat"]["rows"][0][1] = "1.1"
path.write_text(json.dumps(probe))
PY
  git -C "$repo" switch -q --detach "$source_ref"
  (cd "$repo" && bash build.sh)
  set +e
  PATH="$fake_bin:$PATH" RUNNER_TEMP="$runner_temp" \
    PAIRED_FIXTURE_TRACE="$runtime_trace" \
    PAIRED_FIXTURE_EVENT_TRACE="$event_trace" \
    PAIRED_RUNTIME_HELPER="$runtime_helper" PAIRED_COMPARATOR="$comparator" \
    bash "$paired" "$repo" "$source_ref" "$candidate" "$drifted_preflight" "$output" \
      > "$fixture_root/$label.log" 2>&1
  local status=$?
  set -e
  test "$status" -eq 2
  test "$(cat "$runtime_trace")" = "base-before"
  python3 - "$event_trace" "$candidate" <<'PY'
import pathlib
import sys

assert pathlib.Path(sys.argv[1]).read_text().splitlines() == [
    "build-start:" + sys.argv[2],
    "build-complete:" + sys.argv[2],
    "run:base-before",
]
PY
  test ! -e "$output/candidate-ready"
  python3 - "$output/baseline-calibration-before-candidate.json" <<'PY'
import json
import pathlib
import sys

result = json.loads(pathlib.Path(sys.argv[1]).read_text())
assert result["valid"] is False
assert "baseline_oracle_unstable" in result["errors"][0]
PY
}

expect_build_failure_without_measurement() {
  local candidate="$1" label="$2"
  local output="$fixture_root/$label-output"
  local runtime_trace="$fixture_root/$label-runtime-trace.txt"
  local event_trace="$fixture_root/$label-event-trace.txt"
  git -C "$repo" switch -q --detach "$source_ref"
  (cd "$repo" && bash build.sh)
  set +e
  PATH="$fake_bin:$PATH" RUNNER_TEMP="$runner_temp" \
    PAIRED_FIXTURE_FAIL_BUILD=1 \
    PAIRED_FIXTURE_TRACE="$runtime_trace" \
    PAIRED_FIXTURE_EVENT_TRACE="$event_trace" \
    PAIRED_RUNTIME_HELPER="$runtime_helper" PAIRED_COMPARATOR="$comparator" \
    bash "$paired" "$repo" "$source_ref" "$candidate" "$base_before" "$output" \
      > "$fixture_root/$label.log" 2>&1
  local status=$?
  set -e
  test "$status" -eq 42
  test ! -e "$runtime_trace"
  test "$(cat "$event_trace")" = "build-start:$candidate"
  grep -q 'candidate incremental build failed with status 42' "$fixture_root/$label.log"
}

expect_rejected "$old_candidate_ref" old-candidate \
  'unapproved change.*ob_ai_column_worker'
expect_rejected "$mixed_candidate_ref" mixed-candidate \
  'must match exactly one reviewed FTS strategy'
expect_rejected "$charset_handler_cache_extra_candidate_ref" charset-handler-cache-extra \
  'unapproved change.*ob_ai_column_worker'
expect_rejected "$charset_handler_cache_mixed_candidate_ref" charset-handler-cache-mixed \
  'must match exactly one reviewed FTS strategy'
expect_rejected "$invalid_parent_candidate_ref" invalid-parent-candidate \
  'candidate_ref must have source_ref as its sole parent'
expect_rejected "$cardinality_count_limit_candidate_ref" cardinality-count-limit-wrong-source \
  'cardinality_count_limit requires source 152d76954b8c3e2f35a9987c37c2d2327d52ab42'
grep -q '^candidate_strategy=cardinality_count_limit$' \
  "$fixture_root/cardinality-count-limit-wrong-source.log"
expect_build_failure_without_measurement "$candidate_ref" candidate-build-failure
expect_preflight_drift_without_candidate_measurement "$candidate_ref" preflight-rank-drift
run_valid_candidate "$candidate_ref" encoded-sort encoded_sort
run_valid_candidate "$byte_equal_candidate_ref" byte-equal byte_equal
run_valid_candidate "$charset_handler_cache_candidate_ref" charset-handler-cache charset_handler_cache
run_valid_candidate "$boolean_count_taat_candidate_ref" boolean-count-taat boolean_count_taat
run_valid_candidate "$boolean_count_daat_candidate_ref" boolean-count-daat boolean_count_daat
echo 'paired lifecycle fixture: PASS'
