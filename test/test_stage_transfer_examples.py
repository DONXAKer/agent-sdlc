"""Общие контрольные примеры передачи между этапами."""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / 'implementations/claude-code/skills/sdlc-verify/tools'
sys.path.insert(0, str(TOOLS))
import chunk_preconditions  # noqa: E402
import criterion_transition  # noqa: E402
import decision_scope  # noqa: E402

SPEC = importlib.util.spec_from_file_location('readiness_check', TOOLS / 'readiness-check.py')
readiness_check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(readiness_check)

CORPUS = json.loads((ROOT / 'test/stage-transfer-examples.json').read_text(encoding='utf-8'))
QUALITY = (ROOT / 'process-quality.md').read_text(encoding='utf-8')

V2 = '''<!-- sdlc-template: clarification-report v2 -->
## Вопросы и ответы

| ID | Вопрос | Блокирующий | Ответ человека | Область | Редакция | Цитата | Что изменилось |
|---|---|---|---|---|---|---|---|
| ответ-1 | Какой timeout у billing? | да | timeout = 8 s | billing.timeout | 1 | timeout = 8 s | ничего |
'''

PLAN_NUMBER_OK = '''### Шаг 1 — Задать timeout
- файл: billing.py (существующий)
- операция: изменение
- действие: timeout = 8 s
- решение: ответ-1 · область: billing.timeout · редакция: 1
'''

CLARIFICATION_NEGATION = '''# Вопросы и ответы

## Вопросы и ответы

| # | Вопрос | Блокирующий | Ответ человека | Что изменилось в задаче |
|---|---|---|---|---|
| 1 | Какой путь брать? | да | `legacyPath` не использовать | ничего |
'''


def criterion(**overrides):
    base = {
        'claim_id': 'claim-1',
        'attempt': 1,
        'revision': 'abc123',
        'procedure': {'command': 'python -m unittest tests.test_app', 'input': 'кандидат', 'expected': 'черновик скрыт'},
        'observation': 'claim-1: черновик скрыт',
        'evidence': [{'path': 'chunk-1-attempt-1-tests.txt', 'anchor': 'claim-1'}],
        'reason': 'confirmed_code',
    }
    base.update(overrides)
    return base


class StageTransferExampleTests(unittest.TestCase):
    def test_corpus_covers_seven_stages_and_four_profiles(self):
        self.assertEqual([item['stage'] for item in CORPUS['stages']], [1, 2, 3, 4, 5, 6, 7])
        for item in CORPUS['stages']:
            self.assertTrue(item['input'] and item['output'] and item['consumer'])
        for consumer in ('готовность задачи', 'Plan и человек', 'prepare', 'Verify', 'Handoff', 'человек'):
            self.assertIn(consumer, QUALITY)
        self.assertEqual(CORPUS['profiles'], ['bugfix', 'feature', 'service-from-scratch', 'docs-config'])
        for profile in CORPUS['profiles']:
            self.assertIn(profile, QUALITY)
        self.assertTrue(CORPUS['allowed_skips'])
        self.assertIn('ложные допуски', QUALITY)
        self.assertIn('ложные отказы', QUALITY)

    def test_paired_substitutions_stop_and_controls_continue(self):
        number_bad = decision_scope.check_links(V2, PLAN_NUMBER_OK.replace('timeout = 8 s', 'timeout = 9 s', 1))
        number_ok = decision_scope.check_links(V2, PLAN_NUMBER_OK)
        self.assertFalse(number_bad['ok'])
        self.assertTrue(number_ok['ok'], number_ok)

        neg_ok, _ = readiness_check.plan_respects_answers(
            CLARIFICATION_NEGATION,
            '### Шаг 1 — путь\n- действие: `legacyPath` не использовать\n',
        )
        neg_bad, evidence = readiness_check.plan_respects_answers(
            CLARIFICATION_NEGATION,
            '### Шаг 1 — путь\n- действие: использовать `legacyPath`\n',
        )
        self.assertTrue(neg_ok)
        self.assertFalse(neg_bad, evidence)

        scope_bad = decision_scope.check_links(
            V2, PLAN_NUMBER_OK.replace('область: billing.timeout', 'область: catalog.timeout'))
        scope_ok = decision_scope.check_links(V2, PLAN_NUMBER_OK)
        self.assertFalse(scope_bad['ok'])
        self.assertTrue(scope_ok['ok'], scope_ok)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'app.py').write_text('x = 1\n', encoding='utf-8')
            create_bad = (
                '<!-- sdlc-template: plan v7 -->\n## Шаги\n'
                '### Шаг 1 — Создать\n- файл: new.py (новый)\n- операция: создание\n'
                '\n## files_to_touch\n| Путь | Что делаем |\n|---|---|\n| new.py | создать |\n'
            )
            create_ok = create_bad.replace('| new.py | создать |', '| new.py | [new] создать |')
            self.assertTrue(chunk_preconditions.plan_path_errors(root, create_bad))
            self.assertEqual(chunk_preconditions.plan_path_errors(root, create_ok), [])

        attempt_bad = criterion_transition.validate_transition(criterion(observation_attempt=2))
        attempt_ok = criterion_transition.validate_transition(criterion(observation_attempt=1))
        self.assertFalse(attempt_bad['ok'])
        self.assertTrue(any('попытк' in item for item in attempt_bad['problems']))
        self.assertTrue(attempt_ok['ok'], attempt_ok)

        source_bad = criterion_transition.validate_transition(criterion(
            observation='готово',
            evidence=[{'path': 'chunk-1-attempt-1-tests.txt', 'anchor': 'claim-2'}],
        ))
        source_ok = criterion_transition.validate_transition(criterion())
        self.assertFalse(source_bad['ok'])
        self.assertTrue(source_ok['ok'], source_ok)

        ids = {item['id'] for item in CORPUS['pairs']}
        self.assertEqual(ids, {'number', 'negation', 'answer_scope', 'file_operation', 'attempt', 'criterion_source'})

    def test_distinct_actions_and_repeat_keeps_meaning(self):
        actions = {
            'expected_run': criterion_transition.validate_transition(criterion(
                reason='expected_run', observation='', evidence=[])),
            'manual_observation': criterion_transition.validate_transition(criterion(
                reason='manual_observation', observation='', evidence=[], handoff_open=True)),
            'blocked_env': criterion_transition.validate_transition(criterion(
                reason='blocked_env', observation='команда недоступна', resume='установить интерпретатор', evidence=[])),
            'defect': criterion_transition.validate_transition(criterion(
                reason='defect', observation='фильтр пропускает черновик')),
        }
        owners = {name: report['owner'] for name, report in actions.items()}
        self.assertEqual(owners['expected_run'], 'verify')
        self.assertEqual(owners['manual_observation'], 'human')
        self.assertEqual(owners['blocked_env'], 'operator')
        self.assertEqual(owners['defect'], 'chunk')
        self.assertEqual(len(set(owners.values())), 4)
        first = criterion_transition.validate_transition(criterion(reason='expected_run', observation='', evidence=[]))
        second = criterion_transition.validate_transition(criterion(reason='expected_run', observation='', evidence=[]))
        self.assertEqual(first, second)
        self.assertEqual(CORPUS['distinct_actions']['defect'], 'fix_in_chunk')

    def test_counting_rules_are_documented(self):
        for phrase in ('отдельные прогоны', 'ожидаемые остановки', 'Ложный допуск', 'Ложный отказ'):
            self.assertIn(phrase, QUALITY)


if __name__ == '__main__':
    unittest.main()
