#!/usr/bin/env python3
"""Bounded offline-resolvable catalog evidence for multiple local FTS families.

This helper is intentionally not imported by the production diagnostics runner.
It reads catalog rows through the existing probe client and exposes a pure resolver.
Only local inverse/docword type pair 13/14 can produce positive evidence.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import re
from typing import Any, Literal, Mapping, Sequence

import direct_pk_correctness_probe as base


VIRTUAL_GENERATED_FLAG = 1 << 0
LOCAL_INVERSE_TYPE = 13
LOCAL_DOCWORD_TYPE = 14
UNSUPPORTED_PAIRS = {16: 17, 19: 20}
GLOBAL_MAPPING_TYPES = {15, 18}
LOCAL_MAPPING_TYPES = {11, 12}
ALL_PAIR_TYPES = {13, 14, 16, 17, 19, 20}
# ObStringTC plus ObTextTC at the pinned source revision.
STRING_TYPES = {22, 23, 24, 27, 28, 29, 30}
AVAILABLE_STATUS = 2
# Source: src/share/schema/ob_schema_struct.h at the pinned product revision.
UNAVAILABLE_STATUS = 1
INDEX_TABLE_TYPE = 5
USER_ROWKEY_LENGTH = 16 * 1024
HIDDEN_PK_COLUMN_ID = 1
HIDDEN_PK_COLUMN_NAME = "__pk_increment"


@dataclass(frozen=True)
class ExpectedFamily:
    logical_name: str
    kind: Literal["native_signed", "native_unsigned", "hidden_increment", "sequence"]
    user_source_columns: tuple[str, ...]


@dataclass(frozen=True)
class SourceIdentities:
    base_table_id: int
    aux_table_ids: frozenset[int]
    aux_internal_names: frozenset[str]


@dataclass(frozen=True)
class CatalogSnapshot:
    base_row: dict[str, Any]
    base_columns: tuple[dict[str, Any], ...]
    all_aux: tuple[dict[str, Any], ...]
    show_index_rows: tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class FamilyResolution:
    logical_name: str
    kind: str
    user_source_columns: tuple[str, ...]
    inverse_table_id: int
    inverse_table_name: str
    docword_table_id: int
    docword_table_name: str
    doc_id_column_id: int
    word_column_id: int


@dataclass(frozen=True)
class MultiFamilyResolution:
    verified: bool
    scope: str
    base_table_id: int
    database_id: int
    families: tuple[FamilyResolution, ...]
    mapping_table_ids: tuple[int, ...]
    base_columns: tuple[dict[str, Any], ...]
    all_aux: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class NativeCopyWindowResolution:
    scope: str
    base_table_id: int
    database_id: int
    family: FamilyResolution
    base_columns: tuple[dict[str, Any], ...]
    all_aux: tuple[dict[str, Any], ...]


def _catalog_query(client: base.Client, sql: str) -> list[list[str]]:
    try:
        return client.run(sql)
    except Exception as exc:
        raise base.CoverageBoundary(f"catalog SQL unavailable: {exc}") from exc


def _catalog_int(value: str, label: str, *, positive: bool = False) -> int:
    try:
        parsed = base.parse_decimal_id(value)
    except Exception as exc:
        raise base.ProbeFailure(f"non-canonical catalog integer: {label}") from exc
    if positive and parsed <= 0:
        raise base.ProbeFailure(f"catalog {label} must be positive")
    return parsed


def _parse_column(values: Sequence[str], *, with_expression: bool = False) -> dict[str, Any]:
    if len(values) != (12 if with_expression else 11):
        raise base.ProbeFailure("successful column catalog read has an unexpected shape")
    column = {
        "id": _catalog_int(values[0], "column ID", positive=True),
        "name": values[1],
        "position": _catalog_int(values[2], "rowkey position"),
        "index_position": _catalog_int(values[3], "index position"),
        "type": _catalog_int(values[4], "column type"),
        "length": _catalog_int(values[5], "column length"),
        "nullable": _catalog_int(values[6], "nullable"),
        "hidden": _catalog_int(values[7], "hidden"),
        "collation": _catalog_int(values[8], "collation"),
        "flags": _catalog_int(values[9], "column flags"),
        "schema_version": _catalog_int(values[10], "column schema version"),
    }
    if with_expression:
        column["cur_default_value_hex"] = None if values[11] in {"NULL", r"\N"} else values[11]
    return column


def read_multi_fts_catalog(client: base.Client, db: str, table: str, *,
                           include_show_index: bool = True) -> CatalogSnapshot:
    """Read a complete owned-table catalog snapshot through the existing client."""
    if not isinstance(include_show_index, bool):
        raise ValueError("include_show_index must be a bool")
    # Validate identifiers before any SQL. Text predicates still use hex literals.
    base.ident(db)
    base.ident(table)
    base_sql = (
        "SELECT CAST(t.table_id AS CHAR),CAST(t.database_id AS CHAR),"
        "t.table_name,CAST(t.table_type AS CHAR),CAST(t.schema_version AS CHAR) "
        "FROM oceanbase.__all_database d "
        "JOIN oceanbase.__all_table t ON t.database_id=d.database_id "
        f"WHERE d.database_name={base.sql_text(db)} "
        f"AND t.table_name={base.sql_text(table)} AND t.table_type IN (0,3)"
    )
    rows = _catalog_query(client, base_sql)
    if len(rows) != 1 or len(rows[0]) != 5:
        raise base.ProbeFailure("successful base catalog read is empty, ambiguous or malformed")
    base_row = {
        "id": _catalog_int(rows[0][0], "base table ID", positive=True),
        "database_id": _catalog_int(rows[0][1], "database ID", positive=True),
        "name": rows[0][2],
        "table_type": _catalog_int(rows[0][3], "base table type"),
        "schema_version": _catalog_int(rows[0][4], "base schema version"),
    }
    if base_row["name"] != table:
        raise base.ProbeFailure("base catalog returned a different table name")
    base_id = base_row["id"]
    database_id = base_row["database_id"]

    columns_sql = (
        "SELECT CAST(column_id AS CHAR),column_name,CAST(rowkey_position AS CHAR),"
        "CAST(index_position AS CHAR),CAST(data_type AS CHAR),CAST(data_length AS CHAR),"
        "CAST(nullable AS CHAR),CAST(is_hidden AS CHAR),CAST(collation_type AS CHAR),"
        "CAST(column_flags AS CHAR),CAST(schema_version AS CHAR),HEX(cur_default_value_v2) "
        "FROM oceanbase.__all_column "
        f"WHERE table_id={base_id} ORDER BY column_id"
    )
    column_rows = _catalog_query(client, columns_sql)
    if not column_rows:
        raise base.ProbeFailure("base column catalog returned no rows")
    base_columns = tuple(_parse_column(row, with_expression=True) for row in column_rows)

    aux_sql = (
        "SELECT CAST(a.table_id AS CHAR),a.table_name,CAST(a.database_id AS CHAR),"
        "CAST(a.data_table_id AS CHAR),CAST(a.table_type AS CHAR),"
        "CAST(a.index_status AS CHAR),CAST(a.index_type AS CHAR),"
        "CAST(a.rowkey_column_num AS CHAR),CAST(a.schema_version AS CHAR),"
        "CAST(c.column_id AS CHAR),c.column_name,CAST(c.rowkey_position AS CHAR),"
        "CAST(c.index_position AS CHAR),CAST(c.data_type AS CHAR),"
        "CAST(c.data_length AS CHAR),CAST(c.nullable AS CHAR),"
        "CAST(c.is_hidden AS CHAR),CAST(c.collation_type AS CHAR),"
        "CAST(c.column_flags AS CHAR),CAST(c.schema_version AS CHAR) "
        "FROM oceanbase.__all_table a "
        "LEFT JOIN oceanbase.__all_column c ON c.table_id=a.table_id "
        f"WHERE a.database_id={database_id} AND a.data_table_id={base_id} "
        "ORDER BY a.table_id,c.column_id"
    )
    aux_rows = _catalog_query(client, aux_sql)
    if not aux_rows:
        raise base.ProbeFailure("auxiliary catalog returned no rows")
    grouped: dict[int, dict[str, Any]] = {}
    for row in aux_rows:
        if len(row) != 20:
            raise base.ProbeFailure("successful auxiliary catalog read has an unexpected shape")
        aux_id = _catalog_int(row[0], "auxiliary table ID", positive=True)
        metadata = {
            "id": aux_id,
            "name": row[1],
            "database_id": _catalog_int(row[2], "auxiliary database ID", positive=True),
            "data_table_id": _catalog_int(row[3], "auxiliary data table ID", positive=True),
            "table_type": _catalog_int(row[4], "auxiliary table type"),
            "status": _catalog_int(row[5], "index status"),
            "index_type": _catalog_int(row[6], "index type"),
            "rowkey_column_num": _catalog_int(row[7], "rowkey column count"),
            "schema_version": _catalog_int(row[8], "auxiliary schema version"),
        }
        if aux_id not in grouped:
            grouped[aux_id] = {**metadata, "columns": []}
        elif any(grouped[aux_id][key] != value for key, value in metadata.items()):
            raise base.ProbeFailure("auxiliary metadata changed within joined catalog rows")
        if row[9] not in {"NULL", r"\N", ""}:
            grouped[aux_id]["columns"].append(_parse_column(row[9:]))
    all_aux = []
    for aux in grouped.values():
        aux["columns"] = tuple(aux["columns"])
        all_aux.append(aux)

    show_rows: Sequence[Sequence[str]] = ()
    if include_show_index:
        show_sql = f"SHOW INDEX FROM {base.ident(db)}.{base.ident(table)}"
        show_rows = _catalog_query(client, show_sql)
        if not show_rows:
            raise base.ProbeFailure("SHOW INDEX returned no rows")
    return CatalogSnapshot(deepcopy(base_row), deepcopy(base_columns),
                           deepcopy(tuple(all_aux)),
                           tuple(tuple(value for value in row) for row in show_rows))


def _validate_expected(expected_families: Sequence[ExpectedFamily]) -> tuple[ExpectedFamily, ...]:
    try:
        expected = tuple(expected_families)
    except TypeError as exc:
        raise ValueError("expected_families must be a sequence") from exc
    if not expected:
        raise ValueError("at least one expected FTS family is required")
    names: set[str] = set()
    for family in expected:
        if not isinstance(family, ExpectedFamily):
            raise ValueError("expected_families must contain ExpectedFamily records")
        base.ident(family.logical_name)
        if family.kind not in {
                "native_signed", "native_unsigned", "hidden_increment", "sequence"}:
            raise ValueError(f"invalid expected FTS family kind: {family.kind!r}")
        if family.logical_name in names:
            raise ValueError("duplicate expected FTS logical name")
        names.add(family.logical_name)
        if not family.user_source_columns or len(set(family.user_source_columns)) != len(family.user_source_columns):
            raise ValueError("expected source columns must be nonempty and unique")
        for column in family.user_source_columns:
            base.ident(column)
    return expected


def _validate_columns(columns: Sequence[Mapping[str, Any]], label: str) -> tuple[Mapping[str, Any], ...]:
    try:
        result = tuple(columns)
    except TypeError as exc:
        raise base.ProbeFailure(f"{label} columns are malformed") from exc
    numeric_fields = ("id", "position", "index_position", "type", "length", "nullable",
                      "hidden", "collation", "flags", "schema_version")
    for column in result:
        if not isinstance(column, Mapping) or not isinstance(column.get("name"), str):
            raise base.ProbeFailure(f"{label} has a malformed column")
        if any(not isinstance(column.get(field), int) for field in numeric_fields):
            raise base.ProbeFailure(f"{label} has noninteger column metadata")
        if (column["position"] < 0 or column["index_position"] < 0 or column["length"] < 0
                or column["nullable"] not in {0, 1} or column["hidden"] not in {0, 1}
                or column["flags"] < 0):
            raise base.ProbeFailure(f"{label} has invalid column metadata")
    ids = [column["id"] for column in result]
    if any(not isinstance(column_id, int) or column_id <= 0 for column_id in ids):
        raise base.ProbeFailure(f"{label} has an invalid column ID")
    if len(set(ids)) != len(ids):
        raise base.ProbeFailure(f"{label} has duplicate column IDs")
    return result


def _source_names(base_id: int, logical_name: str) -> tuple[str, str]:
    # Exact grammar at 11d147604: build_fts_aux_index_name, then
    # ObTableSchema::build_index_table_name. Keep it centralized and pinned.
    inverse = f"__idx_{base_id}_{logical_name}"
    return inverse, f"{inverse}_fts_doc_word"


def _show_sources(base_name: str, rows: Sequence[Sequence[str]],
                  expected: tuple[ExpectedFamily, ...]) -> dict[str, tuple[str, ...]]:
    groups: dict[str, list[Sequence[str]]] = {}
    fulltext_names: set[str] = set()
    for row in rows:
        if (not isinstance(row, Sequence) or isinstance(row, (str, bytes)) or len(row) < 12
                or any(not isinstance(value, str) for value in row) or row[0] != base_name):
            raise base.ProbeFailure("SHOW INDEX result is malformed or belongs to another table")
        groups.setdefault(row[2], []).append(row)
        if row[10].upper() == "FULLTEXT":
            fulltext_names.add(row[2])
    expected_names = {family.logical_name for family in expected}
    if fulltext_names != expected_names:
        raise base.ProbeFailure("SHOW INDEX FULLTEXT names differ from expected families")
    resolved: dict[str, tuple[str, ...]] = {}
    for family in expected:
        group = groups.get(family.logical_name, [])
        if not group or any(row[10].upper() != "FULLTEXT" or row[11].lower() != "available"
                            for row in group):
            raise base.ProbeFailure("expected SHOW INDEX family is missing or unavailable")
        positioned: list[tuple[int, str]] = []
        for row in group:
            position = _catalog_int(row[3], "SHOW INDEX sequence", positive=True)
            positioned.append((position, row[4]))
        if sorted(position for position, _ in positioned) != list(range(1, len(group) + 1)):
            raise base.ProbeFailure("SHOW INDEX source positions are duplicate or gapped")
        sources = tuple(column for _, column in sorted(positioned))
        if sources != family.user_source_columns:
            raise base.ProbeFailure("SHOW INDEX source columns differ from expected family")
        resolved[family.logical_name] = sources
    return resolved


def _classify_pair_table(aux: Mapping[str, Any], inverse: bool) -> tuple[str, int, int, Mapping[str, Any]]:
    columns = _validate_columns(aux.get("columns", ()), "FTS auxiliary")
    if aux.get("rowkey_column_num") != 2:
        raise base.ProbeFailure("FTS auxiliary rowkey count is not two")
    rowkey = [column for column in columns if column.get("position", 0) > 0]
    if sorted(column.get("position") for column in rowkey) != [1, 2]:
        raise base.ProbeFailure("FTS auxiliary rowkey positions are not exactly one and two")
    direct = [column for column in columns if column.get("flags", 0) & base.DIRECT_FLAG]
    sequence = [column for column in columns if column.get("flags", 0) & base.DOC_ID_FLAG]
    words = [column for column in columns if column.get("flags", 0) & base.WORD_FLAG]
    if direct and sequence:
        raise base.ProbeFailure("FTS auxiliary mixes native and sequence doc-ID roles")
    hidden = [column for column in rowkey
              if column.get("id") == HIDDEN_PK_COLUMN_ID
              and column.get("type") == base.UINT_TYPE]
    if not direct and not sequence and not hidden:
        raise base.ProbeFailure("FTS auxiliary lacks a persisted doc-ID role")
    if hidden and (direct or sequence):
        raise base.ProbeFailure("hidden increment FTS doc-ID has a conflicting persisted role")
    docs = direct or sequence or hidden
    if len(docs) != 1 or len(words) != 1:
        raise base.ProbeFailure("FTS auxiliary lacks a unique doc-ID or word role")
    doc, word = docs[0], words[0]
    conflicting_doc_flags = (base.WORD_FLAG
                             | (base.DOC_ID_FLAG if direct or hidden else base.DIRECT_FLAG)
                             | (base.DIRECT_FLAG if sequence or hidden else 0))
    if doc["flags"] & conflicting_doc_flags:
        raise base.ProbeFailure("FTS doc-ID column has conflicting roles")
    if word["flags"] & (base.DIRECT_FLAG | base.DOC_ID_FLAG):
        raise base.ProbeFailure("FTS word column has conflicting roles")
    expected_positions = (2, 1) if inverse else (1, 2)
    if (doc.get("position"), word.get("position")) != expected_positions:
        raise base.ProbeFailure("FTS inverse/docword rowkey order is wrong")
    if word.get("type") not in STRING_TYPES or word.get("length", 0) <= 0:
        raise base.ProbeFailure("FTS word column metadata is invalid")
    if hidden:
        kind = "hidden_increment"
    elif direct:
        if doc.get("nullable") != 0 or doc.get("type") not in {base.INT_TYPE, base.UINT_TYPE}:
            raise base.ProbeFailure("native FTS doc-ID metadata is invalid")
        kind = "native_signed" if doc["type"] == base.INT_TYPE else "native_unsigned"
    else:
        if (doc.get("type"), doc.get("length"), doc.get("collation"), doc.get("nullable")) != (
                base.VARCHAR_TYPE, 16, base.BINARY_COLLATION, 0):
            raise base.ProbeFailure("sequence FTS doc-ID is not binary varchar(16)")
        kind = "sequence"
    return kind, doc["id"], word["id"], word


def _word_sources(word: Mapping[str, Any]) -> tuple[str, ...]:
    # Generated defaults are persisted as expression bytes, not serialized ObObj.
    # Source: ob_table_sql_service.cpp:3118-3127,3203-3205 at 11d147604.
    encoded = word.get("cur_default_value_hex")
    if (not isinstance(encoded, str) or not encoded
            or re.fullmatch(r"(?:[0-9A-Fa-f]{2})+", encoded) is None):
        raise base.ProbeFailure("base word generated expression is missing or malformed")
    try:
        expression = bytes.fromhex(encoded).decode("ascii")
    except (ValueError, UnicodeDecodeError) as exc:
        raise base.ProbeFailure("base word generated expression is not ASCII") from exc
    match = re.fullmatch(r"WORD_SEGMENT\(\s*(.*?)\s*\)", expression, re.IGNORECASE)
    if match is None:
        raise base.ProbeFailure("base word expression is not WORD_SEGMENT")
    operands = []
    for operand in match.group(1).split(","):
        name = re.fullmatch(r"`([A-Za-z_][A-Za-z0-9_]*)`", operand.strip())
        if name is None:
            raise base.ProbeFailure("base WORD_SEGMENT operand is not a bounded column name")
        operands.append(name.group(1))
    return tuple(operands)


def _base_linkage(family: ExpectedFamily, classification: tuple[str, int, int],
                  aux_words: tuple[Mapping[str, Any], Mapping[str, Any]],
                  base_columns: tuple[Mapping[str, Any], ...]) -> None:
    kind, doc_id, word_id = classification
    by_name: dict[str, list[Mapping[str, Any]]] = {}
    for column in base_columns:
        by_name.setdefault(column.get("name"), []).append(column)
    primary = sorted((column for column in base_columns if column.get("position", 0) > 0),
                     key=lambda column: column["position"])
    if (not primary
            or [column["position"] for column in primary] != list(range(1, len(primary) + 1))
            or any(column["nullable"] != 0
                   or column["flags"] & (base.DIRECT_FLAG | base.DOC_ID_FLAG | base.WORD_FLAG)
                   for column in primary)):
        raise base.ProbeFailure("base primary-key metadata is malformed")
    if any(column.get("flags", 0) & base.DIRECT_FLAG for column in base_columns):
        raise base.ProbeFailure("direct FTS marker must not be persisted on the base table")
    if kind.startswith("native_"):
        if len(primary) != 1:
            raise base.ProbeFailure("native FTS doc-ID requires exactly one base primary-key column")
        pk = primary[0]
        expected_type = base.INT_TYPE if kind == "native_signed" else base.UINT_TYPE
        if (pk.get("id"), pk.get("type"), pk.get("nullable"), pk.get("hidden")) != (
                doc_id, expected_type, 0, 0):
            raise base.ProbeFailure("native FTS doc-ID does not link to the unique base integer PK")
        if pk.get("flags", 0) & (base.DIRECT_FLAG | base.DOC_ID_FLAG | base.WORD_FLAG):
            raise base.ProbeFailure("base primary key has an invalid FTS role")
    elif kind == "hidden_increment":
        if len(primary) != 1:
            raise base.ProbeFailure("hidden increment FTS doc-ID requires one base hidden primary key")
        pk = primary[0]
        if ((pk.get("id"), pk.get("name"), pk.get("type"), pk.get("nullable"),
             pk.get("hidden"), pk.get("collation"), pk.get("position"),
             pk.get("index_position"))
                != (doc_id, HIDDEN_PK_COLUMN_NAME, base.UINT_TYPE, 0, 1,
                    base.BINARY_COLLATION, 1, 0)):
            raise base.ProbeFailure("hidden increment FTS doc-ID does not link to the base hidden PK")
    else:
        generated = [column for column in base_columns if column.get("flags", 0) & base.DOC_ID_FLAG]
        if len(generated) != 1 or generated[0].get("id") != doc_id:
            raise base.ProbeFailure("sequence FTS doc-ID does not link to one base generated DOC_ID")
        doc = generated[0]
        if ((doc.get("flags", 0) & (VIRTUAL_GENERATED_FLAG | base.DOC_ID_FLAG))
                != (VIRTUAL_GENERATED_FLAG | base.DOC_ID_FLAG)
                or doc.get("flags", 0) & (base.DIRECT_FLAG | base.WORD_FLAG)
                or (doc.get("position"), doc.get("index_position"), doc.get("type"),
                    doc.get("length"), doc.get("collation"), doc.get("nullable"),
                    doc.get("hidden")) != (0, 0, base.VARCHAR_TYPE, 16,
                                            base.BINARY_COLLATION, 0, 1)):
            raise base.ProbeFailure("base generated DOC_ID metadata is inconsistent")

    word_candidates = [column for column in base_columns
                       if column.get("id") == word_id and column.get("flags", 0) & base.WORD_FLAG]
    if len(word_candidates) != 1:
        raise base.ProbeFailure("FTS word identity does not link to one base word column")
    word = word_candidates[0]
    if ((word.get("flags", 0) & (VIRTUAL_GENERATED_FLAG | base.WORD_FLAG))
            != (VIRTUAL_GENERATED_FLAG | base.WORD_FLAG)
            or word.get("flags", 0) & (base.DIRECT_FLAG | base.DOC_ID_FLAG)
            or (word.get("position"), word.get("index_position"), word.get("type"),
                word.get("hidden")) != (0, 0, base.VARCHAR_TYPE, 1)):
        raise base.ProbeFailure("base generated word metadata is inconsistent")
    if _word_sources(word) != family.user_source_columns:
        raise base.ProbeFailure("base WORD_SEGMENT sources differ from the expected FTS family")
    source_columns: list[Mapping[str, Any]] = []
    for name in family.user_source_columns:
        matches = by_name.get(name, [])
        if len(matches) != 1:
            raise base.ProbeFailure("expected FTS source column is missing or ambiguous")
        source_columns.append(matches[0])
    if any(column.get("type") not in STRING_TYPES for column in source_columns):
        raise base.ProbeFailure("expected FTS source column is not a string")
    source_collations = {column.get("collation") for column in source_columns}
    if len(source_collations) != 1 or word.get("collation") not in source_collations:
        raise base.ProbeFailure("FTS source and generated word collations differ")
    if word.get("length") != max(column.get("length", -1) for column in source_columns):
        raise base.ProbeFailure("base generated word length differs from its source columns")
    normalized_length = min(word["length"], USER_ROWKEY_LENGTH)
    for aux_word in aux_words:
        if ((aux_word.get("id"), aux_word.get("type"), aux_word.get("length"),
             aux_word.get("nullable"), aux_word.get("collation"), aux_word.get("hidden"))
                != (word_id, base.VARCHAR_TYPE, normalized_length, word.get("nullable"),
                    word.get("collation"), 0)
                or not aux_word.get("flags", 0) & base.WORD_FLAG
                or aux_word.get("flags", 0) & (VIRTUAL_GENERATED_FLAG | base.DIRECT_FLAG | base.DOC_ID_FLAG)):
            raise base.ProbeFailure("aux word metadata does not match builder normalization")


def _validate_source_identities(base_id: int, all_aux: tuple[Mapping[str, Any], ...],
                                source: SourceIdentities | None) -> None:
    if source is None:
        return
    if (not isinstance(source, SourceIdentities) or source.base_table_id <= 0
            or any(not isinstance(aux_id, int) or aux_id <= 0 for aux_id in source.aux_table_ids)
            or any(not isinstance(name, str) or not name for name in source.aux_internal_names)):
        raise ValueError("invalid source identities")
    if base_id == source.base_table_id:
        raise base.ProbeFailure("destination retained the source base table ID")
    current_ids = {aux["id"] for aux in all_aux}
    current_names = {aux["name"] for aux in all_aux}
    if current_ids & source.aux_table_ids:
        raise base.ProbeFailure("destination retained a source auxiliary table ID")
    if current_names & source.aux_internal_names:
        raise base.ProbeFailure("destination retained a source auxiliary internal name")
    prefix = f"__idx_{base_id}_"
    if any(aux["name"].startswith("__idx_") and not aux["name"].startswith(prefix)
           for aux in all_aux):
        raise base.ProbeFailure("destination internal index name embeds a stale base table ID")


def resolve_multi_fts_families(
    base_row: Mapping[str, object],
    base_columns: Sequence[Mapping[str, object]],
    all_aux: Sequence[Mapping[str, object]],
    show_index_rows: Sequence[Sequence[str]],
    expected_families: Sequence[ExpectedFamily],
    source_identities: SourceIdentities | None = None,
) -> MultiFamilyResolution:
    """Pure fail-closed resolution of expected local FTS inverse/docword pairs."""
    expected = _validate_expected(expected_families)
    if not isinstance(base_row, Mapping):
        raise base.ProbeFailure("base catalog row is malformed")
    base_id = base_row.get("id")
    database_id = base_row.get("database_id")
    base_name = base_row.get("name")
    if (not isinstance(base_id, int) or base_id <= 0 or
            not isinstance(database_id, int) or database_id <= 0 or
            not isinstance(base_name, str) or not base_name):
        raise base.ProbeFailure("base catalog identity is invalid")
    if base_row.get("table_type") not in {0, 3}:
        raise base.ProbeFailure("base catalog row is not a supported user table")
    normalized_base = _validate_columns(base_columns, "base table")
    try:
        normalized_aux = tuple(all_aux)
    except TypeError as exc:
        raise base.ProbeFailure("auxiliary catalog is malformed") from exc
    if any(not isinstance(aux, Mapping) for aux in normalized_aux):
        raise base.ProbeFailure("auxiliary metadata is malformed")
    aux_ids = [aux.get("id") for aux in normalized_aux]
    if (any(not isinstance(aux_id, int) or aux_id <= 0 for aux_id in aux_ids)
            or len(set(aux_ids)) != len(aux_ids)):
        raise base.ProbeFailure("auxiliary table IDs are invalid or duplicate")
    for aux in normalized_aux:
        required_ints = ("id", "database_id", "data_table_id", "table_type", "status",
                         "index_type", "rowkey_column_num", "schema_version")
        if (not isinstance(aux, Mapping) or not isinstance(aux.get("name"), str)
                or any(not isinstance(aux.get(field), int) for field in required_ints)
                or aux.get("rowkey_column_num", -1) < 0):
            raise base.ProbeFailure("auxiliary metadata is malformed")
        if aux.get("database_id") != database_id or aux.get("data_table_id") != base_id:
            raise base.ProbeFailure("auxiliary belongs to a different base or database")
        if aux.get("index_type") in ALL_PAIR_TYPES | LOCAL_MAPPING_TYPES | GLOBAL_MAPPING_TYPES:
            if aux.get("table_type") != INDEX_TABLE_TYPE:
                raise base.ProbeFailure("FTS auxiliary does not have index table type")
        _validate_columns(aux.get("columns", ()), f"auxiliary {aux.get('id')}")
    _validate_source_identities(base_id, normalized_aux, source_identities)
    show_sources = _show_sources(base_name, show_index_rows, expected)

    family_results: list[FamilyResolution] = []
    claimed_pair_ids: set[int] = set()
    for family in expected:
        inverse_name, docword_name = _source_names(base_id, family.logical_name)
        inverse_candidates = [aux for aux in normalized_aux
                              if aux.get("name") == inverse_name
                              and aux.get("index_type") in {13, 16, 19}]
        if len(inverse_candidates) != 1:
            raise base.ProbeFailure("expected FTS inverse is missing or ambiguous")
        inverse = inverse_candidates[0]
        inverse_type = inverse["index_type"]
        docword_candidates = [aux for aux in normalized_aux
                              if aux.get("name") == docword_name
                              and aux.get("index_type") in {14, 17, 20}]
        if len(docword_candidates) != 1:
            raise base.ProbeFailure("expected FTS docword is missing or ambiguous")
        docword = docword_candidates[0]
        partner_type = UNSUPPORTED_PAIRS.get(inverse_type, LOCAL_DOCWORD_TYPE)
        for aux, expected_type in ((inverse, inverse_type), (docword, partner_type)):
            if (aux.get("index_type"), aux.get("status"), aux.get("rowkey_column_num")) != (
                    expected_type, AVAILABLE_STATUS, 2):
                raise base.ProbeFailure("FTS pair type, status, or rowkey count is wrong")
        if inverse["id"] == docword["id"]:
            raise base.ProbeFailure("inverse and docword table IDs are not distinct")
        if inverse_type in UNSUPPORTED_PAIRS:
            raise base.CoverageBoundary(
                f"unsupported FTS index type pair {inverse_type}/{partner_type}")
        inverse_class = _classify_pair_table(inverse, True)
        docword_class = _classify_pair_table(docword, False)
        if inverse_class[:3] != docword_class[:3]:
            raise base.ProbeFailure("inverse and docword persisted identities differ")
        kind, doc_id, word_id = inverse_class[:3]
        if kind != family.kind:
            raise base.ProbeFailure("persisted FTS family kind differs from expectation")
        _base_linkage(family, (kind, doc_id, word_id),
                      (inverse_class[3], docword_class[3]), normalized_base)
        family_results.append(FamilyResolution(
            family.logical_name, kind, show_sources[family.logical_name],
            inverse["id"], inverse["name"], docword["id"], docword["name"],
            doc_id, word_id))
        claimed_pair_ids.update((inverse["id"], docword["id"]))

    observed_pair_ids = {aux["id"] for aux in normalized_aux
                         if aux.get("index_type") in ALL_PAIR_TYPES}
    if observed_pair_ids != claimed_pair_ids:
        raise base.ProbeFailure("catalog contains an unclaimed or wrongly named FTS pair table")
    if any(aux.get("index_type") in GLOBAL_MAPPING_TYPES for aux in normalized_aux):
        raise base.CoverageBoundary("global FTS mapping types are unsupported by this helper")
    mappings = [aux for aux in normalized_aux if aux.get("index_type") in LOCAL_MAPPING_TYPES]
    mapping_types = [aux["index_type"] for aux in mappings]
    has_sequence = any(family.kind == "sequence" for family in expected)
    if has_sequence:
        if sorted(mapping_types) != [11, 12] or any(aux.get("status") != AVAILABLE_STATUS for aux in mappings):
            raise base.ProbeFailure("sequence families require one available local mapping pair")
    elif mappings:
        raise base.ProbeFailure("native-only owned fixture unexpectedly has FTS mappings")

    return MultiFamilyResolution(
        True, "local_13_14_multi_family_catalog", base_id, database_id,
        tuple(family_results), tuple(sorted(aux["id"] for aux in mappings)),
        deepcopy(tuple(dict(column) for column in normalized_base)),
        deepcopy(tuple(dict(aux) for aux in normalized_aux)))


def resolve_native_copy_window(
    base_row: Mapping[str, object],
    base_columns: Sequence[Mapping[str, object]],
    all_aux: Sequence[Mapping[str, object]],
    expected_family: ExpectedFamily,
    expected_inverse_table_id: int,
    expected_docword_table_id: int,
) -> NativeCopyWindowResolution:
    """Observe one native FTS family only at the catalog copy window.

    This is deliberately separate from the complete-family resolver: pending
    docword metadata is not visible through SHOW INDEX and must never be made to
    look AVAILABLE merely to reuse the normal resolution path.
    """
    expected = _validate_expected((expected_family,))
    family = expected[0]
    if family.kind not in {"native_signed", "native_unsigned", "hidden_increment"}:
        raise ValueError("copy-window observation supports exactly one native family")
    expected_ids = (expected_inverse_table_id, expected_docword_table_id)
    if (any(not isinstance(table_id, int) or isinstance(table_id, bool) or table_id <= 0
            for table_id in expected_ids) or len(set(expected_ids)) != 2):
        raise ValueError("expected copy-window auxiliary IDs must be distinct positive integers")
    if not isinstance(base_row, Mapping):
        raise base.ProbeFailure("base catalog row is malformed")
    base_id = base_row.get("id")
    database_id = base_row.get("database_id")
    base_name = base_row.get("name")
    if (not isinstance(base_id, int) or isinstance(base_id, bool) or base_id <= 0
            or not isinstance(database_id, int) or isinstance(database_id, bool)
            or database_id <= 0 or not isinstance(base_name, str) or not base_name):
        raise base.ProbeFailure("base catalog identity is invalid")
    if base_row.get("table_type") not in {0, 3}:
        raise base.ProbeFailure("base catalog row is not a supported user table")
    normalized_base = _validate_columns(base_columns, "base table")
    try:
        normalized_aux = tuple(all_aux)
    except TypeError as exc:
        raise base.ProbeFailure("auxiliary catalog is malformed") from exc
    if any(not isinstance(aux, Mapping) for aux in normalized_aux):
        raise base.ProbeFailure("auxiliary metadata is malformed")
    aux_ids = [aux.get("id") for aux in normalized_aux]
    if (any(not isinstance(aux_id, int) or isinstance(aux_id, bool) or aux_id <= 0
            for aux_id in aux_ids) or len(set(aux_ids)) != len(aux_ids)):
        raise base.ProbeFailure("auxiliary table IDs are invalid or duplicate")
    by_id: dict[int, Mapping[str, Any]] = {}
    for aux in normalized_aux:
        required_ints = ("id", "database_id", "data_table_id", "table_type", "status",
                         "index_type", "rowkey_column_num", "schema_version")
        if (not isinstance(aux.get("name"), str)
                or any(not isinstance(aux.get(field), int)
                       or isinstance(aux.get(field), bool) for field in required_ints)
                or aux.get("rowkey_column_num", -1) < 0):
            raise base.ProbeFailure("auxiliary metadata is malformed")
        if aux.get("database_id") != database_id or aux.get("data_table_id") != base_id:
            raise base.ProbeFailure("auxiliary belongs to a different base or database")
        if aux.get("index_type") in ALL_PAIR_TYPES | LOCAL_MAPPING_TYPES | GLOBAL_MAPPING_TYPES:
            if aux.get("table_type") != INDEX_TABLE_TYPE:
                raise base.ProbeFailure("FTS auxiliary does not have index table type")
        _validate_columns(aux.get("columns", ()), f"auxiliary {aux.get('id')}")
        by_id[aux["id"]] = aux

    if any(aux.get("index_type") in LOCAL_MAPPING_TYPES | GLOBAL_MAPPING_TYPES
           for aux in normalized_aux):
        raise base.ProbeFailure("native copy-window catalog unexpectedly has FTS mappings")
    observed_pairs = tuple(aux for aux in normalized_aux
                           if aux.get("index_type") in ALL_PAIR_TYPES)
    unexpected_pair_ids = {aux["id"] for aux in observed_pairs} - set(expected_ids)
    if unexpected_pair_ids:
        raise base.ProbeFailure("copy-window catalog contains an unexpected FTS family")

    inverse_name, docword_name = _source_names(base_id, family.logical_name)
    expected_rows = (
        (expected_inverse_table_id, inverse_name, LOCAL_INVERSE_TYPE, True),
        (expected_docword_table_id, docword_name, LOCAL_DOCWORD_TYPE, False),
    )
    classified: list[tuple[str, int, int, Mapping[str, Any]]] = []
    present_rows: list[Mapping[str, Any]] = []
    for table_id, name, index_type, inverse in expected_rows:
        aux = by_id.get(table_id)
        if aux is None:
            continue
        if aux.get("name") != name or aux.get("index_type") != index_type:
            raise base.ProbeFailure("bound copy-window auxiliary identity is inconsistent")
        if aux.get("rowkey_column_num") != 2:
            raise base.ProbeFailure("bound copy-window auxiliary rowkey count is wrong")
        classification = _classify_pair_table(aux, inverse)
        if classification[0] != family.kind:
            raise base.ProbeFailure("copy-window persisted FTS kind differs from expectation")
        classified.append(classification)
        present_rows.append(aux)

    if classified:
        reference = classified[0]
        if any(item[:3] != reference[:3] for item in classified[1:]):
            raise base.ProbeFailure("copy-window inverse and docword identities differ")
        # A single readable half can still contradict the base/source identity.
        words = tuple(item[3] for item in classified)
        aux_words = (words[0], words[-1])
        _base_linkage(family, reference[:3], aux_words, normalized_base)
    if any(aux.get("status") not in {UNAVAILABLE_STATUS, AVAILABLE_STATUS}
           for aux in present_rows):
        raise base.ProbeFailure("bound native FTS auxiliary has an error or unknown status")
    if len(present_rows) != 2:
        raise base.CoverageBoundary("expected pending native FTS family is not fully readable")
    inverse, docword = present_rows
    if (inverse.get("status"), docword.get("status")) != (
            AVAILABLE_STATUS, UNAVAILABLE_STATUS):
        raise base.CoverageBoundary("native FTS family is outside the required catalog copy window")

    kind, doc_id, word_id = classified[0][:3]
    result = FamilyResolution(
        family.logical_name, kind, family.user_source_columns,
        inverse["id"], inverse["name"], docword["id"], docword["name"],
        doc_id, word_id)
    return NativeCopyWindowResolution(
        "native catalog copy window only", base_id, database_id, result,
        deepcopy(tuple(dict(column) for column in normalized_base)),
        deepcopy(tuple(dict(aux) for aux in normalized_aux)))
