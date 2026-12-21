"""Статусы критериев от ревью кода до ручной приёмки и публикации."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'implementations/claude-code/skills/sdlc-verify/tools'))
import criterion_transition  # noqa: E402


def record(**overrides):
    base = {
        'claim_id': 'claim-1',
        'attempt': 1,
        'revision': 'abc123',
        'procedure': {'command': 'python -m unittest tests.test_app', 'input': 'кандидат', 'expected': 'фильтр скрывает черновик'},
        'observation': 'claim-1: черновик скрыт',
        'evidence': [{'path': 'chunk-1-attempt-1-tests.txt', 'anchor': 'claim-1'}],
        'reason': 'confirmed_code',
    }
    base.update(overrides)
    return base


class CriterionTransitionTests(unittest.TestCase):
    def test_examples_cover_six_reasons(self):
        cases = {
            'confirmed_code': record(),
            'defect': record(reason='defect', observation='фильтр пропускает черновик', status='failed'),
            'missing_sources': record(reason='missing_sources', observation='нет исходника схемы', evidence=[], procedure=''),
            'expected_run': record(reason='expected_run', observation='', evidence=[]),
            'blocked_env': record(reason='blocked_env', observation='команда недоступна', resume='установить интерпретатор', evidence=[]),
            'manual_observation': record(reason='manual_observation', observation='', evidence=[], handoff_open=True),
        }
        for reason, payload in cases.items():
            with self.subTest(reason=reason):
                report = criterion_transition.validate_transition(payload)
                self.assertTrue(report['ok'], report)
                self.assertEqual(report['status'], criterion_transition.STATUS_BY_REASON[reason])

    def test_expected_run_needs_procedure_and_empty_quote_is_not_enough(self):
        missing = criterion_transition.validate_transition(record(reason='expected_run', procedure='', observation=''))
        self.assertFalse(missing['ok'])
        self.assertTrue(any('процедур' in item or 'цитат' in item for item in missing['problems']))

    def test_command_without_claim_link_does_not_confirm(self):
        report = criterion_transition.validate_transition(record(
            command_ok=True,
            observation='тесты прошли',
            evidence=[{'path': 'chunk-1-attempt-1-tests.txt', 'anchor': 'ok'}],
        ))
        self.assertFalse(report['ok'])
        self.assertTrue(any('связи с критерием' in item or 'первичное свидетельство' in item for item in report['problems']))

    def test_claim_binding_uses_exact_evidence(self):
        for anchor in ('claim-2', 'claim-10'):
            with self.subTest(anchor=anchor):
                result = criterion_transition.validate_transition(record(evidence=[{'anchor': anchor}]))
                self.assertFalse(result['ok'])

    def test_procedure_requires_command_input_and_expectation(self):
        invalid = record(reason='expected_run', procedure='command')
        valid = record(reason='expected_run', procedure='command: pytest; input: candidate; expected: pass')
        self.assertFalse(criterion_transition.validate_transition(invalid)['ok'])
        self.assertTrue(criterion_transition.validate_transition(valid)['ok'])

    def test_manual_and_git_require_open_handoff_and_human_confirmation(self):
        open_manual = criterion_transition.validate_transition(record(
            reason='manual_observation', observation='', evidence=[], handoff_open=True))
        self.assertTrue(open_manual['ok'], open_manual)
        hidden = criterion_transition.validate_transition(record(
            reason='manual_observation', observation='', evidence=[], handoff_open=False))
        self.assertFalse(hidden['ok'])
        git_needed = criterion_transition.validate_transition(record(
            reason='manual_observation', observation='', evidence=[],
            required_before_git=True, handoff_open=True))
        self.assertFalse(git_needed['ok'])
        confirmed = criterion_transition.validate_transition(record(
            reason='manual_observation', observation='оператор увидел экран', evidence=[],
            required_before_git=True, handoff_open=True,
            human_confirmation={'name': 'Оператор', 'date': '2026-12-21', 'revision': 'abc123'}))
        self.assertTrue(confirmed['ok'], confirmed)

    def test_legacy_cycle_stays_readable_without_positive_status(self):
        report = criterion_transition.read_legacy({'claim_id': 'claim-1', 'status': 'passed'})
        self.assertTrue(report['legacy'])
        self.assertEqual(report['status'], 'uncertain')
        self.assertFalse(report['ok'])
        self.assertTrue(report['gaps'])


if __name__ == '__main__':
    unittest.main()
