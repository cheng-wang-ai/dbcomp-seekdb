#!/usr/bin/env bash

set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
runner="$script_dir/run-seekdb-diagnostics.sh"
workflow="$script_dir/../../.github/workflows/seekdb-runtime-diagnostics.yml"
fixture_root="$(mktemp -d /tmp/fts-profile-fixture.XXXXXX)"
fixture_shell_pid="$BASHPID"
trap 'if [[ "$BASHPID" == "$fixture_shell_pid" ]]; then jobs -pr | xargs -r kill 2>/dev/null || true; rm -rf "$fixture_root"; fi' EXIT

grep -Fq -- '--control="fifo:' "$runner"
grep -Fq -- '--delay=-1' "$runner"
grep -Fq 'fts-perf-script.txt.zst' "$runner"
grep -Fq 'fts-perf-report-full.txt.zst' "$runner"
! grep -Fq 'truncated after 12000 lines' "$runner"
test "$(grep -Fc "! -name 'fts-perf-script.txt.zst' ! -name 'fts-perf-report-full.txt.zst'" \
  "$workflow")" -eq 3
test "$(grep -Fc "! -name 'fts-log-after-profiled-benchmark.tar.zst'" \
  "$workflow")" -eq 4
grep -Fq 'fts_profile_phase:' "$workflow"
grep -Fq 'FTS_PROFILE_PHASE: ${{ inputs.fts_profile_phase }}' "$workflow"
python3 - "$runner" <<'PY'
import pathlib
import sys
text = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")
main_call = text.index("  run_fixed_fts_workloads\n", text.index("export MYSQL="))
correctness = text.index('  if [[ "$run_fts_correctness" == "1" ]]', main_call)
assert main_call < correctness
PY
test "$(sed -n '/# PROFILE_LIFECYCLE_HELPERS_BEGIN/,/^cleanup() {/p' "$runner" \
  | sha256sum | awk '{print $1}')" \
  = 0c5aa8796879f4a9f9a7190cee04152f7f6eb5c406b76ec5d74c668b2732dc17

# Source only the bounded profiler implementation, not the diagnostics main.
source <(sed -n '/# FTS_PROFILE_PHASE_HELPERS_BEGIN/,/# FTS_PROFILE_PHASE_HELPERS_END/p' "$runner")
source <(sed -n '/# PROFILE_LIFECYCLE_HELPERS_BEGIN/,/# PROFILE_LIFECYCLE_HELPERS_END/p' "$runner")
source <(sed -n '/^run_profiled_fts() {$/,/^}$/p' "$runner")

repo_root="$fixture_root/repo"
fake_bin="$fixture_root/bin"
mkdir -p "$repo_root/tools/benchmark" "$fake_bin" "$fixture_root/runner"
git -C "$repo_root" init -q
git -C "$repo_root" config user.email fixture@example.invalid
git -C "$repo_root" config user.name fixture
printf 'fixture\n' > "$repo_root/README"
git -C "$repo_root" add README
git -C "$repo_root" commit -qm fixture

cat > "$repo_root/tools/benchmark/fts_large_bench.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
: "${OUTPUT:?}"
printf 'started\n' > "${STUB_WORKLOAD_MARKER:?}"
if [[ -n "${STUB_PHASE_TRACE:-}" ]]; then
  printf 'unprofiled\n' >> "$STUB_PHASE_TRACE"
fi
sleep "${STUB_WORKLOAD_SLEEP:-0}"
printf 'fixture report\n' > "$OUTPUT"
exit "${STUB_WORKLOAD_STATUS:-0}"
EOF
chmod +x "$repo_root/tools/benchmark/fts_large_bench.sh"
cat > "$repo_root/tools/benchmark/fts_large_bench_score.py" <<'PY'
#!/usr/bin/env python3
import os
trace = os.environ.get("STUB_PHASE_TRACE")
if trace:
    with open(trace, "a", encoding="utf-8") as output:
        output.write("score\n")
print('{}')
PY
chmod +x "$repo_root/tools/benchmark/fts_large_bench_score.py"

cat > "$fake_bin/sudo" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
[[ "${1:-}" == --non-interactive ]] && shift
if [[ "${1:-}" == chown ]]; then
  exit 0
fi
exec "$@"
EOF

cat > "$fake_bin/perf" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
command="${1:-}"
shift || true
case "$command" in
  --version) echo 'perf fixture 1.0' ;;
  record)
    control="" output=""
    while (($#)); do
      case "$1" in
        --control=*) control="${1#--control=}" ;;
        -o) shift; output="$1" ;;
        --delay=-1) printf 'delay=-1\n' >> "${STUB_COMMAND_LOG:?}" ;;
      esac
      shift
    done
    printf '%s\n' "$$" > "${STUB_RECORDER_PID_FILE:?}"
    [[ -n "$output" ]] && printf 'perf-data\n' > "$output"
    if [[ "${STUB_PERF_SCENARIO:-success}" == early_exit ]]; then exit 17; fi
    if [[ "${STUB_PERF_SCENARIO:-success}" == never_open ]]; then sleep 30; exit 18; fi
    ctl_ack="${control#fifo:}"
    ctl="${ctl_ack%%,*}"
    ack="${ctl_ack#*,}"
    while IFS= read -r request < "$ctl"; do
      printf '%s\n' "$request" >> "${STUB_COMMAND_LOG:?}"
      case "$request" in
        ping|enable)
          if [[ "${STUB_PERF_SCENARIO:-success}" == no_ack ]]; then continue; fi
          if [[ "${STUB_PERF_SCENARIO:-success}" == wrong_ack ]]; then
            printf 'wrong\n' > "$ack"
          else
            printf 'ack\n' > "$ack"
          fi
          ;;
        stop)
          [[ "${STUB_PERF_SCENARIO:-success}" == stop_ignored ]] || exit 0
          ;;
      esac
    done
    ;;
  evlist)
    [[ "${STUB_PERF_SCENARIO:-success}" != evlist_fail ]]
    [[ -s "${3:-}" || -s "${2:-}" ]]
    echo cpu-clock
    ;;
  buildid-list) echo buildid ;;
  report)
    if [[ " $* " == *' --percent-limit 0 '* \
        && "${STUB_PERF_SCENARIO:-success}" == report_fail ]]; then exit 19; fi
    printf 'fixture report\n'
    ;;
  script)
    case "${STUB_PERF_SCENARIO:-success}" in
      script_fail) exit 20 ;;
      script_timeout) sleep 30 ;;
      empty_script) printf '# header only\n' ;;
      large_export) head -c 3000000 /dev/urandom ;;
      *) printf 'fixture script\n' ;;
    esac
    ;;
  *) exit 2 ;;
esac
EOF

cat > "$fake_bin/zstd" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
if [[ "${STUB_PERF_SCENARIO:-success}" == zstd_fail ]]; then exit 21; fi
exec /usr/bin/zstd "$@"
EOF

cat > "$fake_bin/timeout" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
args=("$@")
if [[ "${STUB_PERF_SCENARIO:-success}" == script_timeout ]]; then
  for index in "${!args[@]}"; do
    [[ "${args[$index]}" == 180s ]] && args[$index]=0.2s
  done
fi
for index in "${!args[@]}"; do
  if [[ "${args[$index]}" == 120s ]]; then
    printf '%s\n' "$$" > "${STUB_WRAPPER_PID_FILE:?}"
    args[$index]=8s
  fi
done
exec /usr/bin/timeout "${args[@]}"
EOF
chmod +x "$fake_bin"/*

sleep 300 &
fixture_observer_pid=$!
binary="$(readlink -f "/proc/$fixture_observer_pid/exe")"
resolve_observer_pid() { printf '%s\n' "$fixture_observer_pid"; }
RUNNER_TEMP="$fixture_root/runner"
export RUNNER_TEMP PATH="$fake_bin:$PATH"

for phase in warm cold; do
  (
    output_dir="$fixture_root/phase-$phase"
    mkdir -p "$output_dir"
    profile_fts=1
    fts_profile_phase="$phase"
    STUB_PHASE_TRACE="$output_dir/trace.txt"
    STUB_WORKLOAD_MARKER="$output_dir/workload.marker"
    STUB_WORKLOAD_SLEEP=0
    STUB_WORKLOAD_STATUS=0
    export STUB_PHASE_TRACE STUB_WORKLOAD_MARKER STUB_WORKLOAD_SLEEP STUB_WORKLOAD_STATUS
    run_profiled_fts() {
      printf 'profiled\n' >> "$STUB_PHASE_TRACE"
      printf 'fixture report\n' > "$output_dir/fts-profiled-workload-report.txt"
      printf 'fixture console\n' > "$output_dir/fts-profiled-workload-console.log"
      printf '0\n' > "$output_dir/fts-profiled-workload-status.txt"
    }
    snapshot_profiled_fts_logs() {
      printf 'snapshot\n' >> "$STUB_PHASE_TRACE"
    }
    run_fixed_fts_workloads
    test -s "$output_dir/fts-score.json"
    if [[ "$phase" == warm ]]; then
      test "$(cat "$STUB_PHASE_TRACE")" = $'unprofiled\nscore\nprofiled\nsnapshot'
    else
      test "$(cat "$STUB_PHASE_TRACE")" = $'profiled\nscore\nsnapshot'
      cmp "$output_dir/fts-profiled-workload-report.txt" "$output_dir/fts-report.txt"
      cmp "$output_dir/fts-profiled-workload-console.log" "$output_dir/fts-console.log"
    fi
  )
done

(
  output_dir="$fixture_root/phase-cold-workload-fail"
  mkdir -p "$output_dir"
  profile_fts=1
  fts_profile_phase=cold
  run_profiled_fts() {
    printf 'partial report\n' > "$output_dir/fts-profiled-workload-report.txt"
    printf 'failed console\n' > "$output_dir/fts-profiled-workload-console.log"
    printf '7\n' > "$output_dir/fts-profiled-workload-status.txt"
  }
  snapshot_profiled_fts_logs() {
    : > "$output_dir/unexpected-snapshot"
  }
  set +e
  run_fixed_fts_workloads
  status=$?
  set -e
  test "$status" -eq 7
  test ! -e "$output_dir/fts-report.txt"
  test ! -e "$output_dir/fts-score.json"
  test ! -e "$output_dir/unexpected-snapshot"
)

(
  output_dir="$fixture_root/phase-cold-stale-workload"
  mkdir -p "$output_dir"
  profile_fts=1
  fts_profile_phase=cold
  printf 'old report\n' > "$output_dir/fts-profiled-workload-report.txt"
  printf 'old console\n' > "$output_dir/fts-profiled-workload-console.log"
  printf '0\n' > "$output_dir/fts-profiled-workload-status.txt"
  run_profiled_fts() { :; }
  snapshot_profiled_fts_logs() {
    : > "$output_dir/unexpected-snapshot"
  }
  set +e
  run_fixed_fts_workloads
  status=$?
  set -e
  test "$status" -ne 0
  test ! -e "$output_dir/fts-profiled-workload-report.txt"
  test ! -e "$output_dir/fts-profiled-workload-console.log"
  test ! -e "$output_dir/fts-profiled-workload-status.txt"
  test ! -e "$output_dir/fts-report.txt"
  test ! -e "$output_dir/fts-score.json"
  test ! -e "$output_dir/unexpected-snapshot"
)

output_dir="$fixture_root/snapshot-success"
fts_base_dir="$fixture_root/snapshot-instance"
fts_profile_phase=cold
profile_workload_started_ns=111
profile_workload_finished_ns=222
mkdir -p "$output_dir" "$fts_base_dir/log"
head -c 2200000 /dev/urandom > "$fts_base_dir/log/seekdb.log"
printf 'external\n' > "$fixture_root/external-log-target"
ln -s "$fixture_root/external-log-target" "$fts_base_dir/log/external-link"
snapshot_profiled_fts_logs
snapshot_dir="$output_dir/fts-log-after-profiled-benchmark-snapshot"
archive="$snapshot_dir/fts-log-after-profiled-benchmark.tar.zst"
manifest="$snapshot_dir/manifest.txt"
grep -qx 'status=complete' "$manifest"
grep -qx 'phase=cold' "$manifest"
grep -Eq '^started_ns=[0-9]+$' "$manifest"
grep -Eq '^finished_ns=[0-9]+$' "$manifest"
grep -qx 'capture_mode=stable_copy' "$manifest"
grep -Eq '^capture_started_ns=[0-9]+$' "$manifest"
grep -Eq '^capture_finished_ns=[0-9]+$' "$manifest"
grep -qx 'profile_workload_started_ns=111' "$manifest"
grep -qx 'profile_workload_finished_ns=222' "$manifest"
grep -Eq '^log_bytes=22[0-9]{5}$' "$manifest"
grep -qx "archive_bytes=$(stat -c '%s' "$archive")" "$manifest"
grep -qx "archive_sha256=$(sha256sum "$archive" | awk '{print $1}')" "$manifest"
zstd -q -t "$archive"
zstd -q -dc "$archive" | tar -tf - > "$output_dir/archive-members.txt"
grep -qx 'log/seekdb.log' "$output_dir/archive-members.txt"
grep -qx 'log/external-link' "$output_dir/archive-members.txt"
mkdir -p "$fixture_root/snapshot-extracted"
zstd -q -dc "$archive" | tar -C "$fixture_root/snapshot-extracted" -xf -
cmp "$fts_base_dir/log/seekdb.log" \
  "$fixture_root/snapshot-extracted/log/seekdb.log"
test -L "$fixture_root/snapshot-extracted/log/external-link"
test "$(readlink "$fixture_root/snapshot-extracted/log/external-link")" \
  = "$fixture_root/external-log-target"
test ! -e "$snapshot_dir/captured"

output_dir="$fixture_root/snapshot-live-append"
fts_base_dir="$fixture_root/snapshot-live-append-instance"
mkdir -p "$output_dir" "$fts_base_dir/log"
printf 'stable-prefix\n' > "$fts_base_dir/log/seekdb.log"
python3 - "$fts_base_dir/log/seekdb.log" "$output_dir/appender-ready" <<'PY' &
import os
import pathlib
import sys
import time

log = pathlib.Path(sys.argv[1])
ready = pathlib.Path(sys.argv[2])
fd = os.open(log, os.O_WRONLY | os.O_APPEND)
ready.write_text("ready\n", encoding="utf-8")
try:
    for number in range(10000):
        os.write(fd, ("live-%08d\n" % number).encode() * 32)
        time.sleep(0.001)
finally:
    os.close(fd)
PY
appender_pid=$!
for _ in {1..100}; do
  [[ -f "$output_dir/appender-ready" ]] && break
  sleep 0.01
done
test -f "$output_dir/appender-ready"
kill -0 "$appender_pid"
snapshot_profiled_fts_logs
kill "$appender_pid" 2>/dev/null || true
wait "$appender_pid" 2>/dev/null || true
live_snapshot="$output_dir/fts-log-after-profiled-benchmark-snapshot"
grep -qx 'capture_mode=stable_copy' "$live_snapshot/manifest.txt"
mkdir -p "$fixture_root/snapshot-live-extracted"
zstd -q -dc "$live_snapshot/fts-log-after-profiled-benchmark.tar.zst" \
  | tar -C "$fixture_root/snapshot-live-extracted" -xf -
python3 - "$fts_base_dir/log/seekdb.log" \
  "$fixture_root/snapshot-live-extracted/log/seekdb.log" <<'PY'
import pathlib
import sys

original = pathlib.Path(sys.argv[1]).read_bytes()
captured = pathlib.Path(sys.argv[2]).read_bytes()
assert captured.startswith(b"stable-prefix\n")
assert original.startswith(captured)
PY

output_dir="$fixture_root/snapshot-compress-failure"
fts_base_dir="$fixture_root/snapshot-compress-failure-instance"
failure_bin="$fixture_root/snapshot-failure-bin"
mkdir -p "$output_dir" "$fts_base_dir/log" "$failure_bin"
printf 'log\n' > "$fts_base_dir/log/seekdb.log"
cat > "$failure_bin/zstd" <<'EOF'
#!/usr/bin/env bash
exit 23
EOF
chmod +x "$failure_bin/zstd"
if PATH="$failure_bin:$PATH" snapshot_profiled_fts_logs; then
  echo 'snapshot unexpectedly succeeded with failing zstd' >&2
  exit 1
fi
test ! -e "$output_dir/fts-log-after-profiled-benchmark-snapshot"
test -z "$(find "$output_dir" -maxdepth 1 \
  -name '.fts-log-after-profiled-benchmark-snapshot.tmp.*' -print -quit)"

output_dir="$fixture_root/snapshot-publish-failure"
fts_base_dir="$fixture_root/snapshot-publish-failure-instance"
publish_failure_bin="$fixture_root/snapshot-publish-failure-bin"
mkdir -p "$output_dir" "$fts_base_dir/log" "$publish_failure_bin"
printf 'log\n' > "$fts_base_dir/log/seekdb.log"
cat > "$publish_failure_bin/mv" <<'EOF'
#!/usr/bin/env bash
exit 24
EOF
chmod +x "$publish_failure_bin/mv"
if PATH="$publish_failure_bin:$PATH" snapshot_profiled_fts_logs; then
  echo 'snapshot unexpectedly succeeded with failing publish rename' >&2
  exit 1
fi
test ! -e "$output_dir/fts-log-after-profiled-benchmark-snapshot"
test -z "$(find "$output_dir" -maxdepth 1 \
  -name '.fts-log-after-profiled-benchmark-snapshot.tmp.*' -print -quit)"

output_dir="$fixture_root/snapshot-signal"
fts_base_dir="$fixture_root/snapshot-signal-instance"
signal_bin="$fixture_root/snapshot-signal-bin"
mkdir -p "$output_dir" "$fts_base_dir/log" "$signal_bin"
printf 'log\n' > "$fts_base_dir/log/seekdb.log"
cat > "$signal_bin/tar" <<'EOF'
#!/usr/bin/env bash
kill -TERM "$PPID"
sleep 0.1
exit 25
EOF
chmod +x "$signal_bin/tar"
set +e
PATH="$signal_bin:$PATH" snapshot_profiled_fts_logs
signal_status=$?
set -e
test "$signal_status" -eq 143
test ! -e "$output_dir/fts-log-after-profiled-benchmark-snapshot"
test -z "$(find "$output_dir" -maxdepth 1 \
  -name '.fts-log-after-profiled-benchmark-snapshot.tmp.*' -print -quit)"

output_dir="$fixture_root/snapshot-failure"
fts_base_dir="$fixture_root/missing-snapshot-instance"
mkdir -p "$output_dir"
set +e
snapshot_profiled_fts_logs
snapshot_status=$?
set -e
test "$snapshot_status" -ne 0
test ! -e "$output_dir/fts-log-after-profiled-benchmark-snapshot"

reset_profile_globals() {
  profile_perf_pid=""
  profile_control_dir=""
  profile_ctl_fd=""
  profile_ack_fd=""
  profile_status_file=""
  profile_status_finalized=0
  profile_ping_requested_ns="not_started"
  profile_ping_ack_ns="not_started"
  profile_enable_requested_ns="not_started"
  profile_enable_ack_ns="not_started"
  profile_stop_requested_ns="not_started"
  profile_recorder_finished_ns="not_started"
}

run_case() {
  local scenario="$1" expected_profile="$2" expected_reason="$3"
  output_dir="$fixture_root/$scenario"
  mkdir -p "$output_dir"
  reset_profile_globals
  export STUB_PERF_SCENARIO="$scenario"
  export STUB_COMMAND_LOG="$output_dir/commands.log"
  export STUB_RECORDER_PID_FILE="$output_dir/recorder.pid"
  export STUB_WRAPPER_PID_FILE="$output_dir/wrapper.pid"
  export STUB_WORKLOAD_MARKER="$output_dir/workload.marker"
  export STUB_WORKLOAD_STATUS=0 STUB_WORKLOAD_SLEEP=0
  [[ "$scenario" == workload_fail ]] && STUB_WORKLOAD_STATUS=7
  start="$(date +%s)"
  run_profiled_fts
  elapsed=$(( $(date +%s) - start ))
  grep -qx "profile=$expected_profile" "$output_dir/fts-perf-status.txt"
  grep -qx "reason=$expected_reason" "$output_dir/fts-perf-status.txt"
  (( elapsed < 20 ))
  if [[ -s "$output_dir/recorder.pid" ]]; then
    ! kill -0 "$(cat "$output_dir/recorder.pid")" 2>/dev/null
  fi
  if [[ -s "$output_dir/wrapper.pid" ]]; then
    ! kill -0 "$(cat "$output_dir/wrapper.pid")" 2>/dev/null
  fi
}

run_case success usable complete_whole_workload_profile
grep -qx 'ping' "$fixture_root/success/commands.log"
grep -qx 'enable' "$fixture_root/success/commands.log"
grep -qx 'stop' "$fixture_root/success/commands.log"
grep -qx 'stop_sent=1' "$fixture_root/success/fts-perf-status.txt"
run_case no_ack unusable control_ping_timeout
run_case wrong_ack unusable control_ping_wrong_ack
run_case never_open unusable control_ping_timeout
run_case early_exit unusable control_ping_recorder_exited
run_case stop_ignored unusable recorder_stop_or_exit_failed
run_case workload_fail unusable profiled_workload_failed
run_case report_fail unusable full_report_export_failed
run_case script_fail unusable script_export_failed
run_case script_timeout unusable script_export_failed
run_case empty_script unusable script_export_failed
run_case evlist_fail unusable perf_data_validation_failed
run_case zstd_fail unusable full_report_export_failed

# Signal cleanup reaps only the owned recorder child.
run_signal_case() {
  local signal="$1" code="$2" scenario
  scenario="signal-${signal,,}"
  output_dir="$fixture_root/$scenario"
  mkdir -p "$output_dir"
  export STUB_PERF_SCENARIO=success STUB_WORKLOAD_SLEEP=0 STUB_WORKLOAD_STATUS=0
  export STUB_COMMAND_LOG="$output_dir/commands.log"
  export STUB_RECORDER_PID_FILE="$output_dir/recorder.pid"
  export STUB_WRAPPER_PID_FILE="$output_dir/wrapper.pid"
  export STUB_WORKLOAD_MARKER="$output_dir/ready.marker"
  set +e
  (
    reset_profile_globals
    profile_status_file="$output_dir/fts-perf-status.txt"
    profile_status_finalized=0
    profile_control_dir="$(mktemp -d "$RUNNER_TEMP/fts-perf-control.XXXXXX")"
    control_fifo="$profile_control_dir/control.fifo"
    ack_fifo="$profile_control_dir/ack.fifo"
    mkfifo -m 0600 "$control_fifo" "$ack_fifo"
    exec {profile_ctl_fd}<>"$control_fifo"
    exec {profile_ack_fd}<>"$ack_fifo"
    perf record --delay=-1 --control="fifo:$control_fifo,$ack_fifo" \
      -p "$fixture_observer_pid" -o "$output_dir/fts-perf.data" &
    profile_perf_pid=$!
    send_profile_control_with_ack ping
    profile_ping_status=acknowledged
    send_profile_control_with_ack enable
    profile_enable_status=acknowledged
    trap 'cleanup_profile_recorder' EXIT
    trap "exit $code" "$signal"
    kill -s "$signal" "$BASHPID"
    exit 99
  )
  status=$?
  set -e
  test "$status" -eq "$code"
  recorder_pid="$(cat "$output_dir/recorder.pid")"
  ! kill -0 "$recorder_pid" 2>/dev/null
  grep -qx 'profile=unusable' "$output_dir/fts-perf-status.txt"
}
run_signal_case TERM 143
run_signal_case INT 130

profile_launch_state=launching
profile_deferred_signal=""
handle_profile_signal 130
test "$profile_deferred_signal" -eq 130
profile_launch_state=idle
profile_deferred_signal=""

# EXIT cleanup remains best-effort: collector failures cannot skip mock reap or
# the owned seekdb destroy call.
source <(sed -n '/^cleanup() {$/,/^}$/p' "$runner")
cleanup_root="$fixture_root/cleanup"
mkdir -p "$cleanup_root/fts/log"
cat > "$fixture_root/sdb.py" <<'PY'
import os
from pathlib import Path
Path(os.environ["CLEANUP_DESTROY_LOG"]).write_text("destroyed\n")
PY
export CLEANUP_DESTROY_LOG="$cleanup_root/destroyed.txt"
(
  output_dir="$cleanup_root/output"
  mkdir -p "$output_dir"
  fts_base_dir="$cleanup_root/fts"
  run_fts=1
  sdb_script="$fixture_root/sdb.py"
  collect_fts_markers() { return 31; }
  collect_logs() { return 32; }
  sleep 300 &
  mock_pid=$!
  cleanup
  test -s "$cleanup_root/destroyed.txt"
  ! kill -0 "$mock_pid" 2>/dev/null
)

# A second TERM and an INT while EXIT cleanup is blocked in the owned timeout
# wait cannot re-enter cleanup or skip the eventual destroy.
collect_fts_markers() { return 31; }
collect_logs() { return 32; }
double_root="$fixture_root/double-signal-cleanup"
mkdir -p "$double_root/output" "$double_root/fts/log"
export CLEANUP_DESTROY_LOG="$double_root/destroyed.txt"
export STUB_PERF_SCENARIO=stop_ignored
export STUB_COMMAND_LOG="$double_root/commands.log"
export STUB_RECORDER_PID_FILE="$double_root/recorder.pid"
export STUB_WRAPPER_PID_FILE="$double_root/wrapper.pid"
(
  reset_profile_globals
  output_dir="$double_root/output"
  fts_base_dir="$double_root/fts"
  run_fts=1
  sdb_script="$fixture_root/sdb.py"
  profile_status_file="$output_dir/fts-perf-status.txt"
  profile_status_finalized=0
  profile_launch_state=published
  profile_control_dir="$(mktemp -d "$RUNNER_TEMP/fts-perf-control.XXXXXX")"
  control_fifo="$profile_control_dir/control.fifo"
  ack_fifo="$profile_control_dir/ack.fifo"
  mkfifo -m 0600 "$control_fifo" "$ack_fifo"
  exec {profile_ctl_fd}<>"$control_fifo"
  exec {profile_ack_fd}<>"$ack_fifo"
  sudo --non-interactive timeout --signal=INT --kill-after=5s 120s \
    perf record --delay=-1 --control="fifo:$control_fifo,$ack_fifo" \
    -p "$fixture_observer_pid" -o "$output_dir/fts-perf.data" &
  profile_perf_pid=$!
  send_profile_control_with_ack ping
  send_profile_control_with_ack enable
  sleep 300 &
  mock_pid=$!
  trap cleanup EXIT
  trap 'handle_profile_signal 130' INT
  trap 'handle_profile_signal 143' TERM
  : > "$double_root/ready"
  while :; do sleep 0.1; done
) &
cleanup_shell_pid=$!
for _ in {1..100}; do [[ -e "$double_root/ready" ]] && break; sleep 0.05; done
test -e "$double_root/ready"
kill -TERM "$cleanup_shell_pid"
sleep 0.2
kill -TERM "$cleanup_shell_pid" 2>/dev/null || true
kill -INT "$cleanup_shell_pid" 2>/dev/null || true
set +e
wait "$cleanup_shell_pid"
cleanup_status=$?
set -e
test "$cleanup_status" -eq 143
test -s "$double_root/destroyed.txt"
! kill -0 "$(cat "$double_root/wrapper.pid")" 2>/dev/null
! kill -0 "$(cat "$double_root/recorder.pid")" 2>/dev/null

# A compressed export larger than the workflow trim threshold remains intact.
run_case large_export usable complete_whole_workload_profile
large="$fixture_root/large_export/fts-perf-script.txt.zst"
test "$(stat -c '%s' "$large")" -gt 2097152
before="$(sha256sum "$large")"
find "$fixture_root/large_export" -type f ! -name 'fts-perf.data' ! -name 'fts-perf.data.zst' \
  ! -name 'fts-perf-script.txt.zst' ! -name 'fts-perf-report-full.txt.zst' \
  -size +2M -exec sh -c 'tail -c 2097152 "$1" > "$1.tail" && mv "$1.tail" "$1"' sh {} \;
test "$before" = "$(sha256sum "$large")"

echo 'fts profile lifecycle fixture: PASS'
