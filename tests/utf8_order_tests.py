#!/usr/bin/env python3
"""Unicode code-point oracle for scalar ordering and vector range filters."""
import argparse
import json
import operator
from run_tests import Runner


def unicode_order(session, runner):
    texts = ['', 'a', 'aa', '\x7f', '\x80', '\u07ff', '\u0800', '\ud7ff',
             '\ue000', '\uffff', '\U00010000', '\U0010ffff', '中文', 'é',
             'e\u0301', '😀', '前缀' * 32 + 'a', '前缀' * 32 + 'b']
    data = {i - 768: texts[i % len(texts)] for i in range(1536)}
    session.ok('CREATE TABLE t (id BIGINT PRIMARY KEY, label VARCHAR(128), v VECTOR(32));')
    vector = '[' + ','.join(['1'] * 32) + ']'
    for start in range(-768, 768, 64):
        rows = [f"({pk},'{data[pk]}','{vector}')" for pk in range(start, start + 64)]
        session.ok('INSERT INTO t VALUES ' + ','.join(rows) + ';')
    session.ok('CREATE VECTOR INDEX vi ON t(v);')

    def verify():
        for direction in ['ASC', 'DESC']:
            # Stable Python ordering preserves ascending signed-PK ties.
            expected = sorted(sorted(data), key=lambda pk: data[pk], reverse=direction == 'DESC')
            actual = session.ok(f'SELECT id,label FROM t ORDER BY label {direction};')['rows']
            assert actual == [[pk, data[pk]] for pk in expected]
        for token, op in [('=', operator.eq), ('!=', operator.ne), ('<', operator.lt),
                          ('<=', operator.le), ('>', operator.gt), ('>=', operator.ge)]:
            for pivot in texts:
                want = sorted(pk for pk, text in data.items() if op(text, pivot))
                scalar = session.ok(f"SELECT id FROM t WHERE label{token}'{pivot}' ORDER BY id;")['rows']
                assert scalar == [[pk] for pk in want], (token, pivot)
                for mode in ['exact', 'ann']:
                    # Equal distances isolate predicate and signed-PK semantics.
                    actual = session.ok(f"SELECT id,L2_DISTANCE(v,'{vector}') AS d FROM t WHERE label{token}'{pivot}' ORDER BY d LIMIT 10;", mode=mode)['rows']
                    assert actual == [[pk, 0.0] for pk in want[:10]], (token, pivot, mode)

    verify()
    session.ok('BEGIN;')
    session.ok("UPDATE t SET label='修改' WHERE id=0;")
    original = data[0]
    data[0] = '修改'
    verify()
    session.ok('ROLLBACK;')
    data[0] = original
    session.kill()
    session.start()
    verify()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', default='build/minivectordb')
    parser.add_argument('--work-dir', required=True)
    args = parser.parse_args()
    runner = Runner(args.binary, args.work_dir)
    runner.run('unicode_order', unicode_order)
    passed = all(t['status'] == 'PASS' for t in runner.results)
    (runner.work_root / 'summary.json').write_text(json.dumps({'passed': passed, 'tests': runner.results}, indent=2) + '\n')
    raise SystemExit(0 if passed else 1)
