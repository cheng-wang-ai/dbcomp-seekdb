#!/usr/bin/env bash

set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
paired="$script_dir/run-paired-fts.sh"
comparator="$script_dir/compare-paired-fts.py"
grep -Fq -- '--output "$output_dir/fts-correctness.json" --timeout 180 --extended' \
  "$script_dir/run-seekdb-diagnostics.sh"
fixture_root="$(mktemp -d /tmp/paired-fts-fixture.XXXXXX)"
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
  "$repo/src/rootserver/ddl_task" \
  "$repo/src/sql/optimizer" \
  "$repo/src/observer/ai_service" \
  "$repo/.github/script/seekdb"
for path in \
  src/rootserver/ddl_task/ob_ddl_common_rs_impl.cpp \
  src/sql/optimizer/ob_optimizer_util.cpp \
  src/observer/ai_service/ob_ai_column_worker.cpp \
  src/observer/ai_service/ob_ai_column_worker.h; do
  echo source > "$repo/$path"
done
echo build_release/ > "$repo/.gitignore"
cat > "$repo/build.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
head="$(git rev-parse HEAD)"
mkdir -p build_release/src/observer
cat > build_release/src/observer/seekdb <<SCRIPT
#!/usr/bin/env bash
echo "fixture seekdb revision $head"
SCRIPT
chmod +x build_release/src/observer/seekdb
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
cat > "$destination/fts-correctness.json" <<JSON
{
  "schema_version": 2,
  "label": "${FTS_CORRECTNESS_LABEL}",
  "seed": "fts-sort-correctness-v1",
  "status": "passed",
  "extended": true,
  "cleanup": {"dropped": true},
  "extended_parameters_before": {"ok": true, "values": {"_sort_area_size": "32M", "workarea_size_policy": "AUTO"}},
  "extended_parameters_set": {"ok": true, "alter_issued": true, "effective": true},
  "extended_parameters_restore": {"ok": true, "alter_issued": true, "effective": true},
  "ordering": {
    "utf8mb4_general_ci": {"legacy": {"ok": true, "rows": [["1"]]}, "encoded": {"ok": true, "rows": [["1"]]}, "equal": true},
    "utf8mb4_bin": {"legacy": {"ok": true, "rows": [["1"]]}, "encoded": {"ok": true, "rows": [["1"]]}, "equal": true}
  },
  "invalid_utf8": {"false": {"ok": false, "error": {"code": 1300}}, "true": {"ok": false, "error": {"code": 1300}}, "equal": true},
  "fts": {
    "initial": {"database": {"ok": true, "rows": [["1", "1.0"]]}},
    "post_update": {"database": {"ok": true, "rows": [["6", "1.2"]]}},
    "post_delete": {"repeated": {"ok": true, "rows": [["3", "0.7"]]}}
  },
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

set +e
PATH="$fake_bin:$PATH" RUNNER_TEMP="$runner_temp" \
  PAIRED_RUNTIME_HELPER="$runtime_helper" PAIRED_COMPARATOR="$comparator" \
  bash "$paired" "$repo" "$source_ref" "$old_candidate_ref" \
    "$base_before" "$fixture_root/old-output" \
    > "$fixture_root/old-candidate.log" 2>&1
old_status=$?
set -e
test "$old_status" -eq 2
if ! grep -q 'unapproved change.*ob_ai_column_worker' "$fixture_root/old-candidate.log"; then
  cat "$fixture_root/old-candidate.log" >&2
  exit 1
fi

git -C "$repo" switch -q --detach "$source_ref"
PATH="$fake_bin:$PATH" RUNNER_TEMP="$runner_temp" \
  GITHUB_OUTPUT="$fixture_root/github-output.txt" \
  PAIRED_RUNTIME_HELPER="$runtime_helper" PAIRED_COMPARATOR="$comparator" \
  bash "$paired" "$repo" "$source_ref" "$candidate_ref" \
    "$base_before" "$fixture_root/valid-output"

grep -q '^candidate_ready=true$' "$fixture_root/github-output.txt"
python3 - "$fixture_root/valid-output/comparison.json" <<'PY'
import json
import sys

result = json.load(open(sys.argv[1], encoding="utf-8"))
assert result["valid"] is True
assert result["accepted"] is True
assert result["correctness"]["passed"] is True
PY
test "$(git -C "$repo" rev-parse HEAD)" = "$candidate_ref"
echo 'paired lifecycle fixture: PASS'
