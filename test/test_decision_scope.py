"""Связь ответа владельца с областью и шагом плана."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'implementations/claude-code/skills/sdlc-verify/tools'))
import decision_scope  # noqa: E402


V2 = '''<!-- sdlc-template: clarification-report v2 -->
## Вопросы и ответы

| ID | Вопрос | Блокирующий | Ответ человека | Область | Редакция | Цитата | Что изменилось |
|---|---|---|---|---|---|---|---|
| ответ-1 | Какой timeout у billing? | да | timeout = 8 s | billing.timeout | 1 | timeout = 8 s | ничего |
| ответ-2 | Какой timeout у catalog? | да | timeout = 8 s | catalog.timeout | 1 | timeout = 8 s | ничего |
'''

PLAN_OK = '''### Шаг 1 — Задать timeout
- файл: billing.py (существующий)
- действие: timeout = 8 s
- решение: ответ-1 · область: billing.timeout · редакция: 1
### Шаг 2 — Задать timeout каталога
- файл: catalog.py (существующий)
- действие: timeout = 8 s
- решение: ответ-2 · область: catalog.timeout · редакция: 1
'''


class DecisionScopeTests(unittest.TestCase):
    def test_incomplete_or_differently_cased_scope_is_rejected(self):
        for link in ('ответ-1', 'ответ-1 · область: BILLING.TIMEOUT · редакция: 1'):
            plan = PLAN_OK.replace('ответ-1 · область: billing.timeout · редакция: 1', link)
            self.assertFalse(decision_scope.check_links(V2, plan)['ok'])
        missing_quote = V2.replace('1 | timeout = 8 s | ничего', '1 | | ничего')
        self.assertFalse(decision_scope.check_links(missing_quote, PLAN_OK)['ok'])

    def test_same_wording_does_not_transfer_across_scopes(self):
        plan = PLAN_OK.replace('решение: ответ-1 · область: billing.timeout',
                               'решение: ответ-1 · область: catalog.timeout')
        report = decision_scope.check_links(V2, plan)
        self.assertFalse(report['ok'])
        self.assertTrue(any('область' in item or 'не переносится' in item for item in report['problems']))

    def test_reordered_questions_keep_step_links(self):
        swapped = V2.replace(
            '| ответ-1 | Какой timeout у billing? | да | timeout = 8 s | billing.timeout | 1 | timeout = 8 s | ничего |\n'
            '| ответ-2 | Какой timeout у catalog? | да | timeout = 8 s | catalog.timeout | 1 | timeout = 8 s | ничего |\n',
            '| ответ-2 | Какой timeout у catalog? | да | timeout = 8 s | catalog.timeout | 1 | timeout = 8 s | ничего |\n'
            '| ответ-1 | Какой timeout у billing? | да | timeout = 8 s | billing.timeout | 1 | timeout = 8 s | ничего |\n',
        )
        report = decision_scope.check_links(swapped, PLAN_OK)
        self.assertTrue(report['ok'], report)
        self.assertEqual([item['id'] for item in report['decisions']], ['ответ-2', 'ответ-1'])

    def test_revision_revokes_only_dependent_confirmations(self):
        parsed = decision_scope.parse_decisions(V2)['decisions']
        updated = decision_scope.revoke_dependents(parsed, {'ответ-1'}, 2)
        self.assertFalse(updated[0]['confirmed'])
        self.assertEqual(updated[0]['revision'], 2)
        self.assertNotIn('confirmed', updated[1])
        report = decision_scope.check_links(V2, PLAN_OK, current_revision=2)
        self.assertFalse(report['ok'])
        self.assertTrue(any('отозвана' in item for item in report['problems']))

    def test_number_in_description_does_not_override_step_contradiction(self):
        plan = PLAN_OK.replace('- действие: timeout = 8 s\n- решение: ответ-1',
                               '- действие: timeout = 9 s\n- контракт: в описании timeout = 8 s\n- решение: ответ-1')
        report = decision_scope.check_links(V2, plan)
        self.assertFalse(report['ok'])
        self.assertTrue(any('противоречит' in item or 'описании' in item for item in report['problems']))

    def test_sign_unit_and_negation_are_distinct(self):
        base = decision_scope.parse_constraint('timeout = 8 s')
        self.assertEqual(base['operator'], '=')
        self.assertNotEqual(decision_scope.parse_constraint('timeout >= 8 s')['operator'], base['operator'])
        self.assertNotEqual(decision_scope.parse_constraint('timeout = 8 ms')['unit'], base['unit'])
        self.assertTrue(decision_scope.parse_constraint('не timeout = 8 s')['negated'])

    def test_legacy_document_reports_gap_without_creating_decision(self):
        legacy = '''<!-- sdlc-template: clarification-report v1 -->
## Вопросы и ответы
| # | Вопрос | Блокирующий | Ответ человека | Что изменилось в задаче |
|---|---|---|---|---|
| 1 | Какой timeout? | да | timeout = 8 s | ничего |
'''
        report = decision_scope.check_links(legacy, PLAN_OK)
        self.assertTrue(report['readable'])
        self.assertTrue(report['gaps'])
        self.assertFalse(report['created_owner_decision'])
        self.assertEqual(report['decisions'], [])


if __name__ == '__main__':
    unittest.main()
