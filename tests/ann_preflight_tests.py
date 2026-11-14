#!/usr/bin/env python3
"""Exercise inevitable capped fallback, uncapped sweeps and view invalidation."""
import argparse
import json
import pathlib
import struct

import ann_tests as a
from benchmark_vector import result_distance


def bits(rows):
    return b''.join(struct.pack('<qd', row[0], row[1]) for row in rows)


def run(helper, work, disabled):
    work.mkdir(parents=True, exist_ok=False)
    runner = a.AnnRunner(helper, work, helper, helper)
    centers, data = a.clustered_dataset(10000, 128, 32, 303,
                                       spread=2.0, scale=25.0)
    rows = {r['id']: {'vector': [a.f32(v) for v in r['vector']]}
            for r in data}
    queries = [[a.f32(centers[(j * 7) % 32][i] + .02 * ((j % 3) - 1))
                for i in range(128)] for j in range(16)]
    sqls = [a.topk_sql('t', q, 10) for q in queries]

    def truth(q):
        ranked = sorted((result_distance(row, q), pk)
                        for pk, row in rows.items())[:10]
        return [[pk, d] for d, pk in ranked]

    def check_pair(exact, ann, expected):
        assert bits(exact['rows']) == bits(expected)
        assert bits(ann['rows']) == bits(expected)

    setup = ['E CREATE TABLE t (id BIGINT PRIMARY KEY, category VARCHAR(8), '
             'grp BIGINT, v VECTOR(128));']
    for start in range(0, len(data), 100):
        values = ["(%d,'%s',%d,'%s')" %
                  (r['id'], r['category'], r['grp'], a.vector_text(r['vector']))
                  for r in data[start:start + 100]]
        setup.append('E INSERT INTO t VALUES ' + ','.join(values) + ';')
    setup.append('E CREATE VECTOR INDEX t_v ON t(v);')
    lines = list(setup)
    for sql in sqls:
        lines.extend(['E ' + sql, '#state', 'A ' + sql, '#state'])
    result = runner.helper(work, lines)
    (work / 'routing.log').write_text(result['stdout'] + result['stderr'])
    assert not result['errors'] and len(result['states']) == 33
    steps = result['steps'][-32:]
    triggered = successful = 0
    for i, q in enumerate(queries):
        check_pair(steps[2 * i], steps[2 * i + 1], truth(q))
        before, after = result['states'][2 * i:2 * i + 2]
        delta = lambda key: after.get(key, 0) - before.get(key, 0)
        if delta('preflight_fallbacks'):
            triggered += 1
            assert not disabled
            assert after['mandatory_probes_last'] > 16
            assert after['nprobe_last'] == 0
            assert delta('fallbacks') == delta('proactive_truncations') == 1
            assert delta('candidates') == delta('reranks') == delta('shortlist') == 0
            assert delta('exact_candidates') == 10000
        elif not disabled:
            # These queries also have >16 zero bounds, but their weak
            # boundary disables caps. They must finish the uncapped sweep.
            successful += 1
            assert delta('queries') == 1 and delta('fallbacks') == 0
            assert after['mandatory_probes_last'] > 16
            assert after['nprobe_last'] > 16 and delta('candidates') > 0
    assert triggered == (0 if disabled else 8)
    assert successful == (0 if disabled else 8)

    # A committed mutation invalidates the IVF/compact view; transaction
    # changes bypass it; rollback and a process restart restore exact answers.
    commands = []
    pairs = []

    def add_pair(q):
        pos = len(commands)
        sql = a.topk_sql('t', q, 10)
        commands.extend(['E ' + sql, 'A ' + sql])
        pairs.append((pos, truth(q)))

    commands.append("E UPDATE t SET v='%s' WHERE id=0;" % a.vector_text(queries[0]))
    rows[0]['vector'] = queries[0]
    add_pair(queries[0])
    assert pairs[-1][1][0] == [0, 0.0]
    commands.append('E BEGIN;')
    far = [1000.0] * 128
    commands.append("E UPDATE t SET v='%s' WHERE id=0;" % a.vector_text(far))
    rows[0]['vector'] = far
    add_pair(queries[0])
    assert pairs[-1][1][0][0] != 0
    commands.append('E ROLLBACK;')
    rows[0]['vector'] = queries[0]
    add_pair(queries[0])
    result = runner.helper(work, commands, reuse=True)
    (work / 'mutations.log').write_text(result['stdout'] + result['stderr'])
    assert not result['errors']
    for pos, expected in pairs:
        check_pair(result['steps'][pos], result['steps'][pos + 1], expected)
    commands = []
    pairs = []
    add_pair(queries[0])
    add_pair(queries[1])
    result = runner.helper(work, commands, reuse=True)
    (work / 'restart.log').write_text(result['stdout'] + result['stderr'])
    assert not result['errors']
    for pos, expected in pairs:
        check_pair(result['steps'][pos], result['steps'][pos + 1], expected)
    summary = {'passed': True, 'independent_exact_bit_query_pairs': 21,
               'preflight_queries': triggered, 'uncapped_successes': successful,
               'expected_disabled': disabled,
               'mutation_transaction_rollback_restart': True}
    (work / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary), flush=True)


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--counter-helper', required=True, type=pathlib.Path)
    p.add_argument('--work-dir', required=True, type=pathlib.Path)
    p.add_argument('--expect-disabled', action='store_true')
    args = p.parse_args()
    run(args.counter_helper.resolve(), args.work_dir.resolve(), args.expect_disabled)
