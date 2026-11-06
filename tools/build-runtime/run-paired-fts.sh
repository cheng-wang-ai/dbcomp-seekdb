#!/usr/bin/env bash

set -euo pipefail

repo_root="${1:?repo root is required}"
source_ref="${2:?source ref is required}"
candidate_ref="${3:?candidate ref is required}"
base_before_dir="${4:?base-before diagnostics directory is required}"
output_dir="${5:?output directory is required}"
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
runtime_helper="${PAIRED_RUNTIME_HELPER:-$script_dir/run-seekdb-diagnostics.sh}"
comparator="${PAIRED_COMPARATOR:-$script_dir/compare-paired-fts.py}"
binary="$repo_root/build_release/src/observer/seekdb"
sdb_script="$repo_root/.github/script/seekdb/sdb.py"
direct_root="${RUNNER_TEMP:-/tmp}/seekdb-direct-runtime"
fts_base_dir="$direct_root/fts-instance"
saved_base_dir="${RUNNER_TEMP:-/tmp}/base-binary"
saved_base_binary="$saved_base_dir/seekdb"
candidate_dir="$output_dir/candidate"
base_after_dir="$output_dir/base-after"
lifecycle_log="$output_dir/lifecycle.log"

mkdir -p "$output_dir"
exec > >(tee -a "$lifecycle_log") 2>&1
printf 'candidate_ready=false\n' >> "${GITHUB_OUTPUT:-/dev/null}"

destroy_instance() {
  set +e
  python3 "$sdb_script" destroy --base-dir "$fts_base_dir"
  set -e
}

verify_stopped() {
  local proc_path cmdline
  if [[ -e "$fts_base_dir" ]]; then
    echo "FTS base directory still exists after destroy: $fts_base_dir" >&2
    return 1
  fi
  for proc_path in /proc/[0-9]*; do
    cmdline="$(tr '\0' ' ' 2>/dev/null < "$proc_path/cmdline" || true)"
    if [[ -n "$cmdline" && "$cmdline" == *"$fts_base_dir"* ]]; then
      echo "process still refers to FTS base directory: ${proc_path#/proc/}" >&2
      return 1
    fi
  done
  if command -v ss >/dev/null 2>&1 \
      && ss -H -ltn '( sport = :10100 )' 2>/dev/null | grep -q .; then
    echo "port 10100 is still listening after FTS instance destroy" >&2
    return 1
  fi
}

record_resources() {
  local label="$1"
  {
    echo "[$label]"
    date -u '+timestamp=%Y-%m-%dT%H:%M:%SZ'
    echo "git_head=$(git -C "$repo_root" rev-parse HEAD)"
    df -PB1 "$repo_root"
    free -b
    cat /proc/loadavg
  } >> "$output_dir/resources.txt"
}

normalize_cache_state() {
  local label="$1"
  sync
  if echo 3 | sudo tee /proc/sys/vm/drop_caches >/dev/null; then
    echo "[$label] drop_caches=completed" >> "$output_dir/resources.txt"
  else
    echo "[$label] drop_caches=unavailable" >> "$output_dir/resources.txt"
  fi
  record_resources "$label"
}

record_binary() {
  local label="$1" executable="$2" expected_ref="$3" destination="$4"
  mkdir -p "$destination"
  "$executable" -V > "$destination/version.txt" 2>&1
  if ! grep -Fq "$expected_ref" "$destination/version.txt"; then
    echo "$label binary version does not contain expected ref $expected_ref" >&2
    return 1
  fi
  sha256sum "$executable" > "$destination/binary.sha256"
  printf '%s\n' "$expected_ref" > "$destination/expected-ref.txt"
}

run_fresh_fts() {
  local label="$1" executable="$2" destination="$3"
  destroy_instance
  verify_stopped
  normalize_cache_state "$label-before"
  RUN_FTS=1 PROFILE_FTS=0 RUN_FTS_CORRECTNESS=1 \
    FTS_CORRECTNESS_LABEL="$label" DIAGNOSTIC_PHASE=fts SEEKDB_BINARY="$executable" \
    bash "$runtime_helper" "$repo_root" "$destination"
  test -s "$destination/fts-report.txt"
  test -s "$destination/fts-correctness.json"
  verify_stopped
  record_resources "$label-after"
}

finish() {
  local status=$?
  trap - EXIT
  set +e
  destroy_instance
  if (( status == 0 )); then
    echo "paired_status=complete"
  else
    echo "paired_status=failed exit=$status"
  fi
  exit "$status"
}
trap finish EXIT

if [[ ! "$source_ref" =~ ^[0-9a-f]{40}$ \
    || ! "$candidate_ref" =~ ^[0-9a-f]{40}$ \
    || "$source_ref" == "$candidate_ref" ]]; then
  echo "source and candidate must be distinct exact lowercase 40-character commits" >&2
  exit 2
fi
if [[ ! -x "$binary" || ! -f "$runtime_helper" || ! -f "$comparator" ]]; then
  echo "paired FTS prerequisites are unavailable" >&2
  exit 2
fi
if [[ "$(git -C "$repo_root" rev-parse HEAD)" != "$source_ref" ]]; then
  echo "paired FTS must start at source_ref" >&2
  exit 2
fi
if [[ ! -s "$base_before_dir/fts-report.txt" \
    || ! -s "$base_before_dir/fts-correctness.json" ]]; then
  echo "base-before FTS report or correctness probe is missing" >&2
  exit 2
fi

read -r -a candidate_line <<< "$(git -C "$repo_root" rev-list --parents -n 1 "$candidate_ref")"
if (( ${#candidate_line[@]} != 2 )) || [[ "${candidate_line[1]}" != "$source_ref" ]]; then
  echo "candidate_ref must have source_ref as its sole parent" >&2
  exit 2
fi

declare -A reviewed_paths=(
  [src/rootserver/ddl_task/ob_ddl_common_rs_impl.cpp]=0
  [src/sql/optimizer/ob_optimizer_util.cpp]=0
  [src/oblib/lib/charset/ob_charset.cpp]=0
  [src/share/datum/ob_datum_cmp_func_def.h]=0
  [src/sql/optimizer/ob_log_plan.cpp]=0
  [src/sql/das/iter/ob_das_iter_utils.cpp]=0
  [src/storage/retrieval/ob_text_retrieval_token_iter.cpp]=0
  [src/observer/composition/retrieval/ob_das_legacy_tr_merge_iter.cpp]=0
  [src/storage/retrieval/ob_text_taat_iter.cpp]=0
  [src/storage/retrieval/ob_sparse_taat_iter.cpp]=0
  [src/storage/retrieval/ob_text_daat_iter.cpp]=0
  [src/storage/retrieval/ob_sparse_daat_iter.cpp]=0
  [src/sql/rewrite/ob_transform_utils.h]=0
  [src/sql/rewrite/ob_transform_utils.cpp]=0
  [src/sql/rewrite/ob_transform_pre_process.h]=0
  [src/sql/rewrite/ob_transform_pre_process.cpp]=0
)
changed_count=0
while IFS=$'\t' read -r status path extra; do
  [[ -n "$status" ]] || continue
  if [[ "$status" != "M" || -n "${extra:-}" || -z "${reviewed_paths[$path]+present}" ]]; then
    echo "candidate contains an unapproved change: $status $path ${extra:-}" >&2
    exit 2
  fi
  reviewed_paths[$path]=1
  changed_count=$((changed_count + 1))
done < <(git -C "$repo_root" diff --name-status "$source_ref" "$candidate_ref")
candidate_strategy=""
if (( changed_count == 2 )) \
    && (( reviewed_paths[src/rootserver/ddl_task/ob_ddl_common_rs_impl.cpp] == 1 )) \
    && (( reviewed_paths[src/sql/optimizer/ob_optimizer_util.cpp] == 1 )) \
    && (( reviewed_paths[src/oblib/lib/charset/ob_charset.cpp] == 0 )) \
    && (( reviewed_paths[src/share/datum/ob_datum_cmp_func_def.h] == 0 )); then
  candidate_strategy="encoded_sort"
elif (( changed_count == 1 )) \
    && (( reviewed_paths[src/rootserver/ddl_task/ob_ddl_common_rs_impl.cpp] == 0 )) \
    && (( reviewed_paths[src/sql/optimizer/ob_optimizer_util.cpp] == 0 )) \
    && (( reviewed_paths[src/oblib/lib/charset/ob_charset.cpp] == 1 )) \
    && (( reviewed_paths[src/share/datum/ob_datum_cmp_func_def.h] == 0 )); then
  candidate_strategy="byte_equal"
elif (( changed_count == 1 )) \
    && (( reviewed_paths[src/rootserver/ddl_task/ob_ddl_common_rs_impl.cpp] == 0 )) \
    && (( reviewed_paths[src/sql/optimizer/ob_optimizer_util.cpp] == 0 )) \
    && (( reviewed_paths[src/oblib/lib/charset/ob_charset.cpp] == 0 )) \
    && (( reviewed_paths[src/share/datum/ob_datum_cmp_func_def.h] == 1 )); then
  candidate_strategy="charset_handler_cache"
elif (( changed_count == 6 )) \
    && (( reviewed_paths[src/sql/optimizer/ob_log_plan.cpp] == 1 )) \
    && (( reviewed_paths[src/sql/das/iter/ob_das_iter_utils.cpp] == 1 )) \
    && (( reviewed_paths[src/storage/retrieval/ob_text_retrieval_token_iter.cpp] == 1 )) \
    && (( reviewed_paths[src/observer/composition/retrieval/ob_das_legacy_tr_merge_iter.cpp] == 1 )) \
    && (( reviewed_paths[src/storage/retrieval/ob_text_taat_iter.cpp] == 1 )) \
    && (( reviewed_paths[src/storage/retrieval/ob_sparse_taat_iter.cpp] == 1 )); then
  candidate_strategy="boolean_count_taat"
elif (( changed_count == 8 )) \
    && (( reviewed_paths[src/sql/optimizer/ob_log_plan.cpp] == 1 )) \
    && (( reviewed_paths[src/sql/das/iter/ob_das_iter_utils.cpp] == 1 )) \
    && (( reviewed_paths[src/storage/retrieval/ob_text_retrieval_token_iter.cpp] == 1 )) \
    && (( reviewed_paths[src/observer/composition/retrieval/ob_das_legacy_tr_merge_iter.cpp] == 1 )) \
    && (( reviewed_paths[src/storage/retrieval/ob_text_taat_iter.cpp] == 1 )) \
    && (( reviewed_paths[src/storage/retrieval/ob_sparse_taat_iter.cpp] == 1 )) \
    && (( reviewed_paths[src/storage/retrieval/ob_text_daat_iter.cpp] == 1 )) \
    && (( reviewed_paths[src/storage/retrieval/ob_sparse_daat_iter.cpp] == 1 )); then
  candidate_strategy="boolean_count_daat"
elif (( changed_count == 5 )) \
    && (( reviewed_paths[src/sql/optimizer/ob_log_plan.cpp] == 1 )) \
    && (( reviewed_paths[src/sql/rewrite/ob_transform_utils.h] == 1 )) \
    && (( reviewed_paths[src/sql/rewrite/ob_transform_utils.cpp] == 1 )) \
    && (( reviewed_paths[src/sql/rewrite/ob_transform_pre_process.h] == 1 )) \
    && (( reviewed_paths[src/sql/rewrite/ob_transform_pre_process.cpp] == 1 )); then
  candidate_strategy="cardinality_count_limit"
else
  echo "candidate must match exactly one reviewed FTS strategy" >&2
  exit 2
fi
printf 'candidate_strategy=%s\n' "$candidate_strategy"
if [[ "$candidate_strategy" == "cardinality_count_limit" \
    && "$source_ref" != "152d76954b8c3e2f35a9987c37c2d2327d52ab42" ]]; then
  echo "cardinality_count_limit requires source 152d76954b8c3e2f35a9987c37c2d2327d52ab42" >&2
  exit 2
fi

if [[ -n "$(git -C "$repo_root" status --porcelain --untracked-files=no)" ]]; then
  echo "source checkout has tracked modifications before paired build" >&2
  exit 2
fi

binary_size="$(stat -c '%s' "$binary")"
available_bytes="$(df -PB1 "$repo_root" | awk 'NR == 2 {print $4}')"
required_bytes=$((3 * binary_size + 6 * 1024 * 1024 * 1024))
printf 'binary_bytes=%s\navailable_bytes=%s\nrequired_strictly_greater_than=%s\n' \
  "$binary_size" "$available_bytes" "$required_bytes" > "$output_dir/disk-gate.txt"
if (( available_bytes <= required_bytes )); then
  echo "insufficient disk for retained base binary and incremental candidate build" >&2
  exit 2
fi

mkdir -p "$output_dir/base-before" "$saved_base_dir"
record_binary "source-build" "$binary" "$source_ref" "$output_dir/source-build"
install -m 0755 "$binary" "$saved_base_binary"
record_binary "saved-base" "$saved_base_binary" "$source_ref" "$output_dir/saved-base"
verify_stopped
record_resources "source-elf-saved"

git -C "$repo_root" checkout --detach "$candidate_ref"
test "$(git -C "$repo_root" rev-parse HEAD)" = "$candidate_ref"
set +e
(
  cd "$repo_root"
  timeout --signal=TERM --kill-after=5m 90m bash -c \
    'set -euo pipefail; bash build.sh release -DOB_USE_CCACHE=ON; cmake --build build_release --target seekdb -j2'
) > "$output_dir/candidate-build.log" 2>&1
build_status=$?
set -e
printf '%s\n' "$build_status" > "$output_dir/candidate-build-status.txt"
if (( build_status != 0 )); then
  echo "candidate incremental build failed with status $build_status" >&2
  exit "$build_status"
fi
record_binary "candidate" "$binary" "$candidate_ref" "$candidate_dir"
candidate_sha256="$(awk '{print $1}' "$candidate_dir/binary.sha256")"
record_resources "candidate-build-complete"

# The workflow's earlier run remains a preflight. Build the candidate before
# starting any measured phase, then keep the original fresh-instance A/B/A.
git -C "$repo_root" checkout --detach "$source_ref"
test "$(git -C "$repo_root" rev-parse HEAD)" = "$source_ref"
record_binary "base-before" "$saved_base_binary" "$source_ref" "$output_dir/base-before"
run_fresh_fts "base-before" "$saved_base_binary" "$output_dir/base-before"
python3 "$comparator" --strategy "$candidate_strategy" \
  --baseline-correctness \
  "$base_before_dir/fts-correctness.json" \
  "$output_dir/base-before/fts-correctness.json" \
  --output "$output_dir/baseline-calibration-before-candidate.json"

git -C "$repo_root" checkout --detach "$candidate_ref"
test "$(git -C "$repo_root" rev-parse HEAD)" = "$candidate_ref"
record_binary "candidate" "$binary" "$candidate_ref" "$candidate_dir"
run_fresh_fts "candidate" "$binary" "$candidate_dir"

git -C "$repo_root" checkout --detach "$source_ref"
test "$(git -C "$repo_root" rev-parse HEAD)" = "$source_ref"
record_binary "base-after" "$saved_base_binary" "$source_ref" "$base_after_dir"
run_fresh_fts "base-after" "$saved_base_binary" "$base_after_dir"
python3 "$comparator" --strategy "$candidate_strategy" \
  --baseline-correctness \
  "$base_before_dir/fts-correctness.json" \
  "$output_dir/base-before/fts-correctness.json" \
  "$base_after_dir/fts-correctness.json" \
  --output "$output_dir/baseline-calibration-final.json"

python3 "$comparator" \
  --strategy "$candidate_strategy" \
  --base-before "$output_dir/base-before/fts-report.txt" \
  --candidate "$candidate_dir/fts-report.txt" \
  --base-after "$base_after_dir/fts-report.txt" \
  --base-before-correctness "$output_dir/base-before/fts-correctness.json" \
  --candidate-correctness "$candidate_dir/fts-correctness.json" \
  --base-after-correctness "$base_after_dir/fts-correctness.json" \
  --output "$output_dir/comparison.json"

git -C "$repo_root" checkout --detach "$candidate_ref"
test "$(git -C "$repo_root" rev-parse HEAD)" = "$candidate_ref"
record_binary "candidate-ready" "$binary" "$candidate_ref" "$output_dir/candidate-ready-check"
test "$(awk '{print $1}' "$output_dir/candidate-ready-check/binary.sha256")" = "$candidate_sha256"
find "$repo_root/build_release" -type f -name '*.o' -delete
sync
record_resources "candidate-ready"
touch "$output_dir/candidate-ready"
printf 'candidate_ready=true\n' >> "${GITHUB_OUTPUT:-/dev/null}"
