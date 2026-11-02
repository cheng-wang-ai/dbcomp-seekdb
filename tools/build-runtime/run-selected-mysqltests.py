#!/usr/bin/env python3
"""Run selected checked-in mysqltest suites through the upstream direct runner."""

import argparse
import importlib.util
import subprocess
import sys
from pathlib import Path

MAX_EVIDENCE_BYTES = 2 * 1024 * 1024


def copy_tail(source, destination):
    try:
        with source.open("rb") as stream:
            stream.seek(0, 2)
            stream.seek(max(0, stream.tell() - MAX_EVIDENCE_BYTES))
            content = stream.read(MAX_EVIDENCE_BYTES)
    except OSError:
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(content)


def write_tail(text, destination):
    content = text.encode("utf-8", "replace")[-MAX_EVIDENCE_BYTES:]
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(content)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runner", type=Path, required=True)
    parser.add_argument("--suite", action="append", required=True)
    args, runner_args = parser.parse_known_args()
    if runner_args and runner_args[0] == "--":
        runner_args = runner_args[1:]

    spec = importlib.util.spec_from_file_location("seekdb_mysqltest_runner", args.runner)
    if spec is None or spec.loader is None:
        raise SystemExit("cannot load upstream mysqltest runner")
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)

    discover_cases = runner.discover_cases
    run_case = runner.run_case
    compare_results = runner.files_equal_ignoring_trailing_whitespace
    evidence_context = {"args": None, "case": None, "log_dir": None}
    metadata_collected = False

    def evidence_dir(instance_args, case):
        safe_name = case.name.replace("/", "_").replace("\\", "_")
        return instance_args.work_dir / "attempt_evidence" / safe_name

    def snapshot_reject(instance_args, case, log_dir, destination):
        reject = log_dir / (case.result_file.stem + ".reject")
        copy_tail(reject, destination / "raw.reject")

    def snapshot_mysqltest_log(case, log_dir, destination):
        mysqltest_log = log_dir / (case.result_file.stem + ".log")
        copy_tail(mysqltest_log, destination / "mysqltest.log")

    def snapshot_startup_log(instance_args, destination):
        log_dir = instance_args.base_dir / "log"
        if not log_dir.is_dir():
            return
        candidates = [
            path for path in log_dir.glob("seekdb.log*")
            if path.is_file() and not path.is_symlink()
        ]
        if candidates:
            newest = max(candidates, key=lambda path: path.stat().st_mtime_ns)
            copy_tail(newest, destination / "startup.log")

    def compare_with_snapshot(expected_path, actual_path):
        equal = compare_results(expected_path, actual_path)
        instance_args = evidence_context["args"]
        case = evidence_context["case"]
        if equal and instance_args is not None and case is not None:
            destination = evidence_dir(instance_args, case) / "whitespace_normalized"
            if not destination.exists():
                destination.mkdir(parents=True)
                copy_tail(Path(actual_path), destination / "raw.reject")
                copy_tail(Path(expected_path), destination / "expected.result")
                (destination / "normalization.txt").write_text(
                    "official comparator treated the files as equal after trimming trailing horizontal whitespace\n",
                    encoding="utf-8",
                )
        return equal

    def run_case_with_evidence(instance_args, deploy_dir, case, tmp_dir, log_dir):
        evidence_context.update(
            {"args": instance_args, "case": case, "log_dir": log_dir}
        )
        try:
            return_code, output = run_case(
                instance_args, deploy_dir, case, tmp_dir, log_dir
            )
            if return_code != 0:
                destination = evidence_dir(instance_args, case) / "first_nonzero"
                if not destination.exists():
                    destination.mkdir(parents=True)
                    write_tail(output, destination / "stdout.log")
                    snapshot_reject(instance_args, case, log_dir, destination)
                    snapshot_startup_log(instance_args, destination)
            return return_code, output
        except BaseException as exc:
            destination = evidence_dir(instance_args, case) / "interrupted"
            try:
                if not destination.exists():
                    destination.mkdir(parents=True)
                    (destination / "current-case.txt").write_text(
                        "case={}\nexception={}\n".format(
                            case.name, type(exc).__name__
                        ),
                        encoding="utf-8",
                    )
                    snapshot_reject(instance_args, case, log_dir, destination)
                    snapshot_mysqltest_log(case, log_dir, destination)
                    snapshot_startup_log(instance_args, destination)
            except OSError:
                pass
            raise
        finally:
            evidence_context.update({"args": None, "case": None, "log_dir": None})

    def discover_selected(repo_root):
        prefixes = tuple(suite + "." for suite in args.suite)
        cases = [case for case in discover_cases(repo_root) if case.name.startswith(prefixes)]
        if not cases:
            raise runner.RunnerError("selected mysqltest suites contain no cases")
        return cases

    def prepare_bounded(instance_args, repo_root, sdb_script, deploy_dir):
        nonlocal metadata_collected
        runner.destroy_instance(sdb_script, instance_args.base_dir, repo_root)
        start_arguments = [
            "--binary", instance_args.seekdb,
            "--base-dir", instance_args.base_dir,
            "--port", instance_args.port,
        ]
        for parameter in (
            "memory_budget=2G",
            "datafile_size=2G",
            "log_disk_size=2G",
            "cpu_count=2",
            "syslog_level=WARN",
        ):
            start_arguments.extend(("--parameter", parameter))
        runner.run_sdb(
            sdb_script, "start", start_arguments, "start bounded seekdb", repo_root
        )
        runner.run_sdb(
            sdb_script,
            "wait-ready",
            (
                "--client", instance_args.obclient,
                "--base-dir", instance_args.base_dir,
                "--host", instance_args.host,
                "--port", instance_args.port,
                "--user", "root",
                "--timeout", runner.READY_TIMEOUT,
            ),
            "wait for bounded seekdb",
            repo_root,
        )
        runner.execute_init_sql(instance_args.obclient, instance_args.host, instance_args.port, deploy_dir)
        if "ai_function" in args.suite and not metadata_collected:
            metadata_collected = True
            metadata_output = instance_args.work_dir / "ai-model-metadata.txt"
            command = [
                str(instance_args.obclient),
                "-h", instance_args.host,
                "-P", str(instance_args.port),
                "-uroot",
                "-A",
                "-c",
                "-Doceanbase",
                "--force",
            ]
            sql = "\n".join(
                (
                    "DESC oceanbase.DBA_OB_AI_MODELS;",
                    "SHOW CREATE VIEW oceanbase.DBA_OB_AI_MODELS;",
                    "DESC oceanbase.__all_ai_model;",
                    "SELECT model_id, name, type, model_name "
                    "FROM oceanbase.__all_ai_model LIMIT 5;",
                )
            )
            try:
                result = subprocess.run(
                    command,
                    input=sql,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    timeout=10,
                    universal_newlines=True,
                    check=False,
                )
                output = "exit={}\n{}".format(result.returncode, result.stdout or "")
            except (OSError, subprocess.TimeoutExpired) as exc:
                output = "metadata diagnostic failed: {}\n".format(exc)
            write_tail(output, metadata_output)

    runner.discover_cases = discover_selected
    runner.prepare_instance = prepare_bounded
    runner.files_equal_ignoring_trailing_whitespace = compare_with_snapshot
    runner.run_case = run_case_with_evidence
    return runner.main(runner_args)


if __name__ == "__main__":
    sys.exit(main())
