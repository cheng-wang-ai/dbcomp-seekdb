#!/usr/bin/env python3
"""Deterministic filtered ANN recall regression, independent Python truth.

Uses only JSONL SQL. Fresh work directory is required; transcripts are retained.
Run: python3 tests/ann_filter_adversarial_tests.py --binary PATH --work-dir PATH
This is functional regression evidence, not an official score or performance run.
"""
import argparse
import json
import math
from pathlib import Path
import random
import struct
from ann_tests import CleanSession


def f32(value):
    return struct.unpack('<f', struct.pack('<f', value))[0]


def vector(values):
    return '[' + ','.join(format(x, '.9g') for x in values) + ']'


def run(binary, work, seed, near):
    work.mkdir(parents=True, exist_ok=False)
    rng = random.Random(seed)
    centers = []
    for c in range(64):
        values = [rng.gauss(0, 1) for _ in range(32)]
        norm = math.sqrt(sum(x*x for x in values))
        centers.append([x * (.03 if c < near else 10) / norm for x in values])
    rows = {}
    for c, center in enumerate(centers):
        for j in range(8 if c < near else 100):
            scale = .03 if j == 0 and c >= near else 1
            values = [f32(x*scale+rng.gauss(0, .002 if c < near else .01)) for x in center]
            rows[len(rows)-500] = (values, c % 4)
    session = CleanSession(binary, work/'db', work/'stderr.log')
    transcript = (work/'transcript.jsonl').open('x')
    session.start()

    def execute(sql, mode='exact'):
        transcript.write(json.dumps({'sql': sql, 'mode': mode})+'\n');transcript.flush()
        response = session.request(sql, mode)
        transcript.write(json.dumps(response)+'\n');transcript.flush()
        assert response.get('ok'), response
        return response.get('rows')

    results = []
    try:
        execute('CREATE TABLE t (id BIGINT PRIMARY KEY, v VECTOR(32), g BIGINT);')
        items = list(rows.items())
        for start in range(0, len(items), 100):
            execute('INSERT INTO t VALUES '+','.join(f"({i},'{vector(v)}',{g})" for i,(v,g) in items[start:start+100])+';')
        execute('CREATE VECTOR INDEX ix ON t(v);')
        base = f"SELECT id,L2_DISTANCE(v,'{vector([0.0]*32)}') AS dist FROM t"
        for _ in range(40):
            execute(base+' ORDER BY dist LIMIT 10;', 'ann')
        execute('BEGIN;')
        for j in range(64-near):
            pk = near*8+j*100-500
            execute(f'UPDATE t SET g = 4 WHERE id = {pk};')
            rows[pk] = (rows[pk][0], 4)
        execute('COMMIT;')
        filtered = base+' WHERE id >= 50 AND g < 4 ORDER BY dist LIMIT '
        # Rebuild amortization requires64 table scans after mutation.128
        # queries cover compact deferral and the filtered eligible-row count.
        for _ in range(128):
            execute(filtered+'10;', 'ann')
        truth = sorted((math.sqrt(sum(x*x for x in v)), i) for i,(v,g) in rows.items() if i >= 50 and g < 4)
        for k in (1, 5, 10, 20, 30, 50, 100):
            expected = [i for _,i in truth[:k]]
            exact = execute(filtered+str(k)+';')
            actual = execute(filtered+str(k)+';', 'ann')
            assert [row[0] for row in exact] == expected, 'exact/Python mismatch'
            actual_ids = [row[0] for row in actual]
            assert len(actual_ids) == k and len(set(actual_ids)) == k
            assert all(i in rows and i >= 50 and rows[i][1] < 4 for i in actual_ids)
            recall = len(set(expected)&set(actual_ids))/k
            results.append({'k': k, 'recall': recall})
        (work/'results.json').write_text(json.dumps(results, indent=2)+'\n')
        session.shutdown()
        assert all(x['recall'] >= .95 for x in results), results
    finally:
        session.close()
        transcript.close()
    return {'seed': seed, 'near_groups': near, 'results': results}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--binary', required=True, type=Path)
    parser.add_argument('--work-dir', required=True, type=Path)
    args = parser.parse_args()
    args.work_dir.mkdir(parents=True, exist_ok=False)
    results = [run(args.binary.resolve(), args.work_dir/f'seed-{seed}', seed, near) for seed,near in ((803,4),(804,8))]
    (args.work_dir/'report.json').write_text(json.dumps(results, indent=2)+'\n')
    print('PASS: two mutated filtered ANN families;14 Python-verified recall checks')

if __name__ == '__main__':
    main()
