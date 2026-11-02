#!/usr/bin/env python3
"""Small, dependency-free correctness probe for seekdb encoded VARCHAR sorting.

Run this against a CI-owned server after timing measurements and before teardown.
The probe creates and removes only its own randomly named database.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Iterable


DB_PREFIX = "fts_sort_probe_"
DB_RE = re.compile(r"^fts_sort_probe_[0-9a-f]{16}$")
# Do not include "newsort": EXPLAIN may echo the hint text, which is not proof.
PLAN_MARKERS = ("encode_sortkey", "encoded sort")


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


VALUES = [
    (1, ""), (2, "a"), (3, "A"), (4, "á"), (5, "a\u0301"),
    (6, "abc"), (7, "abc "), (8, "abc  "), (9, "数据库"),
    (10, "數據庫"), (11, "OceanBase"), (12, "oceanbase"),
    (13, "emoji🙂"), (14, "emoji🙃"),
    (15, "prefix_" + "x" * 240 + "a"),
    (16, "prefix_" + "x" * 240 + "b"),
    (17, "nul\x00inside"), (18, "ß"), (19, "ss"),
]


def insert_values_sql(db: str) -> str:
    encoded = [f"({ident},CONVERT(UNHEX('{sql_hex(value)}') USING utf8mb4))"
               for ident, value in VALUES]
    encoded.append("(20,NULL)")
    return f"INSERT INTO `{db}`.sort_values(id,val) VALUES " + ",".join(encoded)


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


def compare_paths(client: Client, db: str, table: str) -> dict[str, Any]:
    legacy = client.run(order_sql(db, table, False), check=False)
    encoded = client.run(order_sql(db, table, True), check=False)
    left, right = comparable_outcome(legacy), comparable_outcome(encoded)
    return {"legacy": left, "encoded": right, "equal": left == right}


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


def fts_query(client: Client, db: str, term: str) -> dict[str, Any]:
    term_hex = sql_hex(term)
    score_expr = "MATCH(body) AGAINST(CONVERT(UNHEX('%s') USING utf8mb4))" % term_hex
    sql = (
        "SELECT id,CAST(MATCH(body) AGAINST(CONVERT(UNHEX('%s') USING utf8mb4)) "
        "AS CHAR) score FROM `%s`.docs WHERE MATCH(body) AGAINST(CONVERT(UNHEX('%s') "
        "USING utf8mb4)) ORDER BY %s DESC,id ASC" % (term_hex, db, term_hex, score_expr)
    )
    return comparable_outcome(client.run(sql, check=False))


def fts_probe(client: Client, db: str) -> dict[str, Any]:
    client.run(fts_insert_sql(db))
    client.run(f"ALTER TABLE `{db}`.docs ADD FULLTEXT INDEX fti_body(body) WITH PARSER ik")
    stages: dict[str, Any] = {
        "initial": {term: fts_query(client, db, term)
                    for term in ("database", "全文索引", "repeated", "café")}
    }
    client.run(f"UPDATE `{db}`.docs SET body='database updated search' WHERE id=6")
    stages["post_update"] = {term: fts_query(client, db, term)
                             for term in ("database", "unrelated")}
    client.run(f"DELETE FROM `{db}`.docs WHERE id=4")
    stages["post_delete"] = {term: fts_query(client, db, term)
                             for term in ("database", "repeated")}
    return stages


def setup(client: Client, db: str, marker: str) -> None:
    client.run(f"CREATE DATABASE `{db}` DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci")
    client.run(f"CREATE TABLE `{db}`.__probe_owner(marker VARCHAR(64) NOT NULL PRIMARY KEY)")
    client.run(f"INSERT INTO `{db}`.__probe_owner VALUES ('{marker}')")
    client.run(
        f"CREATE TABLE `{db}`.sort_values(id INT PRIMARY KEY,val VARCHAR(512)) "
        "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci"
    )
    client.run(
        f"CREATE TABLE `{db}`.sort_values_bin(id INT PRIMARY KEY,val VARCHAR(512)) "
        "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_bin"
    )
    client.run(insert_values_sql(db))
    client.run(f"INSERT INTO `{db}`.sort_values_bin SELECT * FROM `{db}`.sort_values")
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
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)
    token = secrets.token_hex(8)
    db = make_database_name(token)
    marker = secrets.token_hex(24)
    report: dict[str, Any] = {
        "schema_version": 1, "label": args.label, "seed": "fts-sort-correctness-v1",
        "started_unix": int(time.time()), "status": "failed", "database": db,
        "coverage": ["varchar_general_ci_order", "varchar_bin_order", "invalid_utf8_sql_boundary",
                     "fts_hits_rank", "fts_post_update", "fts_post_delete"],
        "gaps": ["low_memory_spill_not_forced", "concurrent_snapshot_not_exercised",
                 "explain_may_not_expose_runtime_encoder", "null_fallback_not_proven"],
    }
    client = Client(args.obclient.resolve(), args.host, args.port, args.user, args.timeout)
    created = False
    exit_code = 1
    try:
        client.run("SELECT 1")
        setup(client, db, marker)
        created = True
        report["ordering"] = {
            "utf8mb4_general_ci": compare_paths(client, db, "sort_values"),
            "utf8mb4_bin": compare_paths(client, db, "sort_values_bin"),
        }
        report["explain"] = {
            "utf8mb4_general_ci": explain_activation(client, db, "sort_values"),
            "utf8mb4_bin": explain_activation(client, db, "sort_values_bin"),
        }
        report["invalid_utf8"] = invalid_utf8_probe(client)
        report["fts"] = fts_probe(client, db)
        ordering_ok = all(item["equal"] for item in report["ordering"].values())
        invalid_ok = report["invalid_utf8"]["equal"]
        fts_ok = all(result["ok"] for stage in report["fts"].values()
                     for result in stage.values())
        report["status"] = "passed" if ordering_ok and invalid_ok and fts_ok else "failed"
        exit_code = 0 if report["status"] == "passed" else 2
    except (RuntimeError, subprocess.TimeoutExpired, ValueError) as exc:
        report["fatal_error"] = {"type": type(exc).__name__, "message": str(exc)[:500]}
    finally:
        report["cleanup"] = (cleanup_owned(client, db, marker) if created else
                             {"dropped": False, "reason": "database was not created"})
        report["finished_unix"] = int(time.time())
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                               encoding="utf-8")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
