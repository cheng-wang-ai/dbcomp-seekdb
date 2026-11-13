#!/usr/bin/env python3
"""Unfiltered post-rebuild ANN cap regression with independent Python truth.

The test uses SQL/JSONL only, with no production counters or expected ID fixture.
A fresh work directory preserves requests, responses, and all measured recalls.
"""
import argparse
import json
import math
from pathlib import Path
import random
import re
import subprocess
from ann_tests import CleanSession, clean_env
from ann_filter_adversarial_tests import f32, vector


def run(binary, work, counter_helper=None):
    work.mkdir(parents=True, exist_ok=False)
    rng = random.Random(803)
    centers = []
    for c in range(64):
        values = [rng.gauss(0, 1) for _ in range(32)]
        norm = math.sqrt(sum(x*x for x in values))
        centers.append([x*(.03 if c < 4 else 10)/norm for x in values])
    rows = {}
    for c, center in enumerate(centers):
        for j in range(8 if c < 4 else 100):
            scale = .03 if j == 0 and c >= 4 else 1
            values = [f32(x*scale+rng.gauss(0, .002 if c < 4 else .01)) for x in center]
            rows[len(rows)-500] = (values, c % 4)
    session = CleanSession(binary, work/'db', work/'stderr.log')
    transcript = (work/'transcript.jsonl').open('x')
    session.start()
    helper_lines = []

    def execute(sql, mode='exact'):
        cap_query = mode == 'ann' and sql.endswith('LIMIT 100;')
        if cap_query:
            helper_lines.append('#state')
        helper_lines.append(('A ' if mode == 'ann' else 'E ') + sql)
        if cap_query:
            helper_lines.append('#state')
        transcript.write(json.dumps({'sql': sql, 'mode': mode})+'\n');transcript.flush()
        response = session.request(sql, mode)
        transcript.write(json.dumps(response)+'\n');transcript.flush()
        assert response.get('ok'), response
        return response.get('rows')

    results = []
    try:
        execute('CREATE TABLE t(id BIGINT PRIMARY KEY,v VECTOR(32),g BIGINT);')
        items = list(rows.items())
        for start in range(0, len(items), 100):
            execute('INSERT INTO t VALUES '+','.join(f"({i},'{vector(v)}',{g})" for i,(v,g) in items[start:start+100])+';')
        execute('CREATE VECTOR INDEX ix ON t(v);')
        base = f"SELECT id,L2_DISTANCE(v,'{vector([0.0]*32)}') AS dist FROM t ORDER BY dist LIMIT "
        for _ in range(128):
            execute(base+'10;', 'ann')
        execute('DELETE FROM t WHERE id < -480;')
        rows = {i: row for i,row in rows.items() if i >= -480}
        execute(f"INSERT INTO t VALUES(-499,'{vector([0.0]*32)}',3);")
        rows[-499] = ([0.0]*32, 3)
        # Exercise rebuilt ANN rather than the amortization exact fallback.
        for _ in range(128):
            execute(base+'10;', 'ann')
        truth = sorted((math.sqrt(sum(x*x for x in v)), i) for i,(v,g) in rows.items())
        for k in (1, 5, 10, 20, 30, 50, 100):
            expected = [i for _,i in truth[:k]]
            exact = execute(base+str(k)+';')
            actual = execute(base+str(k)+';', 'ann')
            assert [row[0] for row in exact] == expected, 'exact/Python mismatch'
            actual_ids = [row[0] for row in actual]
            assert len(actual_ids) == k and len(set(actual_ids)) == k
            assert all(i in rows for i in actual_ids), 'deleted row reappeared'
            results.append({'k': k, 'recall': len(set(expected)&set(actual_ids))/k})
        (work/'results.json').write_text(json.dumps(results, indent=2)+'\n')
        session.shutdown()
        (work/'counter-input.txt').write_text('\n'.join(helper_lines)+'\n')
        if counter_helper is not None:
            helper_db = work/'counter-db'
            helper_db.mkdir()
            completed = subprocess.run([str(counter_helper), str(helper_db)],
                                       input='\n'.join(helper_lines)+'\n', text=True,
                                       capture_output=True, env=clean_env(), timeout=60)
            (work/'counter-output.txt').write_text(completed.stdout)
            (work/'counter-stderr.txt').write_text(completed.stderr)
            assert completed.returncode == 0, completed.stderr
            states = [dict((key, int(value)) for key,value in re.findall(r'(\w+)=(\d+)', line))
                      for line in completed.stdout.splitlines() if line.startswith('STATE ')]
            assert len(states) >= 2, 'missing counter states'
            before, after = states[:2]
            route = {'proactive_truncations': after['proactive_truncations']-before['proactive_truncations'],
                     'fallbacks': after['fallbacks']-before['fallbacks'],
                     'nprobe_last': after['nprobe_last']}
            (work/'counter-route.json').write_text(json.dumps(route, indent=2)+'\n')
            assert route['proactive_truncations'] == 1, route
            assert route['fallbacks'] == 1, route
        assert all(item['recall'] >= .95 for item in results), results
    finally:
        session.close()
        transcript.close()
    print('PASS: unfiltered post-mutation ANN;7 Python-verified recall checks')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--binary', required=True, type=Path)
    parser.add_argument('--work-dir', required=True, type=Path)
    parser.add_argument('--counter-helper', type=Path, help='optional source-bound ANN counter helper')
    args = parser.parse_args()
    run(args.binary.resolve(), args.work_dir, args.counter_helper.resolve() if args.counter_helper else None)

if __name__ == '__main__':
    main()
