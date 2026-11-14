# MiniVectorDB (OceanBase additional round)

Current local performance entry point: `python3 tests/local_performance.py --image <image> --output <fresh-directory>`.
See [local measurement rules and limitations](docs/LOCAL_PERFORMANCE.md).
Historical timing scripts and results below remain diagnostic records of their named snapshots.

> Current candidate: DSH23/24 implementation and DSH25 test-harness repair passed native, sanitizer and actual-production checks. Two independent recall seeds and all four predeclared A/B/A comparisons passed. Publication/formal results are tracked separately; no new formal score is claimed. Historical records below apply only to their named snapshots.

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
- `exact` keeps the ordered double-precision distance path. `ann` may use a
  budgeted in-memory IVF-Flat candidate index for an indexed vector column,
  outside explicit transactions, when a compact view has at least 1,024 rows.
  Selective equality-filter buckets (at most `max(1500, N/4)` rows), unsupported shapes and
  resource/quality failures use exact scanning. ANN candidates are reranked
  with the exact distance and signed primary-key tie order. See Stage2 below
  for validation status; approximate recall is measured separately.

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
- After writing the commit marker, the process calls `fdatasync` on the log file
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

- limit: 32 MiB of conservatively estimated full-row cache memory when no
  compact view exists (16 MiB while a compact view exists);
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

The subsequent v3 query-path candidate adds a narrow exact-result fast path for
one selected `L2_DISTANCE` output ordered ASC with `LIMIT`.  Both validated
modes (`exact` and `ann`) use it; `ann` still returns exact results.  The key
may optionally include the semantically redundant primary-key ASC key, whether
selected directly, projected under an alias, or hidden: distance ties already
fall back to signed 64-bit PK ascending.  The fast path performs the
primary-key/offset visibility check and filter first, computes only the
ordering distance for rows that cannot enter the bounded heap, and calls
`evaluate_output` (including any other distance/vector projections) only for
rows that can enter.  TopK reads use callback-local borrowed cache rows; the
reference is never retained after the callback and a miss decodes into a local
row before cache insertion.  DESC, non-redundant secondary ordering, no-limit
and all other shapes retain the general fallback.  This v3 source was later
compiled and correctness-tested under the bounded gate; no v3 performance
benchmark has been run.

The compact-v4 candidate adds a single-table, fast-path-only compact scan cache
for exactly the same eligible shape.  It stores contiguous little-endian
float32 ordering-vector values, signed PKs, current committed log offsets and
only the scalar predicate columns currently needed by the query (plus any
already-cached predicate columns retained for reuse).  Unused VARCHAR columns,
including long payloads, consume no compact space unless a predicate actually
requires them; eligibility is decided by actual string capacities and the
shared budget, not by a fixed declared-length cutoff. Compact can use at most
16 MiB; Stage1 limits the coexisting row LRU to 2 MiB while a compact view
exists or is building. The full 32 MiB row LRU is restored when no compact
view exists. New predicate
columns extend the compact scalar set in place.  Extension reserves the full
destination scalar-metadata capacity and accounts the actual destination
capacity growth before installing any column; a no-throw move static assertion
and a defensive partial-install catch clear the whole compact view rather than
retain unaccounted columns.  The old view is preserved when precheck/reserve
fails before metadata growth; otherwise it is cleared atomically.  The
shape-specific negative memo is fixed-size and written without allocation, so
allocation-failure fallback cannot throw while recording it.  The builder
streams `read_row_uncached`
with live-offset checks and holds only one decoded row, so it does not populate
the full-row LRU with every source row.  Once K winners exist, a candidate that
cannot beat the worst distance/PK key is rejected before any heap operation.
Cached scalar predicates are compared by const reference through the existing
Unicode comparator, and PK predicates use the full signed 64-bit key.

Direct PK/vector/needed-scalar/distance projections are materialized from the
compact view; any other projected columns are read from the existing
full-row/disk path, only for final winners.  Multiple distance outputs,
projected ordering vectors, aliases, hidden PK ordering and LIMIT remain exact.
Explicit transactions bypass the compact view entirely; committed writes,
same-PK reinsert, recovery, close, tail truncation and WAL cleanup/poison
invalidate it.  Pure row-LRU eviction/allocation failure never frees a compact
view.  Known storage/checksum errors clear/disable the compact view and
propagate.  Unsupported or over-budget vectors, filters and missing generations
fall back to the v3/general path.  No approximate recall relaxation
or query-answer cache is used.  The compact-v4 source was correctness-tested
under the bounded gate; its logical-pread check is not a timing, cgroup-I/O,
E, rank or score measurement.

### Recovery and ready

On startup the process locks the log, validates/replays the committed prefix,
rebuilds every table directory and vector-index catalog entry, and only then
prints the ready handshake. Vector-index metadata is persisted and replayed.
The derived ANN index is rebuilt lazily in memory and follows compact-cache
invalidation on committed writes, schema/catalog changes, recovery and close.
Explicit transactions use the exact visible-record path.

## Tests and validation

> **Historical cache-v2 validation (`54d4f812`).** The supervisor opened the host gate for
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
>
> **Historical TopK-v3 status.** The published baseline is `54d4f812...`; the
> working tree adds the exact-result ORDER BY/LIMIT specialization for both
> `exact` and `ann`, including the redundant PK ASC secondary key.  It was
> compiled under `nice 19` with a 512 MiB child virtual-memory limit and passed
> the frozen 20 public cases, 19-test independent suite, 5 cache tests
> (including forced eviction), and 3 TopK-v3 tests.  Focused ASAN/UBSAN runs
> passed 3/3 TopK-v3 tests and 4/4 cache tests (the LD_PRELOAD fault case is
> skipped for sanitizer binaries).  No v3 benchmark or timing was run.  See
> `.validation/TOPK_V3_VALIDATION.json` and
> `.validation/topk-v3-baseline/source-proof.json`.

The frozen upstream inputs (`mysqltest/`, `protocol_check/`,
`STDIO_PROTOCOL.md`, `.github/`) are not modified.  Independent black-box
tests live in `tests/run_tests.py`, `tests/cache_tests.py`,
`tests/topk_v3_tests.py` and `tests/compact_v4_tests.py` and use only the JSONL
process interface.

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

# TopK-v3 correctness run under the bounded 512 MiB test-child limit
python3 tests/topk_v3_tests.py \
  --binary .validation/topk-v3-release/minivectordb \
  --work-dir .validation/topk-v3-topk-tests --include-slow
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
The cache-v2 formal record later passed admission with E1249.927979; these local timings apply only to cache-v2.

The benchmark defaults to 10,000 rows, 128 dimensions, 100 rows per autocommit
INSERT, 1,000 TopK queries (half filtered, K=10), and serial A1/B/A2 runs in
fresh data directories.  It records exact query/load requests, per-query
durations, binary SHA-256 and source identity, validates every result, and uses
an independent Python float32 brute-force cross-check for a small subset.
`--smoke` provides a smaller plumbing run.  The report is a local timing and
process-diagnostics result only; it is not cgroup `memory.peak`/`io.stat`, an
official E, a rank, or a score.

### TopK v3 correctness validation

The v3 candidate was built into `.validation/topk-v3-release/minivectordb`
with `g++ 13.3.0`, C++17 `-O2 -Wall -Wextra -Wpedantic`, `-j1`, under
`nice 19` and a child `ulimit -v 524288`.  The binary SHA-256 is
`a0681af89f5786ae9ad1ebb7e96a37fe6dfe36071d6dc0a74cd1262a9f69e674`.

| Bounded correctness check | Result | Evidence |
| --- | ---: | --- |
| Frozen handshake | 1/1 PASS | `.validation/topk-v3-protocol-handshake/result.json` |
| Frozen public cases | 20/20 PASS | `.validation/topk-v3-protocol-public/result.json` |
| `tests/run_tests.py` | 19/19 PASS | `.validation/topk-v3-tests/summary.json` |
| `tests/cache_tests.py --include-slow` | 5/5 PASS | `.validation/topk-v3-cache-tests/summary.json` |
| `tests/topk_v3_tests.py --include-slow` | 3/3 PASS | `.validation/topk-v3-topk-tests/summary.json` |
| ASAN/UBSAN TopK-v3 | 3/3 PASS | `.validation/topk-v3-asan-topk-tests/summary.json` |
| ASAN/UBSAN cache | 4/4 PASS (fault test skipped) | `.validation/topk-v3-asan-cache-tests/summary.json` |

The ASAN/UBSAN build used `-O1 -g -fsanitize=address,undefined
-fno-omit-frame-pointer` under the same compile-time 512 MiB child limit; the
sanitizer test runs deliberately had no virtual-memory limit and used
`ASAN_OPTIONS=quarantine_size_mb=16:detect_leaks=1`.  Exact commands, codes,
compiler identity, source/binary hashes, logs and gaps are recorded in
`.validation/TOPK_V3_VALIDATION.json`.  No benchmark or timing claim is made.

The supervisor subsequently built the static Docker image and verified all nine
source files match the candidate. The image passed the frozen handshake and
20 public cases, plus an independent 368-request reference model with 300
random CRUD operations and two SIGKILLs. A separate borrowed-row lifetime test
loaded 1,200 vector rows with 90,000-character payloads (108,065,855 bytes on
disk), kept early TopK winners while later rows evicted their cache entries,
and checked full string/vector projections in exact and ann modes. All 125
requests passed both with the image executable under a 96 MiB child address
limit and with ASAN/UBSAN (no address limit for shadow memory). These checks
are correctness evidence, not cgroup memory/I/O or performance results. Actual
records are committed in `agent/VALIDATION_TOPK_V3.json`.

### Compact v4-atomic correctness and logical-pread validation

The atomic compact-v4 release was built into
`.validation/compact-v4-atomic-release/minivectordb` with `g++ 13.3.0`, C++17
`-O2 -Wall -Wextra -Wpedantic`, `-j1`, under `nice 19` and a child
`ulimit -v 524288`.  Binary SHA-256 is
`f9a671847638a8437985c7e6d9cacfa559fabd013cea1f61c6c762423f3309b2`.
The clean baseline snapshot is `.validation/compact-v4-baseline/` at commit
`b97dc7bc179d79e8966797b8ccc48949b99e4ab4`; the separately labeled pre-atomic
draft snapshot is `.validation/compact-v4-before-atomic/` and is **not** equal
to that baseline.

| Bounded final check | Result | Evidence |
| --- | ---: | --- |
| Frozen handshake | 1/1 PASS | `.validation/compact-v4-atomic-final-handshake/result.json` |
| Frozen public cases | 20/20 PASS | `.validation/compact-v4-atomic-final-public/result.json` |
| `tests/run_tests.py` | 19/19 PASS | `.validation/compact-v4-atomic-final-legacy/summary.json` |
| `tests/cache_tests.py --include-slow` | 5/5 PASS | `.validation/compact-v4-atomic-final-cache/summary.json` |
| `tests/topk_v3_tests.py --include-slow` | 3/3 PASS | `.validation/compact-v4-atomic-final-topk/summary.json` |
| `tests/compact_v4_tests.py --include-slow` | 9/9 PASS | `.validation/compact-v4-atomic-final-compact/summary.json` |
| ASAN/UBSAN compact suite | 8/8 PASS (fault-injection test skipped) | `.validation/compact-v4-atomic-final-asan-tests/summary.json` |
| ASAN/UBSAN TopK-v3 suite | 3/3 PASS | `.validation/compact-v4-atomic-final-asan-topk/summary.json` |

The atomic ASAN/UBSAN binary SHA-256 is
`e0b1ce385bcad887a9974ad10f90a0822d222ae56b7babd63e42c929a4de1cb0`; it
was compiled under the 512 MiB child limit with `-O1 -g
-fno-var-tracking -fno-var-tracking-assignments
-fsanitize=address,undefined -fno-omit-frame-pointer`.  Sanitizer runtime tests
had no virtual-memory limit and used
`ASAN_OPTIONS=quarantine_size_mb=16:detect_leaks=1`.  The final atomic build
fits the 512 MiB compile limit; earlier pre-atomic sanitizer build failures are
preserved separately.

A separate `.validation/pread-layout-v4-atomic` controller reused the original
`LD_PRELOAD` read shim (`ef4786f...`), the same fixed 700 x 128 workload and
vector/query SHA-256 (`a21150c7...`), and four fresh one/two-query processes.
All independent float32 brute-force truth checks passed.  The narrow and wide
second-query increments were both **0 calls / 0 bytes**, compared with the old
H1 wide increment of **1,400 calls / 46,267,550 bytes**.  This is a logical
`pread` count only: not physical cgroup `io.stat`, wall time, E, rank or score.
The full commands, codes, hashes, limits, failure-atomicity reasoning and logs
are recorded in `.validation/COMPACT_V4_ATOMIC_VALIDATION.json`; the earlier
`.validation/COMPACT_V4_VALIDATION.json` is retained as pre-atomic historical
evidence.

The supervisor built the pinned static Docker image
`sha256:68662b8bf161854cc6e4aeb9a166fb3b80faae59d26eb0bf33b430bf3f3af98b`
and verified all nine source files against the current atomic candidate. The
image passed the original handshake and 20 public cases. Its exact executable
passed the independent 368-request model (300 random operations, 52 expected
errors, two SIGKILLs) and a 125-request projection-lifetime test with 1,200 wide
rows and 108,065,855 bytes of data under a native 96 MiB address-space limit.
The latter checks retained winner projections across cache eviction and does
not measure cgroup page-cache accounting. Actual outputs, version bindings and
the preserved earlier fixture failure are in `agent/VALIDATION_COMPACT_V4.json`.
No allocation-fault injection was performed; extension failure atomicity is
supported by the focused budget/capacity regression and structural review.

### Compact v5 next candidate

The compact-v5 next candidate makes one narrow source change relative to the
immutable v4 baseline `be88256f002f32a8c1c6ae1c291ba2a09bb41b69`: it removes
only the per-row `table.live.find(PK)`/offset revalidation from the synchronous
`compact_try_topk` scan and documents the existing invariant. It does not add a
generation token, epoch, new algorithm or test changes. The O(1) table, vector,
shape, scalar-size and live-cardinality checks remain, as do central mutation
invalidation, explicit-transaction bypass, builder/extension one-time
live-offset checks, row-LRU/winner disk visibility checks, and exact arithmetic.

Fresh native checks, compiled with `g++ 13.3.0` under the bounded gate:

- release `.validation/compact-v5-release/minivectordb`, SHA-256
  `41f13fbfe441d910fbc8210e90c9b757fa5ef9e71ece27169574331b5b86d8c2`;
- ASAN/UBSAN `.validation/compact-v5-asan/minivectordb`, SHA-256
  `1229fc89a4027803f4353b70a65c41a66675708240206c6a4c06498be8e50caa`;
- frozen handshake PASS and public cases 20/20 PASS;
- compact suite (9/9, including slow) and TopK-v3 suite (3/3, including slow)
  PASS;
- ASAN compact suite 8/8 PASS (the `LD_PRELOAD` WAL-poison case is skipped for
  sanitizer binaries) and ASAN TopK-v3 3/3 PASS.

Exact commands, gate logs, result paths and the one-file source delta are in
`.validation/COMPACT_V5_VALIDATION.json`. No timing, cgroup-I/O, E, rank or
speedup was measured. The earlier published compact-v4 `be88256` has **no
formal submission result**; compact-v5 likewise has no formal result. This is
correctness evidence for the next candidate only.

The supervisor also built image
`sha256:dbb417d16c9f5f84cfd98536b44130070355757b5dfdb838cfe392e4aa5972ff`
from the pinned Dockerfile and verified all nine builder sources match this
candidate. The image passed the original handshake and 20 public cases. Its
exact executable passed the independent 368-request reference model, including
300 random operations, 52 expected errors and two SIGKILLs. The actual outputs
and DSH review/validation are in `agent/VALIDATION_COMPACT_V5.json`.

### Stage1 bounded implementation (bounded correctness evidence)

Stage1 is based on the immutable v5 sources in
`.validation/kernel-next-baseline-v5` (commit
`57cc16bd7d833d93ce295de8b8b25cb4409394d1`), not on the cancelled
v6/v7/v8 screen experiments. The nine `src/*.cpp`/`src/*.h` files were
restored from that snapshot and only `db.cpp`, `db.h`, `util.cpp` and
`util.h` were changed for Stage1. The Makefile's exact FP flags, the
Dockerfile, frozen inputs and materials were not edited; the four
screen-only test files were removed after byte-identical verification
against the v8 archive.

The four Stage1 parts are implemented:

- INSERT/WAL batching: one reserved `Row` vector is sorted by primary key
  and all type/width/duplicate/visibility errors are raised before state
  changes; autocommit streams records from the sorted rows; explicit
  transactions build statement-local overlay nodes and install them with
  no-throw moves/node transfers. Commits use a bounded contiguous WAL
  buffer and `fdatasync`; txid/count/offset overflow is checked before
  writing; failed appends truncate and `fsync` the tail; an unconfirmed
  cleanup poisons the handle.
- Memory coexistence: an active or building compact view caps the
  full-row LRU at 2 MiB, trimmed before build and at publication/extension.
  Compact accounting remains capped at 16 MiB. Pure row-cache eviction
  does not free the compact view used by winner projection.
- Scalar equality postings: cached BIGINT/VARCHAR predicate columns get a
  budgeted flat dictionary (power-of-two open addressing) and uint32
  posting lists. AND queries start from the shortest available EQ bucket,
  recheck every remaining predicate before distance/heap admission, and
  keep the exact double distance and signed-PK tie order. Sidecars follow
  compact-cache lifecycle invalidation.
- Vector parser: dimension-hinted capacity, a normal-finite
  `from_chars<double>` fast path, and a `strtod` compatibility fallback for
  signed zero, subnormals, overflow and plus-sign forms. Aliased
  `L2_DISTANCE` labels are preserved and unaliased labels retain the v5
  spelling.

Executed local checks in this revision:

- dynamic: Stage1 18/18, legacy 19/19, cache 5/5, TopK 3/3, compact 9/9;
- static: handshake 1/1, public cases 20/20;
- focused ASAN/UBSAN: Stage1 non-shim 14/14, compact 8/8 (fault case
  skipped), TopK 3/3;
- parser differential against the immutable v5 exact binary: 1,937
  generated fuzz cases, 1,326 accepted, 0 accept/error/row mismatches, plus
  exact binary32-midpoint (both signs), normal/subnormal/overflow, signed
  zero, plus-exponent and malformed cases compared by final float32 bits;
- logical I/O shim: one 100-row statement used 1 `pwrite` and 1
  `fdatasync`; 100 statements of 100 rows used 100 and 100. A disposable
  dynamic build of the exact v5 source used 101 and 10,100 `pwrite` calls
  with 0 `fdatasync` calls for the same two shapes;
- WAL test-only capacity evidence: a ten-statement small-batch run used
  at most 4,429 bytes; an explicit transaction crossing the 1 MiB buffer
  and a single 1.5 MiB record both used exactly 1,048,576 bytes, with no
  string growth or concatenated transaction payload.
- test-only allocation evidence: a near-cap equality build admitted a
  40,000-byte order array but rejected the 251,268-byte complete sidecar
  against 56,376 remaining bytes; a 500-scalar compact view near the
  16 MiB cap rejected extension when predicted old+new peak was
  16,857,760 > 16,777,216 and preserved the old valid view. Both queries
  returned v5-exact results after fallback.

The two supervisor allocation findings were repaired in this revision:
the WAL uses one fixed `new char[]` allocation (uninitialized, <=1 MiB)
published before active, with checked `memcpy`/flush and direct streaming
for oversized records; equality construction preflights order/groups,
uses representative UTF-8 row keys and moves order into postings, and
extension budgets the full old+new destination buffers plus scalar and
equality temporary metadata through the VARCHAR fill, sidecar build and
destination reserves. The independent source review of the current
sources reported no remaining Major/Blocker in these reviewed slices.
The supervisor also verified the actual Docker builder's nine sources and
runtime ELF, actual-image handshake/public 20 cases, independent 368 requests
(300 generated operations, 52 expected errors, two SIGKILLs), 167 parser
bit-compatibility cases against the v5 Docker ELF, and 14 non-shim focused
checks. Counter-helper checks use the separately source-bound native helper.

Two predeclared 1,000-query v5 A/B/A comparisons were retained. The exact-mode
timing was UNUSABLE (6.557% A/A drift). The old ann-mode analyzer reported
valid drift (0.0724%); ann still computes exact results in Stage1. Candidate query total was
1.72088 s versus 1.86238/1.86373 s, and load was 0.77735 s versus
0.90389/0.89125 s. All 1,000 outputs and five independent TopK truths matched.
Actual database cgroup memory peaks were approximately unchanged and measured
physical I/O was identical in this warm comparison. A separate exact-mode
first-baseline cold-code read is not a candidate I/O saving. These are local
diagnostics, not official E or rank. See `agent/VALIDATION_STAGE1.json`.
The CPU-coordination audit subsequently found that the old process blacklist
omitted `seekdb` and those timings held no shared exclusive CPU lease. The raw
numbers are retained for provenance, but cannot establish performance readiness
or justify a formal submission. See `.validation/CPU_COORDINATION_AUDIT.json`.

### Stage2 converged candidate — local qualification passed

DSH23/24 implemented explicit Empty, FlatOnly and Clustered derived-index
states, bound to the current table, vector column, row count and cache/catalog
epochs. Training admits only bounded sample scratch first. Poor or imbalanced
samples publish a lightweight FlatOnly state without N-sized assignments or
postings. Cluster-qualified data enters a second admitted allocation phase;
permanent capacities and all still-live training scratch remain within the
16 MiB compact allowance. Query shortlist/rerank scratch is separately bounded
(at most 65,536 entries); 16 MiB is not a whole-process or cgroup memory limit.

Selective equality buckets go directly to the existing exact posting scan
before lazy training. Larger equality buckets reuse their existing posting span
in either derived mode. Every remaining predicate is checked. FlatOnly scans
the raw row-major vectors; Clustered queries may use geometric exclusions or
proactively stop after 12–16 actual probes once a full shortlist exists. Geometric
exclusions can finish with fewer probes. Explicit coverage flags distinguish
complete scans from truncated scans: complete underfull results, including
empty results, are reranked directly; incomplete underfull scans fall back.
Approximate candidates always receive original ordered-double reranking.

Exact TopK uses a function-scoped AVX2/FMA f32-to-f64 reduction only as a
certified lower-bound screen after the original exact heap is full. Two
independent accumulators cover eight coordinates per iteration. Outward bounds,
a conservative error margin, strict rejection and runtime CPU/floating-point
state guards ensure ambiguous rows still use the original ordered scalar
products, additions, square root and signed-PK comparison. SIMD sums never
enter exact output or heap keys. Global floating-point/ISA build options are
unchanged. Sticky floating-point status flags are not promised unchanged.

Executed checks on cpp `074a3bb1237a1bb3954e1449a0a20dfb7ac517fb4bf9f52923fc2e2d5db6d51f`:

- Normal: ANN 18/18, base 19/19, Stage1 18/18, cache 5/5, compact 9/9,
  TopK 3/3, including the existing extended memory/eviction cases.
- ASAN/UBSAN: ANN 17/17, non-shim Stage1 14/14, cache 4/4, compact 8/8,
  TopK 3/3. The ANN budget stress case and preload fault cases run normally;
  disabled-CPU branches use normal source-bound helpers.
- Exact numerical helper: 131 checks passed in both normal and sanitized
  builds with activation verified; a separate no-SIMD helper passed its
  disabled-path check. Coverage includes dimensions/tails through 65,536,
  subnormal/max-exponent values, cutoff edges and unsafe FP-state guards.
- The first ANN harness run passed 15/17. DSH25 corrected an overstrict probe
  minimum and state/epoch bookkeeping, retaining the failed record and adding
  separate positive-truncation and non-mutating FlatOnly reuse tests. Product
  source and helper binaries were unchanged by that harness repair.

Actual Docker11 builder sources and runtime ELF matched the candidate.
Public 20/20, independent 368-request checks (including 300 randomized requests,
52 expected errors and two SIGKILL checks), 167 parser differential checks,
and the 64-query-per-binary exact-bit corpus passed. Both independent production
ANN seeds passed every distribution/selectivity gate at >=0.985; the measured
nonempty groups all had recall 1.0. This does not guarantee hidden-test recall.

All four predeclared single-attempt A/B/A comparisons used 10,000 rows, 128
dimensions, 200 warmup requests and 3,000 timed queries per run, with the shared
CPU lease held throughout and no detected interference:

| Baseline / candidate mode | A1 / B / A2 query seconds | Baseline drift | Query reduction vs both A runs |
| --- | --- | --- | --- |
| Stage1 / ANN random | 5.145 / 2.970 / 5.181 | 0.71% | 42.28–42.68% |
| Stage1 / exact random | 5.094 / 2.947 / 5.098 | 0.08% | 42.15–42.20% |
| Formal-best v3 / exact random | 9.503 / 2.836 / 9.884 | 4.00% | 70.16–71.31% |
| Stage1 / ANN clustered | 5.055 / 2.423 / 5.202 | 2.90% | 52.08–53.43% |

Exact comparisons matched binary64 output bits. ANN filtered/unfiltered recall
was 1.0 in these runs. In the same formal-v3 pair, load took 0.857 / 0.803 /
0.895 s and cgroup memory.peak was 18,350,080 / 13,266,944 / 15,904,768 bytes.
All twelve runs recorded 5,984,256 write bytes before shutdown. Stage1 random
ANN candidate memory.peak was 15,978,496 versus 15,749,120 / 13,324,288 bytes;
read bytes also varied with cold code/page-cache state. These observations do
not establish an ANN memory or physical-I/O gain. Counters include OS page
cache and do not include all eventual post-shutdown writeback.

The first two warmup requests are recorded separately from steady queries;
they include lazy-cache/index work and protocol latency, not isolated training
time. No official E/rank or full-score result is inferred from local timing.
See `agent/VALIDATION_STAGE2_CONVERGENCE.json`.
