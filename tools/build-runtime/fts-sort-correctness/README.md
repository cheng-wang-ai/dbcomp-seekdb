# FTS encoded-sort correctness probe

Run this after each fixed FTS timing workload and before the CI helper destroys its
server. It does not modify the frozen benchmark or its scoring environment.

```bash
python3 solutions/fts-encoded-sort/fts_sort_correctness.py \
  --obclient /absolute/path/to/obclient --port 10100 \
  --label candidate \
  --output artifacts/fts-sort-candidate.json
```

Repeat with labels `base`, `candidate`, and `base-after`. Compare the `ordering`,
`invalid_utf8`, and `fts` objects across the three JSON files. The script exits 0
only when both explicit sort paths agree and all FTS queries execute successfully;
an equal error for invalid UTF-8 means only that the SQL boundary behaved equally.

The probe uses only Python's standard library, permits localhost connections only,
creates a random `fts_sort_probe_<hex>` database, and drops it only after validating
its one-time ownership marker. It does not read passwords, tokens, config files, or
environment credentials.

Deliberate gaps are also emitted in JSON: low-memory spill, concurrent snapshots,
and direct proof of the runtime NULL fallback are not forced by this small probe.
An EXPLAIN plan is hashed and scanned for activation markers, but absence of such a
marker is reported as `not_observed`; supplying the hint is never treated as proof.

For the slower post-benchmark QA pass on a dedicated CI instance, add `--extended`.
This creates at least 32 MiB of deterministic long VARCHAR data, temporarily changes
`_sort_area_size` to `2M` and `workarea_size_policy` to `MANUAL`, compares result
digests, and requires a one-pass/multi-pass counter increase in `V$SQL_WORKAREA`
before reporting spill. Original parameter values are saved, restored in `finally`,
and re-read. Extended mode also builds an FTS index in an independent client while
attempting deterministic insert/update/delete operations; it claims overlap only
when the DDL is visible in `SHOW PROCESSLIST` and DML finishes while that client is
still running. Both modes remain bounded by `--timeout`.
