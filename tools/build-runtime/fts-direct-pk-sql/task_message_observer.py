"""Read one FTS parent record using the matching kernel decoder.

This helper observes serialized fields. It does not validate live schemas,
task-state transitions, ownership, or cleanup and performs no mutations.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any


MAX_MESSAGE_BYTES = 1024 * 1024
MAX_DECODER_OUTPUT = 16384
UINT64_MAX = 2**64 - 1
INT64_MAX = 2**63 - 1
FTS_DDL_TYPE = 7  # src/share/ob_ddl_common.h at product 603d57549.
PREFIXES = ("rowkey_doc", "doc_rowkey", "domain_index_aux", "fts_doc_word")
TABLE_FIELDS = ("rowkey_doc_aux_table_id", "doc_rowkey_aux_table_id",
                "domain_index_aux_table_id", "fts_doc_word_aux_table_id")
ROW_FIELDS = ("task_id", "ddl_type", "object_id", "target_object_id", "status",
              "parent_task_id", "task_version", "execution_id", "trace_id", "message")


class ObservationFailure(RuntimeError):
    pass


class ObservationUnavailable(RuntimeError):
    """The exact task has already disappeared or is not yet observable."""


def positive_id(value: int) -> int:
    if type(value) is not int or not 0 < value < UINT64_MAX:
        raise ValueError("an exact positive task/table ID is required")
    return value


def validate_hex(message: str) -> bytes:
    if (not isinstance(message, str) or not message or len(message) % 2
            or len(message) > 2 * MAX_MESSAGE_BYTES
            or re.fullmatch(r"[0-9a-fA-F]+", message) is None):
        raise ObservationFailure("task message is not bounded, complete hexadecimal text")
    return bytes.fromhex(message)


def parent_sql(task_id: int) -> str:
    positive_id(task_id)
    # message is ALREADY hexadecimal text. SUBSTRING bounds server output;
    # the extra character makes an oversized message a visible failure.
    return ("SELECT task_id,ddl_type,object_id,target_object_id,status,parent_task_id,"
            "task_version,execution_id,trace_id,"
            f"SUBSTRING(message,1,{2 * MAX_MESSAGE_BYTES + 1}) "
            "FROM oceanbase.__all_ddl_task_status "
            f"WHERE task_id={task_id} LIMIT 2")


def parse_parent(rows: list[list[str]], task_id: int, base_id: int,
                 target_id: int) -> dict[str, Any]:
    for identity in (task_id, base_id, target_id):
        positive_id(identity)
    if not rows:
        raise ObservationUnavailable("exact FTS parent row is absent")
    if len(rows) != 1 or len(rows[0]) != len(ROW_FIELDS):
        raise ObservationFailure("FTS parent record has an ambiguous row shape")
    raw = dict(zip(ROW_FIELDS, rows[0]))
    metadata: dict[str, Any] = {}
    for name in ROW_FIELDS[:-2]:
        value = raw[name]
        # ObDDLTaskRecord::is_valid permits the not-yet-executed sentinel -1.
        pattern = r"-1|0|[1-9][0-9]*" if name == "execution_id" else r"0|[1-9][0-9]*"
        if not isinstance(value, str) or re.fullmatch(pattern, value) is None:
            raise ObservationFailure(f"non-canonical parent metadata: {name}")
        parsed = int(value)
        maximum = INT64_MAX if name == "execution_id" else UINT64_MAX
        if parsed > maximum:
            raise ObservationFailure(f"parent metadata out of range: {name}")
        metadata[name] = parsed
    if (metadata["task_id"] != task_id or metadata["object_id"] != base_id
            or metadata["target_object_id"] != target_id
            or metadata["ddl_type"] != FTS_DDL_TYPE):
        raise ObservationFailure("captured parent identity/type differs from requested FTS task")
    trace = raw["trace_id"]
    if not isinstance(trace, str) or re.fullmatch(r"Y[0-9A-Fa-f]+(?:-[0-9A-Fa-f]+)+", trace) is None:
        raise ObservationFailure("parent trace identity is unreadable")
    metadata["trace_id"] = trace
    payload = validate_hex(raw["message"])
    return {"metadata": metadata, "message_hex": raw["message"],
            "message_bytes": len(payload), "message_sha256": hashlib.sha256(payload).hexdigest()}


def validate_decoded(decoded: Any, message_bytes: int) -> dict[str, Any]:
    unsigned = {"format_version", "message_bytes", "doc_id_type", "doc_id_source_col_id",
                "dependency_count", *TABLE_FIELDS}
    signed = {*(prefix + "_task_id" for prefix in PREFIXES), "drop_index_task_id"}
    flags = {"use_doc_id", "rowkey_doc_schema_owned_by_parent", "doc_rowkey_schema_owned_by_parent",
             "drop_index_task_submitted", "dependency_set_exact", "roundtrip_exact",
             *(prefix + "_task_submitted" for prefix in PREFIXES),
             *(prefix + "_succeeded" for prefix in PREFIXES),
             *(prefix + "_dependency_exact" for prefix in PREFIXES)}
    if not isinstance(decoded, dict) or set(decoded) != unsigned | signed | flags:
        raise ObservationFailure("kernel decoder returned an unexpected field set")
    for field in unsigned:
        if type(decoded[field]) is not int or not 0 <= decoded[field] <= UINT64_MAX:
            raise ObservationFailure(f"invalid unsigned decoder field: {field}")
    for field in signed:
        if type(decoded[field]) is not int or not -(2**63) <= decoded[field] <= INT64_MAX:
            raise ObservationFailure(f"invalid signed decoder field: {field}")
    for field in flags:
        if type(decoded[field]) is not bool:
            raise ObservationFailure(f"invalid boolean decoder field: {field}")
    if (decoded["format_version"] != 1 or decoded["message_bytes"] != message_bytes
            or decoded["doc_id_type"] not in range(5) or not decoded["roundtrip_exact"]):
        raise ObservationFailure("kernel decoder format, size, type or roundtrip mismatch")
    positive_children = sum(decoded[prefix + "_task_id"] > 0 for prefix in PREFIXES)
    if (not decoded["dependency_set_exact"] or decoded["dependency_count"] != positive_children
            or not all(decoded[prefix + "_dependency_exact"] for prefix in PREFIXES)):
        raise ObservationFailure("reconstructed child dependency identity is inconsistent")
    return decoded


def decode_message(decoder: Path, expected_sha256: str, message: str,
                   evidence: dict[str, Any], timeout: float = 15) -> dict[str, Any]:
    payload = validate_hex(message)
    if not 0 < timeout <= 60:
        raise ValueError("decoder timeout must be in (0,60]")
    if re.fullmatch(r"[0-9a-f]{64}", expected_sha256) is None:
        raise ValueError("an exact decoder SHA256 is required")
    decoder = decoder.resolve(strict=True)
    if not decoder.is_file() or not os.access(decoder, os.X_OK):
        raise ObservationFailure("kernel decoder is not an executable file")
    with decoder.open("rb") as stream:
        actual_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual_hash != expected_sha256:
        raise ObservationFailure("kernel decoder hash does not match the caller's pinned artifact")
    evidence.update(decoder_path=str(decoder), decoder_sha256=actual_hash, timeout_seconds=timeout)
    with tempfile.TemporaryDirectory(prefix="fts-parent-message-") as directory:
        source = Path(directory) / "message.hex"
        source.write_text(message + "\n", encoding="ascii")
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            try:
                result = subprocess.run([str(decoder), "--decode-task-message", str(source)],
                                        stdout=stdout, stderr=stderr, timeout=timeout, check=False)
            except subprocess.TimeoutExpired as exc:
                raise ObservationFailure("kernel decoder timed out") from exc
            stdout.seek(0)
            stderr.seek(0)
            output = stdout.read(MAX_DECODER_OUTPUT + 1)
            diagnostic = stderr.read(MAX_DECODER_OUTPUT + 1)
        evidence.update(returncode=result.returncode,
                        stderr=diagnostic[:MAX_DECODER_OUTPUT].decode("utf-8", errors="replace"),
                        stderr_truncated=len(diagnostic) > MAX_DECODER_OUTPUT)
    if result.returncode or len(output) > MAX_DECODER_OUTPUT:
        raise ObservationFailure("kernel decoder failed or exceeded its output limit")
    try:
        decoded = json.loads(output)
    except (ValueError, UnicodeError) as exc:
        raise ObservationFailure("kernel decoder did not return one JSON object") from exc
    return validate_decoded(decoded, len(payload))


def capture_parent(runner: Any, decoder: Path, decoder_sha256: str, task_id: int,
                   base_id: int, target_id: int, evidence: dict[str, Any]) -> dict[str, Any]:
    """Caller supplies its deadline-bound SQL runner and proven owned task IDs."""
    for identity in (task_id, base_id, target_id):
        positive_id(identity)
    sql = parent_sql(task_id)
    evidence.update(status="RUNNING", sql=sql,
                    scope="captured parent metadata and real-kernel decoded message only",
                    not_proven=["live schema identity", "cleanup ownership", "task-state validity",
                                "restart or recovery", "decoder-to-server source equivalence"])
    try:
        rows = runner.run(sql)
        evidence["rows"] = rows
        captured = parse_parent(rows, task_id, base_id, target_id)
        evidence["captured"] = captured
        evidence["decoder"] = {}
        decoded = decode_message(decoder, decoder_sha256, captured["message_hex"], evidence["decoder"])
        evidence.update(status="OBSERVED", decoded=decoded)
        return evidence
    except Exception as exc:
        evidence.update(status="UNAVAILABLE" if isinstance(exc, ObservationUnavailable) else "FAIL",
                        error_type=type(exc).__name__, error=str(exc)[:1000])
        raise
