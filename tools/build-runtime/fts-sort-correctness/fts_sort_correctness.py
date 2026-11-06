#!/usr/bin/env python3
"""Small, dependency-free correctness probe for seekdb encoded VARCHAR sorting.

Run this against a CI-owned server after timing measurements and before teardown.
The probe creates and removes only its own randomly named database.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import secrets
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterable


DB_PREFIX = "fts_sort_probe_"
DB_RE = re.compile(r"^fts_sort_probe_[0-9a-f]{16}$")
# Do not include "newsort": EXPLAIN may echo the hint text, which is not proof.
PLAN_MARKERS = ("encode_sortkey", "encoded sort")
PROBE_SCORE_TOLERANCE = 1e-6


def sql_hex(value: str) -> str:
    return value.encode("utf-8").hex().upper()


def make_database_name(token: str) -> str:
    name = DB_PREFIX + token
    if not DB_RE.fullmatch(name):
        raise ValueError("unsafe probe database name")
    return name


def normalize_error(stderr: str) -> dict[str, Any]:
    text = " ".join(stderr.strip().split())
    code_match = re.search(r"ERROR\s+([0-9]+)", text, re.IGNORECASE)
    # Avoid machine paths and unstable line prefixes in cross-run output.
    message = re.sub(r"^.*?ERROR\s+[0-9]+(?:\s*\([^)]*\))?:?\s*", "", text,
                     flags=re.IGNORECASE)
    return {
        "code": int(code_match.group(1)) if code_match else None,
        "message_sha256": hashlib.sha256(message.encode("utf-8")).hexdigest(),
        "message_excerpt": message[:240],
    }


def rows(stdout: str) -> list[list[str]]:
    if not stdout:
        return []
    return [line.split("\t") for line in stdout.rstrip("\n").splitlines()]


def tokenize_concurrency_sql() -> list[str]:
    # Include input beyond the IK parser's 1000-character batch boundary.
    texts = ["", "数", "中华人民共和国自然语言处理", "南京市长江大桥研究生命起源",
             "OceanBase 数据库 123.45% Café café 🙂 日本語 한글",
             "全文检索 分词器 tokenizer 索引稳定性 " * 90]
    statements = []
    for mode in ("smart", "max_word"):
        for output in ("default", "all"):
            options = json.dumps([{"output": output},
                                  {"additional_args": [{"ik_mode": mode}]}])
            for text in texts:
                statements.append(
                    "SET NAMES utf8mb4; SELECT TOKENIZE("
                    f"CONVERT(UNHEX('{sql_hex(text)}') USING utf8mb4), 'ik', '{options}');")
    return statements


def tokenize_concurrency_probe(client: Client) -> dict[str, Any]:
    statements = tokenize_concurrency_sql()
    expected = [client.run(sql, check=False) for sql in statements]
    # Serial results are an isolation oracle. Original frozen mysqltests provide
    # the independent semantic oracle; candidate self-consistency cannot replace it.
    if not all(result.get("ok") is True and len(result.get("rows", [])) == 1
               and len(result["rows"][0]) == 1 for result in expected):
        return {"passed": False, "reason": "serial TOKENIZE failed or returned an invalid shape"}

    def run_session(worker: int) -> dict[str, Any]:
        checked = 0
        for repeat in range(2):
            for offset in range(len(statements)):
                index = (offset + worker) % len(statements)
                actual = client.run(statements[index], check=False)
                if actual.get("ok") is not True or actual.get("rows") != expected[index]["rows"]:
                    return {"passed": False, "worker": worker, "case": index,
                            "repeat": repeat, "checked": checked,
                            "reason": "concurrent TOKENIZE differs from serial output"}
                checked += 1
        return {"passed": True, "worker": worker, "checked": checked}

    with ThreadPoolExecutor(max_workers=4) as pool:
        sessions = list(pool.map(run_session, range(4)))
    return {"passed": all(session["passed"] for session in sessions),
            "serial_cases": len(statements), "workers": 4, "repeats": 2,
            "oracle": "serial isolation plus separate frozen semantic mysqltests",
            "sessions": sessions}


class Client:
    def __init__(self, executable: Path, host: str, port: int, user: str,
                 timeout: int) -> None:
        if host not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("probe only permits a localhost server")
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise ValueError(f"obclient is not executable: {executable}")
        self.command = [
            str(executable), f"-h{host}", f"-P{port}", f"-u{user}",
            "-N", "-s", "-A", "--default-character-set=utf8mb4",
        ]
        self.timeout = timeout

    def start(self, sql: str) -> subprocess.Popen[str]:
        return subprocess.Popen(
            self.command + ["-e", sql], text=True, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def run(self, sql: str, *, check: bool = True) -> dict[str, Any]:
        proc = subprocess.run(
            self.command + ["-e", sql], text=True, capture_output=True,
            timeout=self.timeout, check=False,
        )
        result = {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "rows": rows(proc.stdout),
        }
        if proc.returncode:
            result["error"] = normalize_error(proc.stderr)
            if check:
                raise RuntimeError(json.dumps(result["error"], ensure_ascii=False))
        return result


def process_result(proc: subprocess.Popen[str], timeout: int) -> dict[str, Any]:
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            stdout, stderr = proc.communicate()
        return {"ok": False, "returncode": proc.returncode, "rows": rows(stdout),
                "error": {"code": None, "message_sha256": "timeout",
                          "message_excerpt": "obclient timed out"}}
    result = {"ok": proc.returncode == 0, "returncode": proc.returncode,
              "rows": rows(stdout)}
    if proc.returncode:
        result["error"] = normalize_error(stderr)
    return result


def reap_owned_process(proc: subprocess.Popen[str], timeout: float = 5.0) -> dict[str, Any]:
    """Terminate and reap only the child created by this probe."""
    terminated = False
    killed = False
    try:
        if proc.poll() is None:
            proc.terminate()
            terminated = True
        try:
            proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            killed = True
            proc.communicate()
        return {"reaped": True, "terminated": terminated, "killed": killed}
    except Exception as exc:
        return {"reaped": False, "terminated": terminated, "killed": killed,
                "error_type": type(exc).__name__, "message": str(exc)[:300]}


class ConcurrentFtsProbeError(RuntimeError):
    def __init__(self, original: Exception, child_cleanup: dict[str, Any]) -> None:
        super().__init__(str(original))
        self.original = original
        self.child_cleanup = child_cleanup


VALUES = [
    (1, ""), (2, "a"), (3, "A"), (4, "á"), (5, "a\u0301"),
    (6, "abc"), (7, "abc "), (8, "abc  "), (9, "数据库"),
    (10, "數據庫"), (11, "OceanBase"), (12, "oceanbase"),
    (13, "emoji🙂"), (14, "emoji🙃"),
    (15, "prefix_" + "x" * 240 + "a"),
    (16, "prefix_" + "x" * 240 + "b"),
    (17, "nul\x00inside"), (18, "ß"), (19, "ss"),
    (21, "x" * 64), (22, "x" * 65),
    (23, "x" * 64), (24, "x" * 65),
    (25, "界" * 21 + "a"), (26, "界" * 21 + "aa"),
    (27, "界" * 21 + "a"), (28, "界" * 21 + "aa"),
]

SORT_TABLES = (
    ("utf8mb4_general_ci", "sort_values", "utf8mb4_general_ci", "legacy_encoded_equal"),
    ("utf8mb4_bin", "sort_values_bin", "utf8mb4_bin", "legacy_encoded_equal"),
    ("utf8mb4_unicode_ci", "sort_values_unicode", "utf8mb4_unicode_ci",
     "legacy_only_unsupported_encoded"),
    ("binary", "sort_values_binary", None, "legacy_encoded_equal"),
)


def insert_values_sql(db: str, table: str = "sort_values", binary: bool = False) -> str:
    value_sql = ((lambda value: f"UNHEX('{sql_hex(value)}')") if binary else
                 (lambda value: f"CONVERT(UNHEX('{sql_hex(value)}') USING utf8mb4)"))
    encoded = [f"({ident},{value_sql(value)})" for ident, value in VALUES]
    encoded.append("(20,NULL)")
    return f"INSERT INTO `{db}`.`{table}`(id,val) VALUES " + ",".join(encoded)


def hint(enabled: bool) -> str:
    return "true" if enabled else "false"


def order_sql(db: str, table: str, enabled: bool) -> str:
    return (f"SELECT /*+ opt_param('enable_newsort','{hint(enabled)}') */ id "
            f"FROM `{db}`.`{table}` ORDER BY val ASC,id ASC")


def explain_sql(db: str, table: str, enabled: bool) -> str:
    return "EXPLAIN " + order_sql(db, table, enabled)


def comparable_outcome(result: dict[str, Any]) -> dict[str, Any]:
    if result["ok"]:
        return {"ok": True, "rows": result["rows"]}
    return {"ok": False, "error": result["error"]}


def compare_paths(client: Client, db: str, table: str,
                  mode: str = "legacy_encoded_equal") -> dict[str, Any]:
    legacy = client.run(order_sql(db, table, False), check=False)
    encoded = client.run(order_sql(db, table, True), check=False)
    left, right = comparable_outcome(legacy), comparable_outcome(encoded)
    if mode == "legacy_encoded_equal":
        equal = left == right
        return {"mode": mode, "legacy": left, "encoded": right,
                "equal": equal, "passed": equal and left.get("ok") is True}
    if mode == "legacy_only_unsupported_encoded":
        unsupported = (right.get("ok") is False
                       and right.get("error", {}).get("code") == 1235)
        passed = left.get("ok") is True and isinstance(left.get("rows"), list) and unsupported
        return {"mode": mode, "legacy": left, "encoded": right,
                "equal": False, "passed": passed,
                "encoded_supported": right.get("ok") is True,
                "encoded_boundary": ("explicit_error_1235_not_supported" if unsupported
                                     else "unexpected_encoded_outcome")}
    raise ValueError(f"unsupported sort comparison mode: {mode}")


def compare_equal_values(client: Client, db: str, table: str,
                         collation: str | None) -> dict[str, Any]:
    expected = [[str(ident), "1"] for ident in sorted([ident for ident, _ in VALUES] + [20])]
    outcomes = []
    for enabled in (False, True):
        if collation is None:
            equality = ("CASE WHEN val IS NULL THEN STRCMP(val,val) IS NULL "
                        "ELSE STRCMP(val,SUBSTRING(CONCAT(UNHEX('7A'),val),2))=0 END ")
        else:
            equality = ("CASE WHEN val IS NULL THEN STRCMP(val,val) IS NULL "
                        "ELSE STRCMP(val COLLATE %s,SUBSTRING(CONCAT('z',val),2) "
                        "COLLATE %s)=0 END " % (collation, collation))
        sql = (
            "SELECT /*+ opt_param('enable_newsort','%s') */ id,%s"
            "FROM `%s`.`%s` ORDER BY id" % (hint(enabled), equality, db, table)
        )
        outcomes.append(comparable_outcome(client.run(sql, check=False)))
    legacy_ok = outcomes[0].get("ok") is True and outcomes[0].get("rows") == expected
    passed = legacy_ok and outcomes[1].get("ok") is True \
        and outcomes[1].get("rows") == expected
    return {"mode": "legacy_encoded_equal", "legacy": outcomes[0],
            "encoded": outcomes[1], "equal": passed, "passed": passed,
            "note": "same content in independently produced buffers, including byte-length 64/65 and NULL"}


def explain_activation(client: Client, db: str, table: str) -> dict[str, Any]:
    report: dict[str, Any] = {}
    for enabled in (False, True):
        label = hint(enabled)
        result = client.run(explain_sql(db, table, enabled), check=False)
        text = "\n".join("\t".join(row) for row in result["rows"]).lower()
        observed = [marker for marker in PLAN_MARKERS if marker in text]
        report[label] = {
            "ok": result["ok"], "activation": "observed" if observed else "not_observed",
            "markers": observed, "plan_sha256": hashlib.sha256(text.encode()).hexdigest(),
        }
        if not result["ok"]:
            report[label]["error"] = result["error"]
    report["note"] = "hint presence alone is not evidence of encoded-sort activation"
    return report


def invalid_utf8_probe(client: Client) -> dict[str, Any]:
    outcomes = {}
    for enabled in (False, True):
        sql = ("SELECT /*+ opt_param('enable_newsort','%s') */ HEX(v) FROM "
               "(SELECT CONVERT(UNHEX('FFFE') USING utf8mb4) v) t ORDER BY v" %
               hint(enabled))
        outcomes[hint(enabled)] = comparable_outcome(client.run(sql, check=False))
    outcomes["equal"] = outcomes["false"] == outcomes["true"]
    outcomes["interpretation"] = (
        "matching SQL rejection/result only; this does not prove runtime NULL fallback"
    )
    return outcomes


FTS_DOCS = [
    (1, "OceanBase database performance audit 全文索引"),
    (2, "oceanbase DATABASE performance audit 全文索引"),
    (3, "数据库 稳定 性能 tokenizer repeated repeated"),
    (4, "database stable search repeated"),
    (5, "组合字符 cafe\u0301 café search"),
    (6, "unrelated document"),
]


def fts_insert_sql(db: str) -> str:
    values = ",".join(
        f"({ident},CONVERT(UNHEX('{sql_hex(text)}') USING utf8mb4))"
        for ident, text in FTS_DOCS
    )
    return f"INSERT INTO `{db}`.docs(id,body) VALUES {values}"


def fts_query(client: Client, db: str, term: str,
              boolean_mode: bool = False) -> dict[str, Any]:
    term_hex = sql_hex(term)
    mode = " IN BOOLEAN MODE" if boolean_mode else ""
    score_expr = "MATCH(body) AGAINST(CONVERT(UNHEX('%s') USING utf8mb4)%s)" % (term_hex, mode)
    sql = (
        "SELECT id,CAST(MATCH(body) AGAINST(CONVERT(UNHEX('%s') USING utf8mb4)) "
        "AS CHAR) score FROM `%s`.docs WHERE MATCH(body) AGAINST(CONVERT(UNHEX('%s') "
        "USING utf8mb4)) ORDER BY %s DESC,id ASC" % (term_hex, db, term_hex, score_expr)
    )
    return comparable_outcome(client.run(sql, check=False))


def scored_outcomes_are_stable(first: dict[str, Any],
                               repeat: dict[str, Any]) -> bool:
    if first.get("ok") is not True or repeat.get("ok") is not True:
        return False
    first_rows, repeat_rows = first.get("rows"), repeat.get("rows")
    if not isinstance(first_rows, list) or not isinstance(repeat_rows, list) \
            or len(first_rows) != len(repeat_rows):
        return False
    for first_row, repeat_row in zip(first_rows, repeat_rows):
        if not isinstance(first_row, list) or not isinstance(repeat_row, list) \
                or len(first_row) != 2 or len(repeat_row) != 2 \
                or first_row[0] != repeat_row[0]:
            return False
        try:
            first_score = float(first_row[1])
            repeat_score = float(repeat_row[1])
        except (TypeError, ValueError):
            return False
        if not math.isfinite(first_score) or not math.isfinite(repeat_score) \
                or not math.isclose(first_score, repeat_score,
                                    rel_tol=PROBE_SCORE_TOLERANCE,
                                    abs_tol=PROBE_SCORE_TOLERANCE):
            return False
    return True


def scored_stage(client: Client, db: str,
                 queries: Iterable[tuple[str, str, bool]],
                 expected_row_count: int) -> tuple[dict[str, Any], dict[str, Any]]:
    synchronization = {
        "analyze": count_outcome(client.run(
            f"ANALYZE TABLE `{db}`.docs", check=False)),
        "plan_cache_flush": count_outcome(client.run(
            "ALTER SYSTEM FLUSH PLAN CACHE", check=False)),
        "row_count": count_outcome(client.run(
            f"SELECT COUNT(*) FROM `{db}`.docs", check=False)),
    }
    actual_row_count = None
    count_rows = synchronization["row_count"]["raw_rows"]
    try:
        if len(count_rows) == 1 and len(count_rows[0]) == 1:
            actual_row_count = int(count_rows[0][0])
    except (TypeError, ValueError):
        actual_row_count = None

    results: dict[str, Any] = {}
    query_evidence: dict[str, Any] = {}
    for name, term, boolean_mode in queries:
        first = fts_query(client, db, term, boolean_mode=boolean_mode)
        repeat = fts_query(client, db, term, boolean_mode=boolean_mode)
        stable = scored_outcomes_are_stable(first, repeat)
        results[name] = first
        query_evidence[name] = {
            "passed": stable, "first": first, "repeat": repeat,
        }
    synchronized = all(item["ok"] for item in synchronization.values()) \
        and actual_row_count == expected_row_count
    evidence = {
        "passed": synchronized and all(
            item["passed"] for item in query_evidence.values()),
        "expected_row_count": expected_row_count,
        "actual_row_count": actual_row_count,
        "score_tolerance": PROBE_SCORE_TOLERANCE,
        "synchronization": synchronization,
        "queries": query_evidence,
    }
    return results, evidence


COUNT_QUERY_NAMES = (
    "single_token", "two_token_overlap", "repeated_token", "empty", "no_hit",
    "null_search", "stopword", "ordinary_and", "count_argument", "scalar_subquery",
    "any_subquery", "prepared_terms", "long_taat_fallback",
    "derived_limit_zero", "derived_limit_two", "derived_limit_three",
    "derived_limit_twenty", "derived_limit_no_hit", "derived_limit_empty",
    "derived_prepared_limits",
)
POSITIVE_COUNT_QUERIES = {
    "single_token", "two_token_overlap", "repeated_token", "empty", "no_hit",
    "ordinary_and",
    "count_argument", "scalar_subquery", "any_subquery", "prepared_terms",
    "long_taat_fallback", "derived_limit_zero", "derived_limit_two",
    "derived_limit_three", "derived_limit_twenty", "derived_limit_no_hit",
    "derived_limit_empty", "derived_prepared_limits",
}
DERIVED_LIMITS = (0, 2, 3, 20)
DERIVED_PREPARED_LIMITS = (0, 1, 20)
TYPED_UNSUPPORTED_EXPLAIN_CODES = {1064, 1235}
TYPED_UNSUPPORTED_EXPLAIN_QUERIES = {
    "ineligible_outer_where_score", "ineligible_outer_sum_score",
    "ineligible_outer_count_argument", "ineligible_inner_order_match",
    "ineligible_inner_offset", "ineligible_inner_ordinary_filter",
    "ineligible_named_view", "ineligible_sampled_view", "ineligible_shared_cte",
}

LONG_QUERY_NONSENSE_TERM_COUNT = 320


def long_query_terms() -> tuple[str, ...]:
    terms = []
    for value in range(LONG_QUERY_NONSENSE_TERM_COUNT):
        suffix = []
        number = value
        for _ in range(4):
            suffix.append(chr(ord("a") + number % 26))
            number //= 26
        terms.append("qz" + "".join(reversed(suffix)))
    return tuple(terms)


LONG_QUERY_TEXT = " ".join(("database", *long_query_terms()))


def count_outcome(result: dict[str, Any]) -> dict[str, Any]:
    error = result.get("error") if isinstance(result, dict) else None
    return {
        "ok": result.get("ok") is True,
        "returncode": result.get("returncode"),
        "error_code": error.get("code") if isinstance(error, dict) else None,
        "raw_rows": result.get("rows", []),
    }


def count_match_sql(db: str, term: str, ordinary_and: bool = False,
                    table: str = "docs") -> str:
    match = "MATCH(body) AGAINST(CONVERT(UNHEX('%s') USING utf8mb4))" % sql_hex(term)
    suffix = " AND id > 1" if ordinary_and else ""
    return f"SELECT COUNT(*) FROM `{db}`.`{table}` WHERE {match}{suffix}"


def count_query(client: Client, sql: str) -> dict[str, Any]:
    return count_outcome(client.run(sql, check=False))


def count_argument_sql(db: str) -> str:
    return count_match_sql(db, "database").replace("COUNT(*)", "COUNT(1)", 1)


def count_subquery_sql(db: str, quantified: bool = False) -> str:
    match = "MATCH(d.body) AGAINST(CONVERT(UNHEX('%s') USING utf8mb4))" % sql_hex(
        "database")
    threshold = (
        f"ANY (SELECT c.cutoff FROM `{db}`.count_cutoffs c WHERE c.id=d.id)"
        if quantified else
        f"(SELECT MAX(c.cutoff) FROM `{db}`.count_cutoffs c WHERE c.id<=d.id)"
    )
    return f"SELECT COUNT(*) FROM `{db}`.docs d WHERE {match} AND {match} > {threshold}"


def prepared_count_query(client: Client, db: str) -> dict[str, Any]:
    statement = (
        f"SELECT COUNT(*) FROM `{db}`.docs WHERE MATCH(body) "
        "AGAINST(CONVERT(UNHEX(?) USING utf8mb4))"
    )
    sql = (
        "PREPARE fts_count_stmt FROM '%s';"
        "SET @fts_count_term='%s';EXECUTE fts_count_stmt USING @fts_count_term;"
        "SET @fts_count_term='%s';EXECUTE fts_count_stmt USING @fts_count_term;"
        "DEALLOCATE PREPARE fts_count_stmt"
        % (statement.replace("'", "''"), sql_hex("database"), sql_hex("repeated"))
    )
    return count_query(client, sql)


def derived_count_sql(db: str, term: str, limit: str | int,
                      *, extra_filter: str = "", order: str = "",
                      offset: str = "") -> str:
    match = "MATCH(body) AGAINST(CONVERT(UNHEX('%s') USING utf8mb4))" % sql_hex(term)
    return (
        f"SELECT COUNT(*) FROM (SELECT body FROM `{db}`.docs WHERE {match}"
        f"{extra_filter}{order} LIMIT {limit}{offset}) counted_docs"
    )


def prepared_derived_count_query(client: Client, db: str) -> dict[str, Any]:
    statement = derived_count_sql(db, "database", "?")
    commands = ["PREPARE fts_derived_count_stmt FROM '%s'" %
                statement.replace("'", "''")]
    for limit in DERIVED_PREPARED_LIMITS:
        commands.extend((f"SET @fts_derived_limit={limit}",
                         "EXECUTE fts_derived_count_stmt USING @fts_derived_limit"))
    commands.append("DEALLOCATE PREPARE fts_derived_count_stmt")
    return count_query(client, ";".join(commands))


def long_query_tokenization(client: Client) -> dict[str, Any]:
    result = client.run(
        "SELECT TOKENIZE(CONVERT(UNHEX('%s') USING utf8mb4),'ik',"
        "'[{\"output\":\"all\"}]')" % sql_hex(LONG_QUERY_TEXT), check=False)
    outcome = count_outcome(result)
    outcome["token_count"] = None
    outcome["doc_len"] = None
    raw_rows = outcome["raw_rows"]
    if outcome["ok"] and len(raw_rows) == 1 and len(raw_rows[0]) == 1:
        try:
            detail = json.loads(raw_rows[0][0])
            tokens = detail["tokens"]
            doc_len = detail["doc_len"]
            if not isinstance(tokens, list) or not isinstance(doc_len, int):
                raise ValueError("TOKENIZE detail has unexpected types")
            outcome["token_count"] = len(tokens)
            outcome["doc_len"] = doc_len
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            outcome["parse_error"] = type(exc).__name__
    return outcome


def count_stage(client: Client, db: str) -> dict[str, Any]:
    queries = {
        "single_token": count_query(client, count_match_sql(db, "database")),
        "two_token_overlap": count_query(client, count_match_sql(db, "database audit")),
        "repeated_token": count_query(client, count_match_sql(db, "repeated repeated")),
        "empty": count_query(client, count_match_sql(db, "")),
        "no_hit": count_query(client, count_match_sql(db, "definitelynomatchtoken")),
        "null_search": count_query(
            client, f"SELECT COUNT(*) FROM `{db}`.docs WHERE MATCH(body) AGAINST(NULL)"),
        "stopword": count_query(client, count_match_sql(db, "the")),
        "ordinary_and": count_query(
            client, count_match_sql(db, "database", ordinary_and=True)),
        "count_argument": count_query(client, count_argument_sql(db)),
        "scalar_subquery": count_query(client, count_subquery_sql(db)),
        "any_subquery": count_query(client, count_subquery_sql(db, quantified=True)),
        "prepared_terms": prepared_count_query(client, db),
        "long_taat_fallback": count_query(client, count_match_sql(db, LONG_QUERY_TEXT)),
        "derived_limit_zero": count_query(
            client, derived_count_sql(db, "database", 0)),
        "derived_limit_two": count_query(
            client, derived_count_sql(db, "database", 2)),
        "derived_limit_three": count_query(
            client, derived_count_sql(db, "database", 3)),
        "derived_limit_twenty": count_query(
            client, derived_count_sql(db, "database", 20)),
        "derived_limit_no_hit": count_query(
            client, derived_count_sql(db, "definitelynomatchtoken", 20)),
        "derived_limit_empty": count_query(
            client, derived_count_sql(db, "", 20)),
        "derived_prepared_limits": prepared_derived_count_query(client, db),
    }
    return queries


CALC_RELEVANCE_RE = re.compile(r"\bcalc_relevance\s*=\s*(true|false)\b", re.IGNORECASE)
MATCH_ORDER_OPERATOR_RE = re.compile(
    r"\b(?:SORT|TOP[-_ ]?N|TOPK)\b", re.IGNORECASE)


def explain_evidence(client: Client, sql: str,
                     *, allow_typed_unsupported: bool = False) -> dict[str, Any]:
    result = client.run("EXPLAIN " + sql, check=False)
    raw_rows = result.get("rows", [])
    source = "\n".join("\t".join(row) for row in raw_rows)
    values = sorted(set(value.lower() for value in CALC_RELEVANCE_RE.findall(source)))
    order_markers = sorted(set(
        match.group(0).lower() for match in MATCH_ORDER_OPERATOR_RE.finditer(source)))
    error = result.get("error") if isinstance(result, dict) else None
    evidence = {
        "ok": result.get("ok") is True,
        "returncode": result.get("returncode"),
        "error_code": error.get("code") if isinstance(error, dict) else None,
        "raw_rows": raw_rows,
        "plan_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
        "calc_relevance_values": values,
        "activation": values[0] if len(values) == 1 else "not_observed",
        "match_order_operator_observed": bool(order_markers),
        "match_order_operator_markers": order_markers,
    }
    if not evidence["ok"] and allow_typed_unsupported \
            and evidence["error_code"] in TYPED_UNSUPPORTED_EXPLAIN_CODES:
        evidence.update({
            "activation": "unsupported",
            "coverage_boundary": f"typed_sql_unsupported_{evidence['error_code']}",
        })
    return evidence


def unsupported_explain_evidence(result: dict[str, Any], phase: str) -> dict[str, Any]:
    evidence = count_outcome(result)
    code = evidence["error_code"]
    evidence.update({
        "activation": "unsupported",
        "calc_relevance_values": [],
        "coverage_boundary": (
            f"typed_sql_unsupported_{code}" if code in TYPED_UNSUPPORTED_EXPLAIN_CODES
            else "unexpected_sql_failure"
        ),
        "unsupported_phase": phase,
        "match_order_operator_observed": False,
        "match_order_operator_markers": [],
    })
    return evidence


def count_explain_matrix(client: Client, db: str) -> dict[str, Any]:
    def match(term: str, boolean: bool = False) -> str:
        mode = " IN BOOLEAN MODE" if boolean else ""
        return "MATCH(body) AGAINST(CONVERT(UNHEX('%s') USING utf8mb4)%s)" % (
            sql_hex(term), mode)

    database = match("database")
    audit = match("audit")
    limited_score = (
        f"SELECT body,{database} AS score FROM `{db}`.docs "
        f"WHERE {database} LIMIT 2"
    )
    view_name = f"`{db}`.`derived_count_view`"
    view_create = client.run(
        f"CREATE VIEW {view_name} AS SELECT body FROM `{db}`.docs "
        f"WHERE {database} LIMIT 2", check=False)
    if view_create.get("ok") is True:
        named_view = explain_evidence(
            client, f"SELECT COUNT(*) FROM {view_name}", allow_typed_unsupported=True)
        sampled_view = explain_evidence(
            client, f"SELECT COUNT(*) FROM {view_name} SAMPLE BLOCK(50) SEED(42)",
            allow_typed_unsupported=True)
    else:
        named_view = unsupported_explain_evidence(view_create, "create_named_view")
        sampled_view = unsupported_explain_evidence(view_create, "create_sampled_view")
    matrix = {
        "eligible_single": explain_evidence(client, count_match_sql(db, "database")),
        "eligible_multi": explain_evidence(client, count_match_sql(db, "database audit")),
        "eligible_ordinary_and": explain_evidence(
            client, count_match_sql(db, "database", ordinary_and=True)),
        "ineligible_count_argument": explain_evidence(
            client, count_argument_sql(db)),
        "ineligible_or": explain_evidence(
            client, f"SELECT COUNT(*) FROM `{db}`.docs WHERE {database} "
                    f"AND ({audit} OR id=6)"),
        "ineligible_not": explain_evidence(
            client, f"SELECT COUNT(*) FROM `{db}`.docs WHERE {database} AND NOT ({audit})"),
        "ineligible_boolean": explain_evidence(
            client, f"SELECT COUNT(*) FROM `{db}`.docs WHERE {match('+database', True)}"),
        "ineligible_score_observing": explain_evidence(
            client, f"SELECT id,CAST({database} AS CHAR) FROM `{db}`.docs "
                    f"WHERE {database} ORDER BY {database} DESC,id ASC LIMIT 3"),
        "nested_count_limit_two": explain_evidence(
            client, derived_count_sql(db, "database", 2)),
        "nested_count_limit_twenty": explain_evidence(
            client, derived_count_sql(db, "database", 20)),
        "ineligible_scalar_subquery": explain_evidence(
            client, count_subquery_sql(db)),
        "ineligible_any_subquery": explain_evidence(
            client, count_subquery_sql(db, quantified=True)),
        "ineligible_outer_where_score": explain_evidence(
            client, f"SELECT COUNT(*) FROM ({limited_score}) counted_docs WHERE score>0",
            allow_typed_unsupported=True),
        "ineligible_outer_sum_score": explain_evidence(
            client, f"SELECT SUM(score) FROM ({limited_score}) counted_docs",
            allow_typed_unsupported=True),
        "ineligible_outer_count_argument": explain_evidence(
            client, f"SELECT COUNT(body) FROM (SELECT body FROM `{db}`.docs "
                    f"WHERE {database} LIMIT 2) counted_docs",
            allow_typed_unsupported=True),
        "ineligible_inner_order_match": explain_evidence(
            client, derived_count_sql(
                db, "database", 2, order=f" ORDER BY {database} DESC"),
            allow_typed_unsupported=True),
        "ineligible_inner_offset": explain_evidence(
            client, derived_count_sql(db, "database", 2, offset=" OFFSET 1"),
            allow_typed_unsupported=True),
        "ineligible_inner_ordinary_filter": explain_evidence(
            client, derived_count_sql(db, "database", 2, extra_filter=" AND id>1"),
            allow_typed_unsupported=True),
        "ineligible_named_view": named_view,
        "ineligible_sampled_view": sampled_view,
        "ineligible_shared_cte": explain_evidence(
            client, f"WITH limited_docs AS (SELECT body FROM `{db}`.docs "
                    f"WHERE {database} LIMIT 2) SELECT "
                    "(SELECT COUNT(*) FROM limited_docs)+"
                    "(SELECT COUNT(*) FROM limited_docs)",
            allow_typed_unsupported=True),
    }
    return matrix


def partitioned_count_probe(client: Client, db: str) -> dict[str, Any]:
    create = client.run(
        f"CREATE TABLE `{db}`.partition_docs(id INT PRIMARY KEY,body VARCHAR(1024)) "
        "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci "
        "PARTITION BY HASH(id) PARTITIONS 2", check=False)
    if not create["ok"]:
        return {"supported": False, "boundary": "create_failed",
                "create": count_outcome(create)}
    inserted = client.run(
        f"INSERT INTO `{db}`.partition_docs SELECT id,body FROM `{db}`.docs", check=False)
    if not inserted["ok"]:
        return {"supported": False, "boundary": "insert_failed",
                "insert": count_outcome(inserted)}
    indexed = client.run(
        f"ALTER TABLE `{db}`.partition_docs ADD FULLTEXT INDEX fti_partition_body(body) "
        "WITH PARSER ik", check=False)
    if not indexed["ok"]:
        code = indexed.get("error", {}).get("code")
        return {"supported": False,
                "boundary": "explicit_error_1235_not_supported" if code == 1235
                            else "unexpected_index_error",
                "index": count_outcome(indexed),
                "index_error": indexed.get("error")}
    result = count_query(
        client, count_match_sql(db, "database audit", table="partition_docs"))
    return {"supported": True, "query": result}


def count_result_is_valid(result: Any, expected_rows: int = 1) -> bool:
    if not isinstance(result, dict) or result.get("ok") is not True:
        return False
    raw_rows = result.get("raw_rows")
    if not isinstance(raw_rows, list) or not raw_rows:
        return False
    try:
        counts = [int(row[0]) for row in raw_rows
                  if isinstance(row, list) and len(row) == 1]
    except (TypeError, ValueError):
        return False
    return len(counts) == len(raw_rows) == expected_rows \
        and all(value >= 0 for value in counts)


def positive_counts_are_valid(stages: dict[str, Any]) -> bool:
    for queries in stages.values():
        for name in POSITIVE_COUNT_QUERIES:
            result = queries.get(name)
            expected_rows = (2 if name == "prepared_terms" else
                             3 if name == "derived_prepared_limits" else 1)
            if not count_result_is_valid(result, expected_rows):
                return False
            if name == "long_taat_fallback" \
                    and int(result["raw_rows"][0][0]) <= 0:
                return False
        try:
            single = int(queries["single_token"]["raw_rows"][0][0])
            no_hit = int(queries["no_hit"]["raw_rows"][0][0])
            empty = int(queries["empty"]["raw_rows"][0][0])
            expected = {
                "derived_limit_zero": [min(single, 0)],
                "derived_limit_two": [min(single, 2)],
                "derived_limit_three": [min(single, 3)],
                "derived_limit_twenty": [min(single, 20)],
                "derived_limit_no_hit": [min(no_hit, 20)],
                "derived_limit_empty": [min(empty, 20)],
                "derived_prepared_limits": [
                    min(single, limit) for limit in DERIVED_PREPARED_LIMITS],
            }
            for name, values in expected.items():
                actual = [int(row[0]) for row in queries[name]["raw_rows"]]
                if actual != values:
                    return False
        except (KeyError, IndexError, TypeError, ValueError):
            return False
    return True


def count_explain_result_is_valid(name: str, result: Any) -> bool:
    if not isinstance(result, dict):
        return False
    if result.get("ok") is True:
        return result.get("activation") in {"true", "false"}
    return name in TYPED_UNSUPPORTED_EXPLAIN_QUERIES \
        and result.get("error_code") in TYPED_UNSUPPORTED_EXPLAIN_CODES \
        and isinstance(result.get("returncode"), int) \
        and result["returncode"] != 0 \
        and isinstance(result.get("raw_rows"), list) \
        and result.get("activation") == "unsupported" \
        and result.get("calc_relevance_values") == [] \
        and result.get("coverage_boundary") == \
        f"typed_sql_unsupported_{result['error_code']}"


def fts_probe(client: Client, db: str) -> dict[str, Any]:
    client.run(fts_insert_sql(db))
    client.run(f"ALTER TABLE `{db}`.docs ADD FULLTEXT INDEX fti_body(body) WITH PARSER ik")
    client.run(f"CREATE TABLE `{db}`.count_cutoffs(id INT PRIMARY KEY,cutoff DOUBLE)")
    client.run(
        f"INSERT INTO `{db}`.count_cutoffs VALUES "
        "(1,0.10),(2,0.20),(3,0.30),(4,0.40),(5,0.50),(6,0.60),(7,0.70),(8,0.80)")
    initial_queries = tuple(
        (term, term, False) for term in ("database", "全文索引", "repeated", "café")
    ) + (("boolean_database", "+database", True),)
    stages: dict[str, Any] = {}
    stability: dict[str, Any] = {}
    stages["initial"], stability["initial"] = scored_stage(
        client, db, initial_queries, 6)
    count_stages = {"initial": count_stage(client, db)}
    long_tokenization = long_query_tokenization(client)
    count_explains = count_explain_matrix(client, db)
    partitioned = partitioned_count_probe(client, db)
    client.run(f"UPDATE `{db}`.docs SET body='database updated search' WHERE id=6")
    stages["post_update"], stability["post_update"] = scored_stage(
        client, db,
        tuple((term, term, False) for term in ("database", "unrelated")), 6)
    count_stages["post_update"] = count_stage(client, db)
    client.run(f"DELETE FROM `{db}`.docs WHERE id=4")
    stages["post_delete"], stability["post_delete"] = scored_stage(
        client, db,
        tuple((term, term, False) for term in ("database", "repeated")), 5)
    count_stages["post_delete"] = count_stage(client, db)
    return {"scored_queries": stages, "scored_query_stability": stability,
            "count_queries": count_stages,
            "count_explain": count_explains, "partitioned_count": partitioned,
            "long_query_tokenization": long_tokenization}


PARAMETERS = ("_sort_area_size", "workarea_size_policy")


def read_parameters(client: Client) -> dict[str, Any]:
    names = ",".join(f"'{name}'" for name in PARAMETERS)
    result = client.run(
        "SELECT name,value FROM oceanbase.__all_virtual_parameter_stat "
        f"WHERE name IN ({names}) ORDER BY name", check=False)
    if not result["ok"]:
        return {"ok": False, "error": result["error"]}
    values: dict[str, set[str]] = {name: set() for name in PARAMETERS}
    for row in result["rows"]:
        if len(row) == 2 and row[0] in values:
            values[row[0]].add(row[1])
    unique = {name: next(iter(items)) for name, items in values.items() if len(items) == 1}
    return {"ok": len(unique) == len(PARAMETERS), "values": unique,
            "reason": None if len(unique) == len(PARAMETERS) else "missing or non-uniform values"}


def safe_parameter_value(value: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_.+\-]+", value))


def wait_parameters(client: Client, expected: dict[str, str], seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        current = read_parameters(client)
        if current.get("ok") and current["values"] == expected:
            return True
        time.sleep(0.1)
    return False


def set_parameters(client: Client, values: dict[str, str]) -> dict[str, Any]:
    if set(values) != set(PARAMETERS) or not all(safe_parameter_value(v) for v in values.values()):
        return {"ok": False, "reason": "unsafe or incomplete parameter values"}
    sql = "ALTER SYSTEM SET " + ",".join(f"{name}='{values[name]}'" for name in PARAMETERS)
    changed = client.run(sql, check=False)
    if not changed["ok"]:
        return {"ok": False, "alter_issued": False, "error": changed["error"]}
    effective = wait_parameters(client, values)
    return {"ok": effective, "alter_issued": True, "effective": effective,
            **({} if effective else {"reason": "parameter change not observed before timeout"})}


def create_spill_data(client: Client, db: str, row_count: int = 3000) -> dict[str, Any]:
    client.run(
        f"CREATE TABLE `{db}`.spill_values(id INT PRIMARY KEY,val VARCHAR(16000)) "
        "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci")
    batch = 200
    for start in range(1, row_count + 1, batch):
        end = min(start + batch, row_count + 1)
        values = ",".join(
            "(%d,CONCAT(REPEAT('common-prefix-共同-',600),SHA2(CONCAT('fts-spill-v1-',%d),256)))"
            % (ident, ident) for ident in range(start, end))
        client.run(f"INSERT INTO `{db}`.spill_values(id,val) VALUES {values}")
    size = client.run(f"SELECT COUNT(*),SUM(OCTET_LENGTH(val)) FROM `{db}`.spill_values")
    byte_count = int(size["rows"][0][1])
    return {"rows": int(size["rows"][0][0]), "bytes": byte_count,
            "at_least_32_mib": byte_count >= 32 * 1024 * 1024}


WORKAREA_SQL = (
    "SELECT SQL_ID,OPERATION_TYPE,OPERATION_ID,TOTAL_EXECUTIONS,ONEPASS_EXECUTIONS,"
    "MULTIPASSES_EXECUTIONS,LAST_EXECUTION,MAX_TEMPSEG_SIZE,LAST_TEMPSEG_SIZE "
    "FROM oceanbase.V$SQL_WORKAREA WHERE UPPER(OPERATION_TYPE) LIKE '%SORT%' "
    "ORDER BY SQL_ID,OPERATION_ID"
)


def workarea_snapshot(client: Client) -> dict[str, Any]:
    result = client.run(WORKAREA_SQL, check=False)
    if not result["ok"]:
        return {"ok": False, "error": result["error"]}
    entries = {}
    for row in result["rows"]:
        if len(row) != 9:
            continue
        key = f"{row[0]}:{row[2]}"
        entries[key] = {
            "sql_id": row[0], "operation_type": row[1],
            "total": int(row[3]), "onepass": int(row[4]), "multipass": int(row[5]),
            "last_execution": row[6], "max_tempseg_size": int(row[7]),
            "last_tempseg_size": int(row[8]),
        }
    return {"ok": True, "entries": entries}


def workarea_delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    if not before.get("ok") or not after.get("ok"):
        return {"available": False, "spill_observed": False,
                "reason": "V$SQL_WORKAREA unavailable",
                "before_error": before.get("error"), "after_error": after.get("error")}
    changed = []
    before_entries = before["entries"]
    for key, item in after["entries"].items():
        old = before_entries.get(key, {"total": 0, "onepass": 0, "multipass": 0})
        total_delta = item["total"] - old["total"]
        if total_delta > 0:
            changed.append({
                "sql_id": item["sql_id"], "operation_type": item["operation_type"],
                "total_delta": total_delta, "onepass_delta": item["onepass"] - old["onepass"],
                "multipass_delta": item["multipass"] - old["multipass"],
                "last_execution": item["last_execution"],
                "max_tempseg_size": item["max_tempseg_size"],
                "last_tempseg_size": item["last_tempseg_size"],
            })
    observed = any(item["onepass_delta"] > 0 or item["multipass_delta"] > 0
                   for item in changed)
    return {"available": True, "spill_observed": observed, "changed": changed}


def sort_digest(result: dict[str, Any]) -> dict[str, Any]:
    if not result["ok"]:
        return comparable_outcome(result)
    ids = [row[0] for row in result["rows"]]
    digest = hashlib.sha256(("\n".join(ids) + "\n").encode()).hexdigest()
    return {"ok": True, "count": len(ids), "sha256": digest,
            "first": ids[:5], "last": ids[-5:]}


def spill_sort_path(client: Client, db: str, enabled: bool) -> dict[str, Any]:
    before = workarea_snapshot(client)
    ordered = client.run(order_sql(db, "spill_values", enabled), check=False)
    after = workarea_snapshot(client)
    return {"ordering": sort_digest(ordered), "workarea": workarea_delta(before, after)}


def spill_probe(client: Client, db: str) -> dict[str, Any]:
    data = create_spill_data(client, db)
    legacy = spill_sort_path(client, db, False)
    encoded = spill_sort_path(client, db, True)
    equal = legacy["ordering"] == encoded["ordering"] and legacy["ordering"].get("ok", False)
    both_spilled = legacy["workarea"]["spill_observed"] and encoded["workarea"]["spill_observed"]
    return {"data": data, "legacy": legacy, "encoded": encoded,
            "ordering_equal": equal, "spill_observed": both_spilled,
            "both_paths_spilled": both_spilled,
            "passed": equal and data["at_least_32_mib"] and both_spilled}


def concurrent_fts_query(client: Client, db: str, term: str) -> dict[str, Any]:
    term_hex = sql_hex(term)
    score = "MATCH(body) AGAINST(CONVERT(UNHEX('%s') USING utf8mb4))" % term_hex
    sql = (f"SELECT id,CAST({score} AS CHAR) FROM `{db}`.concurrent_docs "
           f"WHERE {score} ORDER BY {score} DESC,id ASC")
    return comparable_outcome(client.run(sql, check=False))


def create_concurrent_fts_seed(client: Client, db: str, row_count: int = 12000) -> None:
    client.run(
        f"CREATE TABLE `{db}`.concurrent_docs(id INT PRIMARY KEY,body VARCHAR(4096)) "
        "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci")
    batch = 300
    for start in range(1, row_count + 1, batch):
        end = min(start + batch, row_count + 1)
        values = ",".join(
            "(%d,CONCAT('base document %d ',REPEAT('common searchable text ',50)%s))" %
            (ident, ident, ",' deletemarker'" if ident == 2 else "")
            for ident in range(start, end))
        client.run(f"INSERT INTO `{db}`.concurrent_docs(id,body) VALUES {values}")


def read_base_table_identity(client: Client, db: str) -> dict[str, Any]:
    if not DB_RE.fullmatch(db):
        return {"ok": False, "reason": "unsafe probe database name"}
    sql = (
        "SELECT t.table_id,t.tablet_id FROM oceanbase.__all_table t "
        "JOIN oceanbase.__all_database d ON d.database_id=t.database_id "
        f"WHERE d.database_name='{db}' AND t.table_name='concurrent_docs'"
    )
    try:
        result = client.run(sql, check=False)
    except Exception as exc:
        return {"ok": False, "reason": "metadata query raised",
                "error_type": type(exc).__name__, "message": str(exc)[:300]}
    if not isinstance(result, dict) or result.get("ok") is not True:
        return {"ok": False, "reason": "metadata query failed",
                **({"error": result.get("error")} if isinstance(result, dict)
                   and result.get("error") is not None else {})}
    metadata_rows = result.get("rows")
    if not isinstance(metadata_rows, list) or len(metadata_rows) != 1 \
            or not isinstance(metadata_rows[0], list) or len(metadata_rows[0]) != 2:
        return {"ok": False, "reason": "expected exactly one metadata row",
                "row_count": len(metadata_rows) if isinstance(metadata_rows, list) else None}
    try:
        table_id, tablet_id = (int(value) for value in metadata_rows[0])
    except (TypeError, ValueError):
        return {"ok": False, "reason": "metadata identifiers are not integers"}
    if table_id <= 0 or tablet_id <= 0:
        return {"ok": False, "reason": "metadata identifiers are not positive"}
    return {"ok": True, "table_id": table_id, "tablet_id": tablet_id}


def ddl_visible(client: Client, table: str) -> bool:
    result = client.run("SHOW PROCESSLIST", check=False)
    if not result["ok"]:
        return False
    needle = table.lower()
    return any(needle in " ".join(row).lower() and "alter table" in " ".join(row).lower()
               for row in result["rows"])


def concurrent_fts_probe(client: Client, db: str, timeout: int) -> dict[str, Any]:
    create_concurrent_fts_seed(client, db)
    base_table_identity = read_base_table_identity(client, db)
    ddl_started_epoch_us = time.time_ns() // 1000
    ddl = client.start(
        f"ALTER TABLE `{db}`.concurrent_docs ADD FULLTEXT INDEX fti_concurrent(body) WITH PARSER ik")
    reaped = False
    original_error: Exception | None = None
    child_cleanup: dict[str, Any] = {"reaped": False, "reason": "not attempted"}
    try:
        visible = False
        deadline = time.monotonic() + 3.0
        while ddl.poll() is None and time.monotonic() < deadline:
            if ddl_visible(client, "concurrent_docs"):
                visible = True
                break
            time.sleep(0.05)
        actions = [
            ("insert", f"INSERT INTO `{db}`.concurrent_docs VALUES "
                       "(900001,'insertedmarker concurrentmarker alpha')"),
            ("update", f"UPDATE `{db}`.concurrent_docs SET body="
                       "'updatedmarker concurrentmarker beta' WHERE id=1"),
            ("delete", f"DELETE FROM `{db}`.concurrent_docs WHERE id=2"),
        ]
        action_reports = []
        completed_while_ddl_running = False
        for name, sql in actions:
            running_before = ddl.poll() is None
            outcome = comparable_outcome(client.run(sql, check=False))
            running_after = ddl.poll() is None
            completed_while_ddl_running |= outcome["ok"] and running_after
            action_reports.append({"name": name, "running_before": running_before,
                                   "running_after": running_after, "outcome": outcome})
        ddl_result = comparable_outcome(process_result(ddl, timeout))
        ddl_finished_epoch_us = time.time_ns() // 1000
        reaped = True
        child_cleanup = {"reaped": True, "terminated": False, "killed": False,
                         "reason": "normal process_result"}
        queries = {term: concurrent_fts_query(client, db, term) for term in
                   ("concurrentmarker", "insertedmarker", "updatedmarker", "deletemarker")}
        expected = {
            "concurrentmarker": ["1", "900001"], "insertedmarker": ["900001"],
            "updatedmarker": ["1"], "deletemarker": [],
        }
        actual = {term: sorted((row[0] for row in outcome.get("rows", [])), key=int)
                  if outcome["ok"] else None
                  for term, outcome in queries.items()}
        final_ids_match = actual == expected
        overlap = visible and completed_while_ddl_running
        return {"base_table_identity": base_table_identity,
                "ddl_started_epoch_us": ddl_started_epoch_us,
                "ddl_finished_epoch_us": ddl_finished_epoch_us,
                "ddl_processlist_observed": visible,
                "dml_completed_while_ddl_running": completed_while_ddl_running,
                "overlap_observed": overlap, "ddl": ddl_result, "actions": action_reports,
                "queries": queries, "expected_ids": expected, "actual_ids": actual,
                "final_ids_match": final_ids_match, "child_cleanup": child_cleanup,
                "mvcc_evidence": overlap and ddl_result["ok"] and final_ids_match,
                "passed": ddl_result["ok"] and all(a["outcome"]["ok"] for a in action_reports)
                          and final_ids_match}
    except Exception as exc:
        original_error = exc
    finally:
        if not reaped:
            child_cleanup = reap_owned_process(ddl)
    if original_error is not None:
        raise ConcurrentFtsProbeError(original_error, child_cleanup) from original_error
    raise RuntimeError("concurrent FTS probe ended without a result")


def create_owned_database(client: Client, db: str, marker: str) -> None:
    client.run(f"CREATE DATABASE `{db}` DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci")
    client.run(f"CREATE TABLE `{db}`.__probe_owner(marker VARCHAR(64) NOT NULL PRIMARY KEY)")
    client.run(f"INSERT INTO `{db}`.__probe_owner VALUES ('{marker}')")


def setup(client: Client, db: str) -> None:
    client.run(
        f"CREATE TABLE `{db}`.sort_values(id INT PRIMARY KEY,val VARCHAR(512)) "
        "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci"
    )
    client.run(
        f"CREATE TABLE `{db}`.sort_values_bin(id INT PRIMARY KEY,val VARCHAR(512)) "
        "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin"
    )
    client.run(
        f"CREATE TABLE `{db}`.sort_values_unicode(id INT PRIMARY KEY,val VARCHAR(512)) "
        "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
    )
    client.run(
        f"CREATE TABLE `{db}`.sort_values_binary(id INT PRIMARY KEY,val VARBINARY(512))"
    )
    client.run(insert_values_sql(db))
    client.run(f"INSERT INTO `{db}`.sort_values_bin SELECT * FROM `{db}`.sort_values")
    client.run(f"INSERT INTO `{db}`.sort_values_unicode SELECT * FROM `{db}`.sort_values")
    client.run(insert_values_sql(db, "sort_values_binary", binary=True))
    client.run(
        f"CREATE TABLE `{db}`.docs(id INT PRIMARY KEY,body VARCHAR(1024)) "
        "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci"
    )


def cleanup_owned(client: Client, db: str, marker: str) -> dict[str, Any]:
    if not DB_RE.fullmatch(db):
        return {"dropped": False, "reason": "unsafe database name"}
    check = client.run(f"SELECT marker FROM `{db}`.__probe_owner", check=False)
    if not check["ok"] or check["rows"] != [[marker]]:
        return {"dropped": False, "reason": "ownership marker mismatch"}
    drop = client.run(f"DROP DATABASE `{db}`", check=False)
    return {"dropped": drop["ok"], **({} if drop["ok"] else {"error": drop["error"]})}


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--obclient", required=True, type=Path,
                        help="path to the CI-built obclient executable")
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--host", default="127.0.0.1",
                        choices=("127.0.0.1", "localhost", "::1"))
    parser.add_argument("--user", default="root")
    parser.add_argument("--label", required=True, help="base, candidate, or base-after")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--extended", action="store_true",
                        help="after benchmark timing, add spill and concurrent FTS DDL/DML QA")
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)
    token = secrets.token_hex(8)
    db = make_database_name(token)
    marker = secrets.token_hex(24)
    report: dict[str, Any] = {
        "schema_version": 2, "label": args.label, "seed": "fts-sort-correctness-v2",
        "started_unix": int(time.time()), "status": "failed", "database": db,
        "extended": args.extended,
        "coverage": ["varchar_general_ci_order", "varchar_bin_order",
                     "varchar_unicode_ci_legacy_order",
                     "varchar_unicode_ci_encoded_unsupported_1235",
                     "varbinary_binary_order",
                     "invalid_utf8_sql_boundary", "fts_hits_rank", "fts_post_update",
                     "fts_post_delete"],
        "gaps": ["low_memory_spill_not_forced", "concurrent_snapshot_not_exercised",
                 "explain_may_not_expose_runtime_encoder", "null_fallback_not_proven",
                 "varchar_unicode_ci_encoded_sort_not_supported",
                 "prepared_limit_explain_not_probed",
                 "independent_outer_inner_sample_mutation_not_covered"],
        "not_verified": ["prepared_limit_explain_activation",
                         "independent_outer_inner_sample_mutation"],
    }
    client = Client(args.obclient.resolve(), args.host, args.port, args.user, args.timeout)
    owned = False
    saved_parameters: dict[str, str] | None = None
    parameter_mutation_attempted = False
    exit_code = 1
    try:
        client.run("SELECT 1")
        create_owned_database(client, db, marker)
        owned = True
        setup(client, db)
        report["ordering"] = {}
        report["explain"] = {}
        for label, table, collation, mode in SORT_TABLES:
            report["ordering"][label] = compare_paths(client, db, table, mode)
            report["ordering"]["equal_values_" + label] = compare_equal_values(
                client, db, table, collation)
            report["explain"][label] = explain_activation(client, db, table)
        report["invalid_utf8"] = invalid_utf8_probe(client)
        fts_report = fts_probe(client, db)
        report["fts"] = fts_report["scored_queries"]
        report["fts_stability"] = fts_report["scored_query_stability"]
        report["count_queries"] = fts_report["count_queries"]
        report["count_explain"] = fts_report["count_explain"]
        report["partitioned_count"] = fts_report["partitioned_count"]
        report["long_query_tokenization"] = fts_report["long_query_tokenization"]
        extended_ok = True
        if args.extended:
            report["tokenize_concurrency"] = tokenize_concurrency_probe(client)
            report["coverage"].append("concurrent_independent_ik_tokenizers")
            saved = read_parameters(client)
            report["extended_parameters_before"] = saved
            if saved.get("ok"):
                saved_parameters = saved["values"]
                # Any accepted, timed-out, or partially failed ALTER is ambiguous. Restore
                # the saved values unconditionally after dispatch is attempted.
                parameter_mutation_attempted = True
                changed = set_parameters(client, {"_sort_area_size": "2M",
                                                  "workarea_size_policy": "MANUAL"})
                report["extended_parameters_set"] = changed
                if changed.get("ok", False):
                    report["spill"] = spill_probe(client, db)
                else:
                    report["spill"] = {"passed": False, "spill_observed": False,
                                       "reason": "parameters could not be changed safely"}
            else:
                report["spill"] = {"passed": False, "spill_observed": False,
                                   "reason": "original parameters could not be saved uniquely"}
            report["concurrent_fts"] = concurrent_fts_probe(client, db, args.timeout)
            extended_ok = report["spill"]["passed"] and report["concurrent_fts"]["passed"] \
                and report["tokenize_concurrency"]["passed"]
            if report["spill"].get("spill_observed"):
                report["gaps"].remove("low_memory_spill_not_forced")
            else:
                report["gaps"].append("low_memory_spill_not_observed")
            if report["concurrent_fts"].get("mvcc_evidence"):
                report["gaps"].remove("concurrent_snapshot_not_exercised")
            else:
                report["gaps"].append("fts_ddl_dml_overlap_not_observed")
        ordering_ok = all(item["passed"] for item in report["ordering"].values())
        invalid_ok = report["invalid_utf8"]["equal"]
        fts_ok = all(result["ok"] for stage in report["fts"].values()
                     for result in stage.values())
        fts_stability_ok = set(report["fts_stability"]) == {
            "initial", "post_update", "post_delete"} and all(
                stage.get("passed") is True
                for stage in report["fts_stability"].values())
        counts_ok = positive_counts_are_valid(report["count_queries"])
        long_tokenization = report["long_query_tokenization"]
        long_tokenization_ok = long_tokenization.get("ok") is True \
            and isinstance(long_tokenization.get("token_count"), int) \
            and long_tokenization["token_count"] > 256
        unsupported_explains = [
            name for name, result in report["count_explain"].items()
            if result.get("ok") is not True
        ]
        explain_ok = all(
            count_explain_result_is_valid(name, result)
            for name, result in report["count_explain"].items())
        report["gaps"].extend(
            f"{name}_{report['count_explain'][name].get('coverage_boundary')}"
            for name in unsupported_explains
        )
        report["not_verified"].extend(unsupported_explains)
        partitioned = report["partitioned_count"]
        partition_ok = (
            partitioned.get("supported") is True
            and count_result_is_valid(partitioned.get("query"))
        ) or partitioned.get("boundary") == "explicit_error_1235_not_supported"
        if partitioned.get("boundary") == "explicit_error_1235_not_supported":
            report["gaps"].append("partitioned_fts_explicit_error_1235_not_supported")
        else:
            report["coverage"].append("partitioned_fts_count")
        report["status"] = "passed" if ordering_ok and invalid_ok and fts_ok \
            and fts_stability_ok \
            and counts_ok and long_tokenization_ok and explain_ok \
            and partition_ok and extended_ok else "failed"
        exit_code = 0 if report["status"] == "passed" else 2
    except ConcurrentFtsProbeError as exc:
        report["fatal_error"] = {"type": type(exc.original).__name__,
                                 "message": str(exc.original)[:500]}
        report["concurrent_fts_child_cleanup"] = exc.child_cleanup
    except Exception as exc:
        report["fatal_error"] = {"type": type(exc).__name__, "message": str(exc)[:500]}
    finally:
        if args.extended and saved_parameters is not None and parameter_mutation_attempted:
            try:
                report["extended_parameters_restore"] = set_parameters(client, saved_parameters)
            except Exception as exc:  # Preserve cleanup/output after a failed global restore attempt.
                report["extended_parameters_restore"] = {
                    "ok": False, "error_type": type(exc).__name__, "message": str(exc)[:300]}
        elif args.extended:
            report["extended_parameters_restore"] = {
                "ok": not parameter_mutation_attempted,
                "reason": "no confirmed parameter change required restoration",
            }
        try:
            report["cleanup"] = (cleanup_owned(client, db, marker) if owned else
                                 {"dropped": False, "reason": "ownership marker was not established"})
        except Exception as exc:  # Still emit the report when server teardown races cleanup.
            report["cleanup"] = {"dropped": False, "error_type": type(exc).__name__,
                                 "message": str(exc)[:300]}
        if args.extended and not report["extended_parameters_restore"].get("ok", False):
            report["status"] = "failed"
            exit_code = 3
        if owned and not report["cleanup"].get("dropped", False):
            report["status"] = "failed"
            exit_code = 3
        report["finished_unix"] = int(time.time())
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                               encoding="utf-8")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
