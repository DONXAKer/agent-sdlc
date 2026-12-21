"""Явная операция с файлом в карточке плана и подготовке Chunk."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'implementations/claude-code/skills/sdlc-verify/tools'))
import chunk_preconditions  # noqa: E402


def plan(cards, rows):
    table = '\n'.join(f'| {path} | {action} |' for path, action in rows)
    return (
        '<!-- sdlc-template: plan v7 -->\n## Шаги\n' + cards +
        '\n## files_to_touch\n| Путь | Что делаем |\n|---|---|\n' + table + '\n'
    )


class PlanFileOperationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'app.py').write_text('x = 1\n', encoding='utf-8')

    def test_read_change_and_create_are_distinct(self):
        text = plan(
            '### Шаг 1 — Прочитать\n- файл: app.py (существующий)\n- операция: чтение\n'
            '### Шаг 2 — Изменить\n- файл: app.py (существующий)\n- операция: изменение\n'
            '### Шаг 3 — Создать\n- файл: new.py (новый)\n- операция: создание\n',
            [('app.py', 'изменить'), ('new.py', '[new] создать')],
        )
        # чтение того же пути вместе с изменением допустимо: запись даёт шаг изменения
        errors = chunk_preconditions.plan_path_errors(self.root, text)
        self.assertFalse(any('только для чтения' in item for item in errors), errors)

    def test_prepare_rejects_operation_mismatch(self):
        text = plan(
            '### Шаг 1 — Создать\n- файл: app.py (новый)\n- операция: создание\n',
            [('app.py', 'изменить')],
        )
        errors = chunk_preconditions.plan_path_errors(self.root, text)
        self.assertTrue(any('[new]' in item for item in errors), errors)

    def test_read_only_card_does_not_grant_write_scope(self):
        text = plan(
            '### Шаг 1 — Прочитать\n- файл: source.py (существующий)\n- операция: чтение\n'
            '- chunk: 1\n- оценка строк: 0\n- закрывает: нет\n'
            '### Шаг 2 — Изменить\n- файл: app.py (существующий)\n- операция: изменение\n'
            '- chunk: 1\n- оценка строк: 2\n- закрывает: claim-1\n',
            [('app.py', 'изменить')],
        ).replace('plan v7', 'plan v8')
        self.assertEqual(chunk_preconditions.plan_path_errors(self.root, text), [])
        self.assertEqual(chunk_preconditions.chunk_assignments(text)[1]['paths'], {'app.py'})

    def test_api_constraint_keeps_implementation_write(self):
        text = plan(
            '### Шаг 1 — Изменить алгоритм без изменения API\n'
            '- файл: app.py (существующий)\n- операция: изменение\n'
            '- действие: изменить алгоритм без изменения API\n',
            [('app.py', 'изменить')],
        )
        self.assertEqual(chunk_preconditions.plan_path_errors(self.root, text), [])

    def test_legacy_cards_keep_old_rules_and_unknown_operation_does_not_expand(self):
        legacy = plan(
            '### Шаг 1 — Обновить\n- файл: app.py (существующий)\n',
            [('app.py', 'изменить')],
        )
        self.assertEqual(chunk_preconditions.plan_path_errors(self.root, legacy), [])
        unknown = plan(
            '### Шаг 1 — Трогать\n- файл: app.py (существующий)\n- операция: maybe\n',
            [('app.py', 'изменить')],
        )
        errors = chunk_preconditions.plan_path_errors(self.root, unknown)
        self.assertTrue(any('Неизвестная операция' in item for item in errors), errors)

    def test_read_only_path_is_not_writable(self):
        text = plan(
            '### Шаг 1 — Прочитать\n- файл: app.py (существующий)\n- операция: чтение\n',
            [('app.py', 'изменить')],
        )
        errors = chunk_preconditions.plan_path_errors(self.root, text)
        self.assertTrue(any('чтен' in item for item in errors), errors)

    def test_unknown_operation_does_not_grant_write(self):
        unknown = plan(
            '### Шаг 1 — Трогать\n- файл: app.py (существующий)\n- операция: maybe\n',
            [('app.py', 'изменить')],
        )
        errors = chunk_preconditions.plan_path_errors(self.root, unknown)
        self.assertTrue(any('Неизвестная операция' in item for item in errors), errors)


if __name__ == '__main__':
    unittest.main()
