# FTS aux reuse SQL probe

This developer/CI diagnostic checks the proposed domain-to-docword physical
reuse contract without modifying the benchmark, scorer, server configuration,
or server lifecycle.

It creates a randomly named owned database on a localhost seekdb, builds normal
and partitioned IK (`smart` and `max_word`) plus BENG full-text indexes, resolves
each base table's domain/docword siblings through `oceanbase.__all_table`, and
directly compares the complete `(word, doc_id, word_count, doc_length)`
multisets.  It repeats the comparison after concurrent insert/update/delete.
Words and document IDs are compared as binary hex, and Python `Counter` preserves
duplicate multiplicity in both difference directions.

The probe also attempts to observe the transient domain-AVAILABLE / docword-not-
AVAILABLE state while the first index is built.  It issues insert/update/delete
in that window and only records overlap when the catalog remains half-ready after
the DML completes.  Both `EXPLAIN MATCH` and `MATCH` must also be rejected while
that state remains stable.  If either window is not observed, or catalog/hidden-
index direct-select privileges are missing, the result is
`COVERAGE_BOUNDARY` (exit 3), never PASS. This SQL-only probe does not restart
the server. The separate `fts_aux_reuse_long_tx.py` checks a real persistent
transaction and reports either the observed pre-task base-lock barrier or the
first same-base create-index child barrier. The pre-task case requires new,
trace-bound lock conflicts after its log cursor, a continuously empty successful
task catalog, a visible owned CREATE, and a second transaction proof immediately
before COMMIT. Both normal and partitioned cases retain all post-COMMIT checks.
It does not claim to isolate the docword-specific barrier.

The separate CI-only `fts_aux_reuse_recovery.py` checks normal and partitioned
recovery during a persisted docword-copy snapshot, using the same binary, data
directory and runtime parameters. It also checks owned table-drop cleanup. It
requires exact instance marker, process identity and binary hash checks before
signalling an owned process. Ordinary recovery requires the restored physical
source identity and either a fresh source/target-bound reorder or a complete
same-task checkpoint reconciliation chain. The latter requires completed
destination checksums, no old inner session, no new inner SQL, a successful
completion update and the matching checksum-validation transition; it reports
that no rescan occurred. Both modes retain tuple equality, mutation oracles,
and task/snapshot cleanup. Missing or contradictory evidence cannot pass.
Normal primary-key tables exercise domain reuse. Partitioned tables explicitly
exercise the legacy base-source fallback needed for partition-key materialization,
report `optimized=false`, and require base plus target snapshot holds. They are
not reported as partitioned physical-reuse coverage.
Concurrent source DROP may validly finish after CREATE succeeds. That observation
requires complete family/task/snapshot cleanup and reports automatic cancellation
as unobserved. A separate `client_cancel_then_source_drop` case uses the supported
`KILL QUERY` path on the uniquely identified owned CREATE session. It requires
error 1317, matching server cancellation and parent/child cancellation failures,
then physical DROP and zero residual state. It rejects a caller interruption
whose background task succeeds. This case never claims automatic DROP cancellation.
Only the DROP session disables its recyclebin; global settings are unchanged.
Build-window and post-build DML use explicit phases with distinct owned insert IDs,
seed-row deletes, update targets, and update bodies so the second phase cannot
accidentally replay or conflict with the first.
Each insert, update, and delete also has a globally distinct ASCII sentinel.  After
the applicable build finishes, the probe checks exact base rows and independent
`MATCH` expected IDs; therefore two mutually equal but stale aux tables cannot pass.
Any issued DML failure is `FAIL`, while an unobserved timing window alone is a
`COVERAGE_BOUNDARY`.  Cleanup failure always changes the final result to `FAIL`
and retains the pre-cleanup status as `prior_status`.

Example:

```sh
python3 tools/build-runtime/fts-aux-reuse/fts_aux_reuse_probe.py \
  --obclient /path/to/obclient --port 2881 \
  --output /tmp/fts-aux-reuse.json
```

Unit tests do not claim server correctness:

```sh
python3 -m unittest discover -s tools/build-runtime/fts-aux-reuse -p 'test_*.py' -v
```

The diagnostic workflow's `check_fts_aux_reuse` option runs all three probes in
sequence after the unchanged benchmark and ordinary correctness suite. It is
default-off, source-only and incompatible with profiling and paired runs.
An unobserved required window is a coverage boundary and fails the optional
runtime gate. Production runtime evidence remains required before claiming any
of these scenarios passed.
The source-only workflow runs the original FTS mysqltests after a successful
release build even if this optional probe fails. Both results still participate
independently in the final workflow failure status.

One old interface limitation has a separate scoped result: user direct SELECT
on partitioned hidden aux tables resolves the inherited partition expression
`id` although the physical aux has only the four FTS fields. The probe records
all SQL, catalog/schema facts and errors. It may classify only the explicitly
allowed legacy-base partition case when both aux sides have complete catalog
partition names, all four required fields but no `id`, and direct/global COUNT/
explicit-partition COUNT/projection all fail with the same known 1054 boundary.
An explicit quoted `id` is accepted as named evidence. When the server emits
only the complete generic `Unknown column` message, the four actual message
hashes must match and be recomputed successfully, the physical schema must be
exactly the four fields, and the reviewed resolver source file must match its
pinned hash. That report states `error_identifies_column=false`: `id` is inferred
from the live schema and unchanged resolver order, not quoted from the server.
Any resolver source change invalidates this generic inference until reviewed.
That result leaves physical tuple equality unverified (`passed=null`).

`SCOPED_PASS` means the ordinary physical comparisons and every required public
mutation/routing/EXPLAIN and lifecycle check passed, while this known legacy
physical-introspection boundary remains. It never means full physical tuple
coverage. Ordinary optimized-path boundaries, other error codes or columns,
incomplete schema evidence, failed public queries or failed cleanup cannot
produce `SCOPED_PASS`. The production benchmark, scorer and paired gate are
unchanged.
