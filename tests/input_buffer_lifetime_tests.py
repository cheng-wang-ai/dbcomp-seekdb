#!/usr/bin/env python3
"""Black-box ownership/recovery checks across large and small JSONL requests."""
import argparse
import json
from run_tests import Runner, check


def test_large_small_lifecycle(session, runner):
    session.ok('CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(4096), v VECTOR(128));')
    vector = '[' + ','.join(['0.25'] * 128) + ']'
    expected = {}
    for cycle in range(4):
        text = str(cycle) + 'x' * 2048 + "汉字'"
        quoted = text.replace("'", "''")
        rows = [(cycle * 16 + i, text) for i in range(16)]
        sql = 'INSERT INTO t VALUES ' + ','.join(
            f"({pk},'{quoted}','{vector}')" for pk, _ in rows) + ';'
        check(len(sql) > 16384, 'fixture must be a large request')
        if cycle == 2:
            session.ok('BEGIN;')
        response = session.request(sql, ident='large-id-' + 'q' * 20000)
        check(response['ok'] and response['affected_rows'] == 16, response)
        # Failed decoding must leave the process usable. The next valid small
        # message owns its ID even when the old raw line allocation is freed.
        session.proc.stdin.write(b'{"id":9,"op":1}\n')
        session.proc.stdin.flush()
        invalid = session._read_json_line(10.0)
        check(invalid['ok'] is False and invalid['id'] is None, invalid)
        unknown = session.request(op='unsupported', ident='短ID"\\')
        check(unknown['ok'] is False, unknown)
        response = session.request(f'SELECT id,s FROM t WHERE id={rows[-1][0]};',
                                   ident='query-汉字"\\')
        check(response['ok'] and response['rows'] == [list(rows[-1])], response)
        session.error('SELECT missing FROM t;')
        if cycle == 2:
            session.ok('ROLLBACK;')
            session.select(f'SELECT id FROM t WHERE id={rows[0][0]};', expected_rows=[])
        else:
            expected.update(rows)
        answer = session.ok(f"SELECT id,L2_DISTANCE(v,'{vector}') AS d FROM t ORDER BY d LIMIT 10;")
        check(answer['rows'] == [[pk, 0.0] for pk in sorted(expected)[:10]], answer)
    session.kill()
    session.start()
    session.select('SELECT id,s FROM t ORDER BY id;',
                   expected_rows=[[pk, expected[pk]] for pk in sorted(expected)])


def test_large_then_unterminated_eof(session, runner):
    session.ok('CREATE TABLE t (id BIGINT PRIMARY KEY, s VARCHAR(4096));')
    text = 'x' * 3000
    session.ok('INSERT INTO t VALUES ' + ','.join(
        f"({i},'{text}')" for i in range(20)) + ';', affected=20)
    request = {'id': 'EOF-汉字', 'op': 'execute', 'sql': 'SELECT id FROM t WHERE id=19;'}
    session.proc.stdin.write(json.dumps(request, ensure_ascii=False).encode('utf-8'))
    session.proc.stdin.flush()
    session.proc.stdin.close()
    response = session._read_json_line(10.0)
    check(response['id'] == request['id'] and response['rows'] == [[19]], response)
    check(session.proc.wait(timeout=10) == 0, 'EOF exit failed')
    check(session.buffer == b'' and session.proc.stdout.read() == b'',
          'unexpected extra EOF response')
    session.proc.stdout.close()
    session.stderr_file.close()
    session.selector.close()
    session.proc = None
    session.stderr_file = None
    session.selector = None
    session.start()
    session.select('SELECT id FROM t ORDER BY id;', expected_rows=[[i] for i in range(20)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', required=True)
    parser.add_argument('--work-dir', required=True)
    args = parser.parse_args()
    runner = Runner(args.binary, args.work_dir)
    for test in [test_large_small_lifecycle, test_large_then_unterminated_eof]:
        runner.run(test.__name__, test)
    passed = all(x['status'] == 'PASS' for x in runner.results)
    (runner.work_root / 'summary.json').write_text(
        json.dumps({'passed': passed, 'tests': runner.results}, indent=2) + '\n')
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
