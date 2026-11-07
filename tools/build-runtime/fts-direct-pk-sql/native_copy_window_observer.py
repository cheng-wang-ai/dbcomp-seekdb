"""Bounded, read-only live observation of one native FTS copy window.

The result is deliberately non-atomic and is not recovery validation.  The
caller owns the total deadline and the positive server/decoder source proof.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import re
import time
from typing import Any, Callable, Mapping, Sequence

import direct_pk_correctness_probe as base
import functional_match_calibration_probe as functional
import multi_fts_family_catalog as catalog
import selector_coverage_probe as selector
import task_message_observer as tasks


SHA256_RE = re.compile(r"[0-9a-f]{64}")
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
SCOPE = "native copy-window live observation only"
MAX_SQL_CALLS = 14


@dataclass(frozen=True)
class SourceEvidence:
    server_source_commit: str
    decoder_source_commit: str
    decoder_binary_sha256: str
    caller_verified_same_source: bool
    verification_reference: str


@dataclass(frozen=True)
class ObservationRequest:
    database: str
    table: str
    parent_task_id: int
    base_table_id: int
    inverse_table_id: int
    logical_name: str
    kind: str
    source_columns: tuple[str, ...]
    decoder: Path
    source_evidence: SourceEvidence


def _validate_request(client: Any, request: ObservationRequest) -> None:
    if not isinstance(request, ObservationRequest):
        raise ValueError("request must be an ObservationRequest")
    for value in (request.parent_task_id, request.base_table_id, request.inverse_table_id):
        tasks.positive_id(value)
    base.ident(request.database)
    base.ident(request.table)
    family = catalog.ExpectedFamily(
        request.logical_name, request.kind, request.source_columns)
    catalog._validate_expected((family,))
    if request.kind not in {"native_signed", "native_unsigned", "hidden_increment"}:
        raise ValueError("live copy-window observation requires one native family")
    if not callable(getattr(client, "run", None)):
        raise ValueError("client must expose the existing SQL run contract")
    source = request.source_evidence
    if not isinstance(source, SourceEvidence):
        raise ValueError("source_evidence must be a SourceEvidence record")
    commits = (source.server_source_commit, source.decoder_source_commit)
    if any(not isinstance(value, str) or COMMIT_RE.fullmatch(value) is None
           for value in commits):
        raise ValueError("server and decoder source commits must be exact 40-hex identities")
    if (not isinstance(source.decoder_binary_sha256, str)
            or SHA256_RE.fullmatch(source.decoder_binary_sha256) is None):
        raise ValueError("decoder binary SHA256 must be exact lowercase 64-hex")
    if (source.server_source_commit != source.decoder_source_commit
            or source.caller_verified_same_source is not True
            or not isinstance(source.verification_reference, str)
            or not source.verification_reference.strip()
            or len(source.verification_reference) > 1000):
        raise ValueError("caller must provide positive same-source verification evidence")


def tablet_mapping_sql(inverse_id: int, docword_id: int) -> str:
    inverse_id = tasks.positive_id(inverse_id)
    docword_id = tasks.positive_id(docword_id)
    if inverse_id == docword_id:
        raise ValueError("physical source and target IDs must differ")
    return ("SELECT CAST(tablet_id AS CHAR),CAST(table_id AS CHAR) "
            "FROM oceanbase.__all_tablet_to_table "
            f"WHERE table_id IN ({inverse_id},{docword_id}) ORDER BY table_id,tablet_id")


def parse_tablet_mapping(rows: Sequence[Sequence[str]], inverse_id: int,
                         docword_id: int) -> dict[int, tuple[int, ...]]:
    expected = {tasks.positive_id(inverse_id), tasks.positive_id(docword_id)}
    mapped: dict[int, list[int]] = {table_id: [] for table_id in expected}
    seen: set[int] = set()
    for row in rows:
        if (not isinstance(row, Sequence) or isinstance(row, (str, bytes)) or len(row) != 2):
            raise base.ProbeFailure("tablet mapping row is malformed")
        try:
            tablet_id = tasks.positive_id(base.parse_decimal_id(row[0]))
            table_id = tasks.positive_id(base.parse_decimal_id(row[1]))
        except (TypeError, ValueError, base.ProbeFailure) as exc:
            raise base.ProbeFailure("tablet mapping identity is malformed") from exc
        if table_id not in expected or tablet_id in seen:
            raise base.ProbeFailure("tablet mapping is duplicate or outside the bound pair")
        seen.add(tablet_id)
        mapped[table_id].append(tablet_id)
    if any(not tablets for tablets in mapped.values()):
        raise base.CoverageBoundary("physical inverse/docword tablet mapping is incomplete")
    return {table_id: tuple(sorted(tablets)) for table_id, tablets in mapped.items()}


def acquired_snapshot_sql(tablet_ids: Sequence[int]) -> str:
    ids = tuple(sorted({tasks.positive_id(value) for value in tablet_ids}))
    if not ids:
        raise ValueError("at least one exact tablet ID is required")
    return ("SELECT CAST(snapshot_type AS CHAR),CAST(snapshot_scn AS CHAR),"
            "CAST(schema_version AS CHAR),CAST(tablet_id AS CHAR) "
            "FROM oceanbase.__all_acquired_snapshot WHERE snapshot_type=1 "
            f"AND tablet_id IN ({','.join(map(str, ids))}) "
            "ORDER BY snapshot_scn,tablet_id")


def parse_snapshot_hold(rows: Sequence[Sequence[str]], snapshot_version: int,
                        mapping: Mapping[int, Sequence[int]]) -> tuple[tuple[int, int, int | None, int], ...]:
    tasks.positive_id(snapshot_version)
    expected_tablets = {tablet for tablets in mapping.values() for tablet in tablets}
    parsed: list[tuple[int, int, int | None, int]] = []
    for row in rows:
        if (not isinstance(row, Sequence) or isinstance(row, (str, bytes)) or len(row) != 4):
            raise base.ProbeFailure("acquired snapshot row is malformed")
        try:
            snapshot_type = base.parse_decimal_id(row[0])
            snapshot_scn = base.parse_decimal_id(row[1])
            schema_version = (None if row[2] in {"NULL", r"\N"}
                              else base.parse_decimal_id(row[2]))
            tablet_id = base.parse_decimal_id(row[3])
        except (TypeError, base.ProbeFailure) as exc:
            raise base.ProbeFailure("acquired snapshot identity is malformed") from exc
        if (snapshot_type != 1 or snapshot_scn <= 0
                or (schema_version is not None and schema_version < 0)
                or tablet_id <= 0 or tablet_id not in expected_tablets):
            raise base.ProbeFailure("acquired snapshot row contradicts the bounded request")
        parsed.append((snapshot_type, snapshot_scn, schema_version, tablet_id))
    matching = tuple(sorted(
        (row for row in parsed if row[1] == snapshot_version),
        key=lambda row: (row[3], -1 if row[2] is None else row[2])))
    held = {row[3] for row in matching}
    if not expected_tablets.issubset(held):
        raise base.CoverageBoundary("snapshot hold does not cover the physical source and target")
    return matching


def _run_rows(runner: Any, sql: str, evidence: dict[str, Any], label: str) -> list[list[str]]:
    evidence[label] = {"sql": sql}
    try:
        rows = runner.run(sql)
    except Exception as exc:
        evidence[label].update(error_type=type(exc).__name__, error=str(exc)[:1000])
        if isinstance(exc, (base.CoverageBoundary, base.ProbeFailure)):
            raise
        raise base.ProbeFailure(f"{label} SQL failed") from exc
    evidence[label]["rows"] = rows
    return rows


def _capture_parent(runner: Any, request: ObservationRequest,
                    evidence: dict[str, Any]) -> dict[str, Any]:
    parent_evidence: dict[str, Any] = {}
    evidence["parent"] = parent_evidence
    try:
        return tasks.capture_parent(
            runner, request.decoder, request.source_evidence.decoder_binary_sha256,
            request.parent_task_id, request.base_table_id, request.inverse_table_id,
            parent_evidence)
    except tasks.ObservationUnavailable as exc:
        raise base.CoverageBoundary(str(exc)) from exc
    except tasks.ObservationFailure as exc:
        raise base.ProbeFailure(str(exc)) from exc


def _precheck_parent(parent: dict[str, Any], kind: str) -> None:
    """Run every parent/status/native check before requiring a positive child ID."""
    expected_types = {"native_signed": 3, "native_unsigned": 4, "hidden_increment": 2}
    if kind not in expected_types or parent.get("status") != "OBSERVED":
        raise base.ProbeFailure("parent message was not successfully observed as a native family")
    captured = parent.get("captured", {})
    metadata = captured.get("metadata", {})
    decoded = tasks.validate_decoded(parent.get("decoded"), captured.get("message_bytes"))
    if decoded["doc_id_type"] != expected_types[kind] or decoded["use_doc_id"]:
        raise base.ProbeFailure("captured parent does not have the expected native identity")
    for prefix, table_field in zip(tasks.PREFIXES[:2], tasks.TABLE_FIELDS[:2]):
        if (decoded[table_field] != tasks.UINT64_MAX
                or decoded[prefix + "_task_id"] > 0
                or decoded[prefix + "_schema_owned_by_parent"]):
            raise base.ProbeFailure("native parent contains an impossible mapping identity")
    if metadata.get("status") == 99:
        raise base.ProbeFailure("FTS parent has entered FAIL")
    if metadata.get("status") != 28:
        raise base.CoverageBoundary("parent is not in WAIT_AUX_TABLE_COMPLEMENT")
    if not all(decoded[prefix + "_task_submitted"] for prefix in tasks.PREFIXES[:2]):
        raise base.ProbeFailure("WAIT_AUX native parent lacks durable mapping no-ops")


def _sample(runner: Any, request: ObservationRequest, evidence: dict[str, Any]) -> dict[str, Any]:
    parent = _capture_parent(runner, request, evidence)
    _precheck_parent(parent, request.kind)
    decoded = parent["decoded"]
    try:
        child_id = tasks.positive_id(decoded["fts_doc_word_task_id"])
    except ValueError as exc:
        raise base.ProbeFailure("copy-window parent lacks a positive docword child ID") from exc
    child_rows = _run_rows(
        runner, tasks.native_copy_child_sql(child_id), evidence, "docword_child")
    try:
        binding = tasks.bind_native_copy_task(parent, child_rows, request.kind)
    except tasks.ObservationUnavailable as exc:
        raise base.CoverageBoundary(str(exc)) from exc
    except tasks.ObservationFailure as exc:
        raise base.ProbeFailure(str(exc)) from exc
    catalog_reads: list[dict[str, Any]] = []
    evidence["catalog_reads"] = catalog_reads
    catalog_runner = selector.RecordingRunner(runner, catalog_reads)
    try:
        snapshot = catalog.read_multi_fts_catalog(
            catalog_runner, request.database, request.table, include_show_index=False)
    except base.CoverageBoundary:
        if catalog_runner.failure is not None:
            raise catalog_runner.failure
        raise
    evidence["catalog"] = asdict(snapshot)
    resolution = catalog.resolve_native_copy_window(
        snapshot.base_row, snapshot.base_columns, snapshot.all_aux,
        catalog.ExpectedFamily(request.logical_name, request.kind, request.source_columns),
        binding["inverse_table_id"], binding["docword_table_id"])
    evidence["catalog_resolution"] = asdict(resolution)
    if (resolution.base_table_id != binding["base_table_id"]
            or resolution.family.doc_id_column_id != binding["doc_id_source_col_id"]):
        raise base.ProbeFailure("catalog identity differs from the bound parent/base/source")
    mapping_rows = _run_rows(
        runner, tablet_mapping_sql(binding["inverse_table_id"], binding["docword_table_id"]),
        evidence, "tablet_mapping")
    mapping = parse_tablet_mapping(
        mapping_rows, binding["inverse_table_id"], binding["docword_table_id"])
    evidence["physical_mapping"] = mapping
    tablet_ids = tuple(tablet for tablets in mapping.values() for tablet in tablets)
    snapshot_rows = _run_rows(
        runner, acquired_snapshot_sql(tablet_ids), evidence, "acquired_snapshot")
    hold = parse_snapshot_hold(snapshot_rows, binding["snapshot_version"], mapping)
    evidence["matching_snapshot_hold"] = hold
    return {"parent": parent, "binding": binding, "resolution": resolution,
            "mapping": mapping, "snapshot_hold": hold}


def _compare_samples(first: dict[str, Any], second: dict[str, Any]) -> None:
    immutable_binding = ("kind", "base_table_id", "parent_task_id", "inverse_table_id",
                         "docword_table_id", "docword_task_id", "doc_id_source_col_id")
    if any(first["binding"][field] != second["binding"][field]
           for field in immutable_binding):
        raise base.ProbeFailure("durable parent/child identity changed between bounded reads")
    first_meta = first["parent"]["captured"]["metadata"]
    second_meta = second["parent"]["captured"]["metadata"]
    for field in ("task_id", "ddl_type", "object_id", "target_object_id", "parent_task_id",
                  "task_version"):
        if first_meta[field] != second_meta[field]:
            raise base.ProbeFailure("parent identity changed between bounded reads")
    if (first["parent"]["captured"]["message_sha256"]
            != second["parent"]["captured"]["message_sha256"]
            or any(first["binding"][field] != second["binding"][field]
                   for field in ("snapshot_version", "execution_id", "trace_id"))
            or asdict(first["resolution"]) != asdict(second["resolution"])
            or first["mapping"] != second["mapping"]
            or first["snapshot_hold"] != second["snapshot_hold"]):
        raise base.CoverageBoundary("copy window changed during the non-atomic bounded sample")


def observe_native_copy_window(
    client: Any,
    request: ObservationRequest,
    *,
    overall_timeout: float = 60.0,
    max_sql_calls: int = MAX_SQL_CALLS,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Read the window once and immediately re-read its critical identities."""
    _validate_request(client, request)
    runner = functional.DeadlineRunner(
        client, overall_timeout, clock=clock, max_calls=max_sql_calls)
    evidence: dict[str, Any] = {
        "status": "RUNNING", "scope": SCOPE, "atomic": False,
        "recovery_validated": False,
        "source_evidence": asdict(request.source_evidence),
        "source_proof_note": (
            "caller asserted same-source evidence; this adapter validates and records "
            "the assertion and hashes but does not prove the decoder build provenance"),
        "samples": [], "overall_timeout_seconds": overall_timeout,
        "max_sql_calls": max_sql_calls,
    }
    try:
        for label in ("initial", "immediate_reread"):
            sample_evidence: dict[str, Any] = {"label": label}
            evidence["samples"].append(sample_evidence)
            sample = _sample(runner, request, sample_evidence)
            sample_evidence["status"] = "OBSERVED"
            if label == "initial":
                first = sample
            else:
                second = sample
        _compare_samples(first, second)
        evidence.update(status="OBSERVED", binding=first["binding"],
                        sql_calls=runner.calls, dispatched_sql_calls=runner.dispatched_calls,
                        note="stable double-read observation; not an atomic snapshot")
        return evidence
    except Exception as exc:
        boundary = isinstance(exc, base.CoverageBoundary)
        evidence.update(status="COVERAGE_BOUNDARY" if boundary else "FAIL",
                        error_type=type(exc).__name__, error=str(exc)[:1000],
                        sql_calls=runner.calls, dispatched_sql_calls=runner.dispatched_calls)
        setattr(exc, "observation_evidence", evidence)
        raise
