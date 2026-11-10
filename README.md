# MiniVectorDB (OceanBase additional round)

A from-scratch, single-process vector database in C++17 for the
`2026-competition-round2` SQL subset.  It uses only the C++ standard library
and POSIX file system calls; there is no SQLite/RocksDB/Faiss/HNSWlib
dependency and no network listener.

The transport is the current `STDIO_PROTOCOL.md` JSON Lines protocol:

1. open/recover the data directory and print exactly `{"type":"ready"}`;
2. read one JSON object per stdin line and execute its `sql`;
3. print one JSON response per request, immediately flushed;
4. roll back an uncommitted transaction and exit 0 on `shutdown`.

The data directory defaults to `/data` and can be overridden with
`--data-dir PATH` (the local self-test driver uses that option).  All
persistent files are inside the data directory, so the root file system may be
read-only.

## Build

Requirements: a C++17 compiler (`g++` 13 in the supplied Dockerfile) and
GNU make.  No packages or external libraries are fetched.

```bash
make -j1
./build/minivectordb --data-dir "$PWD/.validation/manual-data"
```

The Dockerfile builds from a digest-pinned Ubuntu 24.04 stage with the pinned
`g++-13` package, then copies a statically linked binary into a `scratch`
runtime image.  `.dockerignore` keeps build outputs and test data out of the
build context.  The entry point is `/app/minivectordb --data-dir /data`.  The
image opens no ports and is intended to be started with `docker run -i
--read-only --mount type=bind,src=<host-data>,dst=/data <image>`.  Docker
builds and runs are left to the supervisor.

## Supported SQL

```text
CREATE TABLE name (column definition, ...);
CREATE TABLE [IF NOT EXISTS] name (...);
CREATE VECTOR INDEX index_name ON table_name(vector_column);
INSERT INTO table [(column, ...)] VALUES (row), ...;
SELECT projection FROM table [WHERE condition] [ORDER BY column [ASC|DESC], ...] [LIMIT n];
UPDATE table SET column = literal, ... [WHERE condition];
DELETE FROM table [WHERE condition];
BEGIN; COMMIT; ROLLBACK;          -- START TRANSACTION is also accepted
```

Column types are `BIGINT`, `VARCHAR(n)` and `VECTOR(n)`.  A table has exactly
one `BIGINT` primary key and at most one vector column.  `PRIMARY KEY` may be
inline or a table constraint.

- Projections: `*`, scalar columns, and
  `L2_DISTANCE(vector_column, '[..]') [AS alias]`; vector literals are strings.
- Conditions: one column compared with one literal, joined with `AND`;
  parentheses are accepted.  Operators are `=`, `<`, `<=`, `>`, `>=` (and
  `!=`/`<>` are handled as a strict extension).
- `ORDER BY` supports aliases and table columns, multiple keys, and `DESC`.
  Ties always use ascending primary key, including distance ties.
- `LIMIT` is applied after filtering and ordering.  A vector TopK query first
  filters the visible set, then computes distances, then applies the limit.
- Strings are UTF-8; `VARCHAR(n)` counts Unicode code points and comparisons
  use code-point order without locale collation.
- `BIGINT` is a full signed 64-bit integer end to end.  JSON request IDs are
  echoed as their original JSON token (including integer precision and type).
- Vectors are converted to finite IEEE-754 float32 on input.  NaN, Infinity,
  dimension mismatches and float32 overflow are rejected.  Distances are
  computed from the stored float32 values in double precision and serialized
  only when finite.
- `ann` and `exact` are both accepted.  Queries always have exact semantics in
  this implementation; after a vector index is created, `ann` mode uses the
  same filtered streaming scan, which trivially satisfies recall but does not
  provide an approximate-access speedup.

Unsupported features return an error rather than being ignored or silently
reinterpreted: `NULL`, `JOIN`, aggregates, subqueries, `ALTER`, `DROP`,
foreign keys, nested transactions, primary-key updates, multiple SQL
statements per request, and arbitrary table qualifiers.  DDL inside an
explicit transaction is rejected (rather than implicitly committing or
rolling it back).  Errors have a non-empty `error.code`; the process keeps
running after an expected SQL error.

## Storage and transaction design

The implementation keeps only compact directory metadata and a bounded
immutable-offset row cache in memory; it does not keep an unbounded table
snapshot.

### Append-only transactional log

All persistent state is one append-only file, `minivectordb.log`, in the data
directory:

```text
record := magic(4) | type(4) | txid(8) | payload_len(4) | crc32(4) | payload
types  := table | vector-index | row-put | row-delete | commit
```

- A table record stores the table definition, including every column type,
  parameter and the primary-key/vector-column position.
- A row-put payload stores `(table_id, primary_key)` plus the non-key column
  values.  `VARCHAR` values are length-prefixed UTF-8 and vector values are
  raw little-endian float32 values.
- A transaction is a sequence of records with the same `txid`, followed by a
  commit record.  All records of an explicit `COMMIT` (across all tables) are
  one framed transaction.  Autocommit statements use the same mechanism.
- Each record has its own CRC32.  Recovery validates records sequentially.
  A torn or partial record, or any complete records after the last commit
  marker, are truncated to the end of the last commit.  Truncation is
  idempotent, so killing recovery and restarting cannot expose a partial
  transaction or remove an earlier committed prefix.
- After writing the commit marker, the process calls `fsync` on the log file
  (and fsyncs the data directory when the file is created or truncated) before
  it applies the changes in memory and sends the success response.  Thus a
  response implies durability; an interrupted commit without a response may
  be complete or absent, but is never partially applied.
- If a partial append fails, both the `ftruncate` cleanup and its `fsync` must
  be confirmed.  If either cleanup step fails, the handle is permanently
  poisoned/closed so a later transaction cannot reuse the txid and make an
  orphaned tail visible during recovery.

### In-memory index, not an in-memory table

Each table keeps a compact directory:

```text
primary key -> current row-file offset
live (primary key, offset) references, used for streaming scans
```

Rows and vectors are read from the log one record at a time during scans, with
a disk fallback for every read.  A small LRU row cache is keyed by the
immutable log offset:

- limit: 32 MiB of conservatively estimated cache memory;
- a single row estimated above 1 MiB is never cached;
- the estimate includes the entry object, map/list/allocator overhead and all
  string/vector/value capacities, not just payload bytes;
- the primary-key-to-offset visibility check runs before the cache, so an old
  offset can never answer for a newer visible version;
- update/delete erase the previous live offset's cache entry, oversized rows
  bypass the cache, and the cache is cleared on recovery, WAL cleanup failure,
  truncation and close.

Stale offset references left by updates/deletes are periodically compacted to
roughly twice the live row count (plus a constant), which bounds index growth.
Queries with `ORDER BY ... LIMIT` use a bounded top-K heap rather than
materializing the whole table.  A query without `ORDER BY` streams until its
`LIMIT`, or materializes only the result rows when no limit is present.  A
transaction keeps its uncommitted write set in memory so readers can see their
own writes; committed rows stay on disk.  The cache is a performance
hypothesis and is not claimed to be faster until the paired benchmark has
actually run under the supervisor's resource gate.

### Recovery and ready

On startup the process locks the log, validates/replays the committed prefix,
rebuilds every table directory and vector-index catalog entry, and only then
prints the ready handshake.  There is no separate vector index structure in
this version: index metadata is persisted and replayed, while TopK queries
scan the current visible records exactly.  Consequently index insert/update/
delete maintenance and transaction rollback are automatically consistent with
the record log.

## Tests and validation

> **Current cache-validation status.** The supervisor opened the host gate for
> a bounded validation window.  A fixed baseline was rebuilt from a copied,
> untouched `b6675ae` source tree and the current candidate was built with the
> same `g++ 13.3.0`, C++17 `-O2 -Wall -Wextra -Wpedantic`, one make job.  The
> candidate passed the frozen handshake and all 20 public cases, the 19-test
> independent suite, and all 5 cache tests including the ~36 MB forced-eviction
> test.  One serial full local A1/B/A2 benchmark completed with 2.80% A1/A2
> drift and was classified as a valid local measurement.  See
> `.validation/PERFORMANCE_CACHE_VALIDATION.json` and the run logs for exact
> commands, hashes, result equality checks and raw timings.  These are local
> native measurements, not Docker/formal/cgroup results.

The frozen upstream inputs (`mysqltest/`, `protocol_check/`,
`STDIO_PROTOCOL.md`, `.github/`) are not modified.  Independent black-box
tests live in `tests/run_tests.py` and use only the JSONL process interface.

Public cases (all 20) run against a local process with a temporary database
under this checkout:

```bash
mkdir -p .validation/tmp-open
TMPDIR="$PWD/.validation/tmp-open" python3 protocol_check/run.py \
  --command '["'"$PWD"'/.validation/perf-build/candidate/minivectordb","--data-dir","{data_dir}"]' \
  --handshake-only --output .validation/protocol-handshake-cache-candidate
TMPDIR="$PWD/.validation/tmp-open" python3 protocol_check/run.py \
  --command '["'"$PWD"'/.validation/perf-build/candidate/minivectordb","--data-dir","{data_dir}"]' \
  --output .validation/protocol-public-cache-candidate
python3 tests/run_tests.py \
  --binary .validation/perf-build/candidate/minivectordb \
  --work-dir .validation/tests-cache-open
```

The independent suite covers protocol IDs and active ready, BIGINT min/max and
overflow, Unicode length/order, float32 storage/overflow/NaN/Infinity,
dimension errors, multi-row insert atomicity, duplicate keys, atomic failed
UPDATE, transaction continuation after a failed statement, commit/rollback
read-your-writes, multi-table commit, shutdown rollback, SIGKILL of committed
and uncommitted work, SIGKILL during a large commit (all-or-nothing), torn log
tails and repeated recovery, filtered/ties TopK, vector-index maintenance
through update/delete/insert and rollback, a larger streaming scan, the
4096-column boundary, and a focused WAL-cleanup fault injection (a tiny
`LD_PRELOAD` shim makes the commit `fsync` and cleanup `ftruncate` fail; the
next request must observe the poisoned handle, and a restart must remain
all-or-nothing).  The fault-injection test is skipped only for sanitizer
binaries because preloading changes the ASAN runtime order.  Results are
written to the requested work directory as `summary.json`; each test's stderr
is kept in its test directory.

### Performance cache and paired benchmark validation

The cache-specific suite and the stdlib-only paired benchmark were executed in
the approved window.  Exact commands, exit codes, hashes and logs are in
`.validation/PERFORMANCE_CACHE_VALIDATION.json`; the main runs were:

```bash
python3 tests/cache_tests.py \
  --binary .validation/perf-build/candidate/minivectordb \
  --work-dir .validation/cache-tests-open --include-slow
python3 tests/benchmark_vector.py \
  .validation/perf-build/baseline-src/build/minivectordb \
  .validation/perf-build/candidate/minivectordb \
  --work-dir .validation/benchmark-vector-cache-open-001
```

The single local A1/B/A2 run used 10,000 x 128-dimension float32 rows, 100 rows per
autocommit INSERT, 1,000 TopK queries (half filtered, K=10), fixed
seed, and one serial run per binary.  Totals include the database request and
JSON response handling, not Python validation/truth computation:

| run | query total | median query | p95 query |
| --- | ---: | ---: | ---: |
| A1 baseline | 24.985 s | 23.547 ms | 35.938 ms |
| B candidate | 5.242 s | 5.284 ms | 7.168 ms |
| A2 baseline | 24.285 s | 23.617 ms | 29.874 ms |

- A1/A2 drift: **2.80%** (limit 5%, so the local measurement is not rejected).
- Candidate vs A1: **-79.02%** query total, 4.77x.
- Candidate vs A2: **-78.41%** query total, 4.63x.
- All 1,000 results equal across A1/B/A2; the 5 independent Python float32
  brute-force TopK cross-checks passed.
- Process-only `VmHWM` diagnostic: A1 5,704 KiB, B 13,416 KiB, A2 5,664 KiB.
  This is **not** cgroup `memory.peak`/`io.stat`; no official E/rank/score.

The candidate improved in this one local comparison. The supervisor subsequently
built the actual static Docker image and verified its nine source files match
the candidate. Docker handshake and all 20 public cases passed. An independent
reference model passed 368 requests including 300 random CRUD operations and
two SIGKILLs. A native 96 MiB RLIMIT_AS check passed with 57,000 rows and
236,224,160 bytes of persisted data, including SIGKILL and repeat recovery;
peak process VmHWM was 40,050,688 bytes. This excludes cgroup page-cache
accounting. Committed actual evidence is in `agent/VALIDATION_CACHE_V2.json`;
`agent/conversation.json` keeps human, agent and tool contributions separate.
Formal evaluation remains pending.

The benchmark defaults to 10,000 rows, 128 dimensions, 100 rows per autocommit
INSERT, 1,000 TopK queries (half filtered, K=10), and serial A1/B/A2 runs in
fresh data directories.  It records exact query/load requests, per-query
durations, binary SHA-256 and source identity, validates every result, and uses
an independent Python float32 brute-force cross-check for a small subset.
`--smoke` provides a smaller plumbing run.  The report is a local timing and
process-diagnostics result only; it is not cgroup `memory.peak`/`io.stat`, an
official E, a rank, or a score.

## Source layout

| Path | Purpose |
| --- | --- |
| `src/main.cpp` | JSONL request loop, ready/shutdown, response serialization |
| `src/json.{h,cpp}` | strict JSON parser (preserves raw request IDs), JSON writer |
| `src/sql.{h,cpp}` | SQL tokenizer/parser and AST |
| `src/db.{h,cpp}` | log format, recovery, tables, transactions, query execution |
| `src/util.{h,cpp}` | CRC32, UTF-8 helpers, float32/vector parsing, binary encoding |
| `tests/run_tests.py` | independent black-box regression suite |
| `tests/cache_tests.py` | targeted cache visibility/eviction/SIGKILL regressions |
| `tests/benchmark_vector.py` | local paired A1/B/A2 TopK timing harness (stdlib only) |
| `tests/fault_inject.c` | test-only LD_PRELOAD fault shim for WAL cleanup |
| `Makefile`, `Dockerfile` | local build and container build |

## Known limitations

- The implementation is intentionally single-process/single-client; there is
  no concurrency control or network server.
- There is no approximate vector index.  `ann` mode is exact scanning with the
  correct filter/visibility semantics, not a performance-optimized ANN.
- The log is append-only and is not compacted.  Repeated rewrites grow disk
  usage; recovery time is proportional to the committed log length.  The
  primary-key/offset directory is compact but lives in memory.
- The 32 MiB LRU row cache is per process, starts cold and is not persisted.
  One local A1/B/A2 run measured a ~79% lower query total for this candidate,
  with process-only `VmHWM` rising from 5,704 KiB to 13,416 KiB.  This is a
  single local timing diagnostic, not an official performance result, and it
  does not establish hidden-case behavior or a formal E/rank/score.
- No fresh sanitizer run was performed for the cache candidate. Formal
  cgroup accounting, hidden-test admission and official performance results
  remain unavailable; the earlier baseline submission is still queued.
- `tests/benchmark_vector.py` is a local non-official A1/B/A2 timing harness.
  It records process RSS/`/proc` diagnostics only, not cgroup
  `memory.peak`/`io.stat`; it does not produce official E, rank or scores.
- An explicit transaction's uncommitted write set (including vector values)
  is held in memory.  Very large explicit transactions can therefore be
  memory-heavy even though committed tables are streamed from disk.
- DDL inside an explicit transaction, primary-key updates, `NULL`, joins,
  aggregates, subqueries and `ALTER` are rejected as unsupported.
- Tables are limited to 4096 columns, consistently enforced before commit and
  during recovery.
- Public tests passing is local functional evidence only; it does not
  establish formal admission, hidden-case coverage, or a performance score.

## Design/verification note

This file is the implementation and validation record.  The supervisor owns
Git commits, remote publication, Docker execution, and formal submissions.
