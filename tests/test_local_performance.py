#!/usr/bin/env python3
"""Failure-oriented checks for the local measurement harness and independent truth."""
import copy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

import local_performance as p


def config(**changes):
    c = json.loads((p.ROOT/'tests/local_performance_config.json').read_text())
    c.update(rows=17, dimensions=3, queries=6, k=10, batch=5, warmup_queries=2)
    c.update(changes)
    return c


def python_truth(w):
    return [[[pk, distance] for distance, pk in sorted(
        (p.legacy.result_distance(row, q['vector']), pk) for pk, row in w.row_map.items()
        if not q['filtered'] or row['category'] == 'keep')[:w.k]] for q in w.queries]


def responses(truth):
    return [{'columns': ['id', 'distance'], 'rows': copy.deepcopy(rows)} for rows in truth]


class CorrectnessTests(unittest.TestCase):
    def test_exact_checks_every_query_not_only_returned_distances(self):
        w = p.Workload(config(k=2))
        truth = python_truth(w)
        result = responses(truth)
        # A wrong neighbour with its genuinely correct distance must fail.
        q = w.queries[-1]
        wrong = next(pk for pk in w.row_map if pk not in [x[0] for x in truth[-1]])
        result[-1]['rows'][1] = [wrong, p.legacy.result_distance(w.row_map[wrong], q['vector'])]
        result[-1]['rows'].sort(key=lambda r: (r[1], r[0]))
        with self.assertRaises(p.Failure):
            p.check_queries(w, result, truth)

    def test_small_and_empty_filtered_sets(self):
        for fraction in (0, .1, 1):
            w = p.Workload(config(filter_selectivity=fraction))
            truth = python_truth(w)
            summary = p.check_queries(w, responses(truth), truth)
            self.assertTrue(summary['passed'])
            if fraction == 0:
                self.assertEqual(summary['empty_queries_excluded_from_recall'], 3)
                self.assertIsNone(summary['groups']['filtered']['mean_recall_at_k'])
            if fraction == .1:
                self.assertEqual(len(truth[0]), 2)

    def test_recall_groups_are_not_pooled(self):
        w = p.Workload(config(rows=200, k=10, mode='ann'))
        truth = python_truth(w)
        result = responses(truth)
        for i in range(0, len(result), 2):
            q = w.queries[i]
            replacement = next(pk for pk, row in w.row_map.items()
                               if row['category'] == 'keep' and pk not in [x[0] for x in truth[i]])
            result[i]['rows'][-1] = [replacement, p.legacy.result_distance(w.row_map[replacement], q['vector'])]
            result[i]['rows'].sort(key=lambda r: (r[1], r[0]))
        # Overall .95 would pass; filtered .90 must fail independently.
        with self.assertRaisesRegex(p.Failure, 'filtered recall'):
            p.check_queries(w, result, truth)

    def test_duplicate_and_filter_violations(self):
        w = p.Workload(config(k=2))
        truth = python_truth(w)
        result = responses(truth)
        result[0]['rows'][1] = result[0]['rows'][0]
        with self.assertRaisesRegex(p.Failure, 'duplicate'):
            p.check_queries(w, result, truth)
        result = responses(truth)
        wrong = next(pk for pk, row in w.row_map.items() if row['category'] != 'keep')
        result[0]['rows'][0] = [wrong, 0.]
        with self.assertRaisesRegex(p.Failure, 'filter mismatch'):
            p.check_queries(w, result, truth)

    def test_config_and_strict_json(self):
        p.validate_config(config())
        for changes in ({'queries': 3}, {'cpus': float('nan')}, {'filter_selectivity': 1.1}, {'rows': True}):
            with self.assertRaises(p.Failure):
                p.validate_config(config(**changes))
        for text in ('{"x":1,"x":2}', '{"x":NaN}'):
            with self.assertRaises(ValueError):
                p.strict_json(text)


class ResourceAndScoreTests(unittest.TestCase):
    def test_partition_mapping_uses_sysfs_parent_not_arbitrary_io_line(self):
        with tempfile.TemporaryDirectory(dir=p.ROOT/'.validation') as directory:
            root = Path(directory)
            disk = root/'disk'
            part = disk/'part'
            part.mkdir(parents=True)
            (part/'partition').write_text('2\n')
            (disk/'dev').write_text('259:0\n')
            (root/'259:2').symlink_to(part)
            self.assertEqual(p.resolve_io_device('259:2', root), '259:0')
            (root/'8:0').symlink_to(disk)
            (disk/'slaves').mkdir()
            (disk/'slaves'/'layer').touch()
            with self.assertRaisesRegex(p.Failure, 'stacked'):
                p.resolve_io_device('8:0', root)

    def test_full_device_window_not_query_delta_or_device_sum(self):
        before = {'io.stat': '259:2 rbytes=5 wbytes=7', 'memory.events': 'oom 0\noom_kill 0'}
        after = {'io.stat': '259:2 rbytes=100 wbytes=200\n8:0 rbytes=1000 wbytes=2000',
                 'memory.peak': '4096', 'memory.events': 'oom 0\noom_kill 0'}
        m = p.resource_metrics(before, after, '259:2', 1)
        self.assertEqual(m['B'], 288)
        self.assertEqual(m['M'], 4096)
        with self.assertRaisesRegex(p.Failure, 'missing'):
            p.resource_metrics(before, after, '259:9', 1)
        after['memory.events'] = 'oom 1\noom_kill 1'
        with self.assertRaisesRegex(p.Failure, 'OOM'):
            p.resource_metrics(before, after, '259:2', 1)

    def test_no_io_before_first_write_and_no_silent_missing_final(self):
        before = {'io.stat': '', 'memory.events': 'oom 0\noom_kill 0'}
        after = {**before, 'io.stat': '259:2 rbytes=0 wbytes=8192', 'memory.peak': '4096'}
        self.assertEqual(p.resource_metrics(before, after, '259:2', 1)['B'], 8192)
        after['io.stat'] = ''
        with self.assertRaises(p.Failure):
            p.resource_metrics(before, after, '259:2', 1)

    def test_complete_rounds_before_median_and_failures_invalidate(self):
        ref = {x: {'T': 1., 'B': 1048576, 'M': 1048576} for x in ('write', 'query')}
        measured = []
        for t, b, memory in ((.1, 100000000, 1048576), (1., 1048576, 100000000), (100., 1, 1)):
            metrics = {x: {'T': t, 'B': b, 'M': memory} for x in ref}
            measured.append({'status': 'LOCAL_VALID', 'metrics': metrics})
        a = p.aggregate(measured, ref)
        self.assertEqual(a['complete_round_E'], [p.efficiency(ref, r['metrics']) for r in measured])
        # All per-metric medians equal the baseline. Mixing those medians
        # would yield .5, unlike the median of the three complete rounds.
        self.assertNotEqual(a['median3_rounded6'], '0.500000')
        measured[1]['status'] = 'INVALID'
        with self.assertRaises(p.Failure):
            p.aggregate(measured, ref)
        measured[0]['label'] = 'candidate'
        self.assertEqual(p.compare(measured[:1])['status'], 'RAW_METRICS_ONLY')
        measured[0]['status'] = 'INVALID'
        self.assertIsNone(p.compare(measured[:1])['local_E'])

    def test_baseline_is_three_round_calibration_and_sensitivity_includes_io(self):
        rounds = []
        for label, seconds in (('baseline', 1.), ('candidate', 2.)):
            for i in range(3):
                rounds.append({'label': label, 'round': i+1, 'status': 'LOCAL_VALID',
                               'metrics': {x: {'T': seconds, 'B': 1048576, 'M': 1048576} for x in ('write', 'query')}})
        result = p.compare(rounds)
        self.assertEqual(result['results']['baseline']['median3_rounded6'], '0.500000')
        self.assertEqual(result['results']['candidate']['median3_rounded6'], '0.400067')
        self.assertEqual(result['settings'], 729)
        self.assertEqual(len(result['sensitivity'][0]['reference_scales_write_T_B_M_query_T_B_M']), 6)

    def test_invalid_input_not_zero_cost(self):
        ref = {x: {'T': 1., 'B': 1, 'M': 1} for x in ('write', 'query')}
        bad = copy.deepcopy(ref)
        bad['query']['M'] = None
        with self.assertRaises(p.Failure):
            p.efficiency(ref, bad)
        self.assertEqual(p.efficiency(ref, ref), .5)


class OracleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Keep compiler/test artifacts in the authorized checkout.
        parent = p.ROOT/'.validation'
        parent.mkdir(exist_ok=True)
        cls.temp = tempfile.TemporaryDirectory(prefix='local-perf-unit-', dir=parent)
        cls.directory = Path(cls.temp.name)
        cls.binary = cls.directory/'oracle'
        subprocess.run(['g++', '-std=c++17', '-O2', '-ffp-contract=off', '-fno-fast-math',
                        str(p.ROOT/'tests/perf_oracle.cpp'), '-o', str(cls.binary)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_oracle_against_independent_python_across_shapes(self):
        for distribution in ('uniform', 'gaussian', 'normalized', 'clustered'):
            for fraction in (0, .1, 1):
                w = p.Workload(config(distribution=distribution, filter_selectivity=fraction, dimensions=7))
                path = self.directory/'input.bin'
                w.oracle_input(path)
                actual = json.loads(subprocess.check_output([str(self.binary), str(path)]))
                self.assertEqual(actual, python_truth(w))

    def test_signed_pk_ties_and_float32_subtraction(self):
        w = p.Workload(config(rows=3, dimensions=1, queries=2, k=3))
        w.row_map = {-9: {'category': 'keep', 'vector': [1.]},
                     7: {'category': 'keep', 'vector': [1.]},
                     -1: {'category': 'keep', 'vector': [p.legacy.f32(.001)]}}
        for q in w.queries:
            q['vector'] = [p.legacy.f32(.001)]
        path = self.directory/'ties.bin'
        w.oracle_input(path)
        actual = json.loads(subprocess.check_output([str(self.binary), str(path)]))
        self.assertEqual(actual, python_truth(w))
        self.assertEqual([r[0] for r in actual[0]], [-1, -9, 7])


if __name__ == '__main__':
    unittest.main()
