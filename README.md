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

The implementation deliberately does not keep table rows in memory.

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

Rows and vectors are read from the log one record at a time during scans.
There is no full-table row/vector cache.  Stale offset references left by
updates/deletes are periodically compacted to roughly twice the live row count
(plus a constant), which bounds index growth.  Queries with `ORDER BY ... LIMIT`
use a bounded top-K heap rather than materializing the whole table.  A query
without `ORDER BY` streams until its `LIMIT`, or materializes only the result
rows when no limit is present.  A transaction keeps its uncommitted write set
in memory so readers can see their own writes; committed rows stay on disk.

### Recovery and ready

On startup the process locks the log, validates/replays the committed prefix,
rebuilds every table directory and vector-index catalog entry, and only then
prints the ready handshake.  There is no separate vector index structure in
this version: index metadata is persisted and replayed, while TopK queries
scan the current visible records exactly.  Consequently index insert/update/
delete maintenance and transaction rollback are automatically consistent with
the record log.

## Tests and validation

The frozen upstream inputs (`mysqltest/`, `protocol_check/`,
`STDIO_PROTOCOL.md`, `.github/`) are not modified.  Independent black-box
tests live in `tests/run_tests.py` and use only the JSONL process interface.

Public cases (all 20) run against a local process with a temporary database
under this checkout:

```bash
mkdir -p .validation/tmp
TMPDIR="$PWD/.validation/tmp" python3 protocol_check/run.py \
  --command '["'"$PWD"'/build/minivectordb","--data-dir","{data_dir}"]' \
  --handshake-only --output .validation/protocol-handshake-final
TMPDIR="$PWD/.validation/tmp" python3 protocol_check/run.py \
  --command '["'"$PWD"'/build/minivectordb","--data-dir","{data_dir}"]' \
  --output .validation/protocol-public-final
python3 tests/run_tests.py --binary build/minivectordb \
  --work-dir .validation/tests-final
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

## Source layout

| Path | Purpose |
| --- | --- |
| `src/main.cpp` | JSONL request loop, ready/shutdown, response serialization |
| `src/json.{h,cpp}` | strict JSON parser (preserves raw request IDs), JSON writer |
| `src/sql.{h,cpp}` | SQL tokenizer/parser and AST |
| `src/db.{h,cpp}` | log format, recovery, tables, transactions, query execution |
| `src/util.{h,cpp}` | CRC32, UTF-8 helpers, float32/vector parsing, binary encoding |
| `tests/run_tests.py` | independent black-box regression suite |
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
