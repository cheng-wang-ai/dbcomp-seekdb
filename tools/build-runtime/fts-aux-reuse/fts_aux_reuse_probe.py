#!/usr/bin/env python3
"""Fail-closed SQL probe for FTS domain/docword physical-row equivalence.

The probe only talks to a CI-owned localhost seekdb and creates one randomly
named database.  It intentionally exits with COVERAGE_BOUNDARY when catalog or
hidden-index direct-select privileges are unavailable, or when the transient
domain-ready/docword-not-ready state was not observed.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import secrets
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


HERE = Path(__file__).resolve().parent
SHARED_HELPER = HERE.parent / "fts-sort-correctness" / "fts_sort_correctness.py"
DB_PREFIX = "fts_aux_reuse_probe_"
DB_RE = re.compile(r"^fts_aux_reuse_probe_[0-9a-f]{16}$")
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
AVAILABLE = "2"  # ObIndexStatus::INDEX_STATUS_AVAILABLE, ob_schema_struct.h.
DOMAIN_INDEX_TYPE = "13"  # INDEX_TYPE_FTS_INDEX_LOCAL
DOCWORD_INDEX_TYPE = "14"  # INDEX_TYPE_FTS_DOC_WORD_LOCAL


def _load_shared() -> Any:
    spec = importlib.util.spec_from_file_location("fts_sort_correctness_shared", SHARED_HELPER)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import shared helper: {SHARED_HELPER}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_shared = _load_shared()
Client = _shared.Client
sql_hex = _shared.sql_hex
process_result = _shared.process_result
reap_owned_process = _shared.reap_owned_process


class CoverageBoundary(RuntimeError):
    pass


def ident(value: str) -> str:
    if not IDENT_RE.fullmatch(value):
        raise ValueError(f"unsafe SQL identifier: {value!r}")
    return f"`{value}`"


def make_database_name(token: str) -> str:
    name = DB_PREFIX + token
    if not DB_RE.fullmatch(name):
        raise ValueError("unsafe probe database name")
    return name


def utf8(value: str) -> str:
    return f"CONVERT(UNHEX('{sql_hex(value)}') USING utf8mb4)"


@dataclass(frozen=True)
class AuxPair:
    base_id: str
    domain_id: str
    domain_name: str
    domain_status: str
    docword_id: str
    docword_name: str
    docword_status: str


def one_row(result: dict[str, Any], width: int, context: str) -> list[str]:
    if result.get("ok") is not True:
        raise CoverageBoundary(f"{context}: SQL unavailable")
    rows = result.get("rows")
    if not isinstance(rows, list) or len(rows) != 1 or len(rows[0]) != width:
        raise CoverageBoundary(f"{context}: expected exactly one {width}-column row")
    return rows[0]


def locate_aux_pair(client: Any, db: str, table: str) -> AuxPair:
    """Resolve by database/base identity and verified index types, never fixed IDs."""
    sql = (
        "SELECT b.table_id,d.table_id,d.table_name,d.index_status,"
        "w.table_id,w.table_name,w.index_status "
        "FROM oceanbase.__all_database x "
        "JOIN oceanbase.__all_table b ON b.database_id=x.database_id "
        "JOIN oceanbase.__all_table d ON d.database_id=b.database_id "
        f" AND d.data_table_id=b.table_id AND d.index_type={DOMAIN_INDEX_TYPE} "
        "JOIN oceanbase.__all_table w ON w.database_id=b.database_id "
        f" AND w.data_table_id=b.table_id AND w.index_type={DOCWORD_INDEX_TYPE} "
        f"WHERE x.database_name='{db}' AND b.table_name='{table}'"
    )
    row = one_row(client.run(sql, check=False), 7, f"locate aux pair for {table}")
    if row[0] in {row[1], row[4]} or row[1] == row[4]:
        raise CoverageBoundary(f"{table}: base/domain/docword IDs are not distinct")
    if row[5] != row[2] + "_fts_doc_word":
        raise CoverageBoundary(f"{table}: docword name is not the domain sibling")
    return AuxPair(*row)


def locate_generated_columns(client: Any, pair: AuxPair) -> dict[str, str]:
    result = client.run(
        "SELECT column_name FROM oceanbase.__all_column "
        f"WHERE table_id={pair.base_id} AND (column_name LIKE '__doc_id\\_%' ESCAPE '\\\\' "
        "OR column_name LIKE '__word_segment\\_%' ESCAPE '\\\\' "
        "OR column_name LIKE '__word_count\\_%' ESCAPE '\\\\' "
        "OR column_name LIKE '__doc_length\\_%' ESCAPE '\\\\') ORDER BY column_name",
        check=False,
    )
    if result.get("ok") is not True:
        raise CoverageBoundary("generated-column catalog is not readable")
    grouped: dict[str, list[str]] = {key: [] for key in
                                    ("doc_id", "word", "word_count", "doc_length")}
    prefixes = {"doc_id": "__doc_id_", "word": "__word_segment_",
                "word_count": "__word_count_", "doc_length": "__doc_length_"}
    for row in result.get("rows", []):
        if len(row) != 1:
            raise CoverageBoundary("generated-column catalog returned malformed rows")
        for key, prefix in prefixes.items():
            if row[0].startswith(prefix):
                grouped[key].append(row[0])
    if any(len(values) != 1 for values in grouped.values()):
        raise CoverageBoundary(f"generated columns are ambiguous: {grouped}")
    columns = {key: values[0] for key, values in grouped.items()}
    for value in columns.values():
        ident(value)
    return columns


Tuple4 = tuple[str, str, int, int]


def read_aux_multiset(client: Any, db: str, table: str,
                      columns: dict[str, str]) -> Counter[Tuple4]:
    qtable = f"{ident(db)}.{ident(table)}"
    sql = (
        "SET ob_enable_index_direct_select=ON; "
        f"SELECT HEX(CAST({ident(columns['word'])} AS BINARY)),"
        f"HEX(CAST({ident(columns['doc_id'])} AS BINARY)),"
        f"{ident(columns['word_count'])},{ident(columns['doc_length'])} FROM {qtable}"
    )
    result = client.run(sql, check=False)
    if result.get("ok") is not True:
        raise CoverageBoundary(f"hidden aux direct select denied for {table}")
    counter: Counter[Tuple4] = Counter()
    try:
        for row in result.get("rows", []):
            if len(row) != 4:
                raise ValueError("wrong row width")
            counter[(row[0], row[1], int(row[2]), int(row[3]))] += 1
    except (TypeError, ValueError) as exc:
        raise CoverageBoundary(f"malformed aux tuple from {table}") from exc
    return counter


def counter_digest(counter: Counter[Tuple4]) -> str:
    encoded = "\n".join("\t".join(map(str, row)) + f"\t{count}"
                         for row, count in sorted(counter.items()))
    return hashlib.sha256(encoded.encode()).hexdigest()


def compare_counters(domain: Counter[Tuple4], docword: Counter[Tuple4]) -> dict[str, Any]:
    """Exact multiset comparison; Counter subtraction preserves multiplicity."""
    domain_only = domain - docword
    docword_only = docword - domain

    def sample(counter: Counter[Tuple4]) -> list[dict[str, Any]]:
        return [{"tuple": list(row), "multiplicity": count}
                for row, count in sorted(counter.items())[:12]]

    return {
        "passed": not domain_only and not docword_only,
        "domain_rows": sum(domain.values()), "docword_rows": sum(docword.values()),
        "domain_distinct": len(domain), "docword_distinct": len(docword),
        "domain_sha256": counter_digest(domain), "docword_sha256": counter_digest(docword),
        "domain_minus_docword_count": sum(domain_only.values()),
        "docword_minus_domain_count": sum(docword_only.values()),
        "domain_minus_docword_sample": sample(domain_only),
        "docword_minus_domain_sample": sample(docword_only),
    }


def validate_seed_multiset(counter: Counter[Tuple4]) -> dict[str, Any]:
    """Reject vacuous or degenerate equality for this probe's fixed corpus."""
    empty = not counter
    nonpositive = [list(row) for row in counter if row[2] <= 0 or row[3] <= 0]
    repeated_frequency = any(row[2] > 1 for row in counter)
    return {
        "passed": not empty and not nonpositive and repeated_frequency,
        "empty_unexpected": empty,
        "nonpositive_count_or_length": nonpositive[:12],
        "repeated_frequency_observed": repeated_frequency,
    }


def compare_pair(client: Any, db: str, table: str) -> dict[str, Any]:
    pair = locate_aux_pair(client, db, table)
    if pair.domain_status != AVAILABLE or pair.docword_status != AVAILABLE:
        raise CoverageBoundary(f"{table}: aux pair is not AVAILABLE")
    columns = locate_generated_columns(client, pair)
    domain = read_aux_multiset(client, db, pair.domain_name, columns)
    docword = read_aux_multiset(client, db, pair.docword_name, columns)
    difference = compare_counters(domain, docword)
    domain_content = validate_seed_multiset(domain)
    docword_content = validate_seed_multiset(docword)
    difference["passed"] = (difference["passed"] and domain_content["passed"]
                            and docword_content["passed"])
    return {"pair": pair.__dict__, "columns": columns,
            "domain_content_gate": domain_content,
            "docword_content_gate": docword_content,
            "difference": difference}


CORPUS = (
    (1, "repeat repeat REPEAT café CAFE cafe\u0301"),
    (2, "数据库数据库 南京市长江大桥 中华人民共和国自然语言处理 auxduringdeleteq"),
    (3, None),
    (4, ""),
    (5, "OceanBase oceanbase Straße STRASSE attached\u00a0attached auxpostdeleteq"),
    (6, "超长中文" * 700 + " 尾词 尾词"),
    (7, "BENG-parser punctuation_email@example.com 123.45% hello-world"),
    (8, "重复 重复 repeated repeated repeated"),
)


TABLES = (
    ("docs_ik_smart", "ik", 'PARSER_PROPERTIES=(ik_mode="smart")', False),
    ("docs_ik_max", "ik", 'PARSER_PROPERTIES=(ik_mode="max_word")', True),
    ("docs_beng", "beng", "", False),
)


def create_seed_table(client: Any, db: str, table: str, partitioned: bool,
                      amplify: bool = False) -> None:
    suffix = " PARTITION BY HASH(id) PARTITIONS 4" if partitioned else ""
    client.run(f"CREATE TABLE {ident(db)}.{ident(table)}(id BIGINT PRIMARY KEY,body LONGTEXT){suffix}")
    values = ",".join(f"({row_id},{'NULL' if body is None else utf8(body)})"
                      for row_id, body in CORPUS)
    client.run(f"INSERT INTO {ident(db)}.{ident(table)} VALUES {values}")
    # A non-trivial first build makes the independently published aux-status
    # window observable without server debug sync or lifecycle manipulation.
    if amplify:
        for start in range(1000, 3000, 200):
            batch = ",".join(
                f"({row_id},{utf8(f'文档 {row_id} 数据库 repeat 南京市长江大桥 OceanBase')})"
                for row_id in range(start, start + 200))
            client.run(f"INSERT INTO {ident(db)}.{ident(table)} VALUES {batch}")


def catalog_status_rows(client: Any, db: str, table: str) -> list[list[str]]:
    result = client.run(
        "SELECT i.index_type,i.index_status,i.table_name FROM oceanbase.__all_database d "
        "JOIN oceanbase.__all_table b ON b.database_id=d.database_id "
        "JOIN oceanbase.__all_table i ON i.database_id=b.database_id AND i.data_table_id=b.table_id "
        f"WHERE d.database_name='{db}' AND b.table_name='{table}' AND i.index_type IN "
        f"({DOMAIN_INDEX_TYPE},{DOCWORD_INDEX_TYPE}) ORDER BY i.index_type", check=False)
    return result.get("rows", []) if result.get("ok") is True else []


def aux_state(rows: list[list[str]]) -> dict[str, str]:
    return {row[0]: row[1] for row in rows if len(row) == 3}


def is_half_ready(state: dict[str, str]) -> bool:
    return (state.get(DOMAIN_INDEX_TYPE) == AVAILABLE
            and state.get(DOCWORD_INDEX_TYPE) not in {None, AVAILABLE})


def phase_mutation_spec(phase: str) -> dict[str, Any]:
    if phase == "during_build":
        insert_id, update_id, delete_id = 101, 1, 2
        tokens = {"insert": "auxduringinsertq", "update": "auxduringupdateq",
                  "delete": "auxduringdeleteq"}
        insert_body = f"构建中插入 repeat repeat 数据库 {tokens['insert']}"
        update_body = f"构建中更新 café 数据库 数据库 {tokens['update']}"
    elif phase == "post_build":
        insert_id, update_id, delete_id = 201, 7, 5
        tokens = {"insert": "auxpostinsertq", "update": "auxpostupdateq",
                  "delete": "auxpostdeleteq"}
        insert_body = f"构建后插入 repeated repeated 南京市长江大桥 {tokens['insert']}"
        update_body = f"构建后更新 accent cafe\u0301 OceanBase OceanBase {tokens['update']}"
    else:
        raise ValueError(f"unknown DML phase: {phase}")
    return {"phase": phase, "insert_id": insert_id, "update_id": update_id,
            "delete_id": delete_id, "insert_body": insert_body,
            "update_body": update_body, "tokens": tokens}


def phase_dml_sql(db: str, table: str, phase: str) -> tuple[tuple[str, str], ...]:
    spec = phase_mutation_spec(phase)
    qtable = f"{ident(db)}.{ident(table)}"
    return (
        ("insert", f"INSERT INTO {qtable} VALUES "
                   f"({spec['insert_id']},{utf8(spec['insert_body'])})"),
        ("update", f"UPDATE {qtable} SET body={utf8(spec['update_body'])} "
                   f"WHERE id={spec['update_id']}"),
        ("delete", f"DELETE FROM {qtable} WHERE id={spec['delete_id']}"),
    )


def run_phase_dml(client: Any, db: str, table: str, phase: str) -> dict[str, Any]:
    actions = phase_dml_sql(db, table, phase)
    with ThreadPoolExecutor(max_workers=3) as pool:
        outcomes = list(pool.map(lambda item: client.run(item[1], check=False), actions))
    reports = [{"name": action[0], "ok": outcome.get("ok") is True,
                "error": outcome.get("error")}
               for action, outcome in zip(actions, outcomes)]
    return {"phase": phase, "issued": True,
            "all_ok": all(item["ok"] for item in reports),
            "actions": reports}


def verify_phase_mutations(client: Any, db: str, table: str, phase: str) -> dict[str, Any]:
    """Independent base-row plus MATCH oracle; aux-to-aux equality is insufficient."""
    spec = phase_mutation_spec(phase)
    ids = sorted((spec["insert_id"], spec["update_id"], spec["delete_id"]))
    base = client.run(
        f"SELECT id,HEX(CAST(body AS BINARY)) FROM {ident(db)}.{ident(table)} "
        f"WHERE id IN ({','.join(map(str, ids))}) ORDER BY id", check=False)
    expected_base = sorted([
        [str(spec["insert_id"]), sql_hex(spec["insert_body"])],
        [str(spec["update_id"]), sql_hex(spec["update_body"])],
    ], key=lambda row: int(row[0]))
    base_ok = base.get("ok") is True and base.get("rows") == expected_base
    matches: dict[str, Any] = {}
    expected_ids = {"insert": [str(spec["insert_id"])],
                    "update": [str(spec["update_id"])], "delete": []}
    for action in ("insert", "update", "delete"):
        token = spec["tokens"][action]
        result = client.run(
            f"SELECT id FROM {ident(db)}.{ident(table)} WHERE MATCH(body) "
            f"AGAINST({utf8(token)} IN BOOLEAN MODE) ORDER BY id", check=False)
        result_rows = result.get("rows", [])
        shape_ok = isinstance(result_rows, list) and all(len(row) == 1 for row in result_rows)
        actual_ids = [row[0] for row in result_rows] if shape_ok else []
        matches[action] = {"token": token, "ok": result.get("ok") is True,
                           "expected_ids": expected_ids[action], "actual_ids": actual_ids,
                           "passed": result.get("ok") is True
                           and shape_ok and actual_ids == expected_ids[action],
                           **({} if result.get("ok") is True else {"error": result.get("error")})}
    match_ok = all(item["passed"] for item in matches.values())
    return {"phase": phase, "base_rows": {"passed": base_ok,
                                            "expected": expected_base,
                                            "actual": base.get("rows"),
                                            "sql_ok": base.get("ok") is True},
            "match": matches, "passed": base_ok and match_ok}


def half_ready_gate_probe(client: Any, db: str, table: str, parser: str,
                          properties: str, timeout: int) -> tuple[dict[str, Any], dict[str, Any]]:
    ddl_sql = (f"CREATE FULLTEXT INDEX fti ON {ident(db)}.{ident(table)}(body) "
               f"WITH PARSER {parser} {properties}")
    ddl = client.start(ddl_sql)
    observed: dict[str, Any] | None = None
    overlap_attempt: dict[str, Any] | None = None
    try:
        deadline = time.monotonic() + min(timeout, 120)
        while ddl.poll() is None and time.monotonic() < deadline:
            rows = catalog_status_rows(client, db, table)
            state = aux_state(rows)
            if is_half_ready(state):
                dml = run_phase_dml(client, db, table, "during_build")
                after_dml_rows = catalog_status_rows(client, db, table)
                after_dml_state = aux_state(after_dml_rows)
                overlap = dml["all_ok"] and is_half_ready(after_dml_state)
                overlap_attempt = {
                    "issued": True, "before_catalog_rows": rows,
                    "after_catalog_rows": after_dml_rows, "dml": dml,
                    "observed_overlap": overlap,
                }
                query = (f"SELECT COUNT(*) FROM {ident(db)}.{ident(table)} WHERE "
                         f"MATCH(body) AGAINST({utf8('数据库')})")
                explain = client.run("EXPLAIN " + query, check=False)
                match = client.run(query, check=False)
                after = catalog_status_rows(client, db, table)
                after_state = aux_state(after)
                stable = is_half_ready(after_state)
                if stable:
                    observed = {"observed": True, "state": state,
                                "after_match_catalog_rows": after,
                                "explain_ok": explain.get("ok") is True,
                                "match_ok": match.get("ok") is True,
                                "passed": explain.get("ok") is not True
                                and match.get("ok") is not True}
                break
            time.sleep(0.02)
        ddl_result = process_result(ddl, timeout)
    finally:
        if ddl.poll() is None:
            reap_owned_process(ddl)
    gate = observed or {"observed": False, "passed": False,
                        "coverage_boundary": "stable half-ready MATCH window not observed"}
    gate["build_dml_overlap"] = overlap_attempt or {
        "issued": False, "observed_overlap": False,
        "coverage_boundary": "half-ready window not observed before DML"}
    if not gate["build_dml_overlap"]["observed_overlap"]:
        gate["coverage_boundary"] = "build DML did not complete inside a stable half-ready window"
    gate["build_dml_failed"] = bool(overlap_attempt and not overlap_attempt["dml"]["all_ok"])
    return gate, ddl_result


def concurrent_dml(client: Any, db: str, table: str) -> dict[str, Any]:
    result = run_phase_dml(client, db, table, "post_build")
    return {"phase": result["phase"], "passed": result["all_ok"],
            "outcomes": result["actions"]}


def create_owned_database(client: Any, db: str, marker: str) -> None:
    client.run(f"CREATE DATABASE {ident(db)} DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci")
    client.run(f"CREATE TABLE {ident(db)}.__probe_owner(marker VARCHAR(64) PRIMARY KEY)")
    client.run(f"INSERT INTO {ident(db)}.__probe_owner VALUES ('{marker}')")


def cleanup_owned(client: Any, db: str, marker: str) -> dict[str, Any]:
    if not DB_RE.fullmatch(db):
        return {"dropped": False, "reason": "unsafe database name"}
    check = client.run(f"SELECT marker FROM {ident(db)}.__probe_owner", check=False)
    if check.get("ok") is not True or check.get("rows") != [[marker]]:
        return {"dropped": False, "reason": "ownership marker mismatch"}
    drop = client.run(f"DROP DATABASE {ident(db)}", check=False)
    return {"dropped": drop.get("ok") is True,
            **({} if drop.get("ok") is True else {"error": drop.get("error")})}


def finalize_cleanup(report: dict[str, Any], client: Any, db: str,
                     marker: str, owned: bool) -> None:
    try:
        report["cleanup"] = (cleanup_owned(client, db, marker) if owned else
                             {"dropped": False, "reason": "ownership not established"})
    except Exception as exc:
        report["prior_status"] = report.get("status")
        report["cleanup"] = {"dropped": False, "reason": "cleanup raised",
                             "error_type": type(exc).__name__, "error": str(exc)[:300]}
        report["status"] = "FAIL"
        return
    if not report["cleanup"].get("dropped"):
        report["prior_status"] = report.get("status")
        report["status"] = "FAIL"


def determine_status(tuple_ok: bool, post_dml_ok: bool,
                     mutation_oracles_ok: bool, gate: dict[str, Any]) -> str:
    if (not tuple_ok or not post_dml_ok or not mutation_oracles_ok
            or gate.get("build_dml_failed") is True
            or (gate.get("observed") and not gate.get("passed"))):
        return "FAIL"
    if (gate.get("passed") is True
            and gate.get("build_dml_overlap", {}).get("observed_overlap") is True):
        return "PASS"
    return "COVERAGE_BOUNDARY"


def run_probe(client: Any, timeout: int) -> dict[str, Any]:
    db = make_database_name(secrets.token_hex(8))
    marker = secrets.token_hex(24)
    report: dict[str, Any] = {"database": db, "status": "FAIL"}
    owned = False
    try:
        create_owned_database(client, db, marker)
        owned = True
        first = TABLES[0]
        create_seed_table(client, db, first[0], first[3], amplify=True)
        gate, ddl = half_ready_gate_probe(client, db, first[0], first[1], first[2], timeout)
        report["half_ready_gate"] = gate
        report["first_ddl"] = {"ok": ddl.get("ok") is True, "error": ddl.get("error")}
        if ddl.get("ok") is not True:
            return report
        report["during_build_mutation_oracle"] = verify_phase_mutations(
            client, db, first[0], "during_build")
        for table, parser, properties, partitioned in TABLES[1:]:
            create_seed_table(client, db, table, partitioned)
            client.run(f"CREATE FULLTEXT INDEX fti ON {ident(db)}.{ident(table)}(body) "
                       f"WITH PARSER {parser} {properties}")
        report["initial"] = {table: compare_pair(client, db, table) for table, *_ in TABLES}
        report["concurrent_dml"] = {table: concurrent_dml(client, db, table)
                                    for table, *_ in TABLES}
        report["post_build_mutation_oracle"] = {
            table: verify_phase_mutations(client, db, table, "post_build")
            for table, *_ in TABLES}
        report["post_dml"] = {table: compare_pair(client, db, table) for table, *_ in TABLES}
        tuple_ok = all(stage[table]["difference"]["passed"]
                       for stage in (report["initial"], report["post_dml"])
                       for table, *_ in TABLES)
        dml_ok = all(value["passed"] for value in report["concurrent_dml"].values())
        mutation_oracles_ok = (report["during_build_mutation_oracle"]["passed"]
                               and all(item["passed"] for item in
                                       report["post_build_mutation_oracle"].values()))
        report["status"] = determine_status(tuple_ok, dml_ok, mutation_oracles_ok, gate)
        return report
    except CoverageBoundary as exc:
        report.update(status="COVERAGE_BOUNDARY", coverage_boundary=str(exc))
        return report
    except Exception as exc:
        report.update(error_type=type(exc).__name__, error=str(exc)[:500])
        return report
    finally:
        finalize_cleanup(report, client, db, marker, owned)


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--obclient", required=True, type=Path)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--host", default="127.0.0.1", choices=("127.0.0.1", "localhost", "::1"))
    parser.add_argument("--user", default="root")
    parser.add_argument("--timeout", default=180, type=int)
    parser.add_argument("--output", required=True, type=Path)
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)
    client = Client(args.obclient, args.host, args.port, args.user, args.timeout)
    report = run_probe(client, args.timeout)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"status": report["status"], "output": str(args.output)}))
    return {"PASS": 0, "FAIL": 2, "COVERAGE_BOUNDARY": 3}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
