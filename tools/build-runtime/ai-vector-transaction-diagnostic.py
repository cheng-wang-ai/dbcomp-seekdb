#!/usr/bin/env python3
"""Record an isolated mysqltest reproduction for AI vector transaction failures."""

import argparse
import hashlib
import json
import os
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path


DIAGNOSTIC_DIR = "ai-vector-transaction-diagnostic"
MOCK_PORT = 19129
MAX_TIMEOUT = 90.0


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def regular_file_below(path, root, label):
    root = root.resolve(strict=True)
    path = path.resolve(strict=True)
    path.relative_to(root)
    path_stat = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(path_stat.st_mode):
        raise ValueError("{} is not a regular file".format(label))
    return path


def replace_once(text, old, new, label):
    if text.count(old) != 1:
        raise ValueError("{} anchor count is {}".format(label, text.count(old)))
    return text.replace(old, new, 1)


def build_diagnostic_test(original, namespace):
    database = "ai_col_vec_{}".format(namespace)
    model = "vec_model_{}".format(namespace)
    endpoint = "vec_ep_{}".format(namespace)
    index = "idx_vec_{}".format(namespace)
    ordinary_database = "vec_tx_{}".format(namespace)

    text = original
    replacements = (
        ("ai_column_p0_vector", database),
        ("p0_vector_embed_ep", endpoint),
        ("p0_vector_embed", model),
        ("idx_p0_ai_emb", index),
        ("19123", str(MOCK_PORT)),
    )
    for old, new in replacements:
        if old not in text:
            raise ValueError("missing namespace token: {}".format(old))
        text = text.replace(old, new)

    assertion = (
        "select count(*) = 2 and sum(id = 2) = 0 as old_vector_removed_from_ann\n"
        "from (\n"
        "  select id from {database}.docs\n"
        "  order by l2_distance(emb, [0,0,0,0]) approximate limit 3\n"
        ") ann;"
    ).format(database=database)
    observations = (
        "--echo diagnostic_only: AI vector state before the preserved assertion\n"
        "select id, content, emb from {database}.docs order by id;\n"
        "select id, emb, l2_distance(emb, [0,0,0,0]) as distance\n"
        "from {database}.docs\n"
        "order by distance approximate limit 3;\n"
        "set ob_enable_index_direct_select = 1;\n"
        "set @diag_table_id = (select table_id from oceanbase.__all_table\n"
        "  where table_name = 'docs' and database_id = (select database_id\n"
        "  from oceanbase.__all_database where database_name = '{database}'));\n"
        "set @diag_prefix = concat('`{database}`.`__idx_', @diag_table_id, '_');\n"
        "set @diag_delta_sql = concat('select * from ', @diag_prefix, '{index}`');\n"
        "set @diag_rowkey_vid_sql = concat('select * from ', @diag_prefix, "
        "'rowkey_vid_table`');\n"
        "set @diag_vid_rowkey_sql = concat('select * from ', @diag_prefix, "
        "'vid_rowkey_table`');\n"
        "prepare diag_delta from @diag_delta_sql;\n"
        "prepare diag_rowkey_vid from @diag_rowkey_vid_sql;\n"
        "prepare diag_vid_rowkey from @diag_vid_rowkey_sql;\n"
        "execute diag_delta;\n"
        "execute diag_rowkey_vid;\n"
        "execute diag_vid_rowkey;\n"
        "deallocate prepare diag_delta;\n"
        "deallocate prepare diag_rowkey_vid;\n"
        "deallocate prepare diag_vid_rowkey;\n"
    ).format(database=database, index=index)
    text = replace_once(
        text, assertion, observations + assertion, "AI ANN assertion"
    )

    ordinary = (
        "\n--echo diagnostic_only: ordinary vector same-transaction visibility\n"
        "--disable_warnings\n"
        "drop database if exists {database};\n"
        "--enable_warnings\n"
        "create database {database};\n"
        "create table {database}.docs(id bigint primary key, vec vector(4));\n"
        "insert into {database}.docs values\n"
        "  (1, '[0,0,0,0]'), (2, '[10,0,0,0]'), (3, '[20,0,0,0]');\n"
        "create vector index idx_tx on {database}.docs(vec)\n"
        "  with(distance=l2, type=hnsw, lib=vsag, m=10,\n"
        "       ef_construction=12, ef_search=40);\n"
        "select id, vec, l2_distance(vec, [0,0,0,0]) as distance\n"
        "from {database}.docs order by distance approximate limit 3;\n"
        "start transaction;\n"
        "update {database}.docs set vec = null where id = 2;\n"
        "select id, vec from {database}.docs order by id;\n"
        "select id, vec, l2_distance(vec, [0,0,0,0]) as distance\n"
        "from {database}.docs order by distance approximate limit 3;\n"
        "rollback;\n"
        "select id, vec from {database}.docs order by id;\n"
        "select id, vec, l2_distance(vec, [0,0,0,0]) as distance\n"
        "from {database}.docs order by distance approximate limit 3;\n"
        "drop database {database};\n"
    ).format(database=ordinary_database)
    return text.rstrip() + ordinary


def port_is_available(port):
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", port))
    except OSError:
        return False
    finally:
        probe.close()
    return True


def terminate_group(process, grace=3.0):
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=grace)


def claim_mock_state(state_dir):
    state_dir.mkdir(mode=0o700)
    directory_stat = state_dir.stat(follow_symlinks=False)
    if not stat.S_ISDIR(directory_stat.st_mode):
        raise RuntimeError("mock state claim is not a directory")
    token = secrets.token_hex(32)
    owner_path = state_dir / ".diagnostic-owner"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(str(owner_path), flags, 0o600)
    try:
        os.write(descriptor, token.encode("ascii"))
        os.fsync(descriptor)
        owner_stat = os.fstat(descriptor)
    finally:
        os.close(descriptor)
    return {
        "directory_device": directory_stat.st_dev,
        "directory_inode": directory_stat.st_ino,
        "owner_device": owner_stat.st_dev,
        "owner_inode": owner_stat.st_ino,
        "token": token,
    }


def mock_state_is_owned(state_dir, ownership):
    if ownership is None:
        return False
    try:
        directory_stat = state_dir.stat(follow_symlinks=False)
        if (
            not stat.S_ISDIR(directory_stat.st_mode)
            or directory_stat.st_dev != ownership["directory_device"]
            or directory_stat.st_ino != ownership["directory_inode"]
        ):
            return False
        owner_path = state_dir / ".diagnostic-owner"
        owner_stat = owner_path.stat(follow_symlinks=False)
        if (
            not stat.S_ISREG(owner_stat.st_mode)
            or owner_stat.st_dev != ownership["owner_device"]
            or owner_stat.st_ino != ownership["owner_inode"]
        ):
            return False
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(str(owner_path), flags)
        try:
            opened_stat = os.fstat(descriptor)
            content = os.read(descriptor, 256).decode("ascii")
        finally:
            os.close(descriptor)
        return (
            opened_stat.st_dev == ownership["owner_device"]
            and opened_stat.st_ino == ownership["owner_inode"]
            and content == ownership["token"]
        )
    except (OSError, UnicodeError):
        return False


def cleanup_owned_mock(state_dir, mock_script, ownership):
    if ownership is None:
        return "not_owned"
    if not mock_state_is_owned(state_dir, ownership):
        return "unavailable: mock state ownership changed"
    pid_path = state_dir / "server.pid"
    if pid_path.exists():
        try:
            pid_stat = pid_path.stat(follow_symlinks=False)
            if not stat.S_ISREG(pid_stat.st_mode):
                return "unavailable: mock pid file changed"
            pid = int(pid_path.read_text(encoding="ascii").strip())
            command = (Path("/proc") / str(pid) / "cmdline").read_bytes().split(b"\0")
            decoded = [item.decode("utf-8", "replace") for item in command if item]
            if str(mock_script) not in decoded or "serve" not in decoded or str(MOCK_PORT) not in decoded:
                return "unavailable: refusing to stop an unowned mock process"
            try:
                os.killpg(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            for _ in range(30):
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.1)
            else:
                try:
                    os.killpg(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        except (OSError, ValueError) as exc:
            return "unavailable: mock cleanup failed: {}".format(type(exc).__name__)
    elif not port_is_available(MOCK_PORT):
        return "unavailable: owned mock has no pid but port is in use"
    if not mock_state_is_owned(state_dir, ownership):
        return "unavailable: mock state ownership changed"
    shutil.rmtree(str(state_dir))
    return "cleaned"


def write_status(path, status):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(status, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(str(temporary), str(path))


def parse_args(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--mysqltest", type=Path, required=True)
    parser.add_argument("--test-file", type=Path, required=True)
    parser.add_argument("--result-file", type=Path, required=True)
    parser.add_argument("--deploy-dir", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--base-dir", type=Path, required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--timeout-seconds", type=float, default=MAX_TIMEOUT)
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    work_dir = args.work_dir.resolve(strict=True)
    output_dir = work_dir / DIAGNOSTIC_DIR
    output_dir.mkdir(parents=False, exist_ok=False)
    status_path = output_dir / "status.json"
    namespace = "d{:x}{:x}".format(os.getpid(), time.time_ns() & 0xFFFFFF)
    status = {
        "diagnostic_only": True,
        "namespace": namespace,
        "status": "unavailable",
        "mock_port": MOCK_PORT,
    }
    mock_ownership = None
    state_dir = Path("/tmp/seekdb_ai_column_mock_{}".format(MOCK_PORT))
    mock_script = (
        args.deploy_dir
        / "mysql_test/test_suite/ai_column/include/ai_column_mock.py"
    ).resolve()
    try:
        deploy_dir = args.deploy_dir.resolve(strict=True)
        test_file = regular_file_below(args.test_file, deploy_dir, "test file")
        result_file = regular_file_below(args.result_file, deploy_dir, "result file")
        mysqltest = args.mysqltest.resolve(strict=True)
        if not mysqltest.is_file():
            raise ValueError("mysqltest is not a regular file")
        status.update(
            {
                "original_test_sha256": sha256_file(test_file),
                "original_result_sha256": sha256_file(result_file),
                "test_copy": "diagnostic.test",
                "observed_result": "observed.result",
                "mysqltest_output": "mysqltest.stdout",
            }
        )
        if state_dir.exists() or not port_is_available(MOCK_PORT):
            raise RuntimeError("diagnostic mock port or state is already in use")
        timeout = min(MAX_TIMEOUT, max(0.1, args.timeout_seconds))
        diagnostic_test = output_dir / "diagnostic.test"
        observed_result = output_dir / "observed.result"
        diagnostic_test.write_text(
            build_diagnostic_test(test_file.read_text(encoding="utf-8"), namespace),
            encoding="utf-8",
        )
        help_result = subprocess.run(
            [str(mysqltest), "--help"],
            cwd=str(deploy_dir),
            env=os.environ.copy(),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=5,
            check=False,
            text=True,
        )
        if "--record" not in (help_result.stdout or ""):
            raise RuntimeError("mysqltest does not advertise --record support")

        mock_ownership = claim_mock_state(state_dir)
        if not port_is_available(MOCK_PORT):
            raise RuntimeError("diagnostic mock port became unavailable")
        tmp_dir = output_dir / "tmp"
        log_dir = output_dir / "log"
        tmp_dir.mkdir()
        log_dir.mkdir()
        command = [
            str(mysqltest),
            "--host={}".format(args.host),
            "--port={}".format(args.port),
            "--user=admin",
            "--password=admin",
            "--database=test",
            "--tmpdir={}".format(tmp_dir),
            "--logdir={}".format(log_dir),
            "--silent",
            "--record",
            "--test-file={}".format(diagnostic_test),
            "--result-file={}".format(observed_result),
            "--timer-file={}".format(log_dir / "timer"),
            "--tail-lines=40",
        ]
        with (output_dir / "mysqltest.stdout").open("wb") as output:
            process = subprocess.Popen(
                command,
                cwd=str(deploy_dir),
                env=os.environ.copy(),
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                mysqltest_exit = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                terminate_group(process)
                status["timed_out"] = True
                mysqltest_exit = process.returncode
        status["mysqltest_exit"] = mysqltest_exit
        status["cleanup"] = cleanup_owned_mock(
            state_dir, mock_script, mock_ownership
        )
        status["original_test_unchanged"] = (
            sha256_file(test_file) == status["original_test_sha256"]
        )
        status["original_result_unchanged"] = (
            sha256_file(result_file) == status["original_result_sha256"]
        )
        if (
            mysqltest_exit == 0
            and observed_result.is_file()
            and status["original_test_unchanged"]
            and status["original_result_unchanged"]
            and status["cleanup"] in ("cleaned", "not_started")
        ):
            status["status"] = "captured"
        else:
            status["status"] = "unavailable"
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        status["error"] = "{}: {}".format(type(exc).__name__, exc)
        status["cleanup"] = cleanup_owned_mock(
            state_dir, mock_script, mock_ownership
        )
    write_status(status_path, status)
    return 0


if __name__ == "__main__":
    sys.exit(main())
