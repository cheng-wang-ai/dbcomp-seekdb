#!/usr/bin/env bash

set -euo pipefail

repo_root="${1:-$PWD}"
output_dir="${2:-${RUNNER_TEMP:-/tmp}/seekdb-runtime-diagnostics}"
run_fts="${RUN_FTS:-0}"
profile_fts="${PROFILE_FTS:-0}"
run_fts_correctness="${RUN_FTS_CORRECTNESS:-0}"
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

if [[ "$run_fts" != "0" && "$run_fts" != "1" ]]; then
  echo "RUN_FTS must be 0 or 1" >&2
  exit 2
fi
if [[ "$profile_fts" != "0" && "$profile_fts" != "1" ]]; then
  echo "PROFILE_FTS must be 0 or 1" >&2
  exit 2
fi
if [[ "$profile_fts" == "1" && "$run_fts" != "1" ]]; then
  echo "PROFILE_FTS=1 requires RUN_FTS=1 so the unprofiled benchmark runs first" >&2
  exit 2
fi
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

run_profiled_fts() {
  local observer_pid perf_pid perf_status perf_data report_status
  local script_status script_filter_status
  local -a pipeline_status
  perf_data="$output_dir/fts-perf.data"
  if ! command -v perf >/dev/null 2>&1; then
    echo "unavailable: perf executable is absent" > "$output_dir/fts-perf-status.txt"
    return 0
  fi
  perf --version > "$output_dir/fts-perf-version.txt" 2>&1 || true
  cat /proc/sys/kernel/perf_event_paranoid > "$output_dir/fts-perf-event-paranoid.txt" 2>/dev/null || true
  if ! observer_pid="$(resolve_observer_pid)"; then
    echo "unavailable: deployed observer PID could not be resolved and validated" \
      > "$output_dir/fts-perf-status.txt"
    return 0
  fi
  echo "$observer_pid" > "$output_dir/observer-pid.txt"
  {
    echo "observer_executable=$(readlink -f "/proc/$observer_pid/exe" 2>/dev/null || true)"
    file "$binary" 2>&1 || true
    readelf -S "$binary" 2>/dev/null | grep -E '\.(symtab|debug_info|debug_line)' || true
  } > "$output_dir/observer-symbols.txt"

  set +e
  sudo --non-interactive timeout --signal=INT --kill-after=5s 120s \
    perf record -e cpu-clock -F 49 -g --call-graph dwarf,8192 --max-size 128M \
    -p "$observer_pid" -o "$perf_data" \
    > "$output_dir/fts-perf-record.log" 2>&1 &
  perf_pid=$!
  sleep 2
  if ! kill -0 "$perf_pid" 2>/dev/null; then
    wait "$perf_pid"
    perf_status=$?
    set -e
    echo "unavailable: perf record exited before workload, status=$perf_status" \
      > "$output_dir/fts-perf-status.txt"
    return 0
  fi
  set -e

  set +e
  LABEL="profiled-$(git rev-parse --short=12 HEAD)" ROWS=20000 BATCH=500 \
    ROUNDS=3000 QUERY_ROUNDS=200 SAMPLES=3 WARMUP=30 SKIP_LOAD=0 \
    OUTPUT="$output_dir/fts-profiled-workload-report.txt" \
    bash "$repo_root/tools/benchmark/fts_large_bench.sh" \
    > "$output_dir/fts-profiled-workload-console.log" 2>&1
  echo "$?" > "$output_dir/fts-profiled-workload-status.txt"
  wait "$perf_pid"
  perf_status=$?
  set -e

  if [[ ! -s "$perf_data" ]]; then
    echo "unavailable: perf record failed or produced no data, status=$perf_status" \
      > "$output_dir/fts-perf-status.txt"
    return 0
  fi
  sudo chown "$(id -u):$(id -g)" "$perf_data"
  echo "available: sampled separately from the unprofiled scoring run; recorder_status=$perf_status" \
    > "$output_dir/fts-perf-status.txt"
  perf evlist --input "$perf_data" > "$output_dir/fts-perf-events.txt" 2>&1 || true
  perf buildid-list --input "$perf_data" > "$output_dir/fts-perf-buildids.txt" 2>&1 || true
  set +e
  timeout --signal=TERM --kill-after=5s 60s \
    perf report --stdio --no-inline --no-children --input "$perf_data" \
    --sort comm,dso,symbol --percent-limit 0.5 \
    > "$output_dir/fts-perf-report.txt" 2> "$output_dir/fts-perf-report-error.txt"
  report_status=$?
  printf 'report_status=%s\n' "$report_status" >> "$output_dir/fts-perf-status.txt"
  timeout --signal=TERM --kill-after=5s 60s \
    perf script --input "$perf_data" --header 2> "$output_dir/fts-perf-script-error.txt" \
    | awk 'NR <= 12000 {print} NR == 12001 {print "[truncated after 12000 lines]"; exit}' \
    > "$output_dir/fts-perf-script.txt"
  pipeline_status=("${PIPESTATUS[@]}")
  script_status="${pipeline_status[0]}"
  script_filter_status="${pipeline_status[1]}"
  if [[ "$script_status" == "141" && "$script_filter_status" == "0" ]]; then
    printf 'script_status=141 (truncated_by_12000_line_filter)\n' \
      >> "$output_dir/fts-perf-status.txt"
  else
    printf 'script_status=%s\n' "$script_status" >> "$output_dir/fts-perf-status.txt"
  fi
  printf 'script_filter_status=%s\n' "$script_filter_status" \
    >> "$output_dir/fts-perf-status.txt"
  set -e
  zstd --rm -f -q -T0 "$perf_data" -o "$perf_data.zst"
}

cleanup() {
  set +e
  if [[ "$run_fts" == "1" && -d "$fts_base_dir/log" ]]; then
    collect_fts_markers final "$output_dir/fts-marker-coverage-final.json"
  fi
  collect_logs
  if [[ -n "$mock_pid" ]]; then
    kill "$mock_pid" 2>/dev/null || true
    wait "$mock_pid" 2>/dev/null || true
  fi
  python3 "$sdb_script" destroy --base-dir "$fts_base_dir" \
    > "$output_dir/destroy.log" 2>&1
}
trap cleanup EXIT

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
  LABEL="$(git rev-parse --short=12 HEAD)" ROWS=20000 BATCH=500 \
    ROUNDS=3000 QUERY_ROUNDS=200 SAMPLES=3 WARMUP=30 SKIP_LOAD=0 \
    OUTPUT="$output_dir/fts-report.txt" \
    bash "$repo_root/tools/benchmark/fts_large_bench.sh" \
    > "$output_dir/fts-console.log" 2>&1
  python3 "$repo_root/tools/benchmark/fts_large_bench_score.py" \
    "$output_dir/fts-report.txt" > "$output_dir/fts-score.json"
  if [[ "$profile_fts" == "1" ]]; then
    run_profiled_fts
  fi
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
