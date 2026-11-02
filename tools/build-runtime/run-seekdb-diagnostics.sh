#!/usr/bin/env bash

set -euo pipefail

repo_root="${1:-$PWD}"
output_dir="${2:-${RUNNER_TEMP:-/tmp}/seekdb-runtime-diagnostics}"
run_fts="${RUN_FTS:-0}"
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cluster_name="runtime_diag"
deploy_script="$repo_root/tools/deploy/obd.sh"
binary="$repo_root/build_release/src/observer/seekdb"

if [[ ! -d "$repo_root/.git" || ! -f "$deploy_script" || ! -x "$binary" ]]; then
  echo "Expected a built seekdb checkout: $repo_root" >&2
  exit 2
fi
if [[ "$run_fts" != "0" && "$run_fts" != "1" ]]; then
  echo "RUN_FTS must be 0 or 1" >&2
  exit 2
fi

mkdir -p "$output_dir"
marker="$output_dir/run-started"
: > "$marker"
mock_pid=""

collect_logs() {
  local collected="$output_dir/runtime-files"
  mkdir -p "$collected"
  while IFS= read -r -d '' source; do
    relative="${source#"$repo_root/"}"
    target="$collected/$relative"
    mkdir -p "$(dirname "$target")"
    tail -c 2097152 "$source" > "$target" 2>/dev/null || true
  done < <(find "$repo_root/tools/deploy" -type f -newer "$marker" \
    \( -name '*.reject' -o -name '*.log' -o -name '*.out' -o -name '*.result' \) \
    -print0 2>/dev/null)
}

cleanup() {
  set +e
  collect_logs
  if [[ -n "$mock_pid" ]]; then
    kill "$mock_pid" 2>/dev/null || true
    wait "$mock_pid" 2>/dev/null || true
  fi
  "$deploy_script" destroy -n "$cluster_name" --rm > "$output_dir/destroy.log" 2>&1
}
trap cleanup EXIT

cd "$repo_root"
git rev-parse HEAD > "$output_dir/commit.txt"
"$binary" -V > "$output_dir/version.txt" 2>&1

"$deploy_script" prepare -b "$repo_root/build_release" \
  -p "${RUNNER_TEMP:-/tmp}/seekdb-runtime-data" --seekdb "$binary" \
  > "$output_dir/prepare.log" 2>&1
"$deploy_script" deploy -c "$repo_root/tools/deploy/single.yaml" \
  -n "$cluster_name" -N > "$output_dir/deploy.log" 2>&1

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
"$deploy_script" mysqltest -n "$cluster_name" --disable-reboot \
  --suite ai_function --collect-all > "$output_dir/ai-function.log" 2>&1
ai_function_status=$?
"$deploy_script" mysqltest -n "$cluster_name" --disable-reboot \
  --suite ai_column --collect-all > "$output_dir/ai-column.log" 2>&1
ai_column_status=$?
set -e

printf 'ai_function=%s\nai_column=%s\n' \
  "$ai_function_status" "$ai_column_status" > "$output_dir/status.txt"
collect_logs

if [[ "$run_fts" == "1" ]]; then
  mysql_port="$(awk '/mysql_port:/ {print $2; exit}' "$repo_root/tools/deploy/single.yaml")"
  client="$repo_root/deps/3rd/u01/obclient/bin/obclient"
  if [[ ! "$mysql_port" =~ ^[0-9]+$ || ! -x "$client" ]]; then
    echo "Cannot resolve generated mysql port or obclient" >&2
    exit 3
  fi
  export MYSQL="$client -h127.0.0.1 -P${mysql_port} -uroot -N -s -A --default-character-set=utf8mb4"
  export MYSQL_VERBOSE="$client -h127.0.0.1 -P${mysql_port} -uroot -A --default-character-set=utf8mb4"
  LABEL="$(git rev-parse --short=12 HEAD)" ROWS=20000 BATCH=500 \
    ROUNDS=3000 QUERY_ROUNDS=200 SAMPLES=3 WARMUP=30 SKIP_LOAD=0 \
    OUTPUT="$output_dir/fts-report.txt" \
    bash "$repo_root/tools/benchmark/fts_large_bench.sh" \
    > "$output_dir/fts-console.log" 2>&1
  python3 "$repo_root/tools/benchmark/fts_large_bench_score.py" \
    "$output_dir/fts-report.txt" > "$output_dir/fts-score.json"
fi

if (( ai_function_status != 0 || ai_column_status != 0 )); then
  exit 4
fi
