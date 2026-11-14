#!/usr/bin/env python3
"""Independent exact oracle for selective scalar-range posting spans."""
import argparse
import json
import math
import operator
import random
import struct
import subprocess
from pathlib import Path
from run_tests import Runner


def range_oracle(session, runner):
    dim = 32
    labels = ['', 'a', 'aa', 'b', 'z', '\x7f', '\x80', '\u07ff', '\u0800',
              'é', '中', '甲', '\ud7ff', '\ue000', '\uffff', '\U00010000', '😀', '\U0010ffff']
    data = {}
    rng = random.Random(20261113)
    session.ok('CREATE TABLE t (id BIGINT PRIMARY KEY, score BIGINT, label VARCHAR(16), grp BIGINT, v VECTOR(32));')
    for i in range(2048):
        pk = i - 1024
        score = ((i * 73) % 128) - 64
        if i == 0: score = -(1 << 63)
        if i == 1: score = (1 << 63) - 1
        vector = [rng.randrange(-8, 9) / 8 for _ in range(dim)]
        if i % 11 == 0: vector = [0.25] * dim
        data[pk] = [score, labels[(i * 17) % len(labels)], i % 7, vector]
    for start in range(-1024, 1024, 64):
        values = []
        for pk in range(start, start + 64):
            score, label, group, vector = data[pk]
            values.append(f"({pk},{score},'{label}',{group},'[{','.join(map(str, vector))}]')")
        session.ok('INSERT INTO t VALUES ' + ','.join(values) + ';')
    session.ok('CREATE VECTOR INDEX vi ON t(v);')
    conditions = []
    for token, op in [('<', operator.lt), ('<=', operator.le), ('>', operator.gt), ('>=', operator.ge)]:
        for pivot in [-(1 << 63), -64, -63, -60, -48, -32, 0, 48, 60, 63, (1 << 63) - 1]:
            conditions.append((f'score{token}{pivot}', lambda pk, row, op=op, pivot=pivot: op(row[0], pivot)))
        for pivot in ['', 'a', 'aa', 'ab', '\U00010000', '\U0010ffff']:
            conditions.append((f"label{token}'{pivot}'", lambda pk, row, op=op, pivot=pivot: op(row[1], pivot)))
    conditions += [
        ('grp=3 AND score<-60', lambda pk, r: r[2] == 3 and r[0] < -60),
        ('score<-60 AND grp=3', lambda pk, r: r[0] < -60 and r[2] == 3),
        ('grp=3 AND score<32', lambda pk, r: r[2] == 3 and r[0] < 32),
        ('score<-48 AND score>=-60', lambda pk, r: -60 <= r[0] < -48),
        ('score<-60 AND score>60', lambda pk, r: False),
        ('score<-60 AND score<-60', lambda pk, r: r[0] < -60),
        ("label<'b' AND score>60", lambda pk, r: r[1] < 'b' and r[0] > 60),
        ("label<'b' AND label!='a'", lambda pk, r: r[1] < 'b' and r[1] != 'a'),
        ('id<-1000', lambda pk, r: pk < -1000),
    ]

    # Middle intervals exercise two individually broad bounds, all open/closed
    # combinations, reversed input order, and empty intersections. The oracle
    # evaluates the original conjunction directly, independently of postings.
    for low, high in [(-64, -63), (-5, 5), (0, 0), (1, 0), (62, 63),
                      (-(1 << 63), -(1 << 63)), ((1 << 63) - 1, (1 << 63) - 1)]:
        for lower, lop in [('>', operator.gt), ('>=', operator.ge)]:
            for upper, uop in [('<', operator.lt), ('<=', operator.le)]:
                predicate = lambda pk, r, lop=lop, uop=uop, low=low, high=high: lop(r[0], low) and uop(r[0], high)
                conditions.append((f'score{lower}{low} AND score{upper}{high}', predicate))
                conditions.append((f'score{upper}{high} AND score{lower}{low}', predicate))
    for low, high in [('a', 'b'), ('é', '甲'), ('\ud7ff', '\ue000'), ('😀', '😀'), ('z', 'a')]:
        for lower, lop in [('>', operator.gt), ('>=', operator.ge)]:
            for upper, uop in [('<', operator.lt), ('<=', operator.le)]:
                conditions.append((f"label{lower}'{low}' AND label{upper}'{high}'", lambda pk, r, lop=lop, uop=uop, low=low, high=high: lop(r[1], low) and uop(r[1], high)))
    conditions += [
        ('score>=-6 AND score>=-5 AND score<6 AND score<5', lambda pk, r: -5 <= r[0] < 5),
        ('score>=-5 AND score<5 AND score!=0', lambda pk, r: -5 <= r[0] < 5 and r[0] != 0),
        ('score>=-5 AND score<5 AND grp=3', lambda pk, r: -5 <= r[0] < 5 and r[2] == 3),
        ('score>=-5 AND score<5 AND grp>2 AND grp<=4', lambda pk, r: -5 <= r[0] < 5 and 2 < r[2] <= 4),
        ("label>='a' AND label<'b' AND label!='aa'", lambda pk, r: 'a' <= r[1] < 'b' and r[1] != 'aa'),
    ]

    def verify(full):
        query = [0.25] * dim
        for where, predicate in conditions if full else conditions[::7]:
            expected = []
            for pk, row in data.items():
                if predicate(pk, row):
                    total = 0.0
                    for a, b in zip(row[3], query):
                        difference = a - b
                        total += difference * difference
                    expected.append([pk, math.sqrt(total), row[0], row[1]])
            expected.sort(key=lambda r: (r[1], r[0]))
            for k in ([1, 10, 65, 3000] if full else [10]):
                sql = f"SELECT id,L2_DISTANCE(v,'[{','.join(map(str, query))}]') AS d,score,label FROM t WHERE {where} ORDER BY d LIMIT {k};"
                for mode in ['exact', 'ann']:
                    actual = session.ok(sql, mode=mode)['rows']
                    want = expected[:k]
                    assert actual == want, (where, k, mode)
                    assert [struct.pack('d', r[1]) for r in actual] == [struct.pack('d', r[1]) for r in want]

    verify(True)
    session.ok("UPDATE t SET score=62,label='a' WHERE id=-100;")
    data[-100][:2] = [62, 'a']
    session.ok('DELETE FROM t WHERE id=7;')
    del data[7]
    verify(False)
    session.ok('BEGIN;')
    old = data[0][:2]
    session.ok("UPDATE t SET score=-62,label='😀' WHERE id=0;")
    data[0][:2] = [-62, '😀']
    verify(False)
    session.ok('ROLLBACK;')
    data[0][:2] = old
    verify(False)
    session.kill()
    session.start()
    verify(True)


def candidate_counts(helper, work):
    work.mkdir()
    setup = ['CREATE TABLE t (id BIGINT PRIMARY KEY, s BIGINT, label VARCHAR(8), v VECTOR(2));']
    for start in range(0, 1000, 100):
        setup.append('INSERT INTO t VALUES ' + ','.join(f"({i},{i % 100},'{i % 100:03d}','[1,0]')" for i in range(start, start + 100)) + ';')
    filters = ['s<10', 's<=9', 's>=90', 's>89', 's<-1', 's>99', 's<50',
               "label<'010'", "label>='090'", "label<'010' AND s>=5", 's=7 AND s<50', 's=7 AND s<0']
    expected = [(100, 0), (100, 0), (100, 0), (100, 0), (0, 0), (0, 0),
                (1000, 1000), (100, 0), (100, 0), (100, 0), (10, 0), (0, 0)]
    filters += ['s>=45 AND s<55', 's<55 AND s>=45',
                's>45 AND s<=55', 's>=45 AND s<=55', 's>45 AND s<55',
                's>=55 AND s<45', 's>=50 AND s<50', 's>=50 AND s<=50',
                's>50 AND s<=50', 's>=40 AND s>=45 AND s<60 AND s<55',
                's>=45 AND s<55 AND s!=50', 's=50 AND s>=45 AND s<55',
                's=7 AND s>=45 AND s<55',
                "label>='045' AND label<'055'", "label>='055' AND label<'045'",
                "s>=40 AND s<60 AND label>='045' AND label<'050'",
                's>=10 AND s<90']
    expected += [(100,0), (100,0), (100,0), (110,0), (90,0),
                 (0,0), (0,0), (10,0), (0,0), (100,0), (100,0),
                 (10,0), (10,0), (100,0), (0,0), (50,0), (1000,1000)]
    queries = [f"SELECT id,L2_DISTANCE(v,'[0,0]') AS d FROM t WHERE {where} ORDER BY d LIMIT 10;" for where in filters]
    p = subprocess.run([str(Path(helper).resolve()), str(work / 'data')], input='\n'.join(setup + queries) + '\n', text=True, capture_output=True, timeout=120)
    (work / 'helper.log').write_text(p.stdout + p.stderr)
    assert p.returncode == 0, p.stderr
    steps = [dict(part.split('=', 1) for part in line.split()[2:]) for line in p.stdout.splitlines() if line.startswith('STEP ')]
    previous = steps[len(setup) - 1]
    for where, step, want in zip(filters, steps[len(setup):], expected):
        got = tuple(int(step[key]) - int(previous[key]) for key in ['CANDIDATES', 'FULL'])
        assert got == want, (where, got, want)
        assert int(step['compact']) <= 16 * 1024 * 1024
        previous = step
    assert len(steps) == len(setup) + len(queries)
    return {'passed': True, 'cases': len(queries), 'candidate_and_full_counts': expected}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', default='build/minivectordb')
    parser.add_argument('--work-dir', required=True)
    parser.add_argument('--counter-helper')
    args = parser.parse_args()
    runner = Runner(args.binary, args.work_dir)
    runner.run('range_oracle', range_oracle)
    passed = all(t['status'] == 'PASS' for t in runner.results)
    counts = candidate_counts(args.counter_helper, runner.work_root / 'counts') if args.counter_helper else None
    (runner.work_root / 'summary.json').write_text(json.dumps({'passed': passed, 'tests': runner.results, 'counts': counts}, indent=2) + '\n')
    raise SystemExit(0 if passed else 1)
