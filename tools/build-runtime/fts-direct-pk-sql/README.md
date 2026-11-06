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

`legacy` can return `SCOPED_PASS`, meaning the live semantic cases passed.
The inspector also reads `oceanbase.__all_table` and `__all_column` to check the
persisted family, source column ID, signedness, low-word flags and rowkey order.
Inverse rowkeys are `[word, docID]`; docword rowkeys are `[docID, word]`. Every
mapping type is included in the family read. Unavailable catalogs remain an
explicit evidence gap; readable metadata contradicting the expected mode fails.

After catalog inspection, each probe explains an independently expected nonempty
score-observing MATCH, executes that exact SQL, and explains it again. It checks
the actual operator table for the unique expected `TEXT RETRIEVAL SCAN`, its exact
index name and `calc_relevance=true`. It checks exact IDs and finite positive
scores against the Python oracle. Estimated costs and the full plan hash need
not stay constant; the selected operator/name/relevance fingerprint must agree.

`direct` can return `SCOPED_PASS` only when both tables have positive direct-only
catalog evidence and the query witnesses pass. This is a bounded inference from
persisted identity, selected plans and real execution. It does not observe the
runtime branch or document-ID bytes. Unreadable catalogs or EXPLAIN formats remain
`COVERAGE_BOUNDARY`; readable contradictory schemas, routes or results fail.
High-word column flags are not persisted and are not claimed by this inspector.
An exact, reviewed activation build and its kernel gates are prerequisites for
using a direct result in candidate promotion. The current producer is still OFF.

This first version does not cover restart, compaction/GC, failed/cancelled DDL,
partitioned or composite fallback, multiple FTS indexes, or MV/SPIV coexistence.
Those remain promotion gates. Syntax/unit harness checks are not a live SQL pass.

`direct_pk_build_probe.py` uses the same client, state oracle and catalog inspector
for prefilled index builds. Each signed/unsigned table starts with four boundary
rows and 128 fillers. After checking the first index build, it drops the named
index, verifies retained rows, changes a primary key and text, deletes and reuses
a boundary key, and rebuilds. Checking every historical token detects stale
postings. This is additional SQL evidence, without a performance measurement.

`direct_pk_like_probe.py` checks inherited FTS metadata on an initially empty
CREATE TABLE LIKE target before explicitly copying rows. Independent fresh pairs
check source/target mutation isolation and both index-drop directions. See
`LIKE_PROBE.md` for its scope and copied-family direct-mode evidence checks.

`direct_pk_copy_probe.py --copy-mode fork` checks populated FORK copies without
inserting target rows or repairing missing indexes. It correlates actual DDL
tasks with distinct source/target table IDs and requires positive target data
and FTS checks even when no task remains. Fresh pairs cover mutation isolation,
source table removal and both index-drop directions. See `COPY_PROBE.md` for
catalog prerequisites and copied-family direct-mode evidence checks.

The optional `check_fts_direct_pk` diagnostic input runs all four probes after the
fixed timed workload and existing correctness probe. `fts_direct_pk_expected_mode`
defaults to `legacy`; choosing `direct` requires the probes to be enabled and
requires positive native-family and query evidence. It does not activate the
product selector. No live direct result is claimed yet. Each probe
has a 600-second external cap, in addition to per-command timeouts. Timeout or
any nonzero result fails the diagnostic; the owned server is disposed by the
existing lifecycle cleanup. Default runs are unchanged.

The same opt-in also runs `functional_match_calibration_probe.py` last, as an
inline-index legacy control in both expected modes. It checks ordinary dual
MATCH with either main index and ES single/dual-field score composition. Its
540-second main budget plus at most 30-second cleanup fit inside the external
600-second cap. Unsupported syntax/plans remain coverage boundaries; failures
propagate. These source-derived SQL cases have not yet passed a live engine.
See `FUNCTIONAL_MATCH_CALIBRATION.md` for the exact scope and evidence limits.
