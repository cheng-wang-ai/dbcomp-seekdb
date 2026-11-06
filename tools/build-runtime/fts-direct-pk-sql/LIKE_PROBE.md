# CREATE TABLE LIKE FTS probe

`direct_pk_like_probe.py` is an additional real-SQL semantic probe for
`CREATE TABLE ... LIKE`. It does not modify the frozen benchmark or product
source and records no performance result.

For signed and unsigned BIGINT primary-key tables, each fresh source is populated
before LIKE and given a `beng` FULLTEXT index. The target must initially be empty
and must already expose the exact inherited `ft_body`/`body` FULLTEXT index with
`Comment=available` and the exact target table name in `SHOW INDEX`; the probe
also requires intact `PRIMARY(id)` and `uq_slot(slot)` BTREE anchors before it
can interpret index absence. It never creates a target index to repair missing
inheritance.
Rows are copied explicitly only after this schema check, then exact base and
MATCH IDs are compared with an independent Python state.

The isolation pair performs distinct source and target PK/marker mutations and
checks both tables after every operation. Two additional fresh pairs prove that
dropping the source FTS leaves target base/MATCH/index semantics intact and that
dropping the target FTS leaves the source intact. Missing metadata, unknown
columns, permissions errors and unexpected SHOW INDEX shapes are failures that
retain the original SQL in the report.

```sh
python3 tools/build-runtime/fts-direct-pk-sql/direct_pk_like_probe.py \
  --obclient /path/to/obclient --host 127.0.0.1 --port 2881 --user root \
  --timeout 120 --expected-mode legacy --output /tmp/direct-pk-like.json
```

`legacy` may return `SCOPED_PASS` only after all live stages and exact owned
database cleanup succeed. In `direct` mode each populated source and target must
also have a direct-only inverse/docword family with no mapping tables, followed
by EXPLAIN, execution and EXPLAIN of the same score-observing MATCH SQL. Exact IDs
come from the independent Python state. All six fresh pairs require both proofs;
missing catalog/plan coverage returns `COVERAGE_BOUNDARY`, and contradictory
metadata, route or results fail. This bounded inference does not observe the
internal runtime branch or document-ID bytes. No direct build has yet passed
these live gates. The probe does not cover
FORK, restart/recovery, cancellation, compaction, partitions, or MV/SPIV
coexistence. Mock tests and syntax checks are not live seekdb evidence.
