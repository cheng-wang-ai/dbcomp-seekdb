#!/usr/bin/env python3
"""Run selected checked-in mysqltest suites through the upstream direct runner."""

import argparse
import importlib.util
import sys
from pathlib import Path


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

    def discover_selected(repo_root):
        prefixes = tuple(suite + "." for suite in args.suite)
        cases = [case for case in discover_cases(repo_root) if case.name.startswith(prefixes)]
        if not cases:
            raise runner.RunnerError("selected mysqltest suites contain no cases")
        return cases

    def prepare_bounded(instance_args, repo_root, sdb_script, deploy_dir):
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

    runner.discover_cases = discover_selected
    runner.prepare_instance = prepare_bounded
    return runner.main(runner_args)


if __name__ == "__main__":
    sys.exit(main())
