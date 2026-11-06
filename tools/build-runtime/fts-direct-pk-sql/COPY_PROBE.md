# Supported LIKE and FORK FTS copy probe

`direct_pk_copy_probe.py` combines the LIKE semantic probe with a bounded
FORK TABLE probe. `--copy-mode` selects `like`, `fork`, or `both`; LIKE calls the
existing implementation directly.

The FORK source is populated before its `beng` FTS index is created. The target
must contain the independently expected nonempty boundary/marker state copied by
FORK itself; the probe never inserts rows or creates an index on the target.
Before any FORK statement, a `WHERE 1=0` read validates the exact task-table
fields used later (`ddl_type`, status/task/source/target IDs) without interpreting
emptiness as completion. Catalog lookup then resolves
one positive canonical table ID for the exact owned
database/table. Task polling filters only `ddl_type=10009`, that source ID and
that target ID. FAIL99 fails immediately. SUCCESS100 or task disappearance can
complete only when the target ID remains stable and its exact FULLTEXT metadata,
base rows and MATCH IDs all pass.

Target-ID discovery and task polling share one monotonic deadline. Each SQL call
still has the inherited client timeout and the integration runner must retain its
outer whole-process cap. Reports retain the last 100 task observations plus the
total poll count.

Three fresh FORK pairs per signed/unsigned scenario cover separate source/target
PK+body mutation followed by source-table deletion, source-FTS deletion with the
target surviving, and target-FTS deletion with the source surviving. Cleanup is
limited to the exact database this invocation successfully created.

```sh
python3 tools/build-runtime/fts-direct-pk-sql/direct_pk_copy_probe.py \
  --obclient /path/to/obclient --host 127.0.0.1 --port 2881 --user root \
  --timeout 120 --task-timeout 60 --expected-mode legacy --copy-mode both \
  --output /tmp/direct-pk-copy.json
```

The default loopback client performs catalog reads. A future integration may
pass a separate authenticated `catalog_client`; system-catalog permission is a
deployment prerequisite and is never inferred from an empty result. Permission
or unknown-column failures return a clear coverage boundary. In direct mode,
after positive FORK completion, both copied families must pass the native catalog
and exact-query witnesses described in `LIKE_PROBE.md`. Every requested copy
kind requires all six fresh pairs. Missing evidence remains `COVERAGE_BOUNDARY`;
contradictions fail. Runtime internals and document-ID bytes are not observed,
and this implementation has not yet passed a live direct build.
No mock test is live FORK/LIKE evidence, and this probe does not cover restart,
compaction, cancellation, partitioned fallback, or MV/SPIV coexistence.
