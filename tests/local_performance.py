#!/usr/bin/env python3
"""Default local performance entry point; public-rule alignment, not an official judge.

Three complete rounds, immutable image IDs, exhaustive independent truth,
separate write/query containers, and post-exit/post-sync cgroup snapshots.
Only stdlib, a C/C++ compiler and local Docker are required. See
docs/LOCAL_PERFORMANCE.md for assumptions, interpretation and example commands.
"""
import argparse
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import selectors
import shutil
import statistics
import struct
import subprocess
import sys
import time
import uuid

import benchmark_vector as legacy

ROOT = Path(__file__).resolve().parent.parent
SOURCES = {
    "checked_on": "2026-11-14",
    "brief": "https://oceanbase.yuque.com/org-wiki-obtech-vh7w9r/hc3pio/lg8enxlmwg69unt6",
    "scoring": "https://oceanbase.yuque.com/org-wiki-obtech-vh7w9r/hc3pio/dbf6uzmwsuupp7hn",
    "public_commit": "f4d4e26653af823a7601668802f80e374ad6643c",
}
LIMITATIONS = [
    "Not official admission, a leaderboard E, rank, points, or Agent evaluation.",
    "Official reference implementation, fixed baseline and frozen generator unavailable.",
    "Distribution, filter selectivity, warmup and performance limits are local assumptions.",
    "2 CPU / 2 GiB defaults come from public protocol checks, not a verified performance freeze.",
    "Fresh containers/directories do not reproduce the unpublished official cold-cache procedure; host caches are not changed.",
    "Data device may be shared with image/rootfs; dedicated-device equivalence and filesystem writeback attribution are unverified.",
    "Small static supervisor overhead is included equally in each measured container.",
    "Separate phase containers are a local isolation choice, not an explicit official requirement.",
    "syncfs covers the underlying filesystem; on a shared device unrelated writes may delay finalization.",
    "Disk usage is checked at phase end; disk quota and transient disk peaks are not enforced.",
    "Process-kill recovery checks do not simulate power loss or prove fsync implementation.",
]


class Failure(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise Failure(message)


def strict_json(text):
    def invalid(value):
        raise ValueError("non-standard JSON number: " + value)
    def pairs(items):
        obj = {}
        for key, value in items:
            if key in obj:
                raise ValueError("duplicate JSON key: " + key)
            obj[key] = value
        return obj
    return json.loads(text, parse_constant=invalid, object_pairs_hook=pairs)


def save(path, value):
    path = Path(path)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
    temp.replace(path)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def validate_config(c):
    defaults = json.loads((ROOT / "tests/local_performance_config.json").read_text())
    require(set(c) == set(defaults), "configuration keys must match local_performance_config.json")
    for key in ("rows", "dimensions", "queries", "k", "batch", "memory_bytes", "pids_limit", "max_response_bytes"):
        require(type(c[key]) is int and c[key] > 0, key + " must be a positive integer")
    require(c['queries'] % 2 == 0, "queries must be even: exactly half carry an equality filter")
    require(c['dimensions'] <= 65536 and c['rows'] <= 1000000 and c['queries'] <= 100000 and c['k'] <= 1000000,
            "workload exceeds independent oracle bounds")
    for key in ("cpus", "startup_timeout_s", "request_timeout_s", "preparation_timeout_s", "measurement_timeout_s", "finalization_timeout_s"):
        require(type(c[key]) in (int, float) and math.isfinite(c[key]) and c[key] > 0, key + " must be finite and positive")
    for key in ("disk_limit_bytes", "io_read_bps", "io_write_bps"):
        require(c[key] is None or (type(c[key]) is int and c[key] > 0), key + " must be null or a positive integer")
    require(type(c['seed']) is int, "seed must be an integer")
    require(type(c['warmup_queries']) is int and 0 <= c['warmup_queries'] <= c['queries'], "invalid warmup count")
    require(c['mode'] in ('exact', 'ann'), "mode must be exact or ann")
    require(c['distribution'] in ('uniform', 'gaussian', 'normalized', 'clustered'), "unknown local distribution")
    require(type(c['filter_selectivity']) in (int, float) and math.isfinite(c['filter_selectivity'])
            and 0 <= c['filter_selectivity'] <= 1, "filter_selectivity must be in [0,1]")
    require(c['io_device'] is None or re.fullmatch(r'\d+:\d+', c['io_device']), "io_device must be MAJOR:MINOR")
    available = os.sched_getaffinity(0)
    for key in ('database_cpus', 'driver_cpu'):
        v = c[key]
        require(v is None or (isinstance(v, list) and v and all(type(x) is int and x in available for x in v)),
                key + " must be null or available CPU numbers")
    if c['driver_cpu'] and c['database_cpus']:
        require(not set(c['driver_cpu']) & set(c['database_cpus']), "driver and database CPU sets must be disjoint")


class Workload:
    """Explicit local substitute generator; never described as the frozen generator."""
    def __init__(self, c):
        self.c = c
        self.k = c['k']
        rng = random.Random(c['seed'])
        self.row_map = {}
        keep = set(rng.sample(range(1, c['rows'] + 1), round(c['rows'] * c['filter_selectivity'])))
        centers = [[rng.uniform(-1, 1) for _ in range(c['dimensions'])] for _ in range(8)]

        def vector(i):
            if c['distribution'] == 'uniform':
                values = [rng.uniform(-1, 1) for _ in range(c['dimensions'])]
            elif c['distribution'] == 'clustered':
                values = [v + rng.gauss(0, .05) for v in centers[i % len(centers)]]
            else:
                values = [rng.gauss(0, 1) for _ in range(c['dimensions'])]
                if c['distribution'] == 'normalized':
                    norm = math.sqrt(sum(v*v for v in values))
                    values = [v / norm for v in values]
            return [legacy.f32(v) for v in values]

        for i in range(1, c['rows'] + 1):
            self.row_map[i] = {'category': 'keep' if i in keep else 'other', 'vector': vector(i)}
        self.keep_count = len(keep)
        self.create_sql = f"CREATE TABLE docs (id BIGINT PRIMARY KEY, category VARCHAR(16), embedding VECTOR({c['dimensions']}));"
        self.index_sql = "CREATE VECTOR INDEX docs_vec ON docs(embedding);"
        self.batches = []
        self.batch_sizes = []
        for start in range(1, c['rows'] + 1, c['batch']):
            items = list(range(start, min(start+c['batch'], c['rows']+1)))
            values = [f"({i},'{self.row_map[i]['category']}','{legacy.vector_literal(self.row_map[i]['vector'])}')" for i in items]
            self.batches.append('INSERT INTO docs VALUES ' + ','.join(values) + ';')
            self.batch_sizes.append(len(items))
        self.queries = []
        for i in range(c['queries']):
            q = vector(i)
            filtered = i % 2 == 0
            where = " WHERE category='keep'" if filtered else ''
            sql = f"SELECT id, L2_DISTANCE(embedding, '{legacy.vector_literal(q)}') AS distance FROM docs{where} ORDER BY distance LIMIT {c['k']};"
            self.queries.append({'index': i, 'vector': q, 'filtered': filtered, 'sql': sql})

    def oracle_input(self, path):
        with Path(path).open('wb') as f:
            f.write(b'MVDBPF01' + struct.pack('<IIII', len(self.row_map), self.c['dimensions'], len(self.queries), self.k))
            for pk, row in self.row_map.items():
                f.write(struct.pack('<qB', pk, row['category'] == 'keep'))
                f.write(struct.pack('<' + 'f'*self.c['dimensions'], *row['vector']))
            for q in self.queries:
                f.write(struct.pack('<B', q['filtered']))
                f.write(struct.pack('<' + 'f'*self.c['dimensions'], *q['vector']))


def check_queries(w, responses, truth):
    require(len(responses) == len(w.queries) == len(truth), 'query sequence length mismatch')
    recalls = {'filtered': [], 'unfiltered': []}
    for spec, response, expected in zip(w.queries, responses, truth):
        require(response.get('columns') == ['id', 'distance'], 'wrong result columns')
        rows = response.get('rows')
        require(isinstance(rows, list) and len(rows) == len(expected), f"wrong count for query {spec['index']}")
        ids = []
        previous = None
        for row in rows:
            require(isinstance(row, list) and len(row) == 2, 'malformed result row')
            pk, distance = row
            require(type(pk) is int and pk in w.row_map and pk not in ids, 'invalid or duplicate ID')
            require(type(distance) in (int, float) and math.isfinite(distance), 'nonfinite result distance')
            source = w.row_map[pk]
            require(not spec['filtered'] or source['category'] == 'keep', 'filter mismatch')
            require(math.isclose(distance, legacy.result_distance(source, spec['vector']), rel_tol=1e-5, abs_tol=1e-5), 'distance does not match stored record')
            require(previous is None or previous < (distance, pk), 'distance/primary-key ordering mismatch')
            previous = (distance, pk)
            ids.append(pk)
        expected_ids = [x[0] for x in expected]
        if w.c['mode'] == 'exact':
            require(ids == expected_ids, f"exact TopK differs from exhaustive truth for query {spec['index']}")
        if expected_ids:
            recalls['filtered' if spec['filtered'] else 'unfiltered'].append(len(set(ids) & set(expected_ids))/len(expected_ids))
    summary = {key: {'nonempty_queries': len(values), 'mean_recall_at_k': statistics.mean(values) if values else None}
               for key, values in recalls.items()}
    for key, values in recalls.items():
        require(not values or statistics.mean(values) >= .95, key + ' recall below .95')
    return {'passed': True, 'queries_checked': len(responses), 'groups': summary,
            'empty_queries_excluded_from_recall': sum(not x for x in truth)}


def parse_io(raw):
    result = {}
    for line in raw.splitlines():
        items = line.split()
        require(items[0] not in result, 'duplicate io.stat device')
        result[items[0]] = {k: int(v) for k, v in (item.split('=') for item in items[1:])}
    return result


def resolve_io_device(device, sys_block=Path('/sys/dev/block')):
    node = (sys_block/device).resolve()
    require(node.exists(), 'set io_device explicitly: data path is not directly on a block device')
    # Resolve partition accounting through sysfs, never choose an arbitrary
    # nonempty io.stat line or add together stacked device layers.
    if (node/'partition').exists():
        return (node.parent/'dev').read_text().strip()
    require(not (node/'slaves').exists() or not any((node/'slaves').iterdir()),
            'stacked storage requires an explicit io_device; do not sum device layers')
    return device


def resource_metrics(before, after, device, seconds):
    start, end = parse_io(before['io.stat']), parse_io(after['io.stat'])
    require(device in end, 'data device missing from final io.stat; cannot substitute zero')
    require(all(k in end[device] for k in ('rbytes', 'wbytes')), 'missing physical I/O counters')
    # On a fresh cgroup a device with no I/O yet has no line. Its initial
    # counter is zero only when the final snapshot positively identifies it.
    a = start.get(device, {'rbytes': 0, 'wbytes': 0})
    increments = {key: end[device][key] - a[key] for key in ('rbytes', 'wbytes')}
    require(all(x >= 0 for x in increments.values()), 'I/O counters regressed')
    events_a = dict(line.split() for line in before['memory.events'].splitlines())
    events_b = dict(line.split() for line in after['memory.events'].splitlines())
    for key in ('oom', 'oom_kill'):
        require(key in events_b and int(events_b[key]) - int(events_a.get(key, 0)) == 0, 'OOM invalidates measurement')
    peak = int(after['memory.peak'])
    require(peak > 0, 'missing/nonpositive memory peak')
    return {'T': seconds, 'B': sum(increments.values()), 'M': peak, **increments}


def efficiency(reference, measured):
    eps = {'T': .001, 'B': 1048576, 'M': 1048576}
    weights = {'T': .6, 'B': .2, 'M': .2}
    def phase(p):
        total = 0
        for key in eps:
            a, b = reference[p][key], measured[p][key]
            require(all(type(x) in (int, float) and math.isfinite(x) and x >= 0 for x in (a, b)), 'missing/invalid score input')
            total += weights[key] * (a+eps[key])/(a+b+2*eps[key])
        return total
    return (phase('write') + 2*phase('query'))/3


def aggregate(rounds, reference):
    require(len(rounds) == 3 and all(r['status'] == 'LOCAL_VALID' for r in rounds), 'all three complete rounds must be valid')
    values = [efficiency(reference, r['metrics']) for r in rounds]
    rounded = str(Decimal(str(statistics.median(values))).quantize(Decimal('.000001'), rounding=ROUND_HALF_UP))
    return {'complete_round_E': values, 'median3_rounded6': rounded}


def compare(all_rounds):
    labels = sorted({r['label'] for r in all_rounds})
    if any(r['status'] != 'LOCAL_VALID' for r in all_rounds):
        return {'status': 'INVALID', 'local_E': None, 'reason': 'At least one attempted round failed; no best-round replacement.'}
    if 'baseline' not in labels:
        return {'status': 'RAW_METRICS_ONLY', 'local_E': None, 'reason': 'No measured baseline supplied; absent values are not zero.'}
    base = [r for r in all_rounds if r['label'] == 'baseline']
    require(len(base) == 3, 'three baseline rounds required')
    reference = {p: {k: statistics.median(r['metrics'][p][k] for r in base) for k in ('T', 'B', 'M')}
                 for p in ('write', 'query')}
    results = {label: aggregate([r for r in all_rounds if r['label'] == label], reference) for label in labels}
    grid = []
    # Six independent scale axes, including I/O. These are assumptions, not probabilities.
    import itertools
    for scales in itertools.product((.1, 1, 10), repeat=6):
        ref = {p: dict(v) for p, v in reference.items()}
        for (p, k), scale in zip(((p, k) for p in ('write', 'query') for k in ('T', 'B', 'M')), scales):
            ref[p][k] *= scale
        scores = {label: aggregate([r for r in all_rounds if r['label'] == label], ref) for label in labels}
        delta = float(scores['candidate']['median3_rounded6']) - float(scores['baseline']['median3_rounded6'])
        grid.append({'reference_scales_write_T_B_M_query_T_B_M': scales, 'delta': delta})
    return {'status': 'LOCAL_SURROGATE_ONLY', 'reference': reference, 'results': results,
            'candidate_minus_baseline': float(results['candidate']['median3_rounded6'])-float(results['baseline']['median3_rounded6']),
            'sensitivity': grid, 'positive_settings': sum(x['delta'] > 0 for x in grid),
            'settings': len(grid), 'note': 'Not official baseline, score, confidence interval, or probability.'}


class Docker:
    def __init__(self, executable):
        self.executable = executable

    def run(self, *args, check=True):
        return subprocess.run([self.executable, *map(str, args)], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, check=check, timeout=60)

    def identity(self, image):
        ident = json.loads(self.run('image', 'inspect', '--format', '{{json .Id}}', image).stdout)
        entry = json.loads(self.run('image', 'inspect', '--format', '{{json .Config.Entrypoint}}', ident).stdout) or []
        cmd = json.loads(self.run('image', 'inspect', '--format', '{{json .Config.Cmd}}', ident).stdout) or []
        require(bool(entry + cmd), 'image has no default command')
        return {'image_id': ident, 'argv': entry + cmd}


class Session:
    def __init__(self, docker, image, supervisor, c, data_dir, log_dir, device):
        self.docker, self.image, self.supervisor, self.c = docker, image, supervisor, c
        self.data_dir, self.log_dir, self.device = Path(data_dir), Path(log_dir), device
        self.data_dir.mkdir(parents=True, exist_ok=True)
        # The public protocol drops all capabilities. Container root therefore
        # cannot bypass a host-user-owned bind directory's write permissions.
        # Only this run's isolated data directory is made writable.
        self.data_dir.chmod(0o777)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.name = 'mvdb-local-perf-' + uuid.uuid4().hex
        self.proc = None
        self.selector = None
        self.sequence = 0
        self.buffer = b''
        self.deadline = float('inf')
        self.log = None

    def budget(self, seconds):
        self.deadline = time.monotonic() + seconds

    def remaining(self, limit):
        value = min(limit, self.deadline-time.monotonic())
        require(value > 0, 'phase time limit exceeded')
        return value

    def marker(self, token, timeout):
        deadline = time.monotonic() + self.remaining(timeout)
        while time.monotonic() < deadline:
            lines = (self.log_dir/'stderr.log').read_text(errors='replace').splitlines()
            for line in lines:
                if line.startswith(token):
                    return line
            require(self.proc.poll() is None, 'supervisor exited before completion marker')
            time.sleep(.01)
        raise Failure('supervisor/finalization timeout')

    def snapshot(self):
        keys = ('memory.peak', 'memory.current', 'memory.events', 'memory.stat', 'io.stat', 'cpu.stat', 'memory.max', 'memory.swap.max', 'io.max', 'cpu.max')
        return {key: (self.cgroup/key).read_text().strip() for key in keys}

    def start(self):
        self.budget(self.c['startup_timeout_s'])
        self.log = (self.log_dir/'stderr.log').open('wb', buffering=0)
        args = [self.docker.executable, 'run', '--name', self.name, '--network=none', '--read-only',
                '--cap-drop=ALL', '--security-opt=no-new-privileges', '--cpus', str(self.c['cpus']),
                '--memory', str(self.c['memory_bytes']), '--memory-swap', str(self.c['memory_bytes']),
                '--pids-limit', str(self.c['pids_limit']), '--mount', f'type=bind,src={self.data_dir},dst=/data',
                '--mount', f'type=bind,src={self.supervisor},dst=/bench-supervisor,readonly',
                '--entrypoint', '/bench-supervisor', '-i']
        if self.c['database_cpus']:
            args += ['--cpuset-cpus', ','.join(map(str, self.c['database_cpus']))]
        for key, flag in [('io_read_bps', '--device-read-bps'), ('io_write_bps', '--device-write-bps')]:
            if self.c[key] is not None:
                args += [flag, f"/dev/block/{self.device}:{self.c[key]}"]
        args += [self.image['image_id'], *self.image['argv']]
        save(self.log_dir/'container.json', {'name': self.name, 'argv': args})
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=self.log, start_new_session=True)
        os.set_blocking(self.proc.stdin.fileno(), False)
        os.set_blocking(self.proc.stdout.fileno(), False)
        self.selector = selectors.DefaultSelector()
        self.selector.register(self.proc.stdout, selectors.EVENT_READ)
        self.marker('MVDB_BENCH_SUPERVISOR_READY', self.c['startup_timeout_s'])
        pid = int(self.docker.run('inspect', '--format', '{{.State.Pid}}', self.name).stdout)
        membership = [line[3:] for line in Path(f'/proc/{pid}/cgroup').read_text().splitlines() if line.startswith('0::')]
        require(len(membership) == 1, 'cgroup v2 required')
        self.cgroup = Path('/sys/fs/cgroup') / membership[0].lstrip('/')
        self.before = self.snapshot()
        require(int(self.before['memory.swap.max']) == 0, 'swap must be disabled')
        require(int(self.before['memory.max']) == self.c['memory_bytes'], 'memory cap mismatch')
        self.write(b'MVDB_BENCH_START\n')
        require(self.read(self.c['startup_timeout_s']) == {'type': 'ready'}, 'ready handshake mismatch')

    def write(self, data):
        view = memoryview(data)
        with selectors.DefaultSelector() as writer:
            writer.register(self.proc.stdin, selectors.EVENT_WRITE)
            while view:
                require(bool(writer.select(self.remaining(self.c['request_timeout_s']))), 'request write timeout')
                try:
                    view = view[os.write(self.proc.stdin.fileno(), view):]
                except BlockingIOError:
                    continue

    def read(self, timeout):
        deadline = time.monotonic() + self.remaining(timeout)
        while b'\n' not in self.buffer:
            left = deadline-time.monotonic()
            require(left > 0, 'response timeout')
            if not self.selector.select(min(left, .1)):
                log = (self.log_dir/'stderr.log').read_text(errors='replace')
                require('MVDB_BENCH_COMPLETE ' not in log, 'database exited before response; see stderr.log')
                continue
            chunk = os.read(self.proc.stdout.fileno(), 65536)
            require(bool(chunk), 'database exited before response')
            self.buffer += chunk
            require(len(self.buffer) <= self.c['max_response_bytes'], 'response exceeds byte limit')
        line, self.buffer = self.buffer.split(b'\n', 1)
        value = strict_json(line.decode('utf-8'))
        require(isinstance(value, dict), 'response must be an object')
        return value

    def request(self, sql=None, op='execute'):
        require(not self.buffer and not self.selector.select(0), 'unsolicited or duplicate response')
        self.sequence += 1
        request = {'id': self.sequence, 'op': op}
        if sql is not None:
            request.update(sql=sql, search_mode=self.c['mode'])
        phase_deadline = self.deadline
        self.deadline = min(phase_deadline, time.monotonic() + self.c['request_timeout_s'])
        try:
            self.write((json.dumps(request, ensure_ascii=False, allow_nan=False)+'\n').encode())
            response = self.read(self.c['request_timeout_s'])
        finally:
            self.deadline = phase_deadline
        require(type(response.get('id')) is int and response['id'] == self.sequence, 'response ID mismatch')
        require(response.get('ok') is True, 'SQL/shutdown failed: ' + str(response.get('error', {}))[:240])
        return response

    def finish(self, crash=False):
        self.budget(self.c['finalization_timeout_s'])
        if crash:
            self.docker.run('kill', '--signal=USR1', self.name)
        else:
            self.request(op='shutdown')
        marker = self.marker('MVDB_BENCH_COMPLETE ', self.c['finalization_timeout_s'])
        expected = 137 if crash else 0
        require(marker == f'MVDB_BENCH_COMPLETE code={expected} sync_errno=0', 'database exit or filesystem sync failed: ' + marker)
        extra = self.buffer
        while self.selector.select(.01):
            chunk = os.read(self.proc.stdout.fileno(), 65536)
            if not chunk:
                break
            extra += chunk
        require(not extra, 'extra stdout after database exit')
        after = self.snapshot()
        save(self.log_dir/'cgroup.json', {'before_database_start': self.before, 'after_database_exit_and_syncfs': after,
                                        'device': self.device, 'completion': marker})
        self.write(b'MVDB_BENCH_RELEASE\n')
        self.proc.stdin.close()
        require(self.proc.wait(timeout=self.remaining(self.c['finalization_timeout_s'])) == 0, 'supervisor exit failure')
        return after

    def close(self):
        try:
            if self.proc is not None:
                self.docker.run('rm', '--force', self.name, check=False)
                if self.proc.poll() is None:
                    self.proc.kill()
                self.proc.wait(timeout=10)
        finally:
            if self.proc:
                for stream in (self.proc.stdin, self.proc.stdout):
                    if not stream.closed:
                        stream.close()
            if self.selector:
                self.selector.close()
            if self.log:
                self.log.close()


def load(session, w):
    session.request(w.create_sql)
    for sql, count in zip(w.batches, w.batch_sizes):
        require(session.request(sql).get('affected_rows') == count, 'write affected_rows mismatch')


def check_contents(session, w):
    response = session.request('SELECT id FROM docs ORDER BY id;')
    require(response.get('columns') == ['id'] and response.get('rows') == [[i] for i in w.row_map], 'persisted record IDs/count differ')
    for start in range(1, len(w.row_map)+1, 100):
        end = min(start+100, len(w.row_map)+1)
        response = session.request(f'SELECT id,category,embedding FROM docs WHERE id>={start} AND id<{end} ORDER BY id;')
        expected = [[i, w.row_map[i]['category'], w.row_map[i]['vector']] for i in range(start, end)]
        require(response.get('columns') == ['id', 'category', 'embedding'], 'persisted columns differ')
        rows = response.get('rows')
        require(isinstance(rows, list) and len(rows) == len(expected), 'persisted rows missing')
        for actual, reference in zip(rows, expected):
            require(isinstance(actual, list) and len(actual) == 3 and type(actual[0]) is int
                    and actual[:2] == reference[:2] and isinstance(actual[2], list)
                    and len(actual[2]) == len(reference[2]), 'persisted scalar/content shape differs')
            require(all(type(a) in (int, float) and math.isfinite(a) and legacy.f32(a) == b
                        for a, b in zip(actual[2], reference[2])), 'persisted float32 content differs')
    return {'passed': True, 'rows': len(w.row_map), 'all_scalar_and_float32_contents_checked': True}


def disk_bytes(directory):
    return sum(p.stat().st_blocks*512 for p in Path(directory).rglob('*') if p.is_file())


def verify_restart(make_session, w, data, directory):
    s = make_session(data, directory)
    try:
        s.start()
        s.budget(w.c['preparation_timeout_s'])
        result = check_contents(s, w)
        s.finish()
        return result
    finally:
        s.close()


def measured_phase(make_session, w, truth, phase, directory):
    directory.mkdir()
    data = directory/'data'
    s = make_session(data, directory/'measurement')
    responses = []
    try:
        startup_started = time.perf_counter()
        s.start()
        startup_s = time.perf_counter() - startup_started
        s.budget(w.c['preparation_timeout_s'])
        preparation_started = time.perf_counter()
        if phase == 'write':
            s.request(w.create_sql)
            preparation_s = time.perf_counter() - preparation_started
            s.budget(w.c['measurement_timeout_s'])
            started = time.perf_counter()
            for sql, count in zip(w.batches, w.batch_sizes):
                require(s.request(sql).get('affected_rows') == count, 'write affected_rows mismatch')
            seconds = time.perf_counter()-started
        else:
            load(s, w)
            s.request(w.index_sql)
            for q in w.queries[:w.c['warmup_queries']]:
                s.request(q['sql'])
            preparation_s = time.perf_counter() - preparation_started
            s.budget(w.c['measurement_timeout_s'])
            started = time.perf_counter()
            for q in w.queries:
                responses.append(s.request(q['sql']))
            seconds = time.perf_counter()-started
        # T stops here. B/M remain live through DB exit, filesystem sync and
        # kernel counter collection. No validation requests enter this window.
        require(seconds <= w.c['measurement_timeout_s'], 'measurement time limit exceeded')
        finalization_started = time.perf_counter()
        after = s.finish()
        finalization_s = time.perf_counter() - finalization_started
        metrics = resource_metrics(s.before, after, s.device, seconds)
        size = disk_bytes(data)
        require(w.c['disk_limit_bytes'] is None or size <= w.c['disk_limit_bytes'], 'end-state disk limit exceeded')
        checks = check_queries(w, responses, truth) if phase == 'query' else {'passed': True, 'affected_rows_checked': len(w.row_map)}
    finally:
        s.close()
        save(directory/'responses.json', responses)
    restarted = verify_restart(make_session, w, data, directory/'restart-validation')
    return {'metrics': metrics, 'end_allocated_data_bytes': size, 'correctness': checks, 'restart_contents': restarted,
            'timings_s': {'startup': startup_s, 'preparation': preparation_s, 'measurement': seconds, 'finalization': finalization_s}}


def crash_check(make_session, w, directory):
    directory.mkdir()
    data = directory/'data'
    s = make_session(data, directory/'before-kill')
    try:
        s.start()
        s.budget(w.c['preparation_timeout_s'])
        load(s, w)
        s.request('BEGIN;')
        s.request("UPDATE docs SET category='uncommitted' WHERE id=1;")
        s.finish(crash=True)
    finally:
        s.close()
    return verify_restart(make_session, w, data, directory/'after-kill')


def compile_helpers(out):
    commands = [
        ['cc', '-O2', '-static', '-Wall', '-Wextra', '-Werror', str(ROOT/'tests/perf_supervisor.c'), '-o', str(out/'supervisor')],
        ['g++', '-std=c++17', '-O2', '-ffp-contract=off', '-fno-fast-math', '-Wall', '-Wextra', '-Werror',
         str(ROOT/'tests/perf_oracle.cpp'), '-o', str(out/'oracle')],
    ]
    for i, command in enumerate(commands):
        p = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        (out/f'compile-{i}.log').write_text(p.stdout)
        require(p.returncode == 0, 'helper compilation failed; see compile log')
    return commands


def run(args):
    c = strict_json(Path(args.config).read_text())
    validate_config(c)
    out = Path(args.output).resolve()
    require(out.is_relative_to(ROOT) and out != ROOT, 'output must be a new directory inside this checkout')
    out.mkdir(parents=True, exist_ok=False)
    st = out.stat()
    filesystem_device = f'{os.major(st.st_dev)}:{os.minor(st.st_dev)}'
    device = c['io_device'] or filesystem_device
    report = {'schema': 'minivectordb-local-performance-v1',
              'started_at': datetime.now(timezone(timedelta(hours=8))).isoformat(),
              'status': 'RUNNING', 'sources': SOURCES, 'config': c, 'data_device': device,
              'filesystem_device': filesystem_device,
              'limitations': LIMITATIONS, 'rounds': [], 'crash_checks': {}, 'comparison': None}
    save(out/'report.json', report)
    try:
        if not c['io_device']:
            device = resolve_io_device(filesystem_device)
        require(Path('/sys/dev/block', device).exists(), 'configured block device does not exist')
        report['data_device'] = device
        docker = Docker(args.docker)
        images = {'candidate': docker.identity(args.image)}
        if args.baseline_image:
            images['baseline'] = docker.identity(args.baseline_image)
        commands = compile_helpers(out)
        w = Workload(c)
        w.oracle_input(out/'oracle-input.bin')
        # Plan and identities are fixed before any timed database run.
        paths = [*sorted((ROOT/'src').glob('*.*')), ROOT/'Makefile', ROOT/'Dockerfile',
                 ROOT/'tests/local_performance.py', ROOT/'tests/perf_oracle.cpp', ROOT/'tests/perf_supervisor.c',
                 ROOT/'tests/local_performance_config.json', *sorted((ROOT/'protocol_check').glob('*.py')),
                 ROOT/'protocol_check/config.json', ROOT/'mysqltest/manifest.json', ROOT/'STDIO_PROTOCOL.md']
        plan = {'config': c, 'images': images, 'filesystem_device': filesystem_device, 'io_device': device,
                'device_selection': 'explicit configuration' if c['io_device'] else 'filesystem st_dev with sysfs partition-to-disk resolution',
                'round_order': [['baseline', 'candidate'], ['candidate', 'baseline'], ['baseline', 'candidate']]
                if 'baseline' in images else [['candidate']]*3,
                'compile_commands': commands, 'sha256': {str(p.relative_to(ROOT)): sha(p) for p in paths},
                'supervisor_sha256': sha(out/'supervisor'), 'oracle_sha256': sha(out/'oracle'),
                'workload_sha256': sha(out/'oracle-input.bin'), 'actual_filtered_rows': w.keep_count,
                'provenance': 'Image IDs are immutable. Working source hashes are recorded, but do not by themselves establish image/source correspondence.',
                'unknown_official_inputs': ['generator', 'baseline', 'hardware', 'performance_limits', 'cold_cache', 'warmup', 'phase_container_layout'],
                'sources': SOURCES, 'limitations': LIMITATIONS}
        save(out/'plan.json', plan)
        with (out/'truth.json').open('w') as f, (out/'oracle.log').open('w') as log:
            p = subprocess.run([str(out/'oracle'), str(out/'oracle-input.bin')], stdout=f, stderr=log)
        require(p.returncode == 0, 'independent truth generation failed')
        truth = strict_json((out/'truth.json').read_text())
        require(len(truth) == c['queries'], 'oracle omitted queries')
        report['truth_sha256'] = sha(out/'truth.json')
        report['images'] = images
        print('Full exhaustive truth ready; starting three complete local rounds.', flush=True)
        old_affinity = os.sched_getaffinity(0)
        try:
            if c['driver_cpu']:
                os.sched_setaffinity(0, set(c['driver_cpu']))
            for rnd, order in enumerate(plan['round_order']):
                for label in order:
                    record = {'round': rnd+1, 'label': label, 'image': images[label]['image_id'], 'status': 'RUNNING', 'phases': {}}
                    report['rounds'].append(record)
                    save(out/'report.json', report)
                    def make_session(data, logs):
                        return Session(docker, images[label], out/'supervisor', c, data, logs, device)
                    try:
                        for phase in ('write', 'query'):
                            directory = out/f'{label}-round-{rnd+1}-{phase}'
                            record['phases'][phase] = measured_phase(make_session, w, truth, phase, directory)
                            save(out/'report.json', report)
                        record['metrics'] = {p: r['metrics'] for p, r in record['phases'].items()}
                        record['status'] = 'LOCAL_VALID'
                    except Exception as e:
                        record['status'] = 'INVALID'
                        record['error'] = f'{type(e).__name__}: {e}'
                    save(out/'report.json', report)
                    print(label, 'round', rnd+1, record['status'], record.get('metrics', record.get('error')), flush=True)
            for label in images:
                def make_session(data, logs):
                    return Session(docker, images[label], out/'supervisor', c, data, logs, device)
                try:
                    report['crash_checks'][label] = crash_check(make_session, w, out/f'{label}-crash-validation')
                except Exception as e:
                    report['crash_checks'][label] = {'passed': False, 'error': f'{type(e).__name__}: {e}'}
                save(out/'report.json', report)
        finally:
            os.sched_setaffinity(0, old_affinity)
        report['comparison'] = compare(report['rounds'])
        valid = all(r['status'] == 'LOCAL_VALID' for r in report['rounds']) and all(x['passed'] for x in report['crash_checks'].values())
        if not valid:
            report['comparison'] = {'status': 'INVALID', 'local_E': None, 'reason': 'Any round or persistence failure invalidates the entire experiment.'}
        report['status'] = 'LOCAL_VALID' if valid else 'INVALID'
    except (Exception, KeyboardInterrupt) as e:
        report['status'] = 'INTERRUPTED' if isinstance(e, KeyboardInterrupt) else 'INFRASTRUCTURE_ERROR'
        report['error'] = f'{type(e).__name__}: {e}'
        for record in report['rounds']:
            if record['status'] == 'RUNNING':
                record['status'] = 'INVALID'
                record['error'] = report['error']
    report['finished_at'] = datetime.now(timezone(timedelta(hours=8))).isoformat()
    save(out/'report.json', report)
    print(report['status'], out/'report.json', flush=True)
    return 0 if report['status'] == 'LOCAL_VALID' else 1


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--image', required=True, help='candidate production Docker image; never pulled automatically')
    p.add_argument('--baseline-image', help='optional local reference image, NOT the official baseline')
    p.add_argument('--config', default=str(ROOT/'tests/local_performance_config.json'))
    p.add_argument('--output', required=True, help='fresh output directory inside this checkout')
    p.add_argument('--docker', default=shutil.which('docker') or '/home/wangzhengzhuo/.local/bin/docker')
    args = p.parse_args()
    try:
        return run(args)
    except (Failure, ValueError, OSError) as e:
        print(f'Cannot start: {e}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
