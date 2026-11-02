#!/usr/bin/env bash

set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
fixture_dir="$script_dir/tests/fixtures/runtime-log-capture"
runner="$script_dir/run-selected-mysqltests.py"
test_root="$(mktemp -d /tmp/runtime-log-capture-test.XXXXXX)"
trap 'rm -rf "$test_root"' EXIT

set +e
FAKE_SQL_CAPTURE="$test_root/sql-fail.txt" python3 "$runner" \
  --runner "$fixture_dir/fake_runner.py" --suite ai_column -- \
  --mode fail-twice --base-dir "$test_root/instance-fail" \
  --work-dir "$test_root/work-fail" --obclient "$fixture_dir/fake_obclient.py"
fail_status=$?
FAKE_SQL_CAPTURE="$test_root/sql-interrupt.txt" python3 "$runner" \
  --runner "$fixture_dir/fake_runner.py" --suite ai_column -- \
  --mode interrupt --base-dir "$test_root/instance-interrupt" \
  --work-dir "$test_root/work-interrupt" --obclient "$fixture_dir/fake_obclient.py" \
  >/dev/null 2>&1
interrupt_status=$?
RUN_AI_CONCURRENCY_CHECK=1 \
FAKE_SQL_CAPTURE="$test_root/sql-ai-interrupt.txt" python3 "$runner" \
  --runner "$fixture_dir/fake_runner.py" --suite ai_function -- \
  --mode interrupt --base-dir "$test_root/instance-ai-interrupt" \
  --work-dir "$test_root/work-ai-interrupt" --obclient "$fixture_dir/fake_obclient.py" \
  >/dev/null 2>&1
ai_interrupt_status=$?
FAKE_SQL_CAPTURE="$test_root/sql-non-ai.txt" python3 "$runner" \
  --runner "$fixture_dir/fake_runner.py" --suite basic -- \
  --mode interrupt --base-dir "$test_root/instance-non-ai" \
  --work-dir "$test_root/work-non-ai" --obclient "$fixture_dir/fake_obclient.py" \
  >/dev/null 2>&1
non_ai_status=$?
set -e

test "$fail_status" -eq 1
test "$interrupt_status" -eq 130
test "$ai_interrupt_status" -eq 130
test "$non_ai_status" -eq 130
evidence="$test_root/work-fail/attempt_evidence/ai_column.fixture/first_nonzero"
test -f "$test_root/work-fail/official-finally-ran"
test -f "$test_root/work-interrupt/official-finally-ran"
test ! -e "$test_root/instance-fail"
test ! -e "$test_root/instance-interrupt"
test ! -e "$test_root/instance-ai-interrupt"
test ! -e "$test_root/instance-non-ai"
test "$(cat "$test_root/work-ai-interrupt/ai-concurrency-status.txt")" = not_run
grep -q 'WARN only-on-destroy' "$evidence/post_stop_logs/log__seekdb.log"
! grep -R -q 'attempt=2' "$evidence"
test "$(find "$evidence/pre_stop_logs" -type f | wc -l)" -eq 5
test "$(find "$evidence/post_stop_logs" -type f ! -name manifest.txt | wc -l)" -eq 5
test ! -e "$evidence/pre_stop_logs/log__seekdb.log.3"
test ! -e "$evidence/post_stop_logs/log__seekdb.log.3"
grep -q 'inventory family=warning source=log/seekdb.log.wf' \
  "$evidence/post_stop_logs/manifest.txt"
grep -q 'comm=OB_PLOG' "$evidence/process-threads.txt"
grep -q 'target=log/seekdb.log' "$evidence/process-log-fds.txt"
! grep -q 'external\|secret' "$evidence/process-log-fds.txt"
grep -q 'enable_async_syslog=false' "$test_root/work-fail/start-arguments.txt"
grep -q 'syslog_level=WDIAG' "$test_root/work-fail/start-arguments.txt"
grep -q '^--log-level$' "$test_root/work-fail/start-arguments.txt"
grep -q '^WDIAG$' "$test_root/work-fail/start-arguments.txt"
grep -q '/\.github/script/seekdb/sdb.py$' "$test_root/work-fail/start-sdb-script.txt"
test "$(cat "$test_root/work-non-ai/start-sdb-script.txt")" = fake-sdb.py
! grep -q '^--log-level$' "$test_root/work-non-ai/start-arguments.txt"
grep -q 'syslog_level=WARN' "$test_root/work-non-ai/start-arguments.txt"
python3 - "$test_root/work-fail/current-case.json" \
  "$test_root/work-interrupt/current-case.json" <<'PY'
import json
import sys

failed = json.load(open(sys.argv[1], encoding="utf-8"))
interrupted = json.load(open(sys.argv[2], encoding="utf-8"))
assert failed["name"] == "ai_column.fixture"
assert failed["attempt"] == 2
assert failed["status"] == "failed"
assert isinstance(failed["start_time_unix"], float)
assert interrupted["attempt"] == 1
assert interrupted["status"] == "interrupted"
PY
grep -q '^exit=0$' "$test_root/work-fail/runtime-log-parameters.txt"
grep -q 'enable_async_syslog' "$test_root/sql-fail.txt"

echo 'runtime log capture fixture: PASS'
