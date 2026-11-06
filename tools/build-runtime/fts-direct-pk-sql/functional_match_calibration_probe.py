#!/usr/bin/env python3
"""Bounded legacy calibration for dual functional MATCH and ES MATCH SQL."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import secrets
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Iterable


HERE = Path(__file__).resolve().parent
BASE_PATH = HERE / "direct_pk_correctness_probe.py"
INDEX_A = "fta"
INDEX_B = "ftb"
TOKEN_A = "alpha"
TOKEN_B = "beta"
FILLER_COUNT = 400
MAX_RESULT_ROWS = 1000
MAX_CALLS = 100
UNSUPPORTED_ERROR_RE = re.compile(
    r"syntax|parse error|not supported|unsupported|matching key not found|"
    r"unknown (?:function|column).*(?:match|score)", re.IGNORECASE)


def _load_sibling(name: str, path: Path) -> Any:
    existing = sys.modules.get(name)
    if getattr(existing, "__file__", None) is not None \
            and Path(existing.__file__).resolve() == path:
        return existing
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import sibling probe: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


base = _load_sibling("direct_pk_correctness_probe", BASE_PATH)
catalog = _load_sibling("multi_fts_family_catalog", HERE / "multi_fts_family_catalog.py")
Client = base.Client


class CalibrationUnsupported(base.CoverageBoundary):
    """The source-derived SQL or readable plan shape is not calibrated live."""


@dataclass(frozen=True)
class Doc:
    key: int
    a: str
    b: str


@dataclass(frozen=True)
class CalibrationScenario:
    table: str
    unsigned: bool
    boundary_keys: tuple[int, ...]


SIGNED = CalibrationScenario(
    "functional_signed", False,
    (-(2**63), -7, -1, 0, 17, 2**63 - 1),
)
UNSIGNED = CalibrationScenario(
    "functional_unsigned", True,
    (0, 2**63 - 1, 2**63, 2**63 + 1, 2**64 - 2, 2**64 - 1),
)


def fixture(scenario: CalibrationScenario) -> dict[int, Doc]:
    boundary_bodies = (
        ("alpha atlas", "beta beacon"),
        ("alpha amber", "delta dune"),
        ("gamma grove", "beta birch"),
        ("gamma granite", "delta drift"),
        ("beta bronze", "beta bloom"),
        ("alpha alder", "alpha azure"),
    )
    state = {key: Doc(key, *bodies)
             for key, bodies in zip(scenario.boundary_keys, boundary_bodies)}
    groups = ((136, True, True), (128, True, False),
              (128, False, True), (8, False, False))
    positive_a = ("alpha atlas", "alpha alpha atlas",
                  "alpha atlas amber azure")
    positive_b = ("beta beacon", "beta beta beacon",
                  "beta beacon birch bloom bronze")
    negative_a = ("gamma grove", "gamma granite garnet")
    negative_b = ("delta dune", "delta drift dahlia")
    offset = 0
    for count, hits_a, hits_b in groups:
        for _ in range(count):
            key = 1000 + offset
            if key in state:
                raise AssertionError("filler key collides with a boundary key")
            text_a = (positive_a[offset % len(positive_a)] if hits_a
                      else negative_a[offset % len(negative_a)])
            text_b = (positive_b[(offset // 3) % len(positive_b)] if hits_b
                      else negative_b[(offset // 2) % len(negative_b)])
            state[key] = Doc(key, text_a, text_b)
            offset += 1
    if offset != FILLER_COUNT or len(state) != FILLER_COUNT + 6:
        raise AssertionError("unexpected functional calibration fixture size")
    tokens = [token for row in state.values() for text in (row.a, row.b)
              for token in text.split()]
    if not all(token.isascii() and token.isalpha() for token in tokens):
        raise AssertionError("fixture tokens must be pure ASCII words")
    return state


class DeadlineRunner:
    """Bound every SQL process by a shared deadline and fixed call count."""

    def __init__(self, client: Client, timeout: float,
                 clock: Callable[[], float] = time.monotonic,
                 max_calls: int = MAX_CALLS) -> None:
        if not 0 < timeout <= 3600 or max_calls < 1:
            raise ValueError("invalid bounded runner configuration")
        self.client = client
        self.clock = clock
        self.deadline = clock() + timeout
        self.max_calls = max_calls
        self.calls = 0
        self.dispatched_calls = 0

    def _remaining(self) -> float:
        remaining = self.deadline - self.clock()
        if remaining <= 0:
            raise base.ProbeFailure("functional calibration overall deadline exhausted")
        if self.calls >= self.max_calls:
            raise base.ProbeFailure("functional calibration SQL call bound exceeded")
        self.calls += 1
        return remaining

    def run(self, sql: str) -> list[list[str]]:
        remaining = self._remaining()
        self.dispatched_calls += 1
        if not isinstance(self.client, Client):
            return self.client.run(sql)
        try:
            result = subprocess.run(
                self.client.command + ["-e", sql], text=True, capture_output=True,
                timeout=min(float(self.client.timeout), remaining), check=False)
        except subprocess.TimeoutExpired as exc:
            raise base.ProbeFailure(
                "obclient command timed out within overall deadline") from exc
        if result.returncode:
            raise base.ProbeFailure(f"SQL failed: {base.safe_error(result.stderr)}")
        return base.parse_rows(result.stdout)

    def execute_insert(self, sql: str) -> None:
        remaining = self._remaining()
        self.dispatched_calls += 1
        if isinstance(self.client, Client):
            payload = sql.rstrip().rstrip(";") + ";\n"
            try:
                result = subprocess.run(
                    self.client.command, input=payload, text=True, capture_output=True,
                    timeout=min(float(self.client.timeout), remaining), check=False)
            except subprocess.TimeoutExpired as exc:
                raise base.ProbeFailure(
                    "bulk INSERT client timed out within overall deadline") from exc
            if result.returncode:
                raise base.ProbeFailure(
                    f"bulk INSERT SQL failed: {base.safe_error(result.stderr)}")
            rows = base.parse_rows(result.stdout)
        else:
            with self.client.session() as session:
                rows = session.execute(sql)
        if rows:
            raise base.ProbeFailure("INSERT unexpectedly returned result rows")


def recognized_unsupported(exc: base.ProbeFailure) -> bool:
    return UNSUPPORTED_ERROR_RE.search(str(exc)) is not None


def run_required_sql(client: Any, sql: str, stage: str) -> list[list[str]]:
    try:
        return client.run(sql)
    except base.ProbeFailure as exc:
        message = (f"{stage} SQL failed; sql={sql}; "
                   f"cause={type(exc).__name__}: {str(exc)[:500]}")
        if recognized_unsupported(exc):
            raise CalibrationUnsupported(message) from exc
        raise base.ProbeFailure(message) from exc


def expected_ids(state: dict[int, Doc], field: str,
                 tokens: set[str]) -> list[int]:
    if field not in {"a", "b"} or not tokens:
        raise ValueError("invalid independent membership query")
    return sorted(row.key for row in state.values()
                  if tokens.intersection(getattr(row, field).split()))


def create_table_sql(db: str, scenario: CalibrationScenario) -> str:
    key_type = "BIGINT UNSIGNED" if scenario.unsigned else "BIGINT"
    return (
        f"CREATE TABLE {base.ident(db)}.{base.ident(scenario.table)}("
        f"id {key_type} NOT NULL,a TEXT NOT NULL,b TEXT NOT NULL,PRIMARY KEY(id),"
        f"FULLTEXT INDEX {base.ident(INDEX_A)}(a) WITH PARSER beng,"
        f"FULLTEXT INDEX {base.ident(INDEX_B)}(b) WITH PARSER beng)"
    )


def insert_sql(db: str, scenario: CalibrationScenario,
               state: dict[int, Doc]) -> str:
    values = ",".join(
        f"({row.key},{base.sql_text(row.a)},{base.sql_text(row.b)})"
        for row in sorted(state.values(), key=lambda item: item.key)
    )
    return (f"INSERT INTO {base.ident(db)}.{base.ident(scenario.table)}(id,a,b) "
            f"VALUES {values}")


def ordinary_reference_sql(db: str, table: str, field: str,
                           index: str) -> str:
    score = f"MATCH({field}) AGAINST('{TOKEN_A if field == 'a' else TOKEN_B}')"
    return (f"SELECT /*+ INDEX({table} {index}) */ CAST(id AS CHAR),"
            f"CAST({score} AS CHAR) FROM {base.ident(db)}.{base.ident(table)} "
            f"WHERE {score} ORDER BY id")


def ordinary_dual_sql(db: str, table: str, main_index: str,
                      rowsets: int) -> str:
    score_a = f"MATCH(a) AGAINST('{TOKEN_A}')"
    score_b = f"MATCH(b) AGAINST('{TOKEN_B}')"
    return (f"SELECT /*+ INDEX({table} {main_index}) "
            f"OPT_PARAM('ROWSETS_MAX_ROWS',{rowsets}) */ "
            f"CAST(id AS CHAR),CAST({score_a} AS CHAR),CAST({score_b} AS CHAR) "
            f"FROM {base.ident(db)}.{base.ident(table)} WHERE {score_a} AND {score_b} "
            "ORDER BY id")


def es_sql(db: str, table: str, fields: tuple[str, ...], index: str,
           score_type: str) -> str:
    if score_type not in {"best_fields", "most_fields"}:
        raise ValueError("unsupported ES score type")
    field_sql = ",".join(f"{field}^1" for field in fields)
    options = f"operator=or;type={score_type};boost=1"
    return (f"SELECT /*+ INDEX({table} {index}) */ CAST(id AS CHAR),"
            f"CAST(SCORE() AS CHAR) FROM {base.ident(db)}.{base.ident(table)} WHERE "
            f"MATCH({field_sql}, '{TOKEN_A} {TOKEN_B}', '{options}') ORDER BY id")


def _plan_lines(rows: list[list[str]]) -> list[str]:
    if not rows or len(rows) > MAX_RESULT_ROWS or any(len(row) != 1 for row in rows):
        raise CalibrationUnsupported("EXPLAIN returned an unsupported bounded row shape")
    return [row[0] for row in rows]


def _extract_call(text: str, name: str) -> str:
    start = text.find(name + "(")
    if start < 0:
        raise CalibrationUnsupported(f"selected operator lacks readable {name}")
    depth = 0
    for pos in range(start + len(name), len(text)):
        char = text[pos]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return text[start:pos + 1]
    raise CalibrationUnsupported(f"selected operator has malformed {name}")


def _validate_ordinary_expr(expr: str, table: str, field: str,
                            token: str) -> dict[str, Any]:
    pattern = (rf"match_expr\(MATCH\(\s*{re.escape(table)}\.{re.escape(field)}\s*\)"
               rf"\s+AGAINST\(\s*'{re.escape(token)}'\s*\)\)")
    if re.fullmatch(pattern, expr, re.IGNORECASE) is None:
        raise CalibrationUnsupported(
            "ordinary match_expr is not the exact fixed-fixture expression")
    return {"fields": [field], "query": token}


def _validate_es_expr(expr: str, table: str, fields: tuple[str, ...],
                      score_type: str) -> dict[str, Any]:
    outer = re.fullmatch(r"match_expr\(MATCH\((.*)\)\)", expr, re.IGNORECASE)
    if outer is None:
        raise CalibrationUnsupported("ES match_expr wrapper is unsupported")
    parts = [part.strip() for part in outer[1].split(",")]
    if len(parts) != len(fields) + 2:
        raise CalibrationUnsupported("ES match_expr has unexpected fields or arguments")
    boosts = []
    for part, field in zip(parts, fields):
        match = re.fullmatch(
            rf"{re.escape(table)}\.{re.escape(field)}\s*\^\s*([0-9]+(?:\.[0-9]+)?)",
            part, re.IGNORECASE)
        if match is None:
            raise CalibrationUnsupported("ES match_expr field order/boost is unsupported")
        try:
            boost = Decimal(match[1])
        except InvalidOperation as exc:
            raise CalibrationUnsupported("ES field boost is not numeric") from exc
        if boost != Decimal(1):
            raise CalibrationUnsupported("ES field boost is not exactly one")
        boosts.append(str(boost))
    if parts[-2] != f"'{TOKEN_A} {TOKEN_B}'":
        raise CalibrationUnsupported("ES query text is not the fixed two-token query")
    option_match = re.fullmatch(r"'([^']*)'", parts[-1])
    if option_match is None:
        raise CalibrationUnsupported("ES options are not a readable fixed literal")
    option_parts = option_match[1].split(";")
    if any(item.count("=") != 1 for item in option_parts):
        raise CalibrationUnsupported("ES options are malformed")
    options = dict(item.split("=", 1) for item in option_parts)
    if len(options) != len(option_parts) or set(options) != {"operator", "type", "boost"}:
        raise CalibrationUnsupported("ES options have duplicate, missing, or extra keys")
    try:
        query_boost = Decimal(options["boost"])
    except InvalidOperation as exc:
        raise CalibrationUnsupported("ES query boost is not numeric") from exc
    if options["operator"].lower() != "or" or options["type"].lower() != score_type \
            or query_boost != Decimal(1):
        raise CalibrationUnsupported("ES operator/type/boost differs from fixed calibration")
    return {"fields": list(fields), "field_boosts": boosts,
            "query": f"{TOKEN_A} {TOKEN_B}", "options": options}


def parse_selected_plan(rows: list[list[str]], table: str, index: str,
                        main_field: str, required_fields: tuple[str, ...],
                        require_functional: bool, plan_kind: str = "ordinary",
                        query_token: str | None = None,
                        es_score_type: str | None = None) -> dict[str, Any]:
    """Parse the selected operator cell and only its operator-ID-local details."""
    lines = _plan_lines(rows)
    header = ["ID", "OPERATOR", "NAME", "EST.ROWS", "EST.TIME(us)"]
    headers = [i for i, line in enumerate(lines)
               if line.startswith("|")
               and [cell.strip() for cell in line.split("|")[1:-1]] == header]
    if len(headers) != 1:
        raise CalibrationUnsupported("EXPLAIN operator header is unavailable or ambiguous")
    cursor = headers[0] + 1
    if cursor >= len(lines) or re.fullmatch(r"-+", lines[cursor]) is None:
        raise CalibrationUnsupported("EXPLAIN operator separator is unsupported")
    cursor += 1
    operators: list[tuple[str, str, str]] = []
    while cursor < len(lines) and lines[cursor].startswith("|"):
        cells = [cell.strip() for cell in lines[cursor].split("|")[1:-1]]
        if len(cells) != 5 or re.fullmatch(r"[0-9]+", cells[0]) is None:
            raise CalibrationUnsupported("EXPLAIN operator row is malformed")
        operators.append((cells[0], cells[1].lstrip(" └├─│"), cells[2]))
        cursor += 1
    if cursor >= len(lines) or re.fullmatch(r"=+", lines[cursor]) is None:
        raise CalibrationUnsupported("EXPLAIN operator table is incomplete")
    if plan_kind not in {"ordinary", "es"}:
        raise ValueError("plan_kind must be ordinary or es")
    scans = [operator for operator in operators if operator[1] == "TEXT RETRIEVAL SCAN"]
    expected_name = f"{table}({index})"
    if len(scans) != 1:
        raise CalibrationUnsupported("EXPLAIN did not select one readable FTS main scan")
    if plan_kind == "ordinary" and scans[0][2] != expected_name:
        raise CalibrationUnsupported(
            f"EXPLAIN did not select unique expected main scan {expected_name}")
    if plan_kind == "es" and re.fullmatch(
            rf"{re.escape(table)}\([A-Za-z_][A-Za-z0-9_]*\)", scans[0][2]) is None:
        raise CalibrationUnsupported("ES FTS operator has an unreadable table/index name")
    operator_id, operator, name = scans[0]

    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in lines[cursor + 1:]:
        match = re.match(r"^\s*([0-9]+)\s+-\s+", line)
        if match:
            current = match[1]
            if current in sections:
                raise CalibrationUnsupported("EXPLAIN repeats an operator detail section")
            sections[current] = []
        if current is not None:
            sections[current].append(line)
    details = sections.get(operator_id)
    if not details:
        raise CalibrationUnsupported("selected FTS operator has no local details")
    detail_text = " ".join(" ".join(details).split())
    if plan_kind == "ordinary":
        if len(re.findall(r"\bcalc_relevance=true\b", detail_text)) != 1:
            raise CalibrationUnsupported("selected FTS operator lacks unique relevance evidence")
        markers = re.findall(r"\bhas_functional_lookup=(true|false)\b", detail_text)
        if require_functional and markers != ["true"]:
            raise CalibrationUnsupported(
                "selected FTS operator lacks unique functional lookup evidence")
    match_expr = _extract_call(detail_text, "match_expr")
    if not required_fields or required_fields[0] != main_field:
        raise ValueError("main field must be the first expected MATCH field")
    if plan_kind == "ordinary":
        structured_expr = _validate_ordinary_expr(
            match_expr, table, main_field, query_token or "")
    else:
        if es_score_type not in {"best_fields", "most_fields"}:
            raise ValueError("ES score type is required")
        structured_expr = _validate_es_expr(
            match_expr, table, required_fields, es_score_type)
    return {
        "operator_id": operator_id, "operator": operator, "name": name,
        "calc_relevance": True if plan_kind == "ordinary" else "not_printed_for_es",
        "has_functional_lookup": (require_functional if plan_kind == "ordinary"
                                  else "not_required_for_es"),
        "match_expr": match_expr,
        "structured_match_expr": structured_expr,
        "fingerprint": [operator_id, operator, name, match_expr, plan_kind,
                        require_functional if plan_kind == "ordinary" else None],
        "selected_index_identity_verified": plan_kind == "ordinary",
        "internal_child_identity_verified": False,
    }


def parse_score_rows(rows: list[list[str]], expected: list[int],
                     score_columns: int) -> dict[int, tuple[Decimal, ...]]:
    if len(rows) > MAX_RESULT_ROWS or any(len(row) != score_columns + 1 for row in rows):
        raise base.ProbeFailure("score query returned malformed or unbounded rows")
    ids = [base.parse_decimal_id(row[0]) for row in rows]
    if len(ids) != len(set(ids)):
        raise base.ProbeFailure("score query returned duplicate primary keys")
    if ids != sorted(ids) or ids != expected:
        raise base.ProbeFailure("score query membership differs from independent fixture")
    parsed: dict[int, tuple[Decimal, ...]] = {}
    try:
        for key, row in zip(ids, rows):
            scores = tuple(Decimal(value) for value in row[1:])
            if any(not score.is_finite() or score <= 0 for score in scores):
                raise InvalidOperation("score must be finite and positive")
            parsed[key] = scores
    except (InvalidOperation, ValueError) as exc:
        raise base.ProbeFailure("score query returned invalid numeric relevance") from exc
    return parsed


def execute_case(client: Any, sql: str, table: str, index: str,
                 main_field: str, required_fields: tuple[str, ...],
                 require_functional: bool,
                 validator: Callable[[list[list[str]]], dict[str, Any]],
                 plan_kind: str = "ordinary",
                 query_token: str | None = None,
                 es_score_type: str | None = None,
                 evidence_sink: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    sql_hash = hashlib.sha256(sql.encode()).hexdigest()
    record: dict[str, Any] = {"sql": sql, "sql_sha256": sql_hash,
                              "stage": "started", "exact_sql_parity": False}
    if evidence_sink is not None:
        evidence_sink.append(record)

    def explain(stage: str) -> tuple[list[list[str]], dict[str, Any]]:
        explain_sql = "EXPLAIN " + sql
        try:
            raw = client.run(explain_sql)
        except base.ProbeFailure as exc:
            message = (f"{stage} EXPLAIN failed; sql={sql}; "
                       f"cause={type(exc).__name__}: {str(exc)[:500]}")
            if recognized_unsupported(exc):
                raise CalibrationUnsupported(message) from exc
            raise base.ProbeFailure(message) from exc
        record[f"explain_{stage}"] = {"raw_rows": raw}
        try:
            selected = parse_selected_plan(
                raw, table, index, main_field, required_fields, require_functional,
                plan_kind, query_token, es_score_type)
        except CalibrationUnsupported as exc:
            raise CalibrationUnsupported(
                f"{stage} plan unsupported; sql={sql}; reason={str(exc)[:500]}; "
                f"raw_rows_first_50={raw[:50]!r}; raw_row_count={len(raw)}") from exc
        record[f"explain_{stage}"]["selected"] = selected
        return raw, selected

    try:
        _, before = explain("before")
        record["stage"] = "runtime"
        try:
            raw_result = client.run(sql)
        except base.ProbeFailure as exc:
            message = (f"runtime SQL failed; sql={sql}; "
                       f"cause={type(exc).__name__}: {str(exc)[:500]}")
            if recognized_unsupported(exc):
                raise CalibrationUnsupported(message) from exc
            raise base.ProbeFailure(message) from exc
        record["runtime"] = {"raw_rows": raw_result}
        try:
            checked = validator(raw_result)
        except base.ProbeFailure as exc:
            raise base.ProbeFailure(
                f"runtime validation failed; sql={sql}; cause={str(exc)[:1000]}; "
                f"raw_rows_first_20={raw_result[:20]!r}; raw_row_count={len(raw_result)}"
            ) from exc
        record["runtime"]["checked"] = checked
        record["stage"] = "explain_after"
        _, after = explain("after")
        if before["fingerprint"] != after["fingerprint"]:
            raise base.ProbeFailure(
                f"selected plan changed around exact runtime SQL; sql={sql}")
        record.update(stage="complete", exact_sql_parity=True)
        return record
    except Exception as exc:
        record.update(error_stage=record["stage"], error_type=type(exc).__name__,
                      error=str(exc)[:4000])
        raise


def _score_strings(scores: dict[int, tuple[Decimal, ...]]) -> dict[str, list[str]]:
    return {str(key): [str(value) for value in values]
            for key, values in sorted(scores.items())}


def run_table(client: Any, db: str, scenario: CalibrationScenario,
              case_evidence: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    state = fixture(scenario)
    table = scenario.table
    run_required_sql(client, create_table_sql(db, scenario), "create legacy dual-FTS table")
    insertion = insert_sql(db, scenario, state)
    if isinstance(client, DeadlineRunner):
        try:
            client.execute_insert(insertion)
        except base.ProbeFailure as exc:
            message = (f"fixture INSERT failed; sql={insertion}; "
                       f"cause={type(exc).__name__}: {str(exc)[:500]}")
            if recognized_unsupported(exc):
                raise CalibrationUnsupported(message) from exc
            raise base.ProbeFailure(message) from exc
    else:
        with client.session() as session:
            session.execute(insertion)
    base_sql = (f"SELECT CAST(id AS CHAR),a,b FROM {base.ident(db)}."
                f"{base.ident(table)} ORDER BY id")
    actual_base = run_required_sql(client, base_sql, "base fixture verification")
    expected_base = [[str(row.key), row.a, row.b]
                     for row in sorted(state.values(), key=lambda item: item.key)]
    if actual_base != expected_base:
        raise base.ProbeFailure("base fixture rows differ from independent fixture")

    a_ids = expected_ids(state, "a", {TOKEN_A})
    b_ids = expected_ids(state, "b", {TOKEN_B})
    if len(a_ids) <= 256 or len(b_ids) <= 256:
        raise AssertionError("both ordinary main inputs must exceed 256")
    ordinary: dict[str, Any] = {"references": {}, "dual": []}
    refs: dict[str, dict[int, tuple[Decimal, ...]]] = {}
    for field, index, members in (("a", INDEX_A, a_ids), ("b", INDEX_B, b_ids)):
        sql = ordinary_reference_sql(db, table, field, index)
        holder: dict[str, dict[int, tuple[Decimal, ...]]] = {}

        def validate(rows: list[list[str]], expected: list[int] = members,
                     output: dict[str, dict[int, tuple[Decimal, ...]]] = holder) -> dict[str, Any]:
            scores = parse_score_rows(rows, expected, 1)
            output["scores"] = scores
            return {"members": [str(key) for key in expected],
                    "score_by_pk": _score_strings(scores)}

        ordinary["references"][field] = execute_case(
            client, sql, table, index, field, (field,), False, validate,
            query_token=TOKEN_A if field == "a" else TOKEN_B,
            evidence_sink=case_evidence)
        refs[field] = holder["scores"]
        if len({values[0] for values in refs[field].values()}) < 2:
            raise CalibrationUnsupported(
                f"ordinary {field} reference lacks two distinct observable scores")

    intersection = sorted(set(a_ids).intersection(b_ids))
    intersection_pairs = {(refs["a"][key][0], refs["b"][key][0])
                          for key in intersection}
    if len(intersection_pairs) < 2:
        raise CalibrationUnsupported(
            "ordinary intersection lacks distinct PK-aligned score pairs")
    for main_index, main_field in ((INDEX_A, "a"), (INDEX_B, "b")):
        for rowsets in (4, 256):
            sql = ordinary_dual_sql(db, table, main_index, rowsets)

            def validate_dual(rows: list[list[str]]) -> dict[str, Any]:
                scores = parse_score_rows(rows, intersection, 2)
                for key, values in scores.items():
                    if values != (refs["a"][key][0], refs["b"][key][0]):
                        raise base.ProbeFailure(
                            "dual ordinary score is not aligned to its PK references")
                return {"members": [str(key) for key in intersection],
                        "score_by_pk": _score_strings(scores),
                        "requested_rowsets_max_rows": rowsets,
                        "actual_batching_verified": False}

            ordinary["dual"].append(execute_case(
                client, sql, table, main_index, main_field, (main_field,),
                True, validate_dual,
                query_token=TOKEN_A if main_field == "a" else TOKEN_B,
                evidence_sink=case_evidence))

    es: dict[str, Any] = {}
    query_tokens = {TOKEN_A, TOKEN_B}
    es_a_ids = expected_ids(state, "a", query_tokens)
    es_b_ids = expected_ids(state, "b", query_tokens)
    es_union = sorted(set(es_a_ids).union(es_b_ids))
    for score_type in ("best_fields", "most_fields"):
        type_report: dict[str, Any] = {"references": {}}
        es_refs: dict[str, dict[int, tuple[Decimal, ...]]] = {}
        for field, index, members in (("a", INDEX_A, es_a_ids),
                                      ("b", INDEX_B, es_b_ids)):
            sql = es_sql(db, table, (field,), index, score_type)
            holder = {}

            def validate_es_ref(rows: list[list[str]], expected: list[int] = members,
                                output: dict[str, Any] = holder) -> dict[str, Any]:
                scores = parse_score_rows(rows, expected, 1)
                output["scores"] = scores
                return {"members": [str(key) for key in expected],
                        "score_by_pk": _score_strings(scores)}

            type_report["references"][field] = execute_case(
                client, sql, table, index, field, (field,), False, validate_es_ref,
                "es", es_score_type=score_type, evidence_sink=case_evidence)
            es_refs[field] = holder["scores"]
            if len({values[0] for values in es_refs[field].values()}) < 2:
                raise CalibrationUnsupported(
                    f"ES {score_type} {field} reference lacks observable score variation")
        dual_sql = es_sql(db, table, ("a", "b"), INDEX_A, score_type)

        def validate_es_dual(rows: list[list[str]], kind: str = score_type) -> dict[str, Any]:
            scores = parse_score_rows(rows, es_union, 1)
            mismatches = []
            for key, values in scores.items():
                score_a = es_refs["a"].get(key, (Decimal(0),))[0]
                score_b = es_refs["b"].get(key, (Decimal(0),))[0]
                expected_score = max(score_a, score_b) if kind == "best_fields" \
                    else score_a + score_b
                if values[0] != expected_score:
                    mismatches.append({"id": str(key), "actual": str(values[0]),
                                       "exact_reference": str(expected_score),
                                       "delta": str(values[0] - expected_score)})
            if mismatches:
                raise base.ProbeFailure(
                    f"ES {kind} exact score calibration mismatch: {mismatches[:10]!r}")
            return {"members": [str(key) for key in es_union],
                    "score_by_pk": _score_strings(scores),
                    "comparison": "exact_decimal_no_epsilon"}

        type_report["dual"] = execute_case(
            client, dual_sql, table, INDEX_A, "a", ("a", "b"),
            False, validate_es_dual, "es", es_score_type=score_type,
            evidence_sink=case_evidence)
        es[score_type] = type_report
    return {
        "table": table, "unsigned": scenario.unsigned,
        "boundary_ids": [str(key) for key in scenario.boundary_keys],
        "row_count": len(state), "main_input_counts": {"a": len(a_ids), "b": len(b_ids)},
        "base_sql": base_sql, "ordinary": ordinary, "es": es,
        "claims_not_made": ["actual child identity", "actual batching", "mixed/native family",
                            "spill", "MINMAX normalization"],
    }


def verify_legacy_catalog(client: Any, db: str, table: str,
                          evidence: dict[str, Any]) -> None:
    """Resolve both inline sequence families without claiming query-child identity."""
    evidence.update(status="RUNNING", queries=[])

    class RecordingCatalogClient:
        failure: Exception | None = None

        def run(self, sql: str) -> list[list[str]]:
            query: dict[str, Any] = {"sql": sql}
            evidence["queries"].append(query)
            try:
                rows = client.run(sql)
                query["rows"] = rows
                return rows
            except Exception as exc:
                self.failure = exc
                query.update(error_type=type(exc).__name__, error=str(exc)[:500])
                raise

    reader = RecordingCatalogClient()
    try:
        try:
            snapshot = catalog.read_multi_fts_catalog(reader, db, table)
        except base.CoverageBoundary:
            # This probe's transport/deadline failures remain failures. The
            # generic catalog reader intentionally classifies unavailable SQL
            # more broadly; preserve the original operational error here.
            if reader.failure is not None:
                raise reader.failure
            raise
        evidence["snapshot"] = asdict(snapshot)
        resolution = catalog.resolve_multi_fts_families(
            snapshot.base_row, snapshot.base_columns, snapshot.all_aux,
            snapshot.show_index_rows,
            (catalog.ExpectedFamily(INDEX_A, "sequence", ("a",)),
             catalog.ExpectedFamily(INDEX_B, "sequence", ("b",))))
        evidence.update(status="PASS", resolution=asdict(resolution))
    except Exception as exc:
        evidence.update(
            status="COVERAGE_BOUNDARY" if isinstance(exc, base.CoverageBoundary) else "FAIL",
            error_type=type(exc).__name__, error=str(exc)[:1000])
        raise


def run_probe(client: Client, mode: str = "legacy", token: str | None = None,
              overall_timeout: float = 600.0,
              clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    if mode != "legacy":
        raise ValueError("this calibration probe only accepts legacy mode")
    if not 0 < overall_timeout <= 3600:
        raise ValueError("overall_timeout must be in (0, 3600]")
    db = base.database_name(token or secrets.token_hex(8))
    runner = DeadlineRunner(client, overall_timeout, clock)
    report: dict[str, Any] = {
        "status": "FAIL", "mode": mode, "database": db,
        "live_sql_executed": False, "source_derived_sql_calibrated": False,
        "tables": [], "cleanup": None, "main_sql_calls": 0,
        "overall_timeout_seconds": overall_timeout, "max_sql_calls": MAX_CALLS,
        "coverage_boundaries": ["child index identity", "actual batch boundaries",
                                "mixed/native family", "UNION MERGE", "MINMAX", "spill"],
    }
    owned = False
    try:
        runner.run(f"CREATE DATABASE {base.ident(db)}")
        owned = True
        report["live_sql_executed"] = True
        for scenario in (SIGNED, UNSIGNED):
            progress: dict[str, Any] = {
                "table": scenario.table, "unsigned": scenario.unsigned,
                "status": "RUNNING", "cases": [],
            }
            report["tables"].append(progress)
            completed = run_table(runner, db, scenario, progress["cases"])
            progress.update(completed)
            progress["catalog"] = {}
            verify_legacy_catalog(runner, db, scenario.table, progress["catalog"])
            progress["status"] = "PASS"
        report["source_derived_sql_calibrated"] = True
        report["status"] = "SCOPED_PASS"
    except base.CoverageBoundary as exc:
        report.update(status="COVERAGE_BOUNDARY", error_type=type(exc).__name__,
                      error=str(exc)[:4000])
    except Exception as exc:
        report.update(status="FAIL", error_type=type(exc).__name__, error=str(exc)[:4000])
    finally:
        report["main_sql_calls"] = runner.calls
        if owned:
            try:
                cleanup_runner = DeadlineRunner(
                    client, min(30.0, overall_timeout), clock, max_calls=1)
                cleanup_runner.run(f"DROP DATABASE {base.ident(db)}")
                report["cleanup"] = {"attempted": True, "passed": True,
                                     "exact_owned_database": db,
                                     "separate_timeout_seconds": min(30.0, overall_timeout)}
            except Exception as exc:
                report["cleanup"] = {"attempted": True, "passed": False,
                                     "exact_owned_database": db,
                                     "error_type": type(exc).__name__,
                                     "error": str(exc)[:500]}
                report["status"] = "FAIL"
        else:
            dispatched = runner.dispatched_calls > 0
            report["cleanup"] = {
                "attempted": False,
                "passed": None if dispatched else True,
                "state": "unknown" if dispatched else "not_created",
                "reason": ("CREATE DATABASE was dispatched but not acknowledged; "
                           "unsafe DROP intentionally omitted" if dispatched
                           else "CREATE DATABASE was not dispatched"),
            }
    return report


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--obclient", required=True, type=Path)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--host", default="127.0.0.1",
                        choices=("127.0.0.1", "localhost", "::1"))
    parser.add_argument("--user", default="root")
    parser.add_argument("--timeout", default=120, type=int)
    parser.add_argument("--overall-timeout", default=600, type=float)
    parser.add_argument("--expected-mode", required=True, choices=("legacy",))
    parser.add_argument("--output", required=True, type=Path)
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)
    client = Client(args.obclient, args.host, args.port, args.user, args.timeout)
    report = run_probe(client, args.expected_mode,
                       overall_timeout=args.overall_timeout)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_name(args.output.name + f".tmp.{os.getpid()}")
    temporary.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    temporary.replace(args.output)
    print(json.dumps({"status": report["status"], "output": str(args.output)}))
    return {"SCOPED_PASS": 0, "COVERAGE_BOUNDARY": 3, "FAIL": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
