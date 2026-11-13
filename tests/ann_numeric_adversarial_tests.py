#!/usr/bin/env python3
"""Deterministic ANN numerical-bound regressions with independent Python truth.

Fresh work directory required. Optional v5 exact replay and source-bound counter
helper provide independent corroboration and route evidence. This is functional
regression evidence, not official environment, score, or performance evidence.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import random
import subprocess

from ann_tests import CleanSession, clean_env, parse_fields
from ann_filter_adversarial_tests import f32, vector


CASES = ((1, 32, 1.0), (8, 32, 1.0), (9, 32, 1.0),
         (31, 128, 1.0), (32, 512, 1.0), (33, 2048, 1.0),
         (34, 33, 1e10), (35, 127, 1e-10))
LIMITS = (1, 10, 20)


def ordered_l2(values, query):
    # Do not use sum(): newer Python versions use compensated summation, while
    # the database's authoritative ordering uses sequential binary64 addition.
    total = 0.0
    for value, coordinate in zip(values, query):
        difference = float(value) - float(coordinate)
        total += difference * difference
    return math.sqrt(total)


def dataset(seed, dim, scale):
    rng = random.Random(seed)
    rows = []
    for _ in range(64):
        direction = [rng.gauss(0, 1) for _ in range(dim - 1)]
        norm = math.sqrt(sum(x*x for x in direction))
        center = [f32(x / norm * scale) for x in direction]
        for j in range(16):
            rows.append(center + [f32(scale * (1e-4 + j * 1e-10))])
    return rows


def run_case(binary, work, seed, dim, scale, v5_binary, counter_helper):
    work.mkdir(parents=True, exist_ok=False)
    rows = dataset(seed, dim, scale)
    query = [0.0] * dim
    truth = sorted((ordered_l2(values, query), pk)
                   for pk, values in enumerate(rows))
    setup = [f'CREATE TABLE t(id BIGINT PRIMARY KEY,v VECTOR({dim}));']
    for start in range(0, len(rows), 32):
        setup.append('INSERT INTO t VALUES ' + ','.join(
            f"({pk},'{vector(rows[pk])}')"
            for pk in range(start, min(start + 32, len(rows)))) + ';')
    setup.append('CREATE VECTOR INDEX ix ON t(v);')
    base = (f"SELECT id,L2_DISTANCE(v,'{vector(query)}') AS dist FROM t "
            'ORDER BY dist LIMIT ')
    record = {'seed': seed, 'dimensions': dim, 'scale': scale,
              'row_count': len(rows), 'checks': []}
    helper_lines = ['E ' + sql for sql in setup]
    outputs = {}
    binaries = [('candidate', binary)]
    if v5_binary is not None:
        binaries.append(('v5', v5_binary))
    for label, executable in binaries:
        session = CleanSession(executable, work / (label + '-db'),
                               work / (label + '-stderr.log'))
        with (work / (label + '-transcript.jsonl')).open('x') as transcript:
            def execute(sql, mode='exact'):
                transcript.write(json.dumps({'sql': sql, 'mode': mode}) + '\n')
                transcript.flush()
                response = session.request(sql, mode)
                transcript.write(json.dumps(response) + '\n')
                transcript.flush()
                assert response.get('ok'), response
                return response.get('rows')
            try:
                session.start()
                for sql in setup:
                    execute(sql)
                for k in LIMITS:
                    sql = base + str(k) + ';'
                    modes = ('ann', 'exact') if label == 'candidate' else ('exact',)
                    for mode in modes:
                        outputs[label, mode, k] = execute(sql, mode)
                session.shutdown()
            finally:
                session.close()
    for k in LIMITS:
        expected = [pk for _, pk in truth[:k]]
        exact = outputs['candidate', 'exact', k]
        actual = outputs['candidate', 'ann', k]
        ids = [row[0] for row in actual]
        check = {'k': k, 'expected_ids': expected, 'ann_ids': ids,
                 'exact_ids': [row[0] for row in exact],
                 'recall': len(set(expected).intersection(ids)) / k,
                 'exact_matches_python': [row[0] for row in exact] == expected,
                 'ann_matches_exact': actual == exact}
        check['exact_distances_match_python'] = all(
            math.isclose(row[1], distance, rel_tol=1e-12, abs_tol=1e-30)
            for row, (distance, _) in zip(exact, truth[:k]))
        check['valid_ids'] = (len(ids) == k and len(set(ids)) == k and
                              all(isinstance(pk, int) and 0 <= pk < len(rows)
                                  for pk in ids))
        if v5_binary is not None:
            check['v5_matches_exact'] = outputs['v5', 'exact', k] == exact
        check['passed'] = all(check[name] for name in (
            'exact_matches_python', 'exact_distances_match_python',
            'ann_matches_exact', 'valid_ids',
        )) and check.get('v5_matches_exact', True)
        record['checks'].append(check)
        helper_lines.extend(('#state', 'A ' + base + str(k) + ';', '#state'))
    (work / 'counter-input.txt').write_text('\n'.join(helper_lines) + '\n')
    if counter_helper is not None:
        (work / 'counter-db').mkdir()
        completed = subprocess.run(
            [str(counter_helper), str(work / 'counter-db')],
            input='\n'.join(helper_lines) + '\n', text=True,
            capture_output=True, env=clean_env(), timeout=60)
        (work / 'counter-output.txt').write_text(completed.stdout)
        (work / 'counter-stderr.log').write_text(completed.stderr)
        assert completed.returncode == 0, completed.stderr
        states = [parse_fields(line) for line in completed.stdout.splitlines()
                  if line.startswith('STATE ')]
        # The helper appends an additional terminal STATE; consume only pairs
        # explicitly placed around our ANN queries, never the last two states.
        assert len(states) >= 2 * len(LIMITS), 'missing query counter states'
        for index, check in enumerate(record['checks']):
            before, after = states[2*index:2*index+2]
            check['route'] = {key: after[key] - before[key] for key in (
                'queries', 'fallbacks', 'skipped', 'proactive_truncations',
                'candidates', 'reranks')}
            check['route']['nprobe_last'] = after['nprobe_last']
            check['route']['compact_bytes'] = after['compact']
    (work / 'results.json').write_text(json.dumps(record, indent=2) + '\n')
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', required=True, type=Path)
    parser.add_argument('--work-dir', required=True, type=Path)
    parser.add_argument('--v5-binary', type=Path,
                        help='optional independently rebuilt v5 exact reference')
    parser.add_argument('--counter-helper', type=Path,
                        help='optional source-bound ANN counter executable')
    args = parser.parse_args()
    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=False)
    binary = args.binary.resolve()
    v5 = args.v5_binary.resolve() if args.v5_binary else None
    helper = args.counter_helper.resolve() if args.counter_helper else None
    report = {'binary_sha256': hashlib.sha256(binary.read_bytes()).hexdigest(),
              'cases': []}
    if v5:
        report['v5_sha256'] = hashlib.sha256(v5.read_bytes()).hexdigest()
    if helper:
        report['counter_helper_sha256'] = hashlib.sha256(helper.read_bytes()).hexdigest()
    for seed, dim, scale in CASES:
        record = run_case(binary, work / f'seed-{seed}-d{dim}', seed, dim,
                          scale, v5, helper)
        report['cases'].append(record)
        (work / 'report.json').write_text(json.dumps(report, indent=2) + '\n')
    checks = [check for case in report['cases'] for check in case['checks']]
    failures = sum(not check['passed'] for check in checks)
    report.update(check_count=len(checks), failure_count=failures)
    (work / 'report.json').write_text(json.dumps(report, indent=2) + '\n')
    print(f"{'FAIL' if failures else 'PASS'}: {len(CASES)} numerical ANN families;"
          f'{len(checks)} Python/exact comparisons;{failures} failures', flush=True)
    if failures:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
