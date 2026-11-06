# Functional MATCH legacy calibration probe

`functional_match_calibration_probe.py` is a bounded real-SQL calibration tool,
not a benchmark and not evidence from a run that has not happened. It creates an
owned random database, runs signed and unsigned BIGINT tables, and drops only the
database whose CREATE succeeded.

Each table has six boundary IDs plus 400 deterministic filler rows. Positive
documents vary token frequency and document length independently across A/B;
each ordinary reference and the intersecting PK score pairs must expose at least
two distinct scores before a dual case can count. The two
ordinary main MATCH sets independently contain more than 256 rows. Both FTS
indexes are inline legacy indexes using `beng`; pure ASCII fixture words avoid
ambiguous tokenization. The large INSERT uses one bounded client process,
implemented with `subprocess.run(input=..., timeout=remaining)` so even a client
that never reads stdin cannot block before timeout enforcement. Result-producing
queries use bounded one-shot client processes; no large result passes through the
frozen persistent-session protocol.

The ordinary matrix first records per-PK single-index score references, then
executes dual MATCH with physical-table hints such as
`INDEX(functional_signed fta)` and `INDEX(functional_signed ftb)` at requested
`ROWSETS_MAX_ROWS` values 4 and 256. The ES matrix records single-field
references and dual-field `best_fields` and `most_fields`, all at boost 1. Exact
membership, duplicate rejection, canonical decimal IDs, finite positive scores,
and PK-aligned score maps are checked. ES aggregation uses exact `Decimal`
max/sum comparison. There is deliberately no empirical epsilon; a representational
discrepancy is retained as a raw calibration failure rather than silently widened.

Every candidate is bound to `EXPLAIN before -> identical SQL -> EXPLAIN after`
with a SHA-256. Plan parsing requires the exact `TEXT RETRIEVAL SCAN` operator
cell, isolates details by that operator ID, requires relevance and the main
`match_expr`, and requires `has_functional_lookup=true` for ordinary dual cases.
ES plans use their source-backed contract instead: the same local detail block
must contain the complete ES expression with all fields, query terms, type and
boost, while ordinary-only relevance/functional annotations are not invented as
ES gates. The ES operator name is recorded but is not claimed as proof of all
participating index identities. Hint text and another operator's details cannot
satisfy either check. SQL/EXPLAIN errors and the exact source-derived SQL are
preserved as `COVERAGE_BOUNDARY` evidence. Evidence records are appended before
the first EXPLAIN, then filled with raw before/result/after rows stage by stage;
a failing case therefore remains in the report. Only recognized syntax/feature
or unreadable-plan failures are coverage boundaries. Timeouts, transport errors,
internal errors, wrong rows and wrong scores fail closed.

The main phase has one monotonic overall deadline and a 100-SQL hard bound. Each
real client process receives no more than the remaining time. Exact database
cleanup uses a separate bounded deadline of at most 30 seconds; an unacknowledged
dispatched CREATE timeout never authorizes DROP and is reported as unknown rather
than clean. A CREATE rejected before dispatch is reported separately.

After each table's SQL matrix, the probe also reads and resolves both inline
legacy FTS families using `multi_fts_family_catalog.py`. Four bounded catalog
reads retain their SQL and raw rows; the complete snapshot and successful
resolution are stored separately. The resolver requires the actual local
inverse/docword pair, sequence identity and mappings, and each persisted
`WORD_SEGMENT` expression's ordered source columns. A malformed catalog or
operational timeout fails the probe and preserves completed query evidence.
Catalog errors do not bypass the owned-database cleanup. The eight additional
reads across the two tables remain within the existing 100-call budget.
This proves catalog identities only; it does not prove which internal query
child actually consumed a family. Live validation of this integration is pending.

```sh
python3 tools/build-runtime/fts-direct-pk-sql/functional_match_calibration_probe.py \
  --obclient /path/to/obclient --host 127.0.0.1 --port 2881 --user root \
  --timeout 120 --overall-timeout 600 --expected-mode legacy \
  --output /tmp/functional-match-calibration.json
```

This first probe does **not** verify internal functional-child index identity or
typed datum, actual batch sizes/boundaries, native or mixed families, UNION
MERGE, MINMAX normalization, or spill. A selected main scan plus functional
marker is bounded plan evidence, not proof of those internals. The SQL remains
source-derived and uncalibrated until an owner runs it on a real legacy server;
mock tests establish only oracle, parser, full matrix, call-order, deadline and
cleanup behavior. In particular, binary64 `most_fields` aggregation may differ
from exact arithmetic over printed reference scores. Such an actual/reference/
delta failure is calibration evidence, not a product-regression verdict, until
the owner calibrates and freezes the server output-precision rule; this probe
never invents an epsilon from a candidate discrepancy.
