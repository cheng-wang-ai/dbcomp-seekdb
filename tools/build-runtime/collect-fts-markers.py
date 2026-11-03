#!/usr/bin/env python3
"""Collect bounded, allowlisted FTS diagnostic markers from owned logs."""
import argparse
import hashlib
import json
import os
import re
import signal
import stat
import time
from pathlib import Path

LIMITS = {"files": 8, "bytes": 16 * 1024 * 1024, "seconds": 2.0, "records": 256}


class ScanTimeout(Exception):
    pass


MARKERS = {
    "DBCOMP_FTS_RELEVANCE_GATE_OUTER": (
        "ob_log_plan.cpp", "can_skip_text_retrieval_relevance",
        {"can_skip": "bool", "stmt_not_null": "bool", "is_select_stmt": "bool",
         "match_pred_not_null": "bool", "match_expr_not_null": "bool",
         "natural_language": "bool", "non_shared_match": "bool",
         "scan_match_filter_cnt": "int", "all_match_filter_cnt": "int",
         "one_scan_match_filter": "bool", "one_all_match_filter": "bool",
         "match_pred_type": "int", "bool_match_pred": "bool",
         "one_match_pred_param": "bool", "same_match_child": "bool"}),
    "DBCOMP_FTS_RELEVANCE_GATE_SELECT": (
        "ob_log_plan.cpp", "can_skip_text_retrieval_relevance",
        {"can_skip": "bool", "is_top_level_where_condition": "bool",
         "is_single_table_stmt": "bool", "is_scalar_group_by": "bool",
         "one_select_item": "bool", "one_aggr_item": "bool",
         "no_order_by": "bool", "no_having": "bool", "no_distinct": "bool",
         "no_window_function": "bool", "no_set_stmt": "bool",
         "no_select_into": "bool", "select_expr_not_null": "bool",
         "select_expr_same_aggr": "bool", "select_expr_type": "int",
         "select_expr_is_count": "bool", "count_has_no_match": "bool"}),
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
    parser.add_argument("--max-chunks", type=int, choices=range(1, 5), default=1)
    args = parser.parse_args()
    candidates, previous = logs(args.base_dir), {}
    try:
        previous = json.loads(args.state.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    selected, records, persistent_skips = candidates[-LIMITS["files"]:], [], []
    manifest = []
    for _, path, info in selected:
        identity = f"{info.st_dev}:{info.st_ino}"
        old_offset = int(previous.get(identity, 0))
        start = old_offset if old_offset <= info.st_size else 0
        manifest.append({"path": path, "info": info, "identity": identity,
                         "start": start, "end": info.st_size,
                         "records": [], "windows": []})
        if old_offset > info.st_size:
            persistent_skips.append({"reason": "file_truncated", "count": 1})
    offsets = {item["identity"]: (item["end"] if args.initialize else item["start"])
               for item in manifest}
    if len(candidates) > LIMITS["files"]:
        persistent_skips.append(
            {"reason": "file_limit", "count": len(candidates) - LIMITS["files"]})
    current_ids = {f"{info.st_dev}:{info.st_ino}" for _, _, info in candidates}
    if set(previous) - current_ids:
        persistent_skips.append(
            {"reason": "tracked_file_missing", "count": len(set(previous) - current_ids)})
    scanned = 0
    late_append_ids = set()
    chunks = []
    fatal = False
    staged_record_count = 0
    chunk_verify_byte_upper_bound = 0
    total_deadline = time.monotonic() + args.max_chunks * LIMITS["seconds"]
    if not args.initialize:
        signal.signal(signal.SIGALRM, timeout)
    for chunk_number in range(1, 1 if args.initialize else args.max_chunks + 1):
        if args.initialize or fatal:
            break
        chunk_scanned = 0
        chunk_skips = []
        windows = []
        stop_chunk = False
        chunk_seconds = min(LIMITS["seconds"], max(0.0, total_deadline - time.monotonic()))
        if chunk_seconds <= 0:
            chunks.append({"chunk": chunk_number, "bytes_scanned": 0,
                           "verified_windows": [],
                           "partial_reasons": [{"reason": "time_limit", "count": 1}],
                           "targets_covered": False})
            break
        signal.setitimer(signal.ITIMER_REAL, chunk_seconds)
        try:
            for item in manifest:
                path, info, identity = item["path"], item["info"], item["identity"]
                start, capture_end = offsets[identity], item["end"]
                if start >= capture_end:
                    continue
                file_records = []
                file_skip = None
                records_before = len(item["records"])
                windows_before = len(windows)
                item_windows_before = len(item["windows"])
                late_append_before = identity in late_append_ids
                try:
                    with path.open("rb") as stream:
                        actual = os.fstat(stream.fileno())
                        if (actual.st_dev, actual.st_ino) != (info.st_dev, info.st_ino):
                            file_skip = "rotated_during_scan"
                        elif actual.st_uid != info.st_uid:
                            file_skip = "owner_changed_during_scan"
                        elif actual.st_size < capture_end:
                            file_skip = "truncated_during_scan"
                        if file_skip:
                            persistent_skips.append({"reason": file_skip, "count": 1})
                            chunk_skips.append({"reason": file_skip, "count": 1})
                            fatal = True
                            break
                        stream.seek(start)
                        digest = hashlib.sha256()
                        safe_offset = start
                        while stream.tell() < capture_end:
                            if staged_record_count + len(file_records) >= LIMITS["records"]:
                                file_skip = "record_limit"
                                persistent_skips.append({"reason": file_skip, "count": 1})
                                chunk_skips.append({"reason": file_skip, "count": 1})
                                fatal = True
                                break
                            remaining = LIMITS["bytes"] - chunk_scanned
                            if remaining <= 0:
                                chunk_skips.append({"reason": "byte_limit", "count": 1})
                                stop_chunk = True
                                break
                            read_limit = min(remaining, capture_end - stream.tell())
                            raw = stream.readline(read_limit)
                            chunk_scanned += len(raw)
                            scanned += len(raw)
                            if not raw.endswith(b"\n"):
                                if stream.tell() == capture_end:
                                    file_skip = "incomplete_line"
                                    persistent_skips.append({"reason": file_skip, "count": 1})
                                    chunk_skips.append({"reason": file_skip, "count": 1})
                                    fatal = True
                                else:
                                    chunk_skips.append({"reason": "byte_limit", "count": 1})
                                    stop_chunk = True
                                break
                            digest.update(raw)
                            parsed, malformed = marker(
                                raw.decode("utf-8", "replace"), args.probe)
                            if malformed:
                                persistent_skips.append(
                                    {"reason": "marker_parse_error", "count": 1})
                                chunk_skips.append(
                                    {"reason": "marker_parse_error", "count": 1})
                            elif parsed:
                                file_records.append(parsed)
                            safe_offset = stream.tell()
                        chunk_verify_byte_upper_bound += safe_offset - start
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
                        verification_failure = None
                        if not same_identity:
                            verification_failure = "rotated_during_scan"
                        elif path_after.st_uid != info.st_uid \
                                or actual_after.st_uid != info.st_uid:
                            verification_failure = "owner_changed_during_scan"
                        elif actual_after.st_size < capture_end \
                                or path_after.st_size < capture_end:
                            verification_failure = "truncated_during_scan"
                        elif verified != digest.hexdigest():
                            verification_failure = "prefix_changed_during_scan"
                        if verification_failure:
                            persistent_skips.append(
                                {"reason": verification_failure, "count": 1})
                            chunk_skips.append(
                                {"reason": verification_failure, "count": 1})
                            fatal = True
                        else:
                            offsets[identity] = safe_offset
                            item["records"].extend(file_records)
                            staged_record_count += len(file_records)
                            if safe_offset > start:
                                window = {
                                    "dev": info.st_dev, "ino": info.st_ino,
                                    "start": start, "end": safe_offset,
                                    "sha256": verified,
                                }
                                windows.append(window)
                                item["windows"].append(window)
                            if actual_after.st_size > capture_end \
                                    or path_after.st_size > capture_end:
                                late_append_ids.add(identity)
                except ScanTimeout:
                    offsets[identity] = start
                    removed = len(item["records"]) - records_before
                    del item["records"][records_before:]
                    staged_record_count -= removed
                    del item["windows"][item_windows_before:]
                    del windows[windows_before:]
                    if not late_append_before:
                        late_append_ids.discard(identity)
                    raise
                except OSError:
                    offsets[identity] = start
                    persistent_skips.append({"reason": "read_error", "count": 1})
                    chunk_skips.append({"reason": "read_error", "count": 1})
                    fatal = True
                if fatal or stop_chunk:
                    break
        except ScanTimeout:
            chunk_skips.append({"reason": "time_limit", "count": 1})
            stop_chunk = True
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
        targets_covered = all(offsets[item["identity"]] == item["end"]
                              for item in manifest)
        chunks.append({
            "chunk": chunk_number,
            "bytes_scanned": chunk_scanned,
            "verified_windows": windows,
            "partial_reasons": chunk_skips,
            "targets_covered": targets_covered,
        })
        if fatal or targets_covered:
            break
        if not stop_chunk and not windows:
            break
    targets_covered = bool(candidates) and all(
        offsets[item["identity"]] == item["end"] for item in manifest)
    if not args.initialize and not targets_covered and not persistent_skips:
        persistent_skips.extend(chunks[-1]["partial_reasons"] if chunks else [])
        persistent_skips.append({"reason": "max_chunks_exhausted", "count": 1})
    committed_offsets = {item["identity"]: item["start"] for item in manifest}
    final_chains = []
    final_verify_byte_upper_bound = 0
    if args.initialize:
        committed_offsets = dict(offsets)
    else:
        remaining_seconds = max(0.0, total_deadline - time.monotonic())
        if remaining_seconds > 0:
            signal.setitimer(signal.ITIMER_REAL, remaining_seconds)
        final_timed_out = remaining_seconds <= 0
        try:
            for item in manifest:
                identity, info, path = item["identity"], item["info"], item["path"]
                if final_timed_out:
                    persistent_skips.append(
                        {"reason": "final_verification_time_limit", "count": 1})
                    final_chains.append({"dev": info.st_dev, "ino": info.st_ino,
                                         "verified": False,
                                         "reason": "final_verification_time_limit"})
                    continue
                reason = None
                cursor = item["start"]
                for window in item["windows"]:
                    if window["dev"] != info.st_dev or window["ino"] != info.st_ino \
                            or window["start"] != cursor or window["end"] < window["start"]:
                        reason = "verified_window_gap"
                        break
                    cursor = window["end"]
                if reason is None and cursor != offsets[identity]:
                    reason = "verified_window_gap"
                try:
                    with path.open("rb") as stream:
                        actual = os.fstat(stream.fileno())
                        if (actual.st_dev, actual.st_ino) != (info.st_dev, info.st_ino):
                            reason = reason or "rotated_after_scan"
                        elif actual.st_uid != info.st_uid:
                            reason = reason or "owner_changed_after_scan"
                        elif actual.st_size < item["end"]:
                            reason = reason or "truncated_after_scan"
                        if reason is None:
                            for window in item["windows"]:
                                final_verify_byte_upper_bound += window["end"] - window["start"]
                                digest = prefix_digest(stream, window["start"], window["end"])
                                if digest != window["sha256"]:
                                    reason = "prefix_changed_after_chunk"
                                    break
                        actual_after = os.fstat(stream.fileno())
                    try:
                        path_after = path.lstat()
                    except OSError:
                        path_after = None
                    if path_after is None or not stat.S_ISREG(path_after.st_mode) \
                            or stat.S_ISLNK(path_after.st_mode) \
                            or (path_after.st_dev, path_after.st_ino) \
                            != (info.st_dev, info.st_ino) \
                            or (actual_after.st_dev, actual_after.st_ino) \
                            != (info.st_dev, info.st_ino):
                        reason = reason or "rotated_after_scan"
                    elif path_after.st_uid != info.st_uid \
                            or actual_after.st_uid != info.st_uid:
                        reason = reason or "owner_changed_after_scan"
                    elif path_after.st_size < item["end"] \
                            or actual_after.st_size < item["end"]:
                        reason = reason or "truncated_after_scan"
                except OSError:
                    reason = reason or "final_verification_read_error"
                if reason:
                    persistent_skips.append({"reason": reason, "count": 1})
                    late_append_ids.discard(identity)
                    final_chains.append({"dev": info.st_dev, "ino": info.st_ino,
                                         "verified": False, "reason": reason})
                else:
                    final_chains.append({"dev": info.st_dev, "ino": info.st_ino,
                                         "verified": True, "start": item["start"],
                                         "end": offsets[identity]})
        except ScanTimeout:
            final_timed_out = True
            for item in manifest[len(final_chains):]:
                persistent_skips.append(
                    {"reason": "final_verification_time_limit", "count": 1})
                final_chains.append({"dev": item["info"].st_dev,
                                     "ino": item["info"].st_ino,
                                     "verified": False,
                                     "reason": "final_verification_time_limit"})
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
        verified_identities = {
            f"{item['dev']}:{item['ino']}" for item in final_chains
            if item.get("verified") is True
        }
        for item in manifest:
            if item["identity"] in verified_identities:
                committed_offsets[item["identity"]] = offsets[item["identity"]]
                records.extend(item["records"])
        late_append_ids.intersection_update(verified_identities)
    args.state.parent.mkdir(parents=True, exist_ok=True)
    args.state.write_text(json.dumps(committed_offsets, sort_keys=True) + "\n",
                          encoding="utf-8")
    coverage = ("complete" if candidates and targets_covered and not persistent_skips
                else "partial" if candidates else "unavailable")
    final_by_identity = {(item["dev"], item["ino"]): item for item in final_chains}
    target_manifest = [
        {"dev": item["info"].st_dev, "ino": item["info"].st_ino,
         "start": item["start"], "end": item["end"],
         "committed_end": committed_offsets[item["identity"]],
         "final_chain_verified": final_by_identity.get(
             (item["info"].st_dev, item["info"].st_ino), {}).get("verified", False)}
        for item in manifest
    ]
    io_budget = args.max_chunks * LIMITS["bytes"]
    result = {"schema_version": 1, "probe": args.probe, "coverage": coverage,
              "initialized": args.initialize, "files_considered": len(candidates),
              "files_scanned": len(selected), "bytes_scanned": scanned,
              "complete_through_capture_start": coverage == "complete" and not args.initialize,
              "complete_through_initial_capture_start": (
                  coverage == "complete" and not args.initialize),
              "late_appends_deferred": len(late_append_ids),
              "max_chunks": args.max_chunks, "target_manifest": target_manifest,
              "chunks": chunks, "final_chains": final_chains,
              "io_bounds": {
                  "first_pass_bytes": scanned,
                  "chunk_verify_byte_upper_bound": chunk_verify_byte_upper_bound,
                  "final_verify_byte_upper_bound": final_verify_byte_upper_bound,
                  "maximum_bytes_per_pass": io_budget,
                  "maximum_total_read_bytes": 3 * io_budget,
                  "total_deadline_seconds": args.max_chunks * LIMITS["seconds"],
              },
              "limits": LIMITS,
              "skips": persistent_skips, "records": records}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if args.require_complete and coverage != "complete":
        raise SystemExit(3)


if __name__ == "__main__":
    main()
