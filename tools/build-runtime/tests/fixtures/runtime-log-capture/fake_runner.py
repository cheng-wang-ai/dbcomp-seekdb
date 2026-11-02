import argparse
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

READY_TIMEOUT = 600
CURRENT = None


class RunnerError(RuntimeError):
    pass


def discover_cases(repo_root):
    return []


def files_equal_ignoring_trailing_whitespace(expected, actual):
    return False


def _start_instance(base_dir):
    attempt = int((CURRENT.work_dir / "start-count.txt").read_text()) + 1 \
        if (CURRENT.work_dir / "start-count.txt").exists() else 1
    (CURRENT.work_dir / "start-count.txt").write_text(str(attempt))
    log_dir = base_dir / "log"
    (base_dir / "run").mkdir(parents=True)
    log_dir.mkdir()
    (base_dir / ".sdb-instance").write_text("seekdb-instance-v1\n/fake/seekdb\n")
    names = ["seekdb.log.3", "seekdb.log.2", "seekdb.log.1", "seekdb.log.wf", "seekdb.log"]
    for index, name in enumerate(names):
        path = log_dir / name
        path.write_text("attempt={} file={} startup\n".format(attempt, name))
        timestamp = 1_700_000_000 + index
        os.utime(path, (timestamp, timestamp))
    (log_dir / "console.log").write_text("console attempt={}\n".format(attempt))
    external = CURRENT.work_dir / "external-secret.log"
    external.write_text("must-not-be-reported\n")
    (log_dir / "seekdb.log.external").symlink_to(external)
    code = """
import ctypes, sys, time
ctypes.CDLL(None).prctl(15, b'OB_PLOG', 0, 0, 0)
inside = open(sys.argv[1], 'rb')
outside = open(sys.argv[2], 'rb')
time.sleep(300)
"""
    process = subprocess.Popen(
        [sys.executable, "-c", code, str(log_dir / "seekdb.log"), str(external)],
        cwd=str(base_dir),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    (base_dir / "run" / "seekdb.pid").write_text(str(process.pid))
    time.sleep(0.05)


def run_sdb(sdb_script, command, arguments, description, cwd):
    if command == "start":
        CURRENT.work_dir.mkdir(parents=True, exist_ok=True)
        (CURRENT.work_dir / "start-sdb-script.txt").write_text(str(sdb_script) + "\n")
        (CURRENT.work_dir / "start-arguments.txt").write_text(
            "\n".join(str(item) for item in arguments) + "\n"
        )
        base_index = arguments.index("--base-dir") + 1
        _start_instance(Path(arguments[base_index]))


def execute_init_sql(*args, **kwargs):
    return None


def destroy_instance(sdb_script, base_dir, cwd, check=True):
    if not base_dir.exists():
        return None
    with (base_dir / "log" / "seekdb.log").open("a", encoding="utf-8") as output:
        output.write("WARN only-on-destroy\n")
    try:
        pid = int((base_dir / "run" / "seekdb.pid").read_text())
        os.kill(pid, signal.SIGTERM)
        os.waitpid(pid, 0)
    except (ChildProcessError, FileNotFoundError, ProcessLookupError):
        pass
    shutil.rmtree(str(base_dir))
    return None


def run_case(args, deploy_dir, case, tmp_dir, log_dir):
    if args.mode == "interrupt":
        raise KeyboardInterrupt()
    return 1, "fixture failure\n"


def main(argv):
    global CURRENT
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("fail-twice", "interrupt"), required=True)
    parser.add_argument("--base-dir", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--obclient", type=Path, required=True)
    options = parser.parse_args(argv)
    options.base_dir = options.base_dir.resolve()
    options.work_dir = options.work_dir.resolve()
    options.obclient = options.obclient.resolve()
    options.seekdb = Path("/fake/seekdb")
    options.port = 10102
    options.host = "127.0.0.1"
    CURRENT = options
    options.work_dir.mkdir(parents=True)
    case = SimpleNamespace(name="ai_column.fixture", result_file=options.work_dir / "fixture.result")
    log_dir = options.work_dir / "mysqltest_log"
    log_dir.mkdir()
    try:
        prepare_instance(options, Path.cwd(), Path("fake-sdb.py"), Path.cwd())
        return_code, _ = run_case(options, Path.cwd(), case, options.work_dir, log_dir)
        if options.mode == "fail-twice":
            prepare_instance(options, Path.cwd(), Path("fake-sdb.py"), Path.cwd())
            run_case(options, Path.cwd(), case, options.work_dir, log_dir)
        return return_code
    finally:
        destroy_instance(None, options.base_dir, Path.cwd(), check=False)
        (options.work_dir / "official-finally-ran").write_text("yes\n")
