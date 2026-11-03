#!/usr/bin/env bash
set -euo pipefail

source_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
workflow="$(cd "$source_dir/../.." && pwd)/.github/workflows/seekdb-runtime-diagnostics.yml"
tmp="$(mktemp -d /tmp/fts-diagnostics-mode.XXXXXX)"
trap 'rm -rf "$tmp"' EXIT
repo="$tmp/repo"
helper="$tmp/helper"
mkdir -p "$repo/.github/script/seekdb" "$repo/tools/benchmark" \
  "$repo/build_release/src/observer" "$repo/deps/3rd/u01/obclient/bin" \
  "$helper/fts-sort-correctness"
cp "$source_dir/run-seekdb-diagnostics.sh" "$helper/"
cp "$source_dir/collect-fts-markers.py" "$helper/"
cp "$source_dir/run-selected-mysqltests.py" "$helper/"
git -C "$repo" init -q
git -C "$repo" config user.email fixture@example.invalid
git -C "$repo" config user.name fixture

cat > "$repo/build_release/src/observer/seekdb" <<'EOF'
#!/usr/bin/env bash
echo fixture
EOF
cat > "$repo/.github/script/seekdb/sdb.py" <<'PY'
#!/usr/bin/env python3
import os, pathlib, sys
if sys.argv[1] == "start":
    base = pathlib.Path(sys.argv[sys.argv.index("--base-dir") + 1])
    (base / "log").mkdir(parents=True, exist_ok=True)
    if os.environ.get("INITIAL_UNAVAILABLE") != "1":
        (base / "log/seekdb.log").write_text("startup\n")
PY
cat > "$repo/.github/script/seekdb/mysqltest_for_seekdb.py" <<'PY'
#!/usr/bin/env python3
PY
cat > "$repo/tools/benchmark/fts_large_bench.sh" <<'EOF'
#!/usr/bin/env bash
echo benchmark >> "$RUNNER_TEMP/benchmark-count"
printf 'rows: 20000\n' > "$OUTPUT"
EOF
cat > "$repo/tools/benchmark/fts_large_bench_score.py" <<'PY'
#!/usr/bin/env python3
print('{}')
PY
cat > "$helper/fts-sort-correctness/fts_sort_correctness.py" <<'PY'
#!/usr/bin/env python3
import json, os, pathlib, sys
out = pathlib.Path(sys.argv[sys.argv.index("--output") + 1])
with open(pathlib.Path(os.environ["RUNNER_TEMP"]) / "probe-count", "a") as f: f.write("1\n")
probe_number = sum(1 for _ in open(pathlib.Path(os.environ["RUNNER_TEMP"]) / "probe-count"))
base = pathlib.Path(os.environ["RUNNER_TEMP"]) / "seekdb-direct-runtime/fts-instance"
with open(base / "log/seekdb.log", "a") as f:
    line = '[2026-11-02 18:22:00.000001] WARN [STORAGE] check_schema_version_with_cache (ob_tablet.cpp:5371) [2][T][Y300B427F000001-00065F4F32981B56-0-0] marker="PENDING_DDL_SCHEMA_RETRY", requested_schema_version=21, pending_schema_version=22, tablet_id=200021, trans_stat=1)'
    f.write(line + ("" if os.environ.get("PARTIAL_MARKER_PROBE") == str(probe_number) else "\n"))
out.write_text(json.dumps({"status": "passed"}))
if os.environ.get("FAIL_PROBE") == str(probe_number): raise SystemExit(7)
PY
: > "$repo/deps/3rd/u01/obclient/bin/obclient"
: > "$repo/deps/3rd/u01/obclient/bin/mysqltest"
chmod +x "$repo/build_release/src/observer/seekdb" \
  "$repo/deps/3rd/u01/obclient/bin/obclient" "$repo/deps/3rd/u01/obclient/bin/mysqltest" \
  "$repo/tools/benchmark/fts_large_bench.sh" "$repo/tools/benchmark/fts_large_bench_score.py"
git -C "$repo" add . && git -C "$repo" commit -qm fixture

run_fixture() {
  rm -rf "$tmp/runner" && mkdir -p "$tmp/runner"
  RUNNER_TEMP="$tmp/runner" RUN_FTS=1 PROFILE_FTS=0 RUN_FTS_CORRECTNESS=1 \
    FTS_DIAGNOSTICS_MODE="$1" DIAGNOSTIC_PHASE=fts \
    bash "$helper/run-seekdb-diagnostics.sh" "$repo" "$tmp/output-$1"
}
run_fixture normal
test "$(wc -l < "$tmp/runner/probe-count")" -eq 1
run_fixture pending-schema
test "$(wc -l < "$tmp/runner/probe-count")" -eq 3
test "$(wc -l < "$tmp/runner/benchmark-count")" -eq 1
test -f "$tmp/output-pending-schema/fts-marker-coverage-probe-3.json"
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert d["diagnostics_complete"] and d["marker_coverages"] == ["complete"] * 3' \
  "$tmp/output-pending-schema/fts-pending-schema-summary.json"
python3 - "$tmp/output-normal/fts-marker-coverage.json" \
  "$tmp/output-pending-schema" <<'PY'
import json
import pathlib
import sys

assert json.loads(pathlib.Path(sys.argv[1]).read_text())["max_chunks"] == 1
root = pathlib.Path(sys.argv[2])
for number in (1, 2, 3):
    report = json.loads((root / f"fts-marker-coverage-probe-{number}.json").read_text())
    assert report["max_chunks"] == 4
PY
grep -q 'ai_function=not_run' "$tmp/output-pending-schema/status.txt"
rm -rf "$tmp/runner" && mkdir -p "$tmp/runner"
set +e
RUNNER_TEMP="$tmp/runner" RUN_FTS=1 PROFILE_FTS=0 RUN_FTS_CORRECTNESS=1 \
  FTS_DIAGNOSTICS_MODE=pending-schema DIAGNOSTIC_PHASE=fts FAIL_PROBE=2 \
  bash "$helper/run-seekdb-diagnostics.sh" "$repo" "$tmp/output-pending-fail"
status=$?
set -e
test "$status" -ne 0
test "$(wc -l < "$tmp/runner/probe-count")" -eq 3
python3 -c 'import json,sys; assert json.load(open(sys.argv[1]))["probe_statuses"] == [0, 7, 0]' \
  "$tmp/output-pending-fail/fts-pending-schema-summary.json"
grep -q '^fts=5$' "$tmp/output-pending-fail/status.txt"
rm -rf "$tmp/runner" && mkdir -p "$tmp/runner"
set +e
RUNNER_TEMP="$tmp/runner" RUN_FTS=1 PROFILE_FTS=0 RUN_FTS_CORRECTNESS=1 \
  FTS_DIAGNOSTICS_MODE=pending-schema DIAGNOSTIC_PHASE=fts PARTIAL_MARKER_PROBE=2 \
  bash "$helper/run-seekdb-diagnostics.sh" "$repo" "$tmp/output-pending-partial"
status=$?
set -e
test "$status" -ne 0
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert not d["diagnostics_complete"] and "partial" in d["marker_coverages"]' \
  "$tmp/output-pending-partial/fts-pending-schema-summary.json"
rm -rf "$tmp/runner" && mkdir -p "$tmp/runner"
set +e
RUNNER_TEMP="$tmp/runner" RUN_FTS=1 PROFILE_FTS=0 RUN_FTS_CORRECTNESS=1 \
  FTS_DIAGNOSTICS_MODE=pending-schema DIAGNOSTIC_PHASE=fts INITIAL_UNAVAILABLE=1 \
  bash "$helper/run-seekdb-diagnostics.sh" "$repo" "$tmp/output-initial-partial"
status=$?
set -e
test "$status" -ne 0
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert not d["diagnostics_complete"] and d["marker_initial_coverage"] == "unavailable" and d["marker_coverages"] == ["complete"] * 3' \
  "$tmp/output-initial-partial/fts-pending-schema-summary.json"
expect_invalid() {
  set +e
  env "$@" FTS_DIAGNOSTICS_MODE=pending-schema \
    bash "$helper/run-seekdb-diagnostics.sh" /missing "$tmp/invalid" >/dev/null 2>&1
  status=$?
  set -e
  test "$status" -eq 2
}
expect_invalid RUN_FTS=0 PROFILE_FTS=0 RUN_FTS_CORRECTNESS=1 DIAGNOSTIC_PHASE=fts
expect_invalid RUN_FTS=1 PROFILE_FTS=1 RUN_FTS_CORRECTNESS=1 DIAGNOSTIC_PHASE=fts
expect_invalid RUN_FTS=1 PROFILE_FTS=0 RUN_FTS_CORRECTNESS=1 DIAGNOSTIC_PHASE=ai-function
grep -Fq "inputs.fts_diagnostics != 'pending-schema'" "$workflow"
grep -Fq "inputs.fts_diagnostics == 'pending-schema'" "$workflow"
grep -Fq "candidate_ref empty" "$workflow"
test "$(grep -Fc "inputs.candidate_ref == '' && inputs.fts_diagnostics != 'pending-schema'" "$workflow")" -eq 2
grep -Fq "seekdb-runtime-diagnostics-paired-fts" "$workflow"
grep -Fq "id: original_fts_mysqltests" "$workflow"
grep -Fq "steps.paired_fts.outputs.candidate_ready == 'true'" "$workflow"
grep -Fq -- "--case fts_index/simple_query" "$workflow"
grep -Fq -- "--case fts_index/partitioned_simple_query" "$workflow"
grep -Fq -- "--port 10103" "$workflow"
grep -Fq 'result.get("case_count") != 2' "$workflow"
grep -Fq "steps.original_fts_mysqltests.outcome == 'failure'" "$workflow"
echo 'fts diagnostics mode fixture: PASS'
