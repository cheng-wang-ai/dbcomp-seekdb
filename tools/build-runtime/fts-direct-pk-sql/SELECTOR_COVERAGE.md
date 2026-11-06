# Hidden-PK and fallback SQL controls

Status: helper and runner integration with offline tests; no live database
execution yet. The runner invokes it only in direct mode, after the fixed timed
workload and five existing probes, before the mixed-spill restart. It does not
activate any product selector or change the frozen benchmark. A failure stops
the later spill probe and retains the runner's isolated-instance cleanup.

The owned fixture database contains six separate tables:

| Fixture | Index creation | Required persisted family |
| --- | --- | --- |
| No declared primary key | Standalone after three inserted rows | `hidden_increment` |
| Two-column primary key | Standalone after three inserted rows | `sequence` |
| VARCHAR primary key | Standalone after three inserted rows | `sequence` |
| HASH-partitioned BIGINT primary key | Standalone after three inserted rows | `sequence` |
| BIGINT primary key | ALTER after three inserted rows | `sequence` |
| BIGINT primary key | Inline before inserting rows | `sequence` |

The catalog resolver validates the actual base/aux identities, fulltext source
expression, inverse/docword ordering and mapping presence. Hidden increment
uses persisted column ID 1 and UInt64, linked to the actual hidden
`__pk_increment` primary key. Only sequence families may use a valid composite
base primary key and require the available mapping pair. Visible fixture `id`
values are independent result labels; they are not the hidden storage key.

Each table checks all visible rows and a hinted natural-language MATCH query
against independently computed membership. The exact query is bracketed by
EXPLAIN, whose selected FTS scan and expression must match. Scores must be
finite and positive; no independently computed numeric BM25 or ranking claim
is made. The table is then updated, one row deleted and a new row inserted.
Both semantic checks and catalog inspection repeat, requiring unchanged family
identities and correct new membership.

An explicitly nullable PRIMARY KEY is a rejection control. The probe requires
the source-mapped MySQL error 1171 and checks that no table remained in the
catalog. It never labels this as a persisted nullable-PK fallback.

All raw SQL, returned rows, errors, partial table progress, selected plans and
catalog snapshots are retained. The main phase uses one 540-second default
deadline and at most 160 SQL calls; successful execution requires 134 calls.
Exact-owned-database cleanup has an independent 30-second deadline. A failed
or unacknowledged CREATE DATABASE does not authorize dropping that name.
Transport/deadline failures and readable contradictions are FAIL; unsupported
plan/catalog shapes remain explicit COVERAGE_BOUNDARY. Cleanup failure
overrides any otherwise successful or bounded result.

For a later isolated run, wrap this command in a 600-second deadline with a
15-second kill grace period:

```sh
python3 tools/build-runtime/fts-direct-pk-sql/selector_coverage_probe.py \
  --obclient /absolute/path/to/obclient --port 10100 \
  --overall-timeout 540 --output /absolute/path/to/selector-coverage.json
```

These controls do not prove signed/unsigned activation, encoded key bytes,
empty-task durability, restart/fault cuts, compaction/GC or performance. Those
remain separate activation gates. The unit tests are synthetic harness tests,
not live SQL evidence.
