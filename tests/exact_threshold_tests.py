#!/usr/bin/env python3
"""Independent ordered-binary64 oracle for threshold screening and its fallbacks."""
import argparse
import json
import math
import random
import struct
from run_tests import Runner


def f32(x):
    return struct.unpack('f', struct.pack('f', x))[0]


def literal(v):
    return '[' + ','.join(format(x, '.9g') for x in v) + ']'


def case(dim):
    def test(session, runner):
        rng = random.Random(1311 + dim)
        session.ok(f'CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), v VECTOR({dim}));')
        data = {}
        # Odd cardinality and alternating equality postings cover distinct
        # scan shapes. Insert order differs from signed-PK scan order.
        for i in range(257, 0, -1):
            v = [f32(rng.uniform(-2, 2)) for _ in range(dim)]
            if i % 5 == 0:
                v = [f32(1e-30)] * dim
            elif i % 5 == 1:
                v = [f32(1e30)] * dim
            elif i % 5 == 2:
                v = [1.0] * dim
            pk = i - 129
            category = 'keep' if i % 2 else 'other'
            data[pk] = (category, v)
            session.ok(f"INSERT INTO t VALUES ({pk},'{category}','{literal(v)}');")
        session.ok('CREATE VECTOR INDEX vi ON t(v);')

        def verify():
            queries = [[0.0] * dim, [1.0] * dim,
                       [f32(rng.uniform(-1, 1)) for _ in range(dim)]]
            filters = [('', lambda pk, row: True),
                       (" WHERE category='keep'", lambda pk, row: row[0] == 'keep'),
                       (" WHERE category='keep' AND id>0", lambda pk, row: row[0] == 'keep' and pk > 0)]
            for q in queries:
                for where, predicate in filters:
                    expected = []
                    for pk, row in data.items():
                        if not predicate(pk, row):
                            continue
                        squared = 0.0
                        for x, y in zip(row[1], q):
                            d = x - y
                            squared += d * d
                        expected.append([pk, math.sqrt(squared)])
                    expected.sort(key=lambda r: (r[1], r[0]))
                    for k in [1, 2, 10, 64, 65, 300]:
                        sql = f"SELECT id,L2_DISTANCE(v,'{literal(q)}') AS d FROM t{where} ORDER BY d LIMIT {k};"
                        for mode in ['exact', 'ann']:
                            actual = session.ok(sql, mode=mode)['rows']
                            want = expected[:k]
                            assert [r[0] for r in actual] == [r[0] for r in want], (dim, k, where, mode)
                            assert [struct.pack('d', r[1]) for r in actual] == [struct.pack('d', r[1]) for r in want], (dim, k, where, mode)

        verify()
        session.ok('DELETE FROM t WHERE id=0;')
        del data[0]
        session.ok('BEGIN;')
        verify()  # Explicit transactions bypass the compact threshold path.
        session.ok('ROLLBACK;')
        session.kill()
        session.start()
        verify()
    test.__name__ = f'exact_threshold_dim_{dim}'
    return test


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', default='build/minivectordb')
    parser.add_argument('--work-dir', required=True)
    args = parser.parse_args()
    runner = Runner(args.binary, args.work_dir)
    for dim in [31, 32, 33, 127, 128, 129, 256]:
        test = case(dim)
        runner.run(test.__name__, test)
    passed = all(r['status'] == 'PASS' for r in runner.results)
    (runner.work_root / 'summary.json').write_text(json.dumps({'passed': passed, 'tests': runner.results}, indent=2) + '\n')
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
