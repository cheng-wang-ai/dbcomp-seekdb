#!/usr/bin/env python3
"""Run selected checked-in mysqltest suites through the upstream direct runner."""

import argparse
import importlib.util
import json
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

MAX_EVIDENCE_BYTES = 2 * 1024 * 1024
MAX_SYSLOG_FILES = 4
MAX_PROCESS_THREADS = 128
MAX_PROCESS_LOG_FDS = 128
AI_CONCURRENCY_TIMEOUT = 180
AI_CONCURRENCY_FAILURE = 5
WATCHDOG_DELAY = 120
WATCHDOG_STOP_TIMEOUT = 3
# LOG_WARN uses level 4, named WDIAG in the runtime string table; WARN is level 1.
AI_DIAGNOSTIC_LOG_LEVEL = "WDIAG"


def select_cases(cases, suites, requested_cases, error_type):
    prefixes = tuple(suite + "." for suite in suites)
    suite_cases = [case for case in cases if case.name.startswith(prefixes)]
    if requested_cases:
        requested = set(requested_cases)
        available = {
            case.name.replace(".", "/", 1)
            for case in suite_cases
        }
        missing = sorted(requested - set(available))
        if missing:
            raise error_type(
                "requested mysqltest cases are missing: {}".format(
                    ", ".join(missing)
                )
            )
        suite_cases = [
            case for case in suite_cases
            if case.name.replace(".", "/", 1) in requested
        ]
    if not suite_cases:
        raise error_type("selected mysqltest suites contain no cases")
    return suite_cases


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


def copy_open_tail(stream, destination):
    stream.seek(0, os.SEEK_END)
    stream.seek(max(0, stream.tell() - MAX_EVIDENCE_BYTES))
    content = stream.read(MAX_EVIDENCE_BYTES)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(content)
    return len(content)


def write_tail(text, destination):
    content = text.encode("utf-8", "replace")[-MAX_EVIDENCE_BYTES:]
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(content)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runner", type=Path, required=True)
    parser.add_argument("--suite", action="append", required=True)
    parser.add_argument(
        "--case",
        action="append",
        default=[],
        help="exact suite/name mysqltest case; may be repeated",
    )
    args, runner_args = parser.parse_known_args()
    if runner_args and runner_args[0] == "--":
        runner_args = runner_args[1:]
    run_ai_concurrency = os.environ.get("RUN_AI_CONCURRENCY_CHECK", "0")
    if run_ai_concurrency not in ("0", "1"):
        raise SystemExit("RUN_AI_CONCURRENCY_CHECK must be 0 or 1")
    run_ai_concurrency = run_ai_concurrency == "1"

    spec = importlib.util.spec_from_file_location("seekdb_mysqltest_runner", args.runner)
    if spec is None or spec.loader is None:
        raise SystemExit("cannot load upstream mysqltest runner")
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)

    discover_cases = runner.discover_cases
    run_case = runner.run_case
    mysqltest_environment = getattr(runner, "mysqltest_environment", None)
    compare_results = runner.files_equal_ignoring_trailing_whitespace
    destroy_instance = runner.destroy_instance
    evidence_context = {"args": None, "case": None, "log_dir": None}
    pending_post_stop = {"capture": None}
    ai_metadata_collected = False
    runtime_parameters_collected = False
    ai_concurrency = {"status_seeded": False, "attempted": False, "passed": False}
    case_attempts = {}
    file_sql_pwd = {"path": None}
    vector_transaction_diagnostic_attempted = False

    def mysqltest_environment_with_file_sql_pwd(instance_args):
        environment = mysqltest_environment(instance_args)
        if file_sql_pwd["path"] is not None:
            environment["PWD"] = str(file_sql_pwd["path"])
        return environment

    def write_current_case(instance_args, state):
        path = instance_args.work_dir / "current-case.json"
        temporary = path.with_name(".current-case.{}.tmp".format(os.getpid()))
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with temporary.open("w", encoding="utf-8") as output:
                json.dump(state, output, ensure_ascii=False, sort_keys=True)
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(str(temporary), str(path))
        except OSError:
            try:
                temporary.unlink()
            except OSError:
                pass

    def run_vector_transaction_diagnostic(instance_args, deploy_dir, case):
        nonlocal vector_transaction_diagnostic_attempted
        if vector_transaction_diagnostic_attempted:
            return
        vector_transaction_diagnostic_attempted = True
        helper = (
            Path(__file__).resolve().parent
            / "ai-vector-transaction-diagnostic.py"
        )
        command = [
            sys.executable,
            str(helper),
            "--mysqltest", str(instance_args.mysqltest),
            "--test-file", str(case.test_file),
            "--result-file", str(case.result_file),
            "--deploy-dir", str(deploy_dir),
            "--work-dir", str(instance_args.work_dir),
            "--base-dir", str(instance_args.base_dir),
            "--host", str(instance_args.host),
            "--port", str(instance_args.port),
        ]
        try:
            environment = (
                mysqltest_environment(instance_args)
                if mysqltest_environment is not None
                else os.environ.copy()
            )
            result = subprocess.run(
                command,
                cwd=str(deploy_dir),
                env=environment,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                universal_newlines=True,
                check=False,
            )
            if result.returncode != 0 or result.stdout:
                write_tail(
                    "exit={}\n{}".format(result.returncode, result.stdout or ""),
                    instance_args.work_dir
                    / "ai-vector-transaction-diagnostic-launch.log",
                )
        except Exception as exc:
            write_tail(
                "unavailable: {}: {}\n".format(type(exc).__name__, exc),
                instance_args.work_dir
                / "ai-vector-transaction-diagnostic-launch.log",
            )

    def evidence_dir(instance_args, case):
        safe_name = case.name.replace("/", "_").replace("\\", "_")
        return instance_args.work_dir / "attempt_evidence" / safe_name

    def start_case_watchdog(instance_args, case, attempt):
        if not ("ai_function" in args.suite or "ai_column" in args.suite):
            return None
        helper = Path(__file__).resolve().parent / "ai-case-diagnostics.py"
        output_dir = (
            evidence_dir(instance_args, case)
            / "attempt-{}".format(attempt)
            / "hang-snapshot"
        )
        command = [
            sys.executable,
            str(helper),
            "--base-dir", str(instance_args.base_dir),
            "--client", str(instance_args.obclient),
            "--host", instance_args.host,
            "--port", str(instance_args.port),
            "--user", "root",
            "--output-dir", str(output_dir),
            "--delay", str(WATCHDOG_DELAY),
        ]
        if case.name in ("ai_column.ai_column_t1_dml",
                          "ai_column.ai_column_vector_index"):
            command.extend(["--case-name", case.name])
        try:
            return subprocess.Popen(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env={
                    "LANG": "C.UTF-8",
                    "LC_ALL": "C.UTF-8",
                    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                },
            )
        except OSError as exc:
            try:
                output_dir.mkdir(parents=True, exist_ok=True)
                (output_dir / "status.json").write_text(
                    json.dumps(
                        {"status": "launch_failed", "error": type(exc).__name__},
                        sort_keys=True,
                    ) + "\n",
                    encoding="utf-8",
                )
            except OSError:
                pass
            return None

    def stop_case_watchdog(process):
        if process is None:
            return
        try:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    process.wait(timeout=WATCHDOG_STOP_TIMEOUT)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait(timeout=WATCHDOG_STOP_TIMEOUT)
            else:
                process.wait()
        except (ChildProcessError, OSError, subprocess.TimeoutExpired):
            pass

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

    def schedule_post_stop_capture(instance_args, destination):
        if pending_post_stop["capture"] is None:
            pending_post_stop["capture"] = (instance_args.base_dir, destination)

    def log_family(path):
        return "warning" if ".wf" in path.name else "main"

    def collect_log_inventory(base_dir):
        base_dir = base_dir.resolve(strict=True)
        log_dir = base_dir / "log"
        entries = []
        if not log_dir.is_dir():
            return base_dir, entries
        for path in log_dir.glob("seekdb.log*"):
            try:
                if path.is_symlink():
                    continue
                path_stat = path.stat(follow_symlinks=False)
                if not stat.S_ISREG(path_stat.st_mode):
                    continue
                resolved = path.resolve(strict=True)
                relative = resolved.relative_to(base_dir)
                entries.append(
                    {
                        "family": log_family(path),
                        "path": resolved,
                        "relative": relative,
                        "stat": path_stat,
                    }
                )
            except (OSError, RuntimeError, ValueError):
                continue
        entries.sort(
            key=lambda entry: (
                entry["stat"].st_mtime_ns,
                entry["relative"].as_posix(),
            ),
            reverse=True,
        )
        return base_dir, entries

    def open_log_entry(entry, seen):
        stream = entry["path"].open("rb")
        file_stat = os.fstat(stream.fileno())
        identity = (file_stat.st_dev, file_stat.st_ino)
        expected = (entry["stat"].st_dev, entry["stat"].st_ino)
        if not stat.S_ISREG(file_stat.st_mode) or identity != expected or identity in seen:
            stream.close()
            return None
        seen.add(identity)
        output_name = entry["relative"].as_posix().replace("/", "__")
        return (entry["family"], entry["relative"], output_name, stream)

    def open_instance_logs(base_dir, destination):
        opened = []
        manifest = []
        seen = set()
        try:
            base_dir, entries = collect_log_inventory(base_dir)
        except (OSError, RuntimeError, ValueError) as exc:
            return [], ["inventory unavailable:{}".format(type(exc).__name__)]
        for entry in entries:
            path_stat = entry["stat"]
            manifest.append(
                "inventory family={} source={} size={} mtime_ns={} dev={} inode={}".format(
                    entry["family"],
                    entry["relative"],
                    path_stat.st_size,
                    path_stat.st_mtime_ns,
                    path_stat.st_dev,
                    path_stat.st_ino,
                )
            )
        for entry in entries:
            if len(opened) >= MAX_SYSLOG_FILES:
                break
            try:
                opened_entry = open_log_entry(entry, seen)
            except (OSError, RuntimeError, ValueError) as exc:
                manifest.append(
                    "{} unavailable:{} source={}".format(
                        entry["family"], type(exc).__name__, entry["relative"]
                    )
                )
                continue
            if opened_entry is None:
                manifest.append(
                    "{} skipped:changed-or-duplicate source={}".format(
                        entry["family"], entry["relative"]
                    )
                )
            else:
                opened.append(opened_entry)

        console = base_dir / "log" / "console.log"
        try:
            if not console.is_symlink():
                console_stat = console.stat(follow_symlinks=False)
                console_entry = {
                    "family": "console",
                    "path": console.resolve(strict=True),
                    "relative": console.resolve(strict=True).relative_to(base_dir),
                    "stat": console_stat,
                }
                if stat.S_ISREG(console_stat.st_mode):
                    opened_console = open_log_entry(console_entry, seen)
                    if opened_console is not None:
                        opened.append(opened_console)
        except (OSError, RuntimeError, ValueError) as exc:
            manifest.append("console unavailable:{}".format(type(exc).__name__))

        for family, relative, output_name, stream in opened:
            try:
                byte_count = copy_open_tail(
                    stream, destination / "pre_stop_logs" / output_name
                )
                manifest.append(
                    "{} pre-stop:{} bytes={} source={}".format(
                        family, output_name, byte_count, relative
                    )
                )
            except OSError as exc:
                manifest.append(
                    "{} pre-stop-failed:{} source={}".format(
                        family, type(exc).__name__, relative
                    )
                )
        return opened, manifest

    def write_process_diagnostics(base_dir, destination):
        owner_lines = []
        try:
            base_dir = base_dir.resolve(strict=True)
            marker = base_dir / ".sdb-instance"
            pid_path = base_dir / "run" / "seekdb.pid"
            if marker.is_symlink() or pid_path.is_symlink():
                raise ValueError("instance ownership files must not be symlinks")
            marker_stat = marker.stat(follow_symlinks=False)
            pid_stat = pid_path.stat(follow_symlinks=False)
            if not stat.S_ISREG(marker_stat.st_mode) or not stat.S_ISREG(pid_stat.st_mode):
                raise ValueError("instance ownership files must be regular files")
            if marker.read_text(encoding="utf-8").splitlines()[:1] != ["seekdb-instance-v1"]:
                raise ValueError("invalid instance marker")
            pid = int(pid_path.read_text(encoding="utf-8").strip())
            if pid <= 0:
                raise ValueError("invalid instance pid")
            proc_dir = Path("/proc") / str(pid)
            proc_cwd = Path(os.readlink(str(proc_dir / "cwd"))).resolve(strict=True)
            proc_cwd.relative_to(base_dir)
            owner_lines.append("owned=true pid={} cwd={}".format(pid, proc_cwd.relative_to(base_dir)))

            thread_lines = []
            task_dir = proc_dir / "task"
            for task in sorted(task_dir.iterdir(), key=lambda item: int(item.name)):
                if len(thread_lines) >= MAX_PROCESS_THREADS:
                    break
                try:
                    name = " ".join(
                        (task / "comm").read_text(encoding="utf-8", errors="replace").split()
                    )
                    thread_lines.append("tid={} comm={}".format(task.name, name))
                except OSError:
                    continue
            (destination / "process-threads.txt").write_text(
                "\n".join(thread_lines) + ("\n" if thread_lines else ""),
                encoding="utf-8",
            )

            fd_lines = []
            fd_dir = proc_dir / "fd"
            for fd_path in sorted(fd_dir.iterdir(), key=lambda item: int(item.name)):
                if len(fd_lines) >= MAX_PROCESS_LOG_FDS:
                    break
                try:
                    resolved = fd_path.resolve(strict=True)
                    relative = resolved.relative_to(base_dir)
                    if not relative.parts or relative.parts[0] != "log":
                        continue
                    target_stat = resolved.stat()
                    if not stat.S_ISREG(target_stat.st_mode):
                        continue
                    fd_lines.append(
                        "fd={} target={} dev={} inode={}".format(
                            fd_path.name,
                            relative,
                            target_stat.st_dev,
                            target_stat.st_ino,
                        )
                    )
                except (OSError, RuntimeError, ValueError):
                    continue
            (destination / "process-log-fds.txt").write_text(
                "\n".join(fd_lines) + ("\n" if fd_lines else ""),
                encoding="utf-8",
            )
        except (OSError, RuntimeError, ValueError) as exc:
            owner_lines.append("owned=false error={}".format(type(exc).__name__))
        try:
            (destination / "process-owner.txt").write_text(
                "\n".join(owner_lines) + "\n", encoding="utf-8"
            )
        except OSError:
            pass

    def capture_after_stop(opened, manifest, destination):
        output_dir = destination / "post_stop_logs"
        for family, relative, output_name, stream in opened:
            try:
                byte_count = copy_open_tail(stream, output_dir / output_name)
                manifest.append(
                    "{} captured:{} bytes={} source={}".format(
                        family, output_name, byte_count, relative
                    )
                )
            except OSError as exc:
                manifest.append("{} capture-failed:{}".format(family, type(exc).__name__))
            finally:
                try:
                    stream.close()
                except OSError:
                    pass
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
            (output_dir / "manifest.txt").write_text(
                "\n".join(manifest) + "\n", encoding="utf-8"
            )
        except OSError:
            pass

    def destroy_with_post_stop_capture(*destroy_args, **destroy_kwargs):
        pending = pending_post_stop["capture"]
        pending_post_stop["capture"] = None
        opened = []
        manifest = []
        destination = None
        if pending is not None:
            base_dir, destination = pending
            try:
                write_process_diagnostics(base_dir, destination)
                opened, manifest = open_instance_logs(base_dir, destination)
            except OSError as exc:
                manifest.append("capture setup failed:{}".format(type(exc).__name__))
        try:
            return destroy_instance(*destroy_args, **destroy_kwargs)
        finally:
            if destination is not None:
                capture_after_stop(opened, manifest, destination)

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

    def write_ai_concurrency_status(instance_args, status):
        try:
            instance_args.work_dir.mkdir(parents=True, exist_ok=True)
            (instance_args.work_dir / "ai-concurrency-status.txt").write_text(
                status + "\n", encoding="utf-8"
            )
        except OSError:
            pass

    def seed_ai_concurrency_status(instance_args):
        if run_ai_concurrency and not ai_concurrency["status_seeded"]:
            ai_concurrency["status_seeded"] = True
            write_ai_concurrency_status(instance_args, "not_run")

    def run_ai_concurrency_probe(instance_args):
        ai_concurrency["attempted"] = True
        write_ai_concurrency_status(instance_args, "in_progress")
        helper = Path(__file__).resolve().parent / "ai-concurrency-runtime" / "runtime_probe.py"
        command = [
            sys.executable,
            str(helper),
            "--obclient", str(instance_args.obclient),
            "--host", instance_args.host,
            "--port", str(instance_args.port),
            "--base-dir", str(instance_args.base_dir),
            "--user", "root",
        ]
        output_path = instance_args.work_dir / "ai-concurrency-stdout.log"
        result_path = instance_args.work_dir / "ai-concurrency-result.json"
        probe_exit = 255
        report = {"status": "failed", "error": "probe did not run"}
        raw_output = ""
        try:
            result = subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=AI_CONCURRENCY_TIMEOUT,
                universal_newlines=True,
                check=False,
                env={"LC_ALL": "C.UTF-8", "LANG": "C.UTF-8"},
            )
            probe_exit = result.returncode
            raw_output = result.stdout or ""
            try:
                parsed = json.loads(raw_output.strip())
                if not isinstance(parsed, dict):
                    raise ValueError("probe JSON is not an object")
                report = parsed
            except (ValueError, json.JSONDecodeError) as exc:
                report = {"status": "failed", "error": "invalid probe JSON: {}".format(exc)}
        except subprocess.TimeoutExpired as exc:
            probe_exit = 124
            raw_output = exc.stdout or ""
            if isinstance(raw_output, bytes):
                raw_output = raw_output.decode("utf-8", "replace")
            report = {
                "status": "failed",
                "error": "probe timed out after {} seconds".format(AI_CONCURRENCY_TIMEOUT),
            }
        except OSError as exc:
            report = {"status": "failed", "error": "probe launch failed: {}".format(exc)}
        except Exception as exc:
            report = {
                "status": "failed",
                "error": "probe diagnostic failed: {}".format(exc),
            }
        try:
            write_tail(raw_output, output_path)
        except OSError:
            pass
        report["probe_exit"] = probe_exit
        try:
            result_path.write_text(
                json.dumps(report, ensure_ascii=False, sort_keys=True) + "\n",
                encoding="utf-8",
            )
        except OSError:
            pass
        ai_concurrency["passed"] = probe_exit == 0 and report.get("status") == "passed"
        write_ai_concurrency_status(
            instance_args,
            "exit={} result={}".format(probe_exit, report.get("status", "invalid")),
        )

    def run_case_with_evidence(instance_args, deploy_dir, case, tmp_dir, log_dir):
        attempt = case_attempts.get(case.name, 0) + 1
        case_attempts[case.name] = attempt
        case_state = {
            "attempt": attempt,
            "name": case.name,
            "start_time_unix": time.time(),
            "status": "running",
        }
        write_current_case(instance_args, case_state)
        watchdog = start_case_watchdog(instance_args, case, attempt)
        evidence_context.update(
            {"args": instance_args, "case": case, "log_dir": log_dir}
        )
        try:
            if case.name.startswith("file_sql."):
                if mysqltest_environment is None:
                    raise runner.RunnerError(
                        "cannot normalize the file_sql working directory"
                    )
                try:
                    file_sql_pwd["path"] = Path(deploy_dir).resolve(strict=True)
                except (OSError, RuntimeError) as exc:
                    raise runner.RunnerError(
                        "file_sql working directory is unavailable: {}".format(exc)
                    )
            return_code, output = run_case(
                instance_args, deploy_dir, case, tmp_dir, log_dir
            )
            case_state["status"] = "passed" if return_code == 0 else "failed"
            write_current_case(instance_args, case_state)
            if (
                return_code != 0
                and case.name == "ai_column.ai_column_vector_index"
            ):
                run_vector_transaction_diagnostic(instance_args, deploy_dir, case)
            if (
                return_code == 0
                and run_ai_concurrency
                and "ai_function" in args.suite
                and not ai_concurrency["attempted"]
            ):
                run_ai_concurrency_probe(instance_args)
            if return_code != 0:
                destination = evidence_dir(instance_args, case) / "first_nonzero"
                if not destination.exists():
                    destination.mkdir(parents=True)
                    schedule_post_stop_capture(instance_args, destination)
                    write_tail(output, destination / "stdout.log")
                    snapshot_reject(instance_args, case, log_dir, destination)
                    snapshot_startup_log(instance_args, destination)
            return return_code, output
        except BaseException as exc:
            case_state["status"] = "interrupted"
            write_current_case(instance_args, case_state)
            destination = evidence_dir(instance_args, case) / "interrupted"
            try:
                if not destination.exists():
                    destination.mkdir(parents=True)
                    schedule_post_stop_capture(instance_args, destination)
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
            file_sql_pwd["path"] = None
            stop_case_watchdog(watchdog)
            evidence_context.update({"args": None, "case": None, "log_dir": None})

    def discover_selected(repo_root):
        return select_cases(
            discover_cases(repo_root),
            args.suite,
            args.case,
            runner.RunnerError,
        )

    def prepare_bounded(instance_args, repo_root, sdb_script, deploy_dir):
        nonlocal ai_metadata_collected, runtime_parameters_collected
        seed_ai_concurrency_status(instance_args)
        runner.destroy_instance(sdb_script, instance_args.base_dir, repo_root)
        start_arguments = [
            "--binary", instance_args.seekdb,
            "--base-dir", instance_args.base_dir,
            "--port", instance_args.port,
        ]
        start_sdb_script = sdb_script
        is_ai_suite = "ai_function" in args.suite or "ai_column" in args.suite
        if is_ai_suite:
            start_sdb_script = (
                Path(__file__).resolve().parents[2]
                / ".github" / "script" / "seekdb" / "sdb.py"
            )
            if not start_sdb_script.is_file():
                raise runner.RunnerError(
                    "trusted diagnostic sdb helper is unavailable: {}".format(
                        start_sdb_script
                    )
                )
            start_arguments.extend(("--log-level", AI_DIAGNOSTIC_LOG_LEVEL))
        for parameter in (
            "memory_budget=2G",
            "datafile_size=2G",
            "log_disk_size=2G",
            "cpu_count=2",
            "syslog_level={}".format(AI_DIAGNOSTIC_LOG_LEVEL if is_ai_suite else "WARN"),
            "enable_async_syslog=false",
        ):
            start_arguments.extend(("--parameter", parameter))
        runner.run_sdb(
            start_sdb_script,
            "start",
            start_arguments,
            "start bounded seekdb",
            repo_root,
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
        if not runtime_parameters_collected:
            runtime_parameters_collected = True
            sql = (
                "SHOW PARAMETERS WHERE NAME IN "
                "('syslog_level','enable_async_syslog','max_syslog_file_count',"
                "'syslog_io_bandwidth_limit');"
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
                output = "suite={}\nexit={}\n{}".format(
                    ",".join(args.suite), result.returncode, result.stdout or ""
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                output = "suite={}\nparameter diagnostic failed: {}\n".format(
                    ",".join(args.suite), exc
                )
            write_tail(output, instance_args.work_dir / "runtime-log-parameters.txt")
        if "ai_function" in args.suite and not ai_metadata_collected:
            ai_metadata_collected = True
            metadata_output = instance_args.work_dir / "ai-model-metadata.txt"
            sql = "\n".join(
                (
                    "DESC oceanbase.DBA_OB_AI_MODELS;",
                    "SHOW CREATE VIEW oceanbase.DBA_OB_AI_MODELS;",
                    "DESC oceanbase.__all_ai_model;",
                    "SELECT model_id, name, `type`, model_name "
                    "FROM oceanbase.__all_ai_model LIMIT 1;",
                    "SELECT CASE m.`type` WHEN 1 THEN 'DENSE_EMBEDDING' "
                    "ELSE 'INVALID' END AS `TYPE` "
                    "FROM oceanbase.__all_ai_model m LIMIT 1;",
                    "SELECT NAME, MODEL_NAME FROM oceanbase.DBA_OB_AI_MODELS LIMIT 1;",
                    "SELECT COLUMN_NAME, ORDINAL_POSITION FROM information_schema.columns "
                    "WHERE TABLE_SCHEMA='oceanbase' AND TABLE_NAME='DBA_OB_AI_MODELS' "
                    "ORDER BY ORDINAL_POSITION;",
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
    if mysqltest_environment is not None:
        runner.mysqltest_environment = mysqltest_environment_with_file_sql_pwd
    runner.prepare_instance = prepare_bounded
    runner.files_equal_ignoring_trailing_whitespace = compare_with_snapshot
    runner.run_case = run_case_with_evidence
    runner.destroy_instance = destroy_with_post_stop_capture
    official_status = runner.main(runner_args)
    if official_status != 0:
        return official_status
    if run_ai_concurrency and (
        not ai_concurrency["attempted"] or not ai_concurrency["passed"]
    ):
        return AI_CONCURRENCY_FAILURE
    return official_status


if __name__ == "__main__":
    sys.exit(main())
