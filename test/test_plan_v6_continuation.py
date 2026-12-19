"""Продолжение плана v6 через scaffold шага без миграции (#325)."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test import test_context_evidence as fixtures
import chunk_preconditions
from sdlc_common import plan_step_text

TOOLS = Path(__file__).resolve().parents[1] / 'implementations/claude-code/skills/sdlc-verify/tools'
SCAFFOLD = TOOLS / 'scaffold.py'

V6_PLAN = '''<!-- sdlc-template: plan v6 -->
- **База:** {base}
- **Вид базы:** snapshot
- **Одобрение:** Оператор · 2026-11-09

## Шаги

1. Создать запись в `app.py` и закрыть claim-1.
2. Проверить повтор той же записи для claim-1.

## files_to_touch
| Путь | Что делаем |
|---|---|
| app.py | правка |
'''

V7_PLAN = '''<!-- sdlc-template: plan v7 -->
- **База:** {base}
- **Вид базы:** snapshot
- **Одобрение:** Оператор · 2026-11-09

### Шаг 1 — создать запись
- файл: app.py
- действие: создать запись
- закрывает: claim-1

## files_to_touch
| Путь | Что делаем |
|---|---|
| app.py | правка |
'''


class PlanV6ContinuationTests(fixtures.ContextEvidenceTests):
    def write_plan(self, text):
        self.plan.write_text(text.format(base=self.base), encoding='utf-8')

    def scaffold_step(self, number):
        return self.tool('scaffold.py', self.root, 'step', 'T-1', '--step', number)

    def test_v6_selects_numbered_step_without_rewriting_plan(self):
        self.write_plan(V6_PLAN)
        before = self.plan.read_bytes()
        result = self.scaffold_step(1)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('1. Создать запись в `app.py` и закрыть claim-1.', result.stdout)
        self.assertNotIn('2. Проверить повтор', result.stdout)
        self.assertEqual(self.plan.read_bytes(), before)
        self.assertEqual(plan_step_text(self.plan.read_text(encoding='utf-8'), 2),
                         '2. Проверить повтор той же записи для claim-1.')

    def test_unknown_or_empty_v6_step_is_rejected(self):
        self.write_plan(V6_PLAN)
        missing = self.scaffold_step(9)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn('нумерованный шаг', missing.stdout + missing.stderr)
        self.write_plan(V6_PLAN.replace(
            '1. Создать запись в `app.py` и закрыть claim-1.\n2. Проверить повтор той же записи для claim-1.\n',
            ''))
        empty = self.scaffold_step(1)
        self.assertNotEqual(empty.returncode, 0)
        self.assertIn('не содержит нумерованных шагов', empty.stdout + empty.stderr)

    def test_v7_still_requires_one_step_card(self):
        self.write_plan(V7_PLAN)
        ok = self.scaffold_step(1)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn('### Шаг 1 — создать запись', ok.stdout)
        self.plan.write_text(self.plan.read_text(encoding='utf-8').replace(
            '### Шаг 1 — создать запись', '1. создать запись'), encoding='utf-8')
        broken = self.scaffold_step(1)
        self.assertNotEqual(broken.returncode, 0)
        self.assertIn('карточка выбранного шага', broken.stdout + broken.stderr)

    def test_prepare_records_v6_step_and_plan_hash(self):
        self.write_plan(V6_PLAN)
        self.snapshot()
        before = self.plan.read_bytes()
        journal = self.d / 'chunk-1-journal.md'
        journal.write_text('**Подтвердил:** Оператор\n## Попытки\n', encoding='utf-8')
        blocked = self.prepare()
        self.assertNotEqual(blocked.returncode, 0)
        journal.write_text(
            '**Подтвердил:** Оператор\nВыбранный шаг: 1\nмиграция плана не требуется\n## Попытки\n',
            encoding='utf-8')
        ready = self.prepare()
        self.assertEqual(ready.returncode, 0, ready.stdout + ready.stderr)
        record = json.loads(chunk_preconditions.receipt_path(self.d, 1).read_text(encoding='utf-8'))
        self.assertEqual(record['plan_sha256'], chunk_preconditions.text_digest(self.plan))
        self.assertEqual(record['selected_step']['number'], 1)
        self.assertEqual(record['selected_step']['reason'], 'миграция плана не требуется')
        self.assertEqual(self.plan.read_bytes(), before)
        self.assertEqual(chunk_preconditions.errors(self.root, self.d, 1), [])
        verdict = self.tool('flow-verdict.py', '--at', 'chunk', self.root, 'T-1')
        self.assertNotIn('Квитанция плана v6 не связана с выбранным шагом',
                         verdict.stdout + verdict.stderr)


if __name__ == '__main__':
    unittest.main()
