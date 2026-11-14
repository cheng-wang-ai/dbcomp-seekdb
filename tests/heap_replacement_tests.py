#!/usr/bin/env python3
"""Top-K replacement stress against an ordered-binary64 full-sort oracle."""
import argparse
import json
import math
import struct

from run_tests import Runner


def case(dim):
    def test(session, runner):
        session.ok(f'CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), v VECTOR({dim}));')
        rows = []
        for i in range(2053):
            # Distances decrease in PK traversal order, with three-way ties.
            # Extreme signed keys and reverse insertion expose tie/scan errors.
            pk = -(2**63) + i if i < 1024 else 2**63 - 2053 + i
            v = [float((2053 - i) // 3)] + [0.0] * (dim - 1)
            rows.append((pk, 'other' if i % 4 == 0 else 'keep', v))
        insertion_order = list(reversed(rows))
        for start in range(0, len(rows), 64):
            batch = insertion_order[start:start + 64]
            values = [f"({pk},'{cat}','{json.dumps(v)}')" for pk, cat, v in batch]
            session.ok('INSERT INTO t VALUES ' + ','.join(values) + ';')
        session.ok('CREATE VECTOR INDEX vi ON t(v);')
        for q in [[0.0] * dim, [1.0] * dim]:
            for where, predicate in [('', lambda row: True),
                                     (" WHERE category='keep'", lambda row: row[1] == 'keep'),
                                     (" WHERE category='keep' AND id<0", lambda row: row[1] == 'keep' and row[0] < 0)]:
                expected = []
                for row in rows:
                    if predicate(row):
                        squared = 0.0
                        for x, y in zip(row[2], q):
                            difference = x - y
                            squared += difference * difference
                        expected.append([row[0], math.sqrt(squared)])
                expected.sort(key=lambda row: (row[1], row[0]))
                for k in [1, 2, 3, 10, 42, 43, 63, 64, 65, 257, 4096]:
                    sql = f"SELECT id,L2_DISTANCE(v,'{json.dumps(q)}') AS d FROM t{where} ORDER BY d LIMIT {k};"
                    for mode in ['exact', 'ann']:
                        actual = session.ok(sql, mode=mode)['rows']
                        want = expected[:k]
                        assert [r[0] for r in actual] == [r[0] for r in want], (dim, k, where, mode)
                        assert [struct.pack('d', r[1]) for r in actual] == [struct.pack('d', r[1]) for r in want], (dim, k, where, mode)
    return test


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', default='build/minivectordb')
    parser.add_argument('--work-dir', required=True)
    args = parser.parse_args()
    runner = Runner(args.binary, args.work_dir)
    for dim in [8, 32, 128]:
        runner.run(f'heap_replacement_dim_{dim}', case(dim))
    passed = all(r['status'] == 'PASS' for r in runner.results)
    (runner.work_root / 'summary.json').write_text(json.dumps({'passed': passed, 'tests': runner.results}, indent=2) + '\n')
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
