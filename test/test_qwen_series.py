"""Проверки стенда на записанных формах событий. Сеть и подписка не нужны."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import qwen_series as series


def control(case, stage, plan, candidate, seconds):
    answer = {'plan': {'plan': 'private note'}, 'chunk': series.CASES[case['risk']][3][0],
              'verify': {'ok': True, 'reason': 'private proof'}}
    row = dict(span_id='local', category='model', operation=series.route(case, stage), start_ms=100,
               duration_ms=10, status='passed', input_token_count=100, cached_content_token_count=60,
               output_token_count=20, generation_ms=7)
    return answer[stage], [row], True


class SeriesTest(unittest.TestCase):
    def setUp(self):
        self.case = next(series.matrix())
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def test_equal_bases_all_arms_and_no_solution_in_workspace(self):
        matrix = list(series.matrix())
        self.assertEqual(len({(v['risk'], v['arm'], v['repeat']) for v in matrix}), 27)
        for risk in series.CASES:
            group = [c for c in matrix if c['risk'] == risk]
            self.assertEqual(len({(c['source'], c['acceptance']) for c in group}), 1)
        for case in matrix:
            policy = series.CASES[case['risk']][3][0]
            files, _ = series.prompt(case, 'plan', '', policy)
            self.assertNotIn(series.dump(policy), series.dump(files))
            files, _ = series.prompt(case, 'verify', 'private note', policy)
            self.assertNotIn('private note', series.dump(files))
            self.assertEqual(series.route(case, 'verify') == series.MAX, case['arm'] == 'hybrid')
            self.assertEqual(series.route(case, 'plan') == series.MAX,
                             case['risk'] == 'high' and case['arm'] == 'hybrid')

    def test_reference_tariffs_and_reserve_boundaries(self):
        low, medium, high = (series.CASES[name][3][0] for name in ('low', 'normal', 'high'))
        self.assertEqual(low['day'], 3)
        self.assertEqual(low['night'], (low['day'] + 1) // 2)
        self.assertEqual(low['weekend'], series.CASES['low'][0]['weekend'])
        self.assertEqual(medium['reserve'], series.CASES['normal'][0]['reserve'])
        for places, cost in ((1, 12), (11, 12), (12, 16), (13, 16)):
            self.assertEqual(medium['small' if places <= medium['cutoff'] else 'large'], cost)
        self.assertEqual((high['cap'], high['hold'], high['unit']), (89, 15, 6))
        self.assertEqual(high['min_order'], high['unit'])
        self.assertEqual(high['max_order'] % high['unit'], 0)
        leftover = high['cap'] - high['hold'] - 3 * high['max_order']
        self.assertTrue(0 <= leftover < high['unit'])
        self.assertGreater(high['hold'] + 3 * (high['max_order'] + high['unit']), high['cap'])

    def test_bad_config_or_missing_review_cannot_win(self):
        for case in series.matrix():
            policy = series.CASES[case['risk']][3][0]
            for bad in (dict(policy, extra=5), {}, None, dict.fromkeys(policy, True),
                        {k: v - 1 for k, v in policy.items()}):
                self.assertFalse(series.gates(case, bad)['acceptance'])
        def miss(case, stage, *args):
            answer, rows, valid = control(case, stage, *args)
            return answer, rows, stage != 'verify'
        sample = series.trial(self.case, miss)
        self.assertFalse(sample['passed'])
        group = series.aggregate({('low', 'flash', i): sample for i in range(3)})['groups'][0]
        self.assertFalse(group['comparable'])
        self.assertEqual(group['medians']['requests'], 3)
        self.assertEqual(group['passed'], 0)

    def test_oracle_and_reviewer_are_counted_separately(self):
        def replay(incorrect, approve):
            def run(case, stage, *args):
                answer, rows, valid = control(case, stage, *args)
                if incorrect and stage == 'chunk':
                    answer = dict(answer, day=5)
                if stage == 'verify':
                    answer = dict(answer, ok=approve)
                return answer, rows, valid
            return series.trial(self.case, run)
        group = series.aggregate({('low', 'flash', 0): replay(True, True),
                                  ('low', 'flash', 1): replay(False, False),
                                  ('low', 'flash', 2): replay(False, None)})['groups'][0]
        self.assertEqual(group['accepted'], 2)
        self.assertEqual(group['approved'], 1)
        self.assertEqual(group['false_accepts'], 1)
        self.assertEqual(group['false_rejects'], 1)
        self.assertEqual(group['invalid_reviews'], 1)
        self.assertEqual(group['passed'], 0)

    def test_cost_overlap_and_unknown(self):
        _, rows, _ = control(self.case, 'plan', '', None, 90)
        rows.extend([dict(span_id=k, category=k, status='passed', start_ms=103, duration_ms=4)
                     for k in ('tool', 'wait')])
        measured = series.measure(rows)
        self.assertEqual(measured['active_ms'], 10)
        self.assertEqual(measured['wait_ms'], 4)
        self.assertEqual(measured['fresh'], 40)
        del rows[-1]['duration_ms']
        self.assertIsNone(series.measure(rows))
        rows.pop()
        del rows[0]['cached_content_token_count']
        self.assertIsNone(series.measure(rows))

    def test_resume_budget_and_privacy(self):
        with contextlib.redirect_stderr(io.StringIO()):
            report = series.execute(self.folder, 3000000, 100, control)
            self.assertEqual(report['spent'], 100 + 81 * 120)
            self.assertTrue(report['comparable'])
            self.assertNotIn('private', json.dumps(report))
            self.assertEqual(series.execute(self.folder, 3000000, 100, self.fail), report)
            with self.assertRaises(ValueError):
                series.execute(self.folder, 4000000, 100, self.fail)

    def test_modified_solution_cannot_resume(self):
        with contextlib.redirect_stderr(io.StringIO()):
            series.execute(self.folder, 3000000, 0, control)
        path = self.folder / 'state.json'
        state = json.loads(path.read_text())
        state['calls']['low-flash-0-chunk'][0]['night'] = 999
        path.write_text(json.dumps(state))
        with self.assertRaises(ValueError):
            series.execute(self.folder, 3000000, 0, self.fail)

    def test_insufficient_budget_and_unconfirmed_request(self):
        with self.assertRaises(TimeoutError):
            series.execute(self.folder, series.RESERVE, 1, self.fail)
        with self.assertRaises(AssertionError):
            series.execute(self.folder, 3000000, 0, lambda *args: self.fail())
        with self.assertRaises(ValueError):
            series.execute(self.folder, 3000000, 0, control)

    def test_default_does_not_invoke_cli(self):
        with patch.object(sys, 'argv', ['qwen_series.py']), patch.object(series.subprocess, 'run') as cli:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                series.main()
            cli.assert_not_called()
            self.assertEqual(len(json.loads(out.getvalue())), 27)


if __name__ == '__main__':
    unittest.main()
