#!/usr/bin/env bash

set -euo pipefail

repo_root="${1:-$PWD}"
output_dir="${2:-${RUNNER_TEMP:-/tmp}/seekdb-runtime-diagnostics}"
run_fts="${RUN_FTS:-0}"
profile_fts="${PROFILE_FTS:-0}"
fts_profile_phase="${FTS_PROFILE_PHASE:-warm}"
run_fts_correctness="${RUN_FTS_CORRECTNESS:-0}"
check_fts_aux_reuse="${CHECK_FTS_AUX_REUSE:-0}"
check_fts_direct_pk_sql="${CHECK_FTS_DIRECT_PK_SQL:-0}"
fts_direct_pk_expected_mode="${FTS_DIRECT_PK_EXPECTED_MODE:-legacy}"
fts_diagnostics_mode="${FTS_DIAGNOSTICS_MODE:-normal}"
diagnostic_phase="${DIAGNOSTIC_PHASE:-all}"
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
binary="${SEEKDB_BINARY:-$repo_root/build_release/src/observer/seekdb}"
sdb_script="$repo_root/.github/script/seekdb/sdb.py"
mysqltest_runner="$repo_root/.github/script/seekdb/mysqltest_for_seekdb.py"
selected_runner="$script_dir/run-selected-mysqltests.py"
direct_root="${RUNNER_TEMP:-/tmp}/seekdb-direct-runtime"
fts_base_dir="$direct_root/fts-instance"
client="$repo_root/deps/3rd/u01/obclient/bin/obclient"
mysqltest_bin="$repo_root/deps/3rd/u01/obclient/bin/mysqltest"
mysql_port=10100

if [[ "$check_fts_direct_pk_sql" != "0" && "$check_fts_direct_pk_sql" != "1" ]]; then
  echo "CHECK_FTS_DIRECT_PK_SQL must be 0 or 1" >&2
  exit 2
fi
if [[ "$fts_direct_pk_expected_mode" != "legacy" && "$fts_direct_pk_expected_mode" != "direct" ]]; then
  echo "FTS_DIRECT_PK_EXPECTED_MODE must be legacy or direct" >&2
  exit 2
fi
if [[ "$fts_direct_pk_expected_mode" == "direct" && "$check_fts_direct_pk_sql" != "1" ]]; then
  echo "direct mode requires CHECK_FTS_DIRECT_PK_SQL=1" >&2
  exit 2
fi
if [[ "$check_fts_direct_pk_sql" == "1" && ( "$run_fts" != "1" || "$profile_fts" != "0" || "$run_fts_correctness" != "1" || "$fts_diagnostics_mode" != "normal" || "$diagnostic_phase" != "fts" ) ]]; then
  echo "direct-PK SQL probes require normal FTS correctness without profiling" >&2
  exit 2
fi
if [[ "$check_fts_aux_reuse" != "0" && "$check_fts_aux_reuse" != "1" ]]; then
  echo "CHECK_FTS_AUX_REUSE must be 0 or 1" >&2
  exit 2
fi
if [[ "$check_fts_aux_reuse" == "1" && ( "$run_fts" != "1" || "$profile_fts" != "0" || "$run_fts_correctness" != "1" || "$fts_diagnostics_mode" != "normal" || "$diagnostic_phase" != "fts" ) ]]; then
  echo "aux reuse probes require source-only normal FTS correctness without profiling" >&2
  exit 2
fi
if [[ "$run_fts" != "0" && "$run_fts" != "1" ]]; then
  echo "RUN_FTS must be 0 or 1" >&2
  exit 2
fi
if [[ "$profile_fts" != "0" && "$profile_fts" != "1" ]]; then
  echo "PROFILE_FTS must be 0 or 1" >&2
  exit 2
fi
if [[ "$profile_fts" == "1" && "$run_fts" != "1" ]]; then
  echo "PROFILE_FTS=1 requires RUN_FTS=1" >&2
  exit 2
fi
case "$fts_profile_phase" in
  warm) ;;
  cold)
    if [[ "$run_fts" != "1" || "$profile_fts" != "1" ]]; then
      echo "FTS_PROFILE_PHASE=cold requires RUN_FTS=1 and PROFILE_FTS=1" >&2
      exit 2
    fi
    ;;
  *) echo "FTS_PROFILE_PHASE must be warm or cold" >&2; exit 2 ;;
esac
if [[ "$run_fts_correctness" != "0" && "$run_fts_correctness" != "1" ]]; then
  echo "RUN_FTS_CORRECTNESS must be 0 or 1" >&2
  exit 2
fi
if [[ "$run_fts_correctness" == "1" && "$run_fts" != "1" ]]; then
  echo "RUN_FTS_CORRECTNESS=1 requires RUN_FTS=1" >&2
  exit 2
fi
case "$fts_diagnostics_mode" in
  normal) ;;
  pending-schema)
    if [[ "$run_fts" != "1" || "$profile_fts" != "0" \
        || "$run_fts_correctness" != "1" || "$diagnostic_phase" != "fts" ]]; then
      echo "FTS_DIAGNOSTICS_MODE=pending-schema requires RUN_FTS=1, PROFILE_FTS=0, RUN_FTS_CORRECTNESS=1, DIAGNOSTIC_PHASE=fts" >&2
      exit 2
    fi
    ;;
  *) echo "FTS_DIAGNOSTICS_MODE must be normal or pending-schema" >&2; exit 2 ;;
esac
case "$diagnostic_phase" in
  all|ai-function|fts|ai-column) ;;
  *)
    echo "DIAGNOSTIC_PHASE must be all, ai-function, fts, or ai-column" >&2
    exit 2
    ;;
esac
if [[ ! -d "$repo_root/.git" || ! -x "$binary" || ! -f "$sdb_script" \
    || ! -f "$mysqltest_runner" || ! -f "$selected_runner" \
    || ! -f "$script_dir/collect-fts-markers.py" \
    || ! -x "$client" || ! -x "$mysqltest_bin" ]]; then
  echo "Expected a built seekdb checkout: $repo_root" >&2
  exit 2
fi

mkdir -p "$output_dir"
marker="$output_dir/run-started"
: > "$marker"
mock_pid=""
profile_perf_pid=""
profile_launch_state="idle"
profile_deferred_signal=""
profile_control_dir=""
profile_ctl_fd=""
profile_ack_fd=""
profile_status_file=""
profile_status_finalized=0
profile_recorder_status="not_started"
profile_workload_status="not_started"
profile_stop_sent=0
profile_ping_status="not_started"
profile_enable_status="not_started"
profile_data_status="not_started"
profile_summary_status="not_started"
profile_full_report_status="not_started"
profile_script_status="not_started"
profile_raw_compress_status="not_started"
profile_workload_started_ns="not_started"
profile_workload_finished_ns="not_started"
profile_ping_requested_ns="not_started"
profile_ping_ack_ns="not_started"
profile_enable_requested_ns="not_started"
profile_enable_ack_ns="not_started"
profile_stop_requested_ns="not_started"
profile_recorder_finished_ns="not_started"

collect_logs() {
  local collected="$output_dir/runtime-files"
  local collected_count=0
  local max_collected_files=64
  local home_path relative search_root source target
  local -a search_roots=("$repo_root/tools/deploy")
  mkdir -p "$collected"
  if [[ -f "$repo_root/tools/deploy/single.yaml" ]]; then
    home_path="$(awk '$1 == "home_path:" {print $2; exit}' \
      "$repo_root/tools/deploy/single.yaml")"
    if [[ -n "$home_path" && -d "$home_path" ]]; then
      search_roots+=("$home_path")
    fi
  fi
  if [[ -d "$direct_root" ]]; then
    search_roots+=("$direct_root")
  fi
  for search_root in "${search_roots[@]}"; do
    if (( collected_count >= max_collected_files )); then
      break
    fi
    while IFS= read -r -d '' source; do
      if (( collected_count >= max_collected_files )); then
        break
      fi
      if [[ "$source" == "$repo_root"/* ]]; then
        relative="${source#"$repo_root/"}"
      else
        relative="runtime-home/${source#"$search_root/"}"
      fi
      target="$collected/$relative"
      mkdir -p "$(dirname "$target")"
      tail -c 2097152 "$source" > "$target" 2>/dev/null || true
      collected_count=$((collected_count + 1))
    done < <(find "$search_root" -type f -newer "$marker" \
      \( -name '*.reject' -o -name '*.log' -o -name '*.log.*' \
         -o -name 'observer.log*' -o -name 'seekdb.log*' -o -name '*.log.wf*' \
         -o -name '*.wf' -o -name '*.wf.*' -o -name '*.out' \
         -o -name '*.result' \) -print0 2>/dev/null | sort -z)
  done
  printf 'collected_files=%s\nmax_collected_files=%s\nper_file_bytes=2097152\n' \
    "$collected_count" "$max_collected_files" > "$output_dir/runtime-files-status.txt"
}

collect_fts_markers() {
  local probe="$1" target="$2"
  shift 2
  python3 "$script_dir/collect-fts-markers.py" \
    --base-dir "$fts_base_dir" --output "$target" \
    --state "$direct_root/fts-marker-state.json" --probe "$probe" "$@"
}

collect_fts_doc_id_binary_activation() {
  [[ "$run_fts" == "1" && -d "$fts_base_dir/log" ]] || return 0
  LC_ALL=C grep -ahFm 128 'use FTS DOC_ID binary sort comparator' \
    "$fts_base_dir"/log/seekdb.log* 2>/dev/null \
    | head -n 128 > "$output_dir/fts-docid-binary-activation.log" || true
}

collect_fts_aux_activation() {
  [[ "$check_fts_aux_reuse" == "1" && -d "$fts_base_dir/log" ]] || return 0
  LC_ALL=C grep -ahF 'use FTS domain source for docword build' "$fts_base_dir"/log/seekdb.log* 2>/dev/null \
    | tail -n 256 > "$output_dir/fts-aux-source-activation.log" || true
  LC_ALL=C grep -ahF 'use FTS aux physical direct reorder' "$fts_base_dir"/log/seekdb.log* 2>/dev/null \
    | tail -n 256 > "$output_dir/fts-aux-reorder-activation.log" || true
  LC_ALL=C grep -ahE 'OB_ERR_BAD_FIELD_ERROR|Unknown column|ret=-5217([^0-9]|$)' \
    "$fts_base_dir"/log/seekdb.log* 2>/dev/null \
    | head -n 64 > "$output_dir/fts-aux-unknown-column-evidence.log" || true
}

# FTS_PROFILE_PHASE_HELPERS_BEGIN
snapshot_profiled_fts_logs() (
  set -euo pipefail
  local final_dir="$output_dir/fts-log-after-profiled-benchmark-snapshot"
  local staging_dir="$output_dir/.fts-log-after-profiled-benchmark-snapshot.tmp.$$"
  local capture_dir="$staging_dir/captured"
  local archive="$staging_dir/fts-log-after-profiled-benchmark.tar.zst"
  local manifest="$staging_dir/manifest.txt"
  local started_ns finished_ns capture_started_ns capture_finished_ns
  local archive_bytes archive_sha256 log_files log_bytes
  cleanup_snapshot_staging() {
    if [[ -n "$staging_dir" ]]; then
      rm -rf "$staging_dir"
    fi
  }
  trap cleanup_snapshot_staging EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  started_ns="$(date +%s%N)"
  rm -rf "$final_dir" "$staging_dir" || return 1
  umask 077
  mkdir -p "$capture_dir" || return 1
  if [[ ! -d "$fts_base_dir/log" || -L "$fts_base_dir/log" ]]; then
    echo "profiled FTS log directory is missing or is a symlink" >&2
    return 1
  fi
  capture_started_ns="$(date +%s%N)"
  cp -R --no-dereference --no-preserve=ownership \
    "$fts_base_dir/log" "$capture_dir/log" || return 1
  capture_finished_ns="$(date +%s%N)"
  log_files="$(find "$capture_dir/log" -type f -printf '.' | wc -c)" || return 1
  log_bytes="$(find "$capture_dir/log" -type f -printf '%s\n' \
    | awk '{total += $1} END {print total + 0}')" || return 1
  if ! tar -C "$capture_dir" -cf - log \
      | zstd -q -T0 -c > "$archive"; then
    return 1
  fi
  [[ -s "$archive" ]] || return 1
  zstd -q -t "$archive" || return 1
  archive_bytes="$(stat -c '%s' "$archive")" || return 1
  archive_sha256="$(sha256sum "$archive" | awk '{print $1}')" || return 1
  rm -rf "$capture_dir" || return 1
  finished_ns="$(date +%s%N)"
  {
    printf 'status=complete\nphase=%s\n' "$fts_profile_phase"
    printf 'started_ns=%s\nfinished_ns=%s\n' "$started_ns" "$finished_ns"
    printf 'capture_mode=stable_copy\n'
    printf 'capture_started_ns=%s\ncapture_finished_ns=%s\n' \
      "$capture_started_ns" "$capture_finished_ns"
    printf 'profile_workload_started_ns=%s\nprofile_workload_finished_ns=%s\n' \
      "${profile_workload_started_ns:-not_available}" \
      "${profile_workload_finished_ns:-not_available}"
    printf 'log_files=%s\nlog_bytes=%s\n' "$log_files" "$log_bytes"
    printf 'archive_bytes=%s\narchive_sha256=%s\n' \
      "$archive_bytes" "$archive_sha256"
  } > "$manifest" || return 1
  mv "$staging_dir" "$final_dir" || return 1
  staging_dir=""
)

run_fixed_fts_workloads() {
  if [[ "$profile_fts" == "1" && "$fts_profile_phase" == "cold" ]]; then
    rm -f "$output_dir/fts-profiled-workload-report.txt" \
      "$output_dir/fts-profiled-workload-console.log" \
      "$output_dir/fts-profiled-workload-status.txt"
    run_profiled_fts
    [[ -f "$output_dir/fts-profiled-workload-console.log" ]] || return 1
    [[ -s "$output_dir/fts-profiled-workload-status.txt" ]] || return 1
    local workload_status
    workload_status="$(cat "$output_dir/fts-profiled-workload-status.txt")"
    if [[ "$workload_status" == "0" ]]; then
      :
    elif [[ ! "$workload_status" =~ ^[0-9]+$ ]] \
        || (( workload_status == 0 || workload_status > 255 )); then
      echo "profiled FTS workload status is invalid: $workload_status" >&2
      return 1
    else
      return "$workload_status"
    fi
    [[ -s "$output_dir/fts-profiled-workload-report.txt" ]] || return 1
    cp "$output_dir/fts-profiled-workload-report.txt" "$output_dir/fts-report.txt"
    cp "$output_dir/fts-profiled-workload-console.log" "$output_dir/fts-console.log"
  else
    LABEL="$(git rev-parse --short=12 HEAD)" ROWS=20000 BATCH=500 \
      ROUNDS=3000 QUERY_ROUNDS=200 SAMPLES=3 WARMUP=30 SKIP_LOAD=0 \
      OUTPUT="$output_dir/fts-report.txt" \
      bash "$repo_root/tools/benchmark/fts_large_bench.sh" \
      > "$output_dir/fts-console.log" 2>&1
  fi
  python3 "$repo_root/tools/benchmark/fts_large_bench_score.py" \
    "$output_dir/fts-report.txt" > "$output_dir/fts-score.json"
  if [[ "$profile_fts" == "1" && "$fts_profile_phase" == "warm" ]]; then
    run_profiled_fts
  fi
  if [[ "$profile_fts" == "1" ]]; then
    snapshot_profiled_fts_logs
  fi
}
# FTS_PROFILE_PHASE_HELPERS_END

resolve_observer_pid() {
  local home_path pid_output candidate proc_path exe_path exe_name cwd_path cmdline
  home_path="$fts_base_dir"
  pid_output="$output_dir/observer-pid-command.txt"
  cat "$fts_base_dir/run/seekdb.pid" > "$pid_output" 2>&1 || true

  while IFS= read -r candidate; do
    [[ "$candidate" =~ ^[0-9]+$ && -e "/proc/$candidate/exe" ]] || continue
    exe_path="$(readlink -f "/proc/$candidate/exe" 2>/dev/null || true)"
    exe_name="$(basename "$exe_path")"
    cwd_path="$(readlink -f "/proc/$candidate/cwd" 2>/dev/null || true)"
    cmdline="$(tr '\0' ' ' < "/proc/$candidate/cmdline" 2>/dev/null || true)"
    if [[ "$exe_name" =~ ^(seekdb|observer)$ ]] \
        && { [[ -n "$home_path" && "$exe_path" == "$home_path"/* ]] \
             || [[ -n "$home_path" && "$cwd_path" == "$home_path"* ]] \
             || [[ -n "$home_path" && "$cmdline" == *"$home_path"* ]]; }; then
      echo "$candidate"
      return 0
    fi
  done < <(tr -cs '0-9' '\n' < "$pid_output" | sort -u)

  for proc_path in /proc/[0-9]*; do
    candidate="${proc_path#/proc/}"
    [[ -e "$proc_path/exe" ]] || continue
    exe_path="$(readlink -f "$proc_path/exe" 2>/dev/null || true)"
    exe_name="$(basename "$exe_path")"
    cwd_path="$(readlink -f "$proc_path/cwd" 2>/dev/null || true)"
    cmdline="$(tr '\0' ' ' < "$proc_path/cmdline" 2>/dev/null || true)"
    if [[ "$exe_name" =~ ^(seekdb|observer)$ ]] \
        && { [[ -n "$home_path" && "$exe_path" == "$home_path"/* ]] \
             || [[ -n "$home_path" && "$cwd_path" == "$home_path"* ]] \
             || [[ -n "$home_path" && "$cmdline" == *"$home_path"* ]]; }; then
      echo "$candidate"
      return 0
    fi
  done
  return 1
}

# PROFILE_LIFECYCLE_HELPERS_BEGIN
profile_recorder_running() {
  [[ -n "$profile_perf_pid" ]] || return 1
  [[ -r "/proc/$profile_perf_pid/stat" ]] || return 1
  [[ "$(awk '{print $3}' "/proc/$profile_perf_pid/stat" 2>/dev/null)" != "Z" ]]
}

close_profile_control() {
  if [[ -n "$profile_ctl_fd" ]]; then
    exec {profile_ctl_fd}>&-
    profile_ctl_fd=""
  fi
  if [[ -n "$profile_ack_fd" ]]; then
    exec {profile_ack_fd}>&-
    profile_ack_fd=""
  fi
  if [[ -n "$profile_control_dir" ]]; then
    rm -f "$profile_control_dir/control.fifo" "$profile_control_dir/ack.fifo"
    rmdir "$profile_control_dir" 2>/dev/null || true
    profile_control_dir=""
  fi
}

stop_owned_profile_recorder() {
  local graceful="${1:-0}" wait_status=0
  if profile_recorder_running && [[ "$graceful" == "1" && -n "$profile_ctl_fd" ]]; then
    # Stop is fire-and-forget here; cleanup does not depend on a stop ack.
    profile_stop_requested_ns="$(date +%s%N)"
    if printf 'stop\n' >&"$profile_ctl_fd"; then
      profile_stop_sent=1
    fi
  fi
  if [[ -n "$profile_perf_pid" ]]; then
    # This waits only for the exact direct child launched below. Its privileged
    # timeout bounds failed cleanup to 120s plus the 5s kill-after interval.
    if wait "$profile_perf_pid" 2>/dev/null; then
      wait_status=0
    else
      wait_status=$?
    fi
    profile_recorder_status="$wait_status"
    profile_recorder_finished_ns="$(date +%s%N)"
    profile_perf_pid=""
  fi
  profile_launch_state="idle"
  close_profile_control
}

write_profile_status() {
  local state="$1" reason="$2"
  [[ -n "$profile_status_file" ]] || return 0
  {
    printf 'profile=%s\nreason=%s\n' "$state" "$reason"
    printf 'scope=whole_profiled_workload_not_exact_build_or_tokenize_phase\n'
    printf 'ping_status=%s\nenable_status=%s\nstop_sent=%s\nrecorder_status=%s\n' \
      "$profile_ping_status" "$profile_enable_status" "$profile_stop_sent" \
      "$profile_recorder_status"
    printf 'ping_requested_ns=%s\nping_ack_ns=%s\n' \
      "$profile_ping_requested_ns" "$profile_ping_ack_ns"
    printf 'enable_requested_ns=%s\nenable_ack_ns=%s\n' \
      "$profile_enable_requested_ns" "$profile_enable_ack_ns"
    printf 'stop_requested_ns=%s\nrecorder_finished_ns=%s\n' \
      "$profile_stop_requested_ns" "$profile_recorder_finished_ns"
    printf 'workload_status=%s\nworkload_started_ns=%s\nworkload_finished_ns=%s\n' \
      "$profile_workload_status" "$profile_workload_started_ns" \
      "$profile_workload_finished_ns"
    printf 'data_status=%s\nsummary_status=%s\nfull_report_status=%s\nscript_status=%s\n' \
      "$profile_data_status" "$profile_summary_status" \
      "$profile_full_report_status" "$profile_script_status"
    printf 'raw_compress_status=%s\n' "$profile_raw_compress_status"
  } > "$profile_status_file"
  profile_status_finalized=1
}

cleanup_profile_recorder() {
  if [[ -n "$profile_perf_pid" ]]; then
    stop_owned_profile_recorder 1
  else
    close_profile_control
  fi
  if [[ -n "$profile_status_file" && "$profile_status_finalized" != "1" ]]; then
    write_profile_status unusable interrupted_or_early_exit
  fi
}

handle_profile_signal() {
  local exit_code="$1"
  if [[ "$profile_launch_state" == "launching" ]]; then
    profile_deferred_signal="$exit_code"
  else
    exit "$exit_code"
  fi
}

observer_identity() {
  local pid="$1" starttime exe
  [[ "$pid" =~ ^[0-9]+$ && -r "/proc/$pid/stat" && -e "/proc/$pid/exe" ]] || return 1
  starttime="$(awk '{print $22}' "/proc/$pid/stat" 2>/dev/null)"
  exe="$(readlink -f "/proc/$pid/exe" 2>/dev/null)"
  [[ "$starttime" =~ ^[0-9]+$ && -n "$exe" ]] || return 1
  printf '%s\t%s\n' "$starttime" "$exe"
}

observer_identity_matches() {
  [[ "$(observer_identity "$1" 2>/dev/null || true)" == "$2" ]]
}

send_profile_control_with_ack() {
  local command="$1" ack_line="" attempt
  printf '%s\n' "$command" >&"$profile_ctl_fd" || return 1
  for attempt in {1..50}; do
    if IFS= read -r -t 0.1 ack_line <&"$profile_ack_fd"; then
      [[ "$ack_line" == "ack" ]] && return 0
      return 2
    fi
    profile_recorder_running || return 3
  done
  return 4
}

run_compressed_perf_export() {
  local kind="$1" perf_data="$2" error_file="$3" output_file="$4"
  local status_file="$5" export_timeout="$6" wrapper_status
  local sample_count_file="${status_file%.txt}-sample-count.txt"
  rm -f "$output_file" "$status_file" "$sample_count_file"
  timeout --signal=TERM --kill-after=5s "${export_timeout}s" \
    bash -o pipefail -c '
      set +e
      if [[ "$1" == report ]]; then
        perf report --stdio --no-inline --no-children --input "$2" \
          --sort comm,dso,symbol --percent-limit 0 2>"$3" | zstd -q -T0 -c >"$4"
        statuses=("${PIPESTATUS[@]}")
        printf "perf_status=%s\nzstd_status=%s\n" "${statuses[0]}" "${statuses[1]}" >"$5"
        (( statuses[0] == 0 && statuses[1] == 0 ))
      else
        perf script --input "$2" --header --no-inline --no-demangle --ns \
          2>"$3" | awk -v count_file="$6" '\''
            /^[^#[:space:]]/ { count++ }
            { print }
            END { print count + 0 > count_file; exit(count > 0 ? 0 : 1) }
          '\'' | zstd -q -T0 -c >"$4"
        statuses=("${PIPESTATUS[@]}")
        printf "perf_status=%s\nsample_filter_status=%s\nzstd_status=%s\n" \
          "${statuses[0]}" "${statuses[1]}" "${statuses[2]}" >"$5"
        (( statuses[0] == 0 && statuses[1] == 0 && statuses[2] == 0 ))
      fi
    ' _ "$kind" "$perf_data" "$error_file" "$output_file" "$status_file" \
      "$sample_count_file"
  wrapper_status=$?
  if (( wrapper_status != 0 )) || [[ ! -s "$output_file" ]] \
      || [[ ! -s "$status_file" ]] \
      || ! grep -qx 'perf_status=0' "$status_file" \
      || ! grep -qx 'zstd_status=0' "$status_file" \
      || { [[ "$kind" == script ]] \
           && { ! grep -qx 'sample_filter_status=0' "$status_file" \
                || [[ ! -s "$sample_count_file" ]] \
                || (( $(cat "$sample_count_file") <= 0 )); }; }; then
    rm -f "$output_file"
    (( wrapper_status != 0 )) && return "$wrapper_status"
    return 1
  fi
  return 0
}
# PROFILE_LIFECYCLE_HELPERS_END

run_profiled_fts() {
  local observer_pid observer_fingerprint perf_data control_fifo ack_fifo reason=""
  local export_timeout=180 report_status=0 full_report_status=0 script_status=0
  local compress_status=0 control_status=0
  perf_data="$output_dir/fts-perf.data"
  profile_status_file="$output_dir/fts-perf-status.txt"
  profile_status_finalized=0
  profile_recorder_status="not_started"
  profile_workload_status="not_started"
  profile_stop_sent=0
  profile_ping_status="not_started"
  profile_enable_status="not_started"
  profile_data_status="not_started"
  profile_summary_status="not_started"
  profile_full_report_status="not_started"
  profile_script_status="not_started"
  profile_raw_compress_status="not_started"
  profile_workload_started_ns="not_started"
  profile_workload_finished_ns="not_started"
  profile_deferred_signal=""
  profile_ping_requested_ns="not_started"
  profile_ping_ack_ns="not_started"
  profile_enable_requested_ns="not_started"
  profile_enable_ack_ns="not_started"
  profile_stop_requested_ns="not_started"
  profile_recorder_finished_ns="not_started"
  write_profile_status unusable initialization_in_progress
  profile_status_finalized=0
  if ! command -v perf >/dev/null 2>&1; then
    write_profile_status unusable perf_executable_absent
    return 0
  fi
  perf --version > "$output_dir/fts-perf-version.txt" 2>&1 || true
  cat /proc/sys/kernel/perf_event_paranoid > "$output_dir/fts-perf-event-paranoid.txt" 2>/dev/null || true
  if ! observer_pid="$(resolve_observer_pid)" \
      || ! observer_fingerprint="$(observer_identity "$observer_pid")"; then
    write_profile_status unusable observer_pid_unavailable
    return 0
  fi
  echo "$observer_pid" > "$output_dir/observer-pid.txt"
  {
    printf 'observer_identity=%s\n' "$observer_fingerprint"
    file "$binary" 2>&1 || true
    readelf -S "$binary" 2>/dev/null | grep -E '\.(symtab|debug_info|debug_line)' || true
  } > "$output_dir/observer-symbols.txt"

  umask 077
  profile_control_dir="$(mktemp -d "${RUNNER_TEMP:-/tmp}/fts-perf-control.XXXXXX")"
  chmod 0700 "$profile_control_dir"
  control_fifo="$profile_control_dir/control.fifo"
  ack_fifo="$profile_control_dir/ack.fifo"
  mkfifo -m 0600 "$control_fifo" "$ack_fifo"
  # O_RDWR ownership keeps either FIFO open while perf crosses sudo/exec.
  exec {profile_ctl_fd}<>"$control_fifo"
  exec {profile_ack_fd}<>"$ack_fifo"

  set +e
  profile_launch_state="launching"
  sudo --non-interactive timeout --signal=INT --kill-after=5s 120s \
    perf record -e cpu-clock -F 49 -g --call-graph dwarf,8192 --max-size 128M \
    --delay=-1 --control="fifo:$control_fifo,$ack_fifo" \
    -p "$observer_pid" -o "$perf_data" \
    > "$output_dir/fts-perf-record.log" 2>&1 &
  profile_perf_pid=$!
  profile_launch_state="published"
  set -e
  if [[ -n "$profile_deferred_signal" ]]; then
    exit "$profile_deferred_signal"
  fi

  set +e
  profile_ping_requested_ns="$(date +%s%N)"
  send_profile_control_with_ack ping
  control_status=$?
  [[ "$control_status" == "0" ]] && profile_ping_ack_ns="$(date +%s%N)"
  set -e
  case "$control_status" in
    0) profile_ping_status="acknowledged" ;;
    2) profile_ping_status="wrong_ack" ;;
    3) profile_ping_status="recorder_exited" ;;
    4) profile_ping_status="timeout" ;;
    *) profile_ping_status="write_failed" ;;
  esac
  if [[ "$profile_ping_status" != "acknowledged" ]]; then
    reason="control_ping_$profile_ping_status"
    stop_owned_profile_recorder 1
    write_profile_status unusable "$reason"
    return 0
  fi

  set +e
  profile_enable_requested_ns="$(date +%s%N)"
  send_profile_control_with_ack enable
  control_status=$?
  [[ "$control_status" == "0" ]] && profile_enable_ack_ns="$(date +%s%N)"
  set -e
  case "$control_status" in
    0) profile_enable_status="acknowledged" ;;
    2) profile_enable_status="wrong_ack" ;;
    3) profile_enable_status="recorder_exited" ;;
    4) profile_enable_status="timeout" ;;
    *) profile_enable_status="write_failed" ;;
  esac
  if [[ "$profile_enable_status" != "acknowledged" ]] \
      || ! observer_identity_matches "$observer_pid" "$observer_fingerprint"; then
    reason="control_enable_$profile_enable_status"
    [[ "$profile_enable_status" == "acknowledged" ]] && reason="observer_identity_changed_before_workload"
    stop_owned_profile_recorder 1
    write_profile_status unusable "$reason"
    return 0
  fi

  set +e
  profile_workload_started_ns="$(date +%s%N)"
  LABEL="profiled-$(git rev-parse --short=12 HEAD)" ROWS=20000 BATCH=500 \
    ROUNDS=3000 QUERY_ROUNDS=200 SAMPLES=3 WARMUP=30 SKIP_LOAD=0 \
    OUTPUT="$output_dir/fts-profiled-workload-report.txt" \
    bash "$repo_root/tools/benchmark/fts_large_bench.sh" \
    > "$output_dir/fts-profiled-workload-console.log" 2>&1
  profile_workload_status=$?
  profile_workload_finished_ns="$(date +%s%N)"
  echo "$profile_workload_status" > "$output_dir/fts-profiled-workload-status.txt"
  set -e
  if ! observer_identity_matches "$observer_pid" "$observer_fingerprint"; then
    reason="observer_identity_changed_during_workload"
  fi
  stop_owned_profile_recorder 1

  if [[ ! -s "$perf_data" ]]; then
    write_profile_status unusable "${reason:-perf_record_produced_no_data}"
    return 0
  fi
  if ! sudo --non-interactive chown "$(id -u):$(id -g)" "$perf_data"; then
    write_profile_status unusable perf_data_chown_failed
    return 0
  fi
  set +e
  perf evlist --input "$perf_data" > "$output_dir/fts-perf-events.txt" 2>&1
  profile_data_status=$?
  perf buildid-list --input "$perf_data" > "$output_dir/fts-perf-buildids.txt" 2>&1
  set -e
  set +e
  timeout --signal=TERM --kill-after=5s 60s \
    perf report --stdio --no-inline --no-children --input "$perf_data" \
    --sort comm,dso,symbol --percent-limit 0.5 \
    > "$output_dir/fts-perf-report.txt" 2> "$output_dir/fts-perf-report-error.txt"
  report_status=$?
  set -e
  profile_summary_status="$report_status"

  if run_compressed_perf_export report "$perf_data" \
      "$output_dir/fts-perf-report-full-error.txt" \
      "$output_dir/fts-perf-report-full.txt.zst" \
      "$output_dir/fts-perf-report-full-pipeline-status.txt" "$export_timeout"; then
    full_report_status=0
  else
    full_report_status=$?
  fi
  if run_compressed_perf_export script "$perf_data" \
      "$output_dir/fts-perf-script-error.txt" "$output_dir/fts-perf-script.txt.zst" \
      "$output_dir/fts-perf-script-pipeline-status.txt" "$export_timeout"; then
    script_status=0
  else
    script_status=$?
  fi
  profile_full_report_status="$full_report_status"
  profile_script_status="$script_status"

  set +e
  zstd --rm -f -q -T0 "$perf_data" -o "$perf_data.zst"
  compress_status=$?
  set -e
  profile_raw_compress_status="$compress_status"
  if [[ ! -s "$perf_data.zst" ]]; then
    profile_raw_compress_status="empty"
    compress_status=1
  fi

  if [[ -n "$reason" ]]; then
    :
  elif [[ "$profile_workload_status" != "0" ]]; then
    reason="profiled_workload_failed"
  elif [[ "$profile_stop_sent" != "1" || "$profile_recorder_status" != "0" ]]; then
    reason="recorder_stop_or_exit_failed"
  elif [[ ! "$profile_ping_requested_ns" =~ ^[0-9]+$ \
      || ! "$profile_ping_ack_ns" =~ ^[0-9]+$ \
      || ! "$profile_enable_requested_ns" =~ ^[0-9]+$ \
      || ! "$profile_enable_ack_ns" =~ ^[0-9]+$ \
      || ! "$profile_workload_started_ns" =~ ^[0-9]+$ \
      || ! "$profile_workload_finished_ns" =~ ^[0-9]+$ \
      || ! "$profile_stop_requested_ns" =~ ^[0-9]+$ \
      || ! "$profile_recorder_finished_ns" =~ ^[0-9]+$ ]]; then
    reason="lifecycle_timing_incomplete"
  elif [[ "$profile_data_status" != "0" ]]; then
    reason="perf_data_validation_failed"
  elif (( report_status != 0 )); then
    reason="summary_export_failed"
  elif (( full_report_status != 0 )); then
    reason="full_report_export_failed"
  elif (( script_status != 0 )); then
    reason="script_export_failed"
  elif (( compress_status != 0 )); then
    reason="raw_data_compression_failed"
  else
    write_profile_status usable complete_whole_workload_profile
    return 0
  fi
  write_profile_status unusable "$reason"
}

cleanup() {
  trap '' INT TERM
  set +e
  cleanup_profile_recorder
  if [[ "$run_fts" == "1" && -d "$fts_base_dir/log" ]]; then
    collect_fts_markers final "$output_dir/fts-marker-coverage-final.json"
  fi
  collect_fts_doc_id_binary_activation
  collect_fts_aux_activation
  collect_logs
  if [[ -n "$mock_pid" ]]; then
    kill "$mock_pid" 2>/dev/null || true
    wait "$mock_pid" 2>/dev/null || true
  fi
  python3 "$sdb_script" destroy --base-dir "$fts_base_dir" \
    > "$output_dir/destroy.log" 2>&1
}
trap cleanup EXIT
trap 'handle_profile_signal 130' INT
trap 'handle_profile_signal 143' TERM

cd "$repo_root"
git rev-parse HEAD > "$output_dir/commit.txt"
"$binary" -V > "$output_dir/version.txt" 2>&1
if [[ "$diagnostic_phase" == "ai-function" || "$diagnostic_phase" == "ai-column" ]]; then
  if LC_ALL=C grep -aFq 'DBCOMP_AI_DIAG' "$binary"; then
    echo 'direct_ai_diagnostics=present' > "$output_dir/ai-diag-marker.txt"
  else
    echo 'direct_ai_diagnostics=absent' > "$output_dir/ai-diag-marker.txt"
  fi
fi

ai_function_status="not_run"
fts_status="not_run"
ai_column_status="not_run"

write_status() {
  printf 'ai_function=%s\nfts=%s\nai_column=%s\n' \
    "$ai_function_status" "$fts_status" "$ai_column_status" > "$output_dir/status.txt"
}
write_status

if [[ "$diagnostic_phase" == "all" || "$diagnostic_phase" == "ai-function" ]]; then
  ai_function_status="in_progress"
  write_status
  python3 "$script_dir/ai-function-mock.py" --port 8000 \
    --log "$output_dir/ai-function-mock-requests.jsonl" \
    > "$output_dir/ai-function-mock.log" 2>&1 &
  mock_pid=$!
  for _ in {1..50}; do
    if python3 -c 'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8000/", timeout=0.2)' \
        >/dev/null 2>&1; then
      break
    fi
    if ! kill -0 "$mock_pid" 2>/dev/null; then
      echo "AI function mock exited before it became ready" >&2
      exit 3
    fi
    sleep 0.1
  done
  if ! kill -0 "$mock_pid" 2>/dev/null; then
    echo "AI function mock is not running" >&2
    exit 3
  fi

  set +e
  python3 "$selected_runner" --runner "$mysqltest_runner" --suite ai_function --suite file_sql -- \
    run --seekdb "$binary" --obclient "$client" --mysqltest "$mysqltest_bin" \
    --base-dir "$direct_root/ai-function-instance" \
    --work-dir "$output_dir/ai-function" --port 10101 \
    --slice-index 0 --slice-count 1 > "$output_dir/ai-function.log" 2>&1
  ai_function_status=$?
  set -e
  write_status
fi

if [[ "$diagnostic_phase" == "all" || "$diagnostic_phase" == "ai-column" ]]; then
  ai_column_status="in_progress"
  write_status
  set +e
  python3 "$selected_runner" --runner "$mysqltest_runner" --suite ai_column -- \
    run --seekdb "$binary" --obclient "$client" --mysqltest "$mysqltest_bin" \
    --base-dir "$direct_root/ai-column-instance" \
    --work-dir "$output_dir/ai-column" --port 10102 \
    --slice-index 0 --slice-count 1 > "$output_dir/ai-column.log" 2>&1
  ai_column_status=$?
  set -e
  write_status
fi

if [[ "$run_fts" == "1" \
    && ( "$diagnostic_phase" == "all" || "$diagnostic_phase" == "fts" ) ]]; then
  fts_status="in_progress"
  write_status
  python3 "$sdb_script" destroy --base-dir "$fts_base_dir" >/dev/null 2>&1 || true
  python3 "$sdb_script" start --binary "$binary" --base-dir "$fts_base_dir" \
    --port "$mysql_port" --parameter memory_budget=2G \
    --parameter datafile_size=2G --parameter log_disk_size=2G \
    --parameter cpu_count=2 > "$output_dir/fts-start.log" 2>&1
  python3 "$sdb_script" wait-ready --client "$client" --base-dir "$fts_base_dir" \
    --host 127.0.0.1 --port "$mysql_port" --user root --timeout 180 \
    > "$output_dir/fts-ready.log" 2>&1
  export MYSQL="$client -h127.0.0.1 -P${mysql_port} -uroot -N -s -A --default-character-set=utf8mb4"
  export MYSQL_VERBOSE="$client -h127.0.0.1 -P${mysql_port} -uroot -A --default-character-set=utf8mb4"
  run_fixed_fts_workloads
  if [[ "$run_fts_correctness" == "1" ]]; then
    if [[ "$fts_diagnostics_mode" == "pending-schema" ]]; then
      set +e
      collect_fts_markers initial "$output_dir/fts-marker-coverage-initial.json" \
        --initialize --require-complete
      marker_initial_status=$?
      set -e
      probe_statuses=()
      marker_statuses=()
      for probe_number in 1 2 3; do
        set +e
        python3 "$script_dir/fts-sort-correctness/fts_sort_correctness.py" \
          --obclient "$client" --host 127.0.0.1 --port "$mysql_port" --user root \
          --label "pending-schema-$probe_number" \
          --output "$output_dir/fts-correctness-probe-$probe_number.json" \
          --timeout 180 --extended \
          > "$output_dir/fts-correctness-probe-$probe_number.log" 2>&1
        probe_statuses+=("$?")
        collect_fts_markers "probe-$probe_number" \
          "$output_dir/fts-marker-coverage-probe-$probe_number.json" \
          --max-chunks 4 --require-complete
        marker_statuses+=("$?")
        set -e
      done
      coverage_complete="$(python3 - "$output_dir/fts-pending-schema-summary.json" \
        "$marker_initial_status" "${probe_statuses[@]}" "${marker_statuses[@]}" <<'PY'
import json
import sys
from pathlib import Path
initial = int(sys.argv[2])
statuses = [int(value) for value in sys.argv[3:6]]
markers = [int(value) for value in sys.argv[6:9]]
output = Path(sys.argv[1])
try:
    initial_coverage = json.loads(
        (output.parent / "fts-marker-coverage-initial.json").read_text()).get(
            "coverage", "unavailable")
except (OSError, ValueError):
    initial_coverage = "unavailable"
coverages = []
for number in (1, 2, 3):
    try:
        report = json.loads((output.parent / f"fts-marker-coverage-probe-{number}.json").read_text())
        coverages.append(report.get("coverage", "unavailable"))
    except (OSError, ValueError):
        coverages.append("unavailable")
complete = initial == 0 and initial_coverage == "complete" \
    and all(value == 0 for value in markers) \
    and all(value == "complete" for value in coverages)
output.write_text(json.dumps(
    {"schema_version": 1, "mode": "pending-schema", "benchmark_runs": 1,
     "probe_statuses": statuses, "marker_initial_status": initial,
     "marker_initial_coverage": initial_coverage,
     "marker_statuses": markers, "marker_coverages": coverages,
     "all_probes_passed": all(value == 0 for value in statuses),
     "diagnostics_complete": complete}, indent=2, sort_keys=True) + "\n")
print("1" if complete else "0")
PY
      )"
      if [[ "$coverage_complete" != "1" ]] \
          || printf '%s\n' "${probe_statuses[@]}" "${marker_statuses[@]}" | grep -qv '^0$'; then
        fts_status=5
      else
        fts_status=0
      fi
    else
      collect_fts_markers initial "$output_dir/fts-marker-coverage-initial.json" --initialize
      python3 "$script_dir/fts-sort-correctness/fts_sort_correctness.py" \
        --obclient "$client" --host 127.0.0.1 --port "$mysql_port" --user root \
        --label "${FTS_CORRECTNESS_LABEL:-$(git rev-parse --short=12 HEAD)}" \
        --output "$output_dir/fts-correctness.json" --timeout 180 --extended
      if [[ "$check_fts_direct_pk_sql" == "1" ]]; then
        timeout --kill-after=15s 600s \
          python3 "$script_dir/fts-direct-pk-sql/direct_pk_correctness_probe.py" \
            --obclient "$client" --host 127.0.0.1 --port "$mysql_port" --user root \
            --expected-mode "$fts_direct_pk_expected_mode" --timeout 90 \
            --output "$output_dir/fts-direct-pk-sql.json" \
            > "$output_dir/fts-direct-pk-sql.log" 2>&1
        timeout --kill-after=15s 600s \
          python3 "$script_dir/fts-direct-pk-sql/direct_pk_build_probe.py" \
            --obclient "$client" --host 127.0.0.1 --port "$mysql_port" --user root \
            --expected-mode "$fts_direct_pk_expected_mode" --timeout 120 \
            --output "$output_dir/fts-direct-pk-build.json" \
            > "$output_dir/fts-direct-pk-build.log" 2>&1
        timeout --kill-after=15s 600s \
          python3 "$script_dir/fts-direct-pk-sql/direct_pk_like_probe.py" \
            --obclient "$client" --host 127.0.0.1 --port "$mysql_port" --user root \
            --expected-mode "$fts_direct_pk_expected_mode" --timeout 120 \
            --output "$output_dir/fts-direct-pk-like.json" \
            > "$output_dir/fts-direct-pk-like.log" 2>&1
        timeout --kill-after=15s 600s \
          python3 "$script_dir/fts-direct-pk-sql/direct_pk_copy_probe.py" \
            --obclient "$client" --host 127.0.0.1 --port "$mysql_port" --user root \
            --expected-mode "$fts_direct_pk_expected_mode" --copy-mode fork --timeout 120 --task-timeout 60 \
            --output "$output_dir/fts-direct-pk-copy.json" \
            > "$output_dir/fts-direct-pk-copy.log" 2>&1
        # Inline indexes remain a legacy control even when native probes are enabled.
        timeout --kill-after=15s 600s \
          python3 "$script_dir/fts-direct-pk-sql/functional_match_calibration_probe.py" \
            --obclient "$client" --host 127.0.0.1 --port "$mysql_port" --user root \
            --expected-mode legacy --timeout 120 --overall-timeout 540 \
            --output "$output_dir/fts-functional-match-calibration.json" \
            > "$output_dir/fts-functional-match-calibration.log" 2>&1
        if [[ "$fts_direct_pk_expected_mode" == "direct" ]]; then
          timeout --kill-after=15s 600s \
            python3 "$script_dir/fts-direct-pk-sql/selector_coverage_probe.py" \
              --obclient "$client" --host 127.0.0.1 --port "$mysql_port" --user root \
              --timeout 120 --overall-timeout 540 \
              --output "$output_dir/fts-selector-coverage.json" \
              > "$output_dir/fts-selector-coverage.log" 2>&1
          # Preserve the original process logs before the isolated spill restart.
          # The fixed timed workload and its startup parameters stay unchanged.
          (output_dir="$output_dir/fts-before-spill-restart"; collect_logs)
          timeout --kill-after=15s 120s \
            python3 "$sdb_script" stop --base-dir "$fts_base_dir" --require-match \
              > "$output_dir/fts-mixed-spill-stop.log" 2>&1
          timeout --kill-after=15s 120s \
            python3 "$sdb_script" start --binary "$binary" --base-dir "$fts_base_dir" \
              --port "$mysql_port" --parameter memory_budget=2G \
              --parameter datafile_size=2G --parameter log_disk_size=2G \
              --parameter cpu_count=2 --parameter enable_async_syslog=false \
              > "$output_dir/fts-mixed-spill-start.log" 2>&1
          timeout --kill-after=15s 210s \
            python3 "$sdb_script" wait-ready --client "$client" --base-dir "$fts_base_dir" \
              --host 127.0.0.1 --port "$mysql_port" --user root --timeout 180 \
              > "$output_dir/fts-mixed-spill-ready.log" 2>&1
          # Leave room for both restoration attempts and owned-database cleanup.
          timeout --kill-after=15s 600s \
            python3 "$script_dir/fts-direct-pk-sql/mixed_spill_probe.py" \
              --obclient "$client" --binary "$binary" --base-dir "$fts_base_dir" \
              --runner-temp "$RUNNER_TEMP" --source-root "$repo_root" \
              --source-sha "$(git rev-parse HEAD)" --host 127.0.0.1 \
              --port "$mysql_port" --user root --timeout 120 --overall-timeout 480 \
              --output "$output_dir/fts-mixed-spill.json" \
              > "$output_dir/fts-mixed-spill.log" 2>&1
        fi
      fi
      if [[ "$check_fts_aux_reuse" == "1" ]]; then
        python3 "$script_dir/fts-aux-reuse/fts_aux_reuse_probe.py" \
          --obclient "$client" --host 127.0.0.1 --port "$mysql_port" --user root \
          --output "$output_dir/fts-aux-reuse.json" --timeout 180
        python3 "$script_dir/fts-aux-reuse/fts_aux_reuse_long_tx.py" \
          --obclient "$client" --host 127.0.0.1 --port "$mysql_port" --user root \
          --base-dir "$fts_base_dir" \
          --output "$output_dir/fts-aux-reuse-long-tx.json" --timeout 180
        python3 "$script_dir/fts-aux-reuse/fts_aux_reuse_recovery.py" \
          --obclient "$client" --host 127.0.0.1 --port "$mysql_port" --user root \
          --binary "$binary" --sdb "$sdb_script" --base-dir "$fts_base_dir" \
          --runner-temp "$RUNNER_TEMP" \
          --output "$output_dir/fts-aux-reuse-recovery.json" --timeout 240
        collect_fts_aux_activation
        test -s "$output_dir/fts-aux-source-activation.log"
        test -s "$output_dir/fts-aux-reorder-activation.log"
      fi
      collect_fts_markers correctness "$output_dir/fts-marker-coverage.json"
    fi
  fi
  [[ "$fts_status" == "in_progress" ]] && fts_status=0
  write_status
fi

collect_logs

if [[ "$ai_function_status" =~ ^[0-9]+$ && "$ai_function_status" != "0" ]] \
    || [[ "$ai_column_status" =~ ^[0-9]+$ && "$ai_column_status" != "0" ]] \
    || [[ "$fts_status" =~ ^[0-9]+$ && "$fts_status" != "0" ]]; then
  exit 4
fi
