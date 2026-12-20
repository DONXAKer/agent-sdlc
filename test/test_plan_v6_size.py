"""Распознавание обоснования размера chunk в plan v6 (#327)."""

import hashlib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test import test_context_evidence as fixtures
from sdlc_common import size_explained

V6 = '''<!-- sdlc-template: plan v6 -->
- **База:** {base}
- **Вид базы:** snapshot
- **Одобрение:** Оператор · 2026-11-09

## Шаги

1. Сохранить межпутевой инвариант claim-1.

## Распределение chunk'ей

{reason}

## files_to_touch
| Путь | Что делаем |
|---|---|
{rows}
'''

V7_FIELD = '- **Почему этот chunk больше ориентира:** {reason}\n'


class PlanV6SizeTests(fixtures.ContextEvidenceTests):
    def v6_plan(self, reason, files=9):
        rows = '\n'.join(f'| file-{i}.py | правка |' for i in range(files))
        return V6.format(base=self.base, reason=reason, rows=rows)

    def test_v6_section_with_concrete_reason_is_explained(self):
        plan = self.v6_plan('Причина: неполный межпутевой инвариант нельзя разделить без потери проверки.')
        self.assertTrue(size_explained(plan))

    def test_v6_missing_or_placeholder_reason_is_not_explained(self):
        self.assertFalse(size_explained(self.v6_plan('chunk 1 правит связанные файлы.')))
        self.assertFalse(size_explained(self.v6_plan('Причина: ‹конкретная причина превышения›')))
        self.assertFalse(size_explained(self.v6_plan('')))

    def test_v7_keeps_current_field_contract(self):
        plan = '<!-- sdlc-template: plan v7 -->\n' + V7_FIELD.format(reason='общий контракт.')
        self.assertTrue(size_explained(plan))
        self.assertFalse(size_explained('<!-- sdlc-template: plan v7 -->\n' + V7_FIELD.format(reason='нет')))
        self.assertFalse(size_explained(
            '<!-- sdlc-template: plan v7 -->\n## Распределение chunk\'ей\n\n'
            'Причина: неполный межпутевой инвариант нельзя разделить.\n'))

    def test_prepare_keeps_approved_v6_plan_bytes(self):
        for i in range(9):
            (self.root / f'file-{i}.py').write_text('value = 1\n', encoding='utf-8')
        self.plan.write_text(self.v6_plan(
            'Причина: неполный межпутевой инвариант нельзя разделить без потери проверки.'),
            encoding='utf-8')
        self.snapshot()
        before = hashlib.sha256(self.plan.read_bytes()).hexdigest()
        journal = self.d / 'chunk-1-journal.md'
        journal.write_text(
            '**Подтвердил:** Оператор\nВыбранный шаг: 1\nмиграция плана не требуется\n## Попытки\n',
            encoding='utf-8')
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(hashlib.sha256(self.plan.read_bytes()).hexdigest(), before)

    def prepare_v6(self, reason):
        for i in range(9):
            (self.root / f'file-{i}.py').write_text('value = 1\n', encoding='utf-8')
        self.plan.write_text(self.v6_plan(reason), encoding='utf-8')
        self.snapshot()
        (self.d / 'chunk-1-journal.md').write_text(
            '**Подтвердил:** Оператор\nВыбранный шаг: 1\nмиграция плана не требуется\n## Попытки\n',
            encoding='utf-8')
        return self.prepare()

    def test_v6_positive_split_cause_is_explained(self):
        phrase = 'Разделение оставило бы проверку инварианта неполной между путями записи'
        self.assertTrue(size_explained(self.v6_plan(phrase)))
        result = self.prepare_v6(phrase)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_v6_negated_split_cause_is_not_explained(self):
        for phrase in ('причина не в разделении', 'не из-за разделения',
                       'Не из-за разделения chunk больше ориентира.'):
            with self.subTest(phrase=phrase):
                self.assertFalse(size_explained(self.v6_plan(phrase)))
        result = self.prepare_v6('причина не в разделении')
        self.assertNotEqual(result.returncode, 0)

    def test_v6_positive_contrast_is_explained(self):
        phrases = (
            'Размер нужен не только для читаемости, но и потому что разделение оставило бы проверку инварианта неполной.',
            'Причина в неполной проверке инварианта, а не количество файлов.',
        )
        for phrase in phrases:
            with self.subTest(phrase=phrase):
                self.assertTrue(size_explained(self.v6_plan(phrase)))
        result = self.prepare_v6(phrases[1])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_v6_neutral_mention_is_not_explained(self):
        phrase = 'Chunk разделяет связанные файлы и проверяет инвариант.'
        self.assertFalse(size_explained(self.v6_plan(phrase)))
        result = self.prepare_v6(phrase)
        self.assertNotEqual(result.returncode, 0)

    def test_v7_field_still_accepts_concrete_reason_without_v6_section(self):
        plan = '<!-- sdlc-template: plan v7 -->\n' + V7_FIELD.format(reason='общий контракт.')
        self.assertTrue(size_explained(plan))
        self.assertFalse(size_explained(
            '<!-- sdlc-template: plan v7 -->\n## Распределение chunk\'ей\n\n'
            'Разделение оставило бы проверку инварианта неполной между путями записи.\n'))


if __name__ == '__main__':
    unittest.main()
