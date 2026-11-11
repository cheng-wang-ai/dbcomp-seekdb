# Independent supervisor review

These are review findings from a separate read-only reviewer, not student learning claims or completed test evidence. Fix them and add independent regressions before reporting completion. Do not modify frozen upstream tests.

## SQL parser snapshot

Reviewed sql.cpp SHA-256: 2b278125be5960dabc67c1d7cc42896e21057d5b6efe5fa6c185347a541d1f4f.

1. **Major: arbitrary qualifiers are discarded.** `parse_column_name()` at lines 304-310 discards `other.` in `DELETE FROM docs WHERE other.id = 1;`, producing the AST for `WHERE id = 1`. This can silently turn unsupported cross-table syntax into a destructive mutation. Qualified projections, conditions, ordering and index columns share the path, and qualified `*` is also discarded. Reject unsupported qualification, or preserve and validate every qualifier against the actual selected table. A regression must show a mismatched qualifier fails without changing rows. The reviewer traced source; the runtime regression has not yet been executed.

2. **Major: trailing CREATE TABLE comma accepted.** `CREATE TABLE docs (id BIGINT PRIMARY KEY,);` can be accepted because the definition loop consumes `)` after an earlier item even when the previous token was a comma. Require a new definition after each comma; prove the invalid statement fails and no table is created. The reviewer traced source; the runtime regression has not yet been executed.

## Cross-layer checks to retain

- Validate INSERT column lists, duplicate/unknown columns and every row width before any mutation.
- Resolve distance aliases, filter before TopK, use primary-key ascending for ties, then LIMIT. Avoid materializing all rows or vectors for a LIMIT query on a larger-than-memory table.
- Reject primary-key UPDATE atomically.
- Preserve full signed BIGINT boundaries, Unicode VARCHAR semantics, finite float32 conversion and strict JSONL IDs.
- Finish recovery before ready; confirmed commits must survive SIGKILL, and repeated recovery must retain them.

The reviewed JSON/util snapshot had no source-proven Major or Blocker findings. That is a source review only, not a successful runtime validation.

## Storage snapshot

Reviewed db.cpp SHA-256: 345c77ac9d0955437ab80e580ff18161921998cc3601e54279e044209f20f66a.

3. **Major: failed WAL cleanup must fail-stop.** In append_transaction, after a partial write/commit-fsync error, cleanup ftruncate or cleanup fsync can also fail. Those failures are ignored, next_txid is not advanced, and the database can continue. A subsequent transaction can reuse the same txid and make old failed-statement records visible during committed-txid replay. Check both cleanup operations and permanently poison/close the database if rollback cleanup cannot be confirmed; do not keep executing against an unremoved tail. Prefer a focused fault-injection regression if practical. This is source-traced I/O-error behavior; no fault injection has been executed by the reviewer.

4. **Major: schema encode/recovery limits disagree.** encode_table accepts up to 65,535 columns, but decode_table rejects counts above 4,096. A successful CREATE with 4,097 columns can therefore make the next startup fail. Enforce one consistent bound before commit and during recovery, or remove the unexplained recovery-only restriction. Verify the chosen boundary with CREATE followed by restart. This is source-traced; the boundary regression has not yet been executed.

## Supervisor's independent runtime validation

The supervisor pinned a compiled baseline binary with SHA-256 prefix ace0448ab251 and ran an external stdlib reference-model black-box validator. It passed 368 requests, including 300 seeded random CRUD operations, 52 expected errors, four process starts and two SIGKILLs. The checks included transaction rollback, failed-statement continuation, Unicode and BIGINT boundaries, float32 filtered TopK, index transaction rollback and repeatable recovery. This does not cover the four review findings above and does not establish formal hidden-test success.

The raw result is outside the workspace in the supervisor task directory; do not read outside the workspace. You should still complete your own in-workspace regression suite and address each finding.

## Docker build facts

The supervisor owns the actual Docker build. Root filesystem headroom is about 1.3-1.5 GiB; avoid requiring a multi-gigabyte gcc image when a lean compiler stage suffices. The host already has `ubuntu:24.04` cached with digest `ubuntu@sha256:786a8b558f7be160c6c8c4a54f9a57274f3b4fb1491cf65146521ae77ff1dc54`. A static executable can use a scratch runtime. Pin the build base and compiler version, and exclude build outputs/test data from the context. Do not run Docker yourself or download a compiler/library in this workspace.

## Final supervisor validation — implementation checks are complete

All four review findings above have been fixed and independently re-reviewed. Historical finding text is retained for provenance, not as outstanding work.

The supervisor built the actual Docker image from the pinned Ubuntu/compiler Dockerfile and verified all nine source files inside the builder match the current checkout. Runtime image ID: sha256:e622aa8846897bdd35053a129b9af3000e5e4f733a6c4bbdcc276e1a56b3e17c. The original frozen driver passed the Docker handshake and all 20 public cases with the image's default entry point, read-only root filesystem and isolated /data.

The exact image executable also passed the supervisor's independent reference-model test (368 requests, 300 random operations, 52 expected errors, two SIGKILLs) and the corrected bounded-memory test (600 requests, 57,000 rows, 236,224,160B persisted data, 96MiB RLIMIT_AS, approximately 10MiB peak RSS, SIGKILL and repeat recovery). This native memory check does not measure official cgroup page-cache accounting. The 72 frozen upstream files remain unchanged.

Your own final native 19-test suite, sanitizer 18-test suite and static public 20 cases are also already recorded as passing. Do not start additional exploratory tests or compilers now: another chat is entering a shared-host performance window. Return the final implementation report using the completed evidence. The supervisor owns material assembly, Git publication and formal evaluation. No formal score has been obtained for this candidate yet; do not invent student answers or wait for the student's exercise response.

## Compact-v4 review requirement — before final validation

The current TopK-v3 formal version b97dc7bc passed admission with E1447.336424. The four controlled logical-pread runs support full-row cache pollution: the wide second query adds1400calls/46267550logicalbytes while the narrow second query adds0. This is not a timing or cgroup-I/O measurement.

For the compact-v4 implementation, honor the task's predicate-driven scalar admission. Cache only scalar columns needed by the query predicates (and already cached columns retained for reuse), with PK handled directly. Do not use an arbitrary declared VARCHAR length threshold as the only filter admission rule or cache every short column by default. For example, a needed `VARCHAR(4096)` category holding short values should be eligible if its actual capacities fit the shared budget, while unused VARCHAR columns should consume no compact budget. A bounded rebuild/extension when new predicate columns appear, with unfiltered queries reusing a superset, is acceptable. Any negative memo must match the relevant bounded shape and be cleared on mutations. Add a regression for a large declared VARCHAR length containing short filter values, plus unrelated unused short columns. This clarifies the existing design requirement; no performance gain is asserted before measurement.

Keep the compact builder from unnecessarily duplicating every decoded row into the full-row LRU. Streaming `read_row_uncached` with live-offset checks is acceptable after making the shared budget available; retain only the compact data and one temporary decoded row. This avoids a needless cache-memory peak during preparation. Pure LRU eviction/clear must never free a compact view currently used by SELECT projections.

Retain the V3 heap-admission rule in the compact scan: once K winners exist, reject a row whose distance/PK key cannot beat the worst winner before calling heap.push/pop. The compact path should not reintroduce the per-row heap work that V3 removed. Compare cached scalar strings by const reference through the existing Unicode comparator instead of copying them into a temporary Value on every predicate evaluation. These are implementation requirements for this allocation-reduction change; actual speed still needs measurement.

### Major: extension installation must stay atomic on allocation failure

In `compact_extend`, the loop that pushes built scalar columns into `compact_cache_.scalars` can allocate/reallocate after one or more additions have already moved into the live cache. If a later push throws `std::bad_alloc`, the catch calls `set_negative_keep()` and keeps the cache valid, while `compact_cache_.bytes` is updated only after the whole loop. The retained cache can therefore contain additional owned data that its budget counter does not include; later extensions use the stale remaining budget.

Reserve the complete destination metadata capacity and account its actual capacity before installing any additions, then ensure installation cannot throw (or invalidate the compact cache on any partial-install failure). Include the actual destination scalar-vector capacity growth in the cost, rather than only the temporary additions vector's capacity. Preserve the original valid cache or clear it atomically on failure. A focused multi-column-extension/capacity-fallback regression plus structural proof that no throwing allocation follows the first committed move is acceptable; do not invent an allocation-fault test result.

## Compact-v4 atomic-fix verification

The extension finding above is addressed in the current atomic candidate. The supervisor traced the complete destination reserve, actual capacity-growth charge before installation, the nothrow-move static assertion and the defensive whole-view clear on any unexpected installation exception. Negative-memo recording now uses a fixed4096-entry array and performs no allocation. Build/extension storage exceptions invalidate the compact view and propagate. No allocation-fault injection was performed; the failure-atomicity claim is structural proof plus the focused extension/budget-fallback regression.

Fresh DSH current-source results:20public,19legacy,5cache,3TopK,9compact; focused ASAN8compact+3TopK, allPASS. The supervisor independently built the static Docker image, verified all nine sources match, ran its handshake and20public cases, the368-request reference model/300random operations/twoSIGKILLs, and a125-request1200-row/108065855B projection-lifetime test under96MiB child address space. Allpassed. These are local correctness checks, not formal admission or a performance score forv4. Actual records are assembled in agent/VALIDATION_COMPACT_V4.json.

## Compact-v5 synchronous-scan review

The supervisor independently traced current live-map writes: append/apply invalidation precedes committed visibility changes; recovery clears the view before replay and ready; explicit transactions bypass compact; close/truncate clear the view; winner projection performs reads only. There is no write interleaving during the single synchronous SELECT. Removing only the per-row map lookup/offset block therefore retains the current invariant; the O(1) shape/cardinality checks and builder/extension checks remain. No epoch is needed. A future concurrent/reentrant executor or direct map mutation would require re-review.

Fresh DSH normal handshake+20public/9compact/3TopK and focused ASAN8compact+3TopK all passed. The supervisor built Docker-v5, matched all nine sources, and independently ran its handshake+20public and exact-image368request reference/300random/twoSIGKILL model, all passed. Current evidence is agent/VALIDATION_COMPACT_V5.json. This phase has no timing, cgroup or formal v5 result; no speedup or full-score claim follows from these correctness checks.
