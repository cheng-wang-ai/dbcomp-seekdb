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
  "$helper/fts-sort-correctness" "$helper/fts-direct-pk-sql"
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
import json, os, pathlib, sys
root = pathlib.Path(os.environ["RUNNER_TEMP"])
with open(root / "sdb-argv.jsonl", "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
with open(root / "lifecycle", "a") as f:
    f.write(sys.argv[1] + "\n")
phase = None
if sys.argv[1] == "stop":
    assert "--require-match" in sys.argv
    phase = "spill-stop"
elif sys.argv[1] == "start" and "enable_async_syslog=false" in sys.argv:
    phase = "spill-start"
elif sys.argv[1] == "wait-ready" and (root / "sync-started").exists():
    phase = "spill-ready"
if phase:
    with open(root / "probe-order", "a") as f:
        f.write(phase + "\n")
    if os.environ.get("FAIL_DIRECT_PROBE") == phase:
        raise SystemExit(8)
if sys.argv[1] == "start":
    if phase == "spill-start":
        (root / "sync-started").touch()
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
echo benchmark >> "$RUNNER_TEMP/probe-order"
printf 'rows: 20000\n' > "$OUTPUT"
EOF
cat > "$repo/tools/benchmark/fts_large_bench_score.py" <<'PY'
#!/usr/bin/env python3
print('{}')
PY
cat > "$helper/fts-sort-correctness/fts_sort_correctness.py" <<'PY'
#!/usr/bin/env python3
import json, os, pathlib, sys
with open(pathlib.Path(os.environ["RUNNER_TEMP"]) / "probe-order", "a") as f:
    f.write("correctness\n")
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
for probe in correctness build like copy; do
  cat > "$helper/fts-direct-pk-sql/direct_pk_${probe}_probe.py" <<'PY'
import json, os, pathlib, sys
kind = pathlib.Path(__file__).stem.removeprefix("direct_pk_").removesuffix("_probe")
with open(pathlib.Path(os.environ["RUNNER_TEMP"]) / "probe-order", "a") as f:
    f.write("direct-" + kind + "\n")
assert sys.argv[sys.argv.index("--expected-mode") + 1] == os.environ.get("FTS_DIRECT_PK_EXPECTED_MODE", "legacy")
if kind == "copy":
    assert sys.argv[sys.argv.index("--copy-mode") + 1] == "fork"
out = pathlib.Path(sys.argv[sys.argv.index("--output") + 1])
out.write_text(json.dumps({"scope": "shell orchestration fixture only"}))
if os.environ.get("FAIL_DIRECT_PROBE") == kind:
    raise SystemExit(9)
PY
done
cat > "$helper/fts-direct-pk-sql/functional_match_calibration_probe.py" <<'PY'
import json, os, pathlib, sys
with open(pathlib.Path(os.environ["RUNNER_TEMP"]) / "probe-order", "a") as f:
    f.write("functional-calibration\n")
assert sys.argv[sys.argv.index("--expected-mode") + 1] == "legacy"
assert sys.argv[sys.argv.index("--overall-timeout") + 1] == "540"
out = pathlib.Path(sys.argv[sys.argv.index("--output") + 1])
out.write_text(json.dumps({"scope": "shell orchestration fixture only"}))
if os.environ.get("FAIL_DIRECT_PROBE") == "calibration":
    raise SystemExit(9)
PY
cat > "$helper/fts-direct-pk-sql/selector_coverage_probe.py" <<'PY'
import json, os, pathlib, sys
root = pathlib.Path(os.environ["RUNNER_TEMP"])
assert not (root / "sync-started").exists()
assert sys.argv[sys.argv.index("--overall-timeout") + 1] == "540"
with open(root / "probe-order", "a") as f:
    f.write("selector-coverage\n")
out = pathlib.Path(sys.argv[sys.argv.index("--output") + 1])
out.write_text(json.dumps({"scope": "shell orchestration fixture only"}))
if os.environ.get("FAIL_DIRECT_PROBE") == "selector":
    raise SystemExit(9)
PY
cat > "$helper/fts-direct-pk-sql/mixed_spill_probe.py" <<'PY'
import json, os, pathlib, subprocess, sys
root = pathlib.Path(os.environ["RUNNER_TEMP"])
assert (root / "sync-started").exists()
assert sys.argv[sys.argv.index("--overall-timeout") + 1] == "480"
assert sys.argv[sys.argv.index("--runner-temp") + 1] == str(root)
assert sys.argv[sys.argv.index("--base-dir") + 1] == str(root / "seekdb-direct-runtime/fts-instance")
source = sys.argv[sys.argv.index("--source-root") + 1]
assert sys.argv[sys.argv.index("--source-sha") + 1] == subprocess.check_output(
    ["git", "-C", source, "rev-parse", "HEAD"], text=True).strip()
with open(root / "probe-order", "a") as f:
    f.write("spill\n")
out = pathlib.Path(sys.argv[sys.argv.index("--output") + 1])
out.write_text(json.dumps({"scope": "shell orchestration fixture only"}))
if os.environ.get("FAIL_DIRECT_PROBE") == "spill":
    raise SystemExit(9)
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
test "$(cat "$tmp/runner/probe-order")" = $'benchmark\ncorrectness'
for expected_mode in legacy direct; do
failures=(none correctness build like copy calibration)
if [[ "$expected_mode" == "direct" ]]; then
  failures+=(selector spill-stop spill-start spill-ready spill)
fi
for failure in "${failures[@]}"; do
  rm -rf "$tmp/runner" && mkdir -p "$tmp/runner"
  set +e
  RUNNER_TEMP="$tmp/runner" RUN_FTS=1 PROFILE_FTS=0 RUN_FTS_CORRECTNESS=1 \
    CHECK_FTS_DIRECT_PK_SQL=1 FTS_DIAGNOSTICS_MODE=normal DIAGNOSTIC_PHASE=fts \
    FTS_DIRECT_PK_EXPECTED_MODE="$expected_mode" \
    FAIL_DIRECT_PROBE="$failure" \
    bash "$helper/run-seekdb-diagnostics.sh" "$repo" "$tmp/output-$expected_mode-$failure"
  status=$?
  set -e
  expected=$'benchmark\ncorrectness\ndirect-correctness'
  if [[ "$failure" != "correctness" ]]; then expected+=$'\ndirect-build'; fi
  if [[ "$failure" != "correctness" && "$failure" != "build" ]]; then expected+=$'\ndirect-like'; fi
  if [[ "$failure" == "none" || "$failure" == "copy" || "$failure" == "calibration" || "$failure" == "selector" || "$failure" == spill* ]]; then expected+=$'\ndirect-copy'; fi
  if [[ "$failure" == "none" || "$failure" == "calibration" || "$failure" == "selector" || "$failure" == spill* ]]; then expected+=$'\nfunctional-calibration'; fi
  if [[ "$expected_mode" == "direct" && ( "$failure" == "none" || "$failure" == "selector" || "$failure" == spill* ) ]]; then
    expected+=$'\nselector-coverage'
  fi
  if [[ "$expected_mode" == "direct" && ( "$failure" == "none" || "$failure" == spill* ) ]]; then
    expected+=$'\nspill-stop'
    if [[ "$failure" != "spill-stop" ]]; then expected+=$'\nspill-start'; fi
    if [[ "$failure" == "none" || "$failure" == "spill-ready" || "$failure" == "spill" ]]; then expected+=$'\nspill-ready'; fi
    if [[ "$failure" == "none" || "$failure" == "spill" ]]; then expected+=$'\nspill'; fi
    grep -q 'PENDING_DDL_SCHEMA_RETRY' \
      "$tmp/output-$expected_mode-$failure/fts-before-spill-restart/runtime-files/runtime-home/fts-instance/log/seekdb.log"
  fi
  test "$(cat "$tmp/runner/probe-order")" = "$expected"
  test "$(tail -1 "$tmp/runner/lifecycle")" = destroy
  python3 - "$tmp/runner/sdb-argv.jsonl" "$expected_mode" "$failure" <<'PY'
import json, pathlib, sys
commands = [json.loads(line) for line in pathlib.Path(sys.argv[1]).read_text().splitlines()]
starts = [command for command in commands if command[0] == "start"]
assert "enable_async_syslog=false" not in starts[0]
should_restart = sys.argv[2] == "direct" and sys.argv[3] in {"none", "spill-start", "spill-ready", "spill"}
assert len(starts) == (2 if should_restart else 1)
if should_restart:
    assert starts[1] == starts[0] + ["--parameter", "enable_async_syslog=false"]
PY
  if [[ "$failure" == "none" ]]; then
    test "$status" -eq 0
    test -s "$tmp/output-$expected_mode-none/fts-direct-pk-build.json"
    test -s "$tmp/output-$expected_mode-none/fts-direct-pk-like.json"
    test -s "$tmp/output-$expected_mode-none/fts-direct-pk-copy.json"
    test -s "$tmp/output-$expected_mode-none/fts-functional-match-calibration.json"
    if [[ "$expected_mode" == "direct" ]]; then
      test -s "$tmp/output-direct-none/fts-selector-coverage.json"
      test -s "$tmp/output-direct-none/fts-mixed-spill.json"
    else
      test ! -e "$tmp/output-legacy-none/fts-selector-coverage.json"
      test ! -e "$tmp/output-legacy-none/fts-mixed-spill.json"
    fi
  elif [[ "$failure" == spill-* ]]; then
    test "$status" -eq 8
  else
    test "$status" -eq 9
  fi
done
done
for bad_mode in invalid direct; do
  rm -rf "$tmp/runner" && mkdir -p "$tmp/runner"
  set +e
  RUNNER_TEMP="$tmp/runner" FTS_DIRECT_PK_EXPECTED_MODE="$bad_mode" \
    CHECK_FTS_DIRECT_PK_SQL=0 bash "$helper/run-seekdb-diagnostics.sh" "$repo" "$tmp/invalid-direct-mode" \
    >"$tmp/invalid-direct-mode.log" 2>&1
  status=$?
  set -e
  test "$status" -eq 2
  test ! -e "$tmp/runner/lifecycle"
done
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
expect_profile_phase_invalid() {
  expected="$1"
  shift
  error_log="$tmp/invalid-profile-phase.log"
  set +e
  env "$@" FTS_DIAGNOSTICS_MODE=normal DIAGNOSTIC_PHASE=fts \
    bash "$helper/run-seekdb-diagnostics.sh" "$repo" "$tmp/invalid-profile-phase" \
    >/dev/null 2>"$error_log"
  status=$?
  set -e
  test "$status" -eq 2
  grep -Fxq "$expected" "$error_log"
}
expect_profile_phase_invalid 'FTS_PROFILE_PHASE must be warm or cold' \
  RUN_FTS=1 PROFILE_FTS=1 FTS_PROFILE_PHASE=invalid
expect_profile_phase_invalid 'PROFILE_FTS=1 requires RUN_FTS=1' \
  RUN_FTS=0 PROFILE_FTS=1 FTS_PROFILE_PHASE=cold
expect_profile_phase_invalid \
  'FTS_PROFILE_PHASE=cold requires RUN_FTS=1 and PROFILE_FTS=1' \
  RUN_FTS=1 PROFILE_FTS=0 FTS_PROFILE_PHASE=cold
set +e
RUN_FTS=0 PROFILE_FTS=0 FTS_PROFILE_PHASE=warm \
  FTS_DIAGNOSTICS_MODE=normal DIAGNOSTIC_PHASE=fts \
  bash "$helper/run-seekdb-diagnostics.sh" /missing "$tmp/legal-warm-missing" \
  >/dev/null 2>"$tmp/legal-warm-missing.log"
status=$?
set -e
test "$status" -eq 2
! grep -Fq 'FTS_PROFILE_PHASE' "$tmp/legal-warm-missing.log"
grep -Fq "inputs.fts_diagnostics != 'pending-schema'" "$workflow"
grep -Fq "inputs.fts_diagnostics == 'pending-schema'" "$workflow"
grep -Fq "candidate_ref empty" "$workflow"
test "$(grep -Fc "inputs.candidate_ref == '' && inputs.fts_diagnostics != 'pending-schema'" "$workflow")" -eq 2
grep -Fq "seekdb-runtime-diagnostics-paired-fts" "$workflow"
grep -Fq 'fts_profile_phase:' "$workflow"
grep -Fq 'cold FTS profiling requires run_fts=true, profile_fts=true, candidate_ref empty' \
  "$workflow"
grep -Fq "id: original_fts_mysqltests" "$workflow"
grep -Fq "steps.paired_fts.outputs.candidate_ready == 'true'" "$workflow"
grep -Fq -- "--case fts_index/simple_query" "$workflow"
grep -Fq -- "--case fts_index/partitioned_simple_query" "$workflow"
grep -Fq -- "--case fts_index/tokenize_function" "$workflow"
test "$(sed -n '/id: original_fts_mysqltests/,/- name: Upload original FTS mysqltest diagnostics/p' \
  "$workflow" | grep -c -- '--case fts_index/')" -eq 3
grep -Fq -- "--port 10103" "$workflow"
grep -Fq 'result.get("case_count") != 3' "$workflow"
grep -Fq 'if (( runner_status != 0 ))' "$workflow"
grep -Fq "steps.original_fts_mysqltests.outcome == 'failure'" "$workflow"

python3 - "$source_dir/run-selected-mysqltests.py" "$workflow" <<'PY'
import importlib.util
import os
import pathlib
import subprocess
import sys
import tempfile
import textwrap

path = pathlib.Path(sys.argv[1])
workflow_text = pathlib.Path(sys.argv[2]).read_text(encoding="utf-8")
validation_step = workflow_text.split("      - name: Validate requested commit", 1)[1].split(
    "      - name: Reclaim preinstalled hosted-runner space", 1)[0]
validation_script = textwrap.dedent(validation_step.split("        run: |\n", 1)[1])
with tempfile.TemporaryDirectory(prefix="fts-workflow-validation-") as temp:
    env = dict(os.environ, RUNNER_TEMP=temp, GITHUB_ENV=temp + "/env",
               GITHUB_WORKSPACE=temp, SOURCE_REF="1" * 40, CANDIDATE_REF="",
               RUN_FTS="1", PROFILE_FTS="0", FTS_PROFILE_PHASE="warm",
               FTS_DIAGNOSTICS="normal", CHECK_FTS_AUX_REUSE="0")
    for mode, enabled, expected in (("legacy", "0", 0), ("legacy", "1", 0),
                                    ("direct", "1", 0), ("direct", "0", 2),
                                    ("invalid", "1", 2)):
        result = subprocess.run(["bash", "-eu", "-c", validation_script],
            env=dict(env, FTS_DIRECT_PK_EXPECTED_MODE=mode, CHECK_FTS_DIRECT_PK=enabled),
            capture_output=True, text=True, timeout=10)
        assert result.returncode == expected, (mode, enabled, result.stderr)
spec = importlib.util.spec_from_file_location("selected_wrapper", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

original_step = workflow_text.split("id: original_fts_mysqltests", 1)[1].split(
    "- name: Upload original FTS mysqltest diagnostics", 1
)[0]
assert original_step.count("--case fts_index/") == 3
assert '''expected = [
              "fts_index.partitioned_simple_query",
              "fts_index.simple_query",
              "fts_index.tokenize_function",
          ]''' in original_step
final_failure_step = workflow_text.split(
    "- name: Preserve diagnostic failure status", 1
)[1]
assert "steps.original_fts_mysqltests.outcome == 'failure'" in final_failure_step

class Case:
    def __init__(self, name):
        self.name = name

cases = [Case(name) for name in (
    "fts_index.partitioned_simple_query",
    "fts_index.simple_query",
    "fts_index.tokenize_function",
    "fts_index.unselected_control",
)]
requested = [
    "fts_index/simple_query",
    "fts_index/partitioned_simple_query",
    "fts_index/tokenize_function",
]
selected = module.select_cases(cases, ["fts_index"], requested, ValueError)
assert sorted(case.name for case in selected) == [
    "fts_index.partitioned_simple_query",
    "fts_index.simple_query",
    "fts_index.tokenize_function",
]
try:
    module.select_cases(cases, ["fts_index"], requested + ["fts_index/missing"], ValueError)
except ValueError as exc:
    assert "fts_index/missing" in str(exc)
else:
    raise AssertionError("missing selected case must fail closed")
PY
echo 'fts diagnostics mode fixture: PASS'
