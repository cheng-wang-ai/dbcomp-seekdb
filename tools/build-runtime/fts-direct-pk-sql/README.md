# Direct-PK FTS correctness probe

`direct_pk_correctness_probe.py` is a future real-server semantic probe for the
direct signed/unsigned BIGINT document-ID design. It is outside the frozen
competition scorer and does not make a performance claim.

The probe accepts only a localhost `obclient`, never accepts a password, creates
one random database, and drops it only after that exact `CREATE DATABASE`
succeeds. Every SQL command and persistent transaction has a bounded timeout.
It covers signed and unsigned boundary keys, text and primary-key updates,
delete/reinsert, REPLACE, ODKU, rollback, and repeatable-read old/new snapshot
visibility. Python constructs the expected state independently of SQL results;
base rows and MATCH IDs are checked after mutations, including stale tokens and
duplicate postings.

Example for a CI-owned server:

```sh
python3 tools/build-runtime/fts-direct-pk-sql/direct_pk_correctness_probe.py \
  --obclient /path/to/obclient --host 127.0.0.1 --port 2881 --user root \
  --timeout 90 --expected-mode legacy --output /tmp/direct-pk-probe.json
```

`legacy` can return `SCOPED_PASS`, meaning only the live semantic cases passed.
`direct` currently returns `COVERAGE_BOUNDARY` after semantics because the
production direct selector is disabled and a source-backed auxiliary marker and
native-ID inspector does not yet exist. An unreadable catalog is never treated as
proof that mappings are absent.

This first version does not cover restart, compaction/GC, failed/cancelled DDL,
partitioned or composite fallback, multiple FTS indexes, or MV/SPIV coexistence.
Those remain promotion gates. Syntax/unit harness checks are not a live SQL pass.

The optional `check_fts_direct_pk` diagnostic input runs this in legacy mode after the fixed timed workload and existing correctness probe. A 600-second external cap bounds the whole probe, in addition to per-command timeouts. Timeout or any nonzero result fails the diagnostic; the owned server is disposed by the existing lifecycle cleanup. Default runs are unchanged.
