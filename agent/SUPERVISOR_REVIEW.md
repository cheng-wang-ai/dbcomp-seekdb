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
