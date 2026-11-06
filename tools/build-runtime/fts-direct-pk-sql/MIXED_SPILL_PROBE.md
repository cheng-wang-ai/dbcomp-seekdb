# Mixed native/sequence FTS spill probe

Status: **helper and mock tests only; no live SQL or spill has been executed by
this change**.

The runtime runner invokes this gate only with `CHECK_FTS_DIRECT_PK_SQL=1`
and `FTS_DIRECT_PK_EXPECTED_MODE=direct`. After the unchanged fixed timed
workload and existing correctness probes, it preserves a bounded copy of the
first process's logs, stops the owned instance with `--require-match`, then
restarts the same binary/data directory/port with the original parameters plus
`enable_async_syslog=false`. The initial benchmark startup is unchanged.

The probe independently requires `enable_async_syslog=False` (or equivalent
`OFF`/`0`) before any database creation or mutation. The restart and probe have
separate logs and external deadlines. The runner allows 480 seconds for the
main probe, leaving room under its 600-second wrapper for two 30-second restore
attempts and 30-second owned-database cleanup. Its EXIT trap collects evidence
and destroys the isolated instance on success or failure. Legacy mode does
not restart or invoke this gate.

This integration is shell-fixture tested; an activated live CI run is still
required before claiming mixed-family spill coverage.

## Positive claim

A `SCOPED_PASS` requires all of the following in one owned single-observer
instance:

- the source checkout HEAD equals `--source-sha`, the running process is the
  exact executable/cwd/port recorded by the existing `.sdb-instance` marker,
  the executable is an ELF whose SHA-256 and inode identity remain stable, and
  `@@version_comment` contains the same full source SHA; the runner's local
  `enable_async_syslog` value must also prove synchronous logging;
- the fixture creates standalone `fta(a)` first and only then adds legacy
  `ftb(b)` through `ALTER TABLE`; the complete catalog resolver positively
  identifies `fta` as native signed, `ftb` as sequence, and exactly one local
  mapping pair;
- the exact mixed ES target has no `ORDER BY`, `DISTINCT`, grouping, window or
  `LIMIT`, no visible plan `SORT`, and the selected FTS operator reports the
  effective `rowset=4` requested by `OPT_PARAM('ROWSETS_MAX_ROWS',4)`;
- independent single-family ES references determine the complete expected PK
  and exact finite `Decimal` score map; the target returns between 5 and 999
  rows, and client-derived rank is score descending then PK ascending;
- event-off and injected executions use byte-identical target SQL and the same
  selected-plan fingerprint, with exact PK/score/rank equality;
- the injected target is followed immediately, in the same persistent client
  write, by `SELECT 'mixed_spill_trace_v1',last_trace_id()`. The existing
  Session sentinel is emitted only after that statement;
- the exact injected trace has at least one `dump sort file` record with
  `rows>0` in the owned instance's main observer-log interval. The gate does
  not require both internal children to spill.

Readable but malformed or contradictory catalog, plan, result, event, or log
data is `FAIL`. Only an actually unavailable catalog/tracepoint/plan/log
capability is `COVERAGE_BOUNDARY`.

## Global-state and evidence safety

Before mutation the probe records the exact local `syslog_level` and all event
246 mutable fields (`frequency`, stored negative `error_code`, `occur`, and
`match`). It verifies TRACE, verifies the all-zero baseline event, then verifies
the injected `-1/1/0/0` state. Event state is restored before log level and both
are re-read for exact equality before any post-run EXPLAIN. A failed first
restore is retained as the ordered `initial` attempt and retried in the
unconditional cleanup path as `retry`. `final_restored` separately records the
last attempt's verdict and `final_state` retains its independently re-read event
and syslog values; an initial failure keeps the run `FAIL` even when the retry
succeeds.

The log reader accepts only regular non-symlink `seekdb.log*` files below the
qualified base directory, excludes `.wf`, holds original file descriptors
across rotation, reads new inodes from offset zero, and fails closed on
truncation, compression, missing inventory, more than eight unique inode
identities across the union of initial and post-query inventories, or more than
32 MiB of interval data.

The main phase is capped at 80 SQL calls and has one monotonic deadline.
Restoration and exact-owned-database cleanup receive independent deadlines.
Partial raw plans, results, catalog rows, trace IDs, and restoration/cleanup
outcomes remain in the JSON report.

## Invocation candidate

Use only an instance created by the existing isolated runtime runner:

```sh
python3 tools/build-runtime/fts-direct-pk-sql/mixed_spill_probe.py \
  --obclient /absolute/path/to/obclient \
  --binary /absolute/path/to/seekdb \
  --base-dir "$RUNNER_TEMP/seekdb-direct-runtime/fts-instance" \
  --runner-temp "$RUNNER_TEMP" \
  --source-root /absolute/path/to/exact/source \
  --source-sha 0123456789abcdef0123456789abcdef01234567 \
  --port 2881 \
  --output /absolute/path/to/mixed-spill.json
```

The source SHA above is a placeholder, not a tested revision.

Run the mock-only suite with:

```sh
python3 -m unittest -v \
  tools/build-runtime/fts-direct-pk-sql/test_mixed_spill_probe.py
```

These tests exercise framing, trace rejection, visible-sort and rowset gates,
score/rank mismatch, log rotation/truncation, exact event restoration SQL, and
restore failure. They are not runtime spill evidence.
