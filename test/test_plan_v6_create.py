"""Операции создания в старых plan v6 (#329)."""

import hashlib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test import test_context_evidence as fixtures

V6 = '''<!-- sdlc-template: plan v6 -->
- **База:** {base}
- **Вид базы:** snapshot
- **Одобрение:** Оператор · 2026-11-09

## Шаги

1. Добавить ограничение claim-1.

## files_to_touch
| Путь | Что делаем |
|---|---|
| constraint.sql | {action} |
'''

V7 = '''<!-- sdlc-template: plan v7 -->
- **База:** {base}
- **Вид базы:** snapshot
- **Одобрение:** Оператор · 2026-11-09
- **Ветка витка:** ignored

### Шаг 1 — добавить ограничение
- файл: constraint.sql
- действие: добавить ограничение
- закрывает: claim-1

## files_to_touch
| Путь | Что делаем |
|---|---|
| constraint.sql | {action} |
'''


class PlanV6CreateTests(fixtures.ContextEvidenceTests):
    def test_new_card_without_marker_blocks_prepare_before_receipt(self):
        from chunk_preconditions import receipt_path
        self.plan.write_text(V7.format(base=self.base, action='создать').replace(
            '- файл: constraint.sql', '- файл: `constraint.sql` (новый)'), encoding='utf-8')
        (self.d / 'intent.md').write_text(
            '- **Ветка витка:** sdlc/T-1\n**Контур:** мелкий\n| claim-1 | Ответ | Проверить ответ |\n',
            encoding='utf-8')
        self.git('checkout', '-b', 'sdlc/T-1')
        self.snapshot()
        result = self.prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Карточка объявляет новый путь constraint.sql. Укажи [new] в files_to_touch',
                      result.stdout + result.stderr)
        self.assertFalse(receipt_path(self.d, 1).exists())
        self.assertFalse((self.root / 'constraint.sql').exists())

    def write_journal(self):
        (self.d / 'chunk-1-journal.md').write_text(
            '**Подтвердил:** Оператор\nВыбранный шаг: 1\nмиграция плана не требуется\n## Попытки\n',
            encoding='utf-8')

    def test_v6_explicit_create_allows_missing_path(self):
        self.plan.write_text(V6.format(base=self.base, action='Добавляем три ограничения'), encoding='utf-8')
        self.snapshot()
        before = hashlib.sha256(self.plan.read_bytes()).hexdigest()
        self.write_journal()
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(hashlib.sha256(self.plan.read_bytes()).hexdigest(), before)

    def test_v6_without_create_action_rejects_missing_path(self):
        self.plan.write_text(V6.format(base=self.base, action='проверить ограничения'), encoding='utf-8')
        self.snapshot()
        self.write_journal()
        result = self.prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('не существует', result.stdout + result.stderr)

    def test_v7_requires_new_marker(self):
        self.plan.write_text(V7.format(base=self.base, action='Добавляем три ограничения'), encoding='utf-8')
        (self.d / 'intent.md').write_text(
            '- **Ветка витка:** sdlc/T-1\n**Контур:** мелкий\n| claim-1 | Ответ | Проверить ответ |\n',
            encoding='utf-8')
        self.git('checkout', '-b', 'sdlc/T-1')
        self.snapshot()
        result = self.prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('[new]', result.stdout + result.stderr)

    def test_v6_create_keeps_existing_path_as_edit(self):
        (self.root / 'constraint.sql').write_text('select 1;\n', encoding='utf-8')
        plan = V6.format(base=self.base, action='Добавляем ограничение')
        self.plan.write_text(plan, encoding='utf-8')
        self.snapshot()
        before = hashlib.sha256(self.plan.read_bytes()).hexdigest()
        self.write_journal()
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(hashlib.sha256(self.plan.read_bytes()).hexdigest(), before)
        from sdlc_common import planned_paths
        operations = dict(planned_paths(plan, self.root))
        self.assertNotEqual(operations['constraint.sql'], '[new]')

    def test_explicit_new_rejects_occupied_path(self):
        (self.root / 'constraint.sql').write_text('select 1;\n', encoding='utf-8')
        self.plan.write_text(V6.format(base=self.base, action='[new] создать ограничение'), encoding='utf-8')
        self.snapshot()
        self.write_journal()
        result = self.prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('уже занят', result.stdout + result.stderr)
        self.assertIn('constraint.sql', result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
