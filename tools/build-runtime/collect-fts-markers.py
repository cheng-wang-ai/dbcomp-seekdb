#!/usr/bin/env python3
"""Collect bounded, allowlisted FTS diagnostic markers from owned logs."""
import argparse
import hashlib
import json
import os
import re
import signal
import stat
from pathlib import Path

LIMITS = {"files": 8, "bytes": 16 * 1024 * 1024, "seconds": 2.0, "records": 256}


class ScanTimeout(Exception):
    pass


MARKERS = {
    "PENDING_DDL_SCHEMA_RETRY": (
        "ob_tablet.cpp", "check_schema_version_with_cache",
        {"requested_schema_version": "int", "pending_schema_version": "int",
         "tablet_id": "int", "trans_stat": "int"}),
    "DBCOMP_DOMAIN_ID_MERGE_INVARIANT": (
        "ob_das_domain_id_merge_iter.cpp", "concat_rows",
        {"branch": "branch", "data_row_cnt": "int", "domain_ids.count()": "int",
         "rowkey_domain_row_cnt": "int", "expect_iter_end": "bool", "i": "int",
         "capacity": "int", "real_cap": "int", "data_ref_table_id": "int",
         "data_tablet_id": "id", "data_effective_read_snapshot_scn": "int",
         "domain_ref_table_id": "int", "domain_tablet_id": "id",
         "domain_effective_read_snapshot_scn": "int"}),
}
def value(line, key, kind):
    key = re.escape(key)
    patterns = {
        "id": rf"(?:^|, ){key}=\{{id:([0-9]+)\}}",
        "int": rf"(?:^|, ){key}=(-?[0-9]+)(?:,|\))",
        "bool": rf"(?:^|, ){key}=(true|false)(?:,|\))",
        "branch": rf'(?:^|, ){key}="(expected_iterator_end|row_count_mismatch)"',
    }
    match = re.search(patterns[kind], line)
    if not match:
        return None
    raw = match.group(1)
    return int(raw) if kind in ("id", "int") else raw == "true" if kind == "bool" else raw


def marker(line, probe):
    for tag, (source, function, fields) in MARKERS.items():
        anchor = re.match(
            rf"^\[([0-9-]+ [0-9:.]+)\] (?:WARN|WDIAG) +\[[A-Z0-9_]+\] "
            rf"{re.escape(function)} \({re.escape(source)}:[0-9]+\) "
            rf"\[[0-9]+\]\[[^]\r\n]+\]\[(Y[0-9A-F-]+)\]", line)
        if not anchor or f'marker="{tag}"' not in line:
            continue
        record = {"probe": probe, "tag": tag, "timestamp": anchor.group(1),
                  "trace_id": anchor.group(2), "source": source, "function": function}
        for key, kind in fields.items():
            parsed = value(line, key, kind)
            if parsed is None:
                return None, True
            record[key.replace("domain_ids.count()", "domain_id_count")] = parsed
        return record, False
    return None, False


def logs(base):
    raw = base / "log"
    if raw.is_symlink() or not raw.is_dir():
        return []
    root, found = raw.resolve(), []
    for path in raw.glob("seekdb.log*"):
        try:
            info, resolved = path.lstat(), path.resolve()
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode) and not path.is_symlink() and resolved.parent == root:
            found.append((info.st_mtime_ns, path, info))
    return sorted(found, key=lambda item: (item[0], item[1].name))


def timeout(*_):
    raise ScanTimeout


def prefix_digest(stream, start, end):
    digest = hashlib.sha256()
    stream.seek(start)
    remaining = end - start
    while remaining:
        chunk = stream.read(min(64 * 1024, remaining))
        if not chunk:
            return None
        digest.update(chunk)
        remaining -= len(chunk)
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser()
    for name in ("base-dir", "output", "state"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--probe", choices=("initial", "correctness", "final",
                                             "probe-1", "probe-2", "probe-3"), required=True)
    parser.add_argument("--initialize", action="store_true")
    parser.add_argument("--require-complete", action="store_true")
    args = parser.parse_args()
    candidates, previous = logs(args.base_dir), {}
    try:
        previous = json.loads(args.state.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    selected, records, skips = candidates[-LIMITS["files"]:], [], []
    offsets = {f"{info.st_dev}:{info.st_ino}":
               (int(previous.get(f"{info.st_dev}:{info.st_ino}", 0))
                if int(previous.get(f"{info.st_dev}:{info.st_ino}", 0)) <= info.st_size else 0)
               for _, _, info in selected}
    if len(candidates) > LIMITS["files"]:
        skips.append({"reason": "file_limit", "count": len(candidates) - LIMITS["files"]})
    current_ids = {f"{info.st_dev}:{info.st_ino}" for _, _, info in candidates}
    if set(previous) - current_ids:
        skips.append({"reason": "tracked_file_missing", "count": len(set(previous) - current_ids)})
    scanned = 0
    late_appends = 0
    if not args.initialize:
        signal.signal(signal.SIGALRM, timeout)
        signal.setitimer(signal.ITIMER_REAL, LIMITS["seconds"])
    try:
        stop = False
        for _, path, info in selected:
            identity = f"{info.st_dev}:{info.st_ino}"
            old_offset = int(previous.get(identity, 0))
            if old_offset > info.st_size:
                skips.append({"reason": "file_truncated", "count": 1})
            start = old_offset if old_offset <= info.st_size else 0
            offsets[identity] = info.st_size if args.initialize else start
            if args.initialize:
                continue
            capture_end = info.st_size
            file_records = []
            try:
                with path.open("rb") as stream:
                    actual = os.fstat(stream.fileno())
                    if (actual.st_dev, actual.st_ino) != (info.st_dev, info.st_ino):
                        skips.append({"reason": "rotated_during_scan", "count": 1}); continue
                    if actual.st_uid != info.st_uid:
                        skips.append({"reason": "owner_changed_during_scan", "count": 1}); continue
                    if actual.st_size < capture_end:
                        skips.append({"reason": "truncated_during_scan", "count": 1}); continue
                    stream.seek(start)
                    digest = hashlib.sha256()
                    safe_offset = start
                    while stream.tell() < capture_end:
                        if len(records) + len(file_records) >= LIMITS["records"]:
                            skips.append({"reason": "record_limit", "count": 1})
                            stop = True
                            break
                        remaining = LIMITS["bytes"] - scanned
                        if remaining <= 0:
                            skips.append({"reason": "byte_limit", "count": 1}); break
                        raw = stream.readline(min(remaining, capture_end - stream.tell()))
                        scanned += len(raw)
                        if not raw.endswith(b"\n"):
                            reason = "byte_limit" if len(raw) == remaining else "incomplete_line"
                            skips.append({"reason": reason, "count": 1}); break
                        digest.update(raw)
                        parsed, malformed = marker(raw.decode("utf-8", "replace"), args.probe)
                        if malformed:
                            skips.append({"reason": "marker_parse_error", "count": 1})
                        elif parsed:
                            file_records.append(parsed)
                        safe_offset = stream.tell()
                    verified = prefix_digest(stream, start, safe_offset)
                    actual_after = os.fstat(stream.fileno())
                    try:
                        path_after = path.lstat()
                    except OSError:
                        path_after = None
                    same_identity = (path_after is not None
                                     and stat.S_ISREG(path_after.st_mode)
                                     and not stat.S_ISLNK(path_after.st_mode)
                                     and (path_after.st_dev, path_after.st_ino)
                                     == (info.st_dev, info.st_ino)
                                     and (actual_after.st_dev, actual_after.st_ino)
                                     == (info.st_dev, info.st_ino))
                    if not same_identity:
                        skips.append({"reason": "rotated_during_scan", "count": 1})
                    elif path_after.st_uid != info.st_uid \
                            or actual_after.st_uid != info.st_uid:
                        skips.append({"reason": "owner_changed_during_scan", "count": 1})
                    elif actual_after.st_size < capture_end or path_after.st_size < capture_end:
                        skips.append({"reason": "truncated_during_scan", "count": 1})
                    elif verified != digest.hexdigest():
                        skips.append({"reason": "prefix_changed_during_scan", "count": 1})
                    else:
                        offsets[identity] = safe_offset
                        records.extend(file_records)
                        if actual_after.st_size > capture_end or path_after.st_size > capture_end:
                            late_appends += 1
            except ScanTimeout:
                offsets[identity] = start
                raise
            except OSError:
                offsets[identity] = start
                skips.append({"reason": "read_error", "count": 1}); continue
            if stop:
                break
    except ScanTimeout:
        skips.append({"reason": "time_limit", "count": 1})
    finally:
        if not args.initialize:
            signal.setitimer(signal.ITIMER_REAL, 0)
    args.state.parent.mkdir(parents=True, exist_ok=True)
    args.state.write_text(json.dumps(offsets, sort_keys=True) + "\n", encoding="utf-8")
    coverage = "complete" if candidates and not skips else "partial" if candidates else "unavailable"
    result = {"schema_version": 1, "probe": args.probe, "coverage": coverage,
              "initialized": args.initialize, "files_considered": len(candidates),
              "files_scanned": len(selected), "bytes_scanned": scanned,
              "complete_through_capture_start": coverage == "complete" and not args.initialize,
              "late_appends_deferred": late_appends,
              "limits": LIMITS, "skips": skips, "records": records}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if args.require_complete and coverage != "complete":
        raise SystemExit(3)


if __name__ == "__main__":
    main()
