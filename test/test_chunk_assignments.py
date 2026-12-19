"""Проверки области, размера и распределения claims в плане из нескольких chunks."""

import unittest

import test_context_evidence as fixtures
from test_issue_regressions import flow
from sdlc_common import CHUNK_FILES, CHUNK_LINES, chunk_assignments, parse_line_estimate


class ChunkAssignmentsTests(unittest.TestCase):
    setUp = fixtures.ContextEvidenceTests.setUp
    git = fixtures.ContextEvidenceTests.git
    tool = fixtures.ContextEvidenceTests.tool
    snapshot = fixtures.ContextEvidenceTests.snapshot
    prepare = fixtures.ContextEvidenceTests.prepare
    write = fixtures.ContextEvidenceTests.write

    def assign(self, numbers, lines=5):
        original = self.plan.read_text('utf-8')
        prefix = ''.join(line + '\n' for line in original.splitlines() if line.startswith('- **'))
        paths = [f'module_{i}.py' for i in range(len(numbers))]
        claims = [f'claim-{i+1}' for i in range(len(numbers))]
        cards = [f'### Шаг {i+1} — создать модуль\n- chunk: {n}\n- файл: `{path}` (новый)\n'
                 f'- оценка строк: {lines}\n- закрывает: {cid}\n'
                 for i, (n, path, cid) in enumerate(zip(numbers, paths, claims))]
        table = '## files_to_touch\n| Путь | Что делаем |\n|---|---|\n'
        plan = prefix + ''.join(cards) + table + ''.join(f'| {path} | [new] создать |\n' for path in paths)
        self.plan.write_text(plan, encoding='utf-8')
        (self.d / 'intent.md').write_text('**Контур:** мелкий\n' + ''.join(
            f'| {cid} | Получить результат | Проверить результат |\n' for cid in claims), encoding='utf-8')
        return plan, claims

    def test_prepare_limits_only_current_chunk_and_scope_rejects_foreign_paths(self):
        self.snapshot()
        self.assign([1]*4 + [2]*4 + [3]*4)
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for k, module in enumerate(('module_0.py', 'module_4.py', 'outside.py'), 1):
            with self.subTest(path=module):
                (self.root / module).write_text('value = 1\n', encoding='utf-8')
                self.write(k)
                for suffix in ('chunk', 'diff'):
                    patch = self.d / f'chunk-1-attempt-{k}-{suffix}.patch'
                    result = self.tool('gates/scope.py', 'outside', self.root, self.d.name, patch)
                    self.assertEqual(result.returncode, int(k != 1), result.stdout + result.stderr)
                    if k != 1:
                        self.assertIn(module, result.stdout)
                (self.root / module).unlink()

    def test_prepare_refuses_oversized_path_or_line_count(self):
        self.snapshot()
        for numbers, lines in (([1]*(CHUNK_FILES+1) + [2], 1), ([1, 2], CHUNK_LINES+1)):
            with self.subTest(numbers=numbers, lines=lines):
                plan, _ = self.assign(numbers, lines)
                self.plan.write_text(plan + '\nПочему этот chunk больше ориентира: общий контракт.\n', encoding='utf-8')
                result = self.prepare()
                self.assertEqual(result.returncode, 1)
                self.assertIn('Раздели chunk-1', result.stdout + result.stderr)
                self.assertFalse((self.d / '.chunk-1-preconditions.json').exists())

    def test_five_steps_route_exact_claims_and_handoff_requires_all(self):
        plan, claims = self.assign([1, 2, 3, 4, 5])
        for number, claim in enumerate(claims, 1):
            expected, errors = flow.claims_for_chunk(plan, number, set(claims), local_plan=True)
            self.assertEqual((expected, errors), ({claim}, []))
            report = f'## 1. Пункты приёмки\n| {claim} | Результат | ✅ | тест | н/п |\n'
            self.assertEqual(flow.acceptance_claim_errors(report, expected), [])
            self.assertTrue(flow.acceptance_claim_errors(report.replace(claim, 'claim-8'), expected))
            self.assertTrue(flow.acceptance_claim_errors(report + '| claim-8 | Лишний | ✅ | тест | н/п |\n', expected))
        self.assertTrue(flow.multi_chunk_context(self.d, plan))
        handoff = '## Сводка claims\n| Claim | Статус | Основание и продолжение |\n|---|---|---|\n'
        handoff += ''.join(f'| {claim} | passed | Проверено |\n' for claim in claims)
        intent = (self.d / 'intent.md').read_text('utf-8')
        self.assertEqual(flow.handoff_claim_status_errors(handoff, intent, True), [])
        self.assertTrue(flow.handoff_claim_status_errors(handoff.replace('| claim-5 |', '| claim-1 |'), intent, True))

    def test_single_chunk_accepts_template_notes_and_subject_matter(self):
        plan = self.plan.read_text('utf-8')
        plan += ('\nДля нескольких chunks заполни номер и оценку строк в каждой карточке до одобрения.\n'
                 '### Шаг 1 — описать chunk 2 в справке\n- закрывает: claim-1\n')
        self.assertEqual(flow.claims_for_chunk(plan, 1, {'claim-1'}), ({'claim-1'}, []))
        plan += ('\n### Шаг 2 — завершить работу\n- закрывает: claim-2\n'
                 '\n| Шаг | Claims |\n|---|---|\n| 1 | claim-1 |\n| 2 | claim-2 |\n')
        claims = {'claim-1', 'claim-2'}
        self.assertEqual(flow.claims_for_chunk(plan, 1, claims), (claims, []))

    def test_unrecognized_chunk_table_fails_before_prepare(self):
        self.snapshot()
        text = self.plan.read_text('utf-8')
        claims = [f'claim-{number}' for number in range(1, 7)]
        (self.d / 'intent.md').write_text('**Контур:** мелкий\n' + ''.join(
            f'| {claim} | Результат | Проверить результат |\n' for claim in claims), encoding='utf-8')
        table = '| Назначение | Chunk |\n|---|---|\n' + ''.join(
            f'| {claim} | {number} |\n' for number, claim in enumerate(claims, 1))
        self.plan.write_text(text + '\n## Распределение\n' + table, encoding='utf-8')
        result = self.prepare()
        self.assertEqual(result.returncode, 1)
        self.assertIn('Используй карточки', result.stdout + result.stderr)
        self.assertFalse((self.d / '.chunk-1-preconditions.json').exists())
        self.assertTrue(flow.claims_for_chunk(self.plan.read_text('utf-8'), 1, set(claims))[1])

    def test_unmapped_step_claim_table_is_not_a_single_chunk(self):
        self.snapshot()
        claims = {f'claim-{number}' for number in range(1, 7)}
        mapping = '''## Распределение claims по шагам

| Шаг | Покрываемые claims | Изменения | Обязательная проверка и ожидаемое наблюдение |
|---|---|---|---|
| 1. Первый результат | claim-1 | путь A | проверка A |
| 2. Второй результат | claim-2, claim-5, claim-6 | путь B | проверка B |
| 3. Третий результат | claim-2, claim-3, claim-5 | путь C | проверка C |
| 4. Четвёртый результат | claim-2, claim-4, claim-6 | путь D | проверка D |
| 5. Итоговый результат | claim-1, claim-2, claim-3, claim-4, claim-5, claim-6 | пути A–D | общая проверка |
'''
        plan = self.plan.read_text('utf-8') + '\n' + mapping
        self.plan.write_text(plan, encoding='utf-8')
        (self.d / 'intent.md').write_text('**Контур:** мелкий\n' + ''.join(
            f'| {claim} | Результат | Проверить результат |\n' for claim in sorted(claims)), encoding='utf-8')
        prepared = self.prepare()
        self.assertEqual(prepared.returncode, 1, prepared.stdout + prepared.stderr)
        self.assertIn('Используй карточки', prepared.stdout + prepared.stderr)
        self.assertFalse((self.d / '.chunk-1-preconditions.json').exists())
        expected, errors = flow.claims_for_chunk(plan, 1, claims)
        self.assertEqual(expected, set())
        self.assertTrue(errors)
        self.assertTrue(flow.multi_chunk_context(self.d, plan))
        reordered = mapping.replace(
            '| Шаг | Покрываемые claims | Изменения | Обязательная проверка и ожидаемое наблюдение |',
            '| Изменения | Шаг | Покрываемые claims | Обязательная проверка и ожидаемое наблюдение |',
        )
        for old, new in (
            ('| 1. Первый результат | claim-1 | путь A | проверка A |', '| путь A | 1. Первый результат | claim-1 | проверка A |'),
            ('| 2. Второй результат | claim-2, claim-5, claim-6 | путь B | проверка B |', '| путь B | 2. Второй результат | claim-2, claim-5, claim-6 | проверка B |'),
            ('| 3. Третий результат | claim-2, claim-3, claim-5 | путь C | проверка C |', '| путь C | 3. Третий результат | claim-2, claim-3, claim-5 | проверка C |'),
            ('| 4. Четвёртый результат | claim-2, claim-4, claim-6 | путь D | проверка D |', '| путь D | 4. Четвёртый результат | claim-2, claim-4, claim-6 | проверка D |'),
            ('| 5. Итоговый результат | claim-1, claim-2, claim-3, claim-4, claim-5, claim-6 | пути A–D | общая проверка |', '| пути A–D | 5. Итоговый результат | claim-1, claim-2, claim-3, claim-4, claim-5, claim-6 | общая проверка |'),
        ):
            reordered = reordered.replace(old, new)
        self.assertTrue(flow.describes_multiple_chunks(reordered))
        self.assertTrue(flow.claims_for_chunk(reordered, 1, claims)[1])
        partial_plan = (self.plan.read_text('utf-8').replace(mapping, '').rstrip() + '\n'
                        + '### Шаг 1 — описать первый результат\n- закрывает: claim-1\n'
                        + mapping)
        self.plan.write_text(partial_plan, encoding='utf-8')
        prepared_partial = self.prepare()
        self.assertEqual(prepared_partial.returncode, 1,
                         prepared_partial.stdout + prepared_partial.stderr)
        self.assertIn('Используй карточки', prepared_partial.stdout + prepared_partial.stderr)
        self.assertFalse((self.d / '.chunk-1-preconditions.json').exists())
        self.assertTrue(flow.claims_for_chunk(partial_plan, 1, claims)[1])

    def test_single_chunk_step_claim_summary_is_not_a_chunk_assignment(self):
        plan = '''### Шаг 1 — описать первый результат
- закрывает: claim-1

### Шаг 2 — описать второй результат
- закрывает: claim-2

| Шаг | Покрываемые claims | Изменения | Обязательная проверка и ожидаемое наблюдение |
|---|---|---|---|
| 1. Первый результат | claim-1 | путь | проверка |
| 2. Второй результат | claim-2 | путь | проверка |
'''
        plan += ('\n## Проверки\n'
                 'Verify rejection of a fixture with five chunks.\n'
                 'Test input: Chunks 3-4 depend on chunk 2.\n'
                 'Overall plan includes five chunks.\n')
        claims = {'claim-1', 'claim-2'}
        self.assertEqual(flow.claims_for_chunk(plan, 1, claims), (claims, []))
        self.assertFalse(flow.multi_chunk_context(self.d, plan))

    def test_local_single_chunk_summary_keeps_original_step_numbers(self):
        plan = '''### Шаг 3 — описать третий результат
- закрывает: claim-1

### Шаг 4 — описать четвёртый результат
- закрывает: claim-2

| Шаг | Покрываемые claims | Изменения | Обязательная проверка и ожидаемое наблюдение |
|---|---|---|---|
| 3. Третий результат | claim-1 | путь C | проверка C |
| 4. Четвёртый результат | claim-2 | путь D | проверка D |
'''
        self.assertEqual(flow.claims_for_chunk(plan, 1, {'claim-1', 'claim-2'}),
                         ({'claim-1', 'claim-2'}, []))
        self.assertFalse(flow.multi_chunk_context(self.d, plan))

    def test_explicit_chunk_count_supports_two_digit_values(self):
        plan = '- число chunks: 12\n'
        self.assertTrue(flow.describes_multiple_chunks(plan))
        self.assertTrue(flow.claims_for_chunk(plan, 1, {'claim-1'})[1])

    def test_test_prose_does_not_define_chunk_assignments(self):
        plan = ('### Шаг 1 — выполнить проверку\n- закрывает: claim-1\n'
                '- число chunks: 1\n\n## Проверки\n'
                'Verify rejection of a fixture with five chunks.\n'
                'Test input: Chunks 3-4 depend on chunk 2.\n'
                'Overall plan includes five chunks.\n')
        self.assertEqual(flow.claims_for_chunk(plan, 1, {'claim-1'}), ({'claim-1'}, []))

    def plan_with_estimate(self, estimate):
        return (
            '<!-- sdlc-template: plan v6 -->\n'
            '### Шаг 1 — создать модуль\n'
            '- chunk: 1\n'
            '- файл: `module_0.py` (новый)\n'
            f'- оценка строк: {estimate}\n'
            '- закрывает: claim-1\n'
            '## files_to_touch\n| Путь | Что делаем |\n|---|---|\n| module_0.py | [new] создать |\n'
        )

    def test_plan_v6_added_deleted_estimate_counts_changed_lines(self):
        groups = chunk_assignments(self.plan_with_estimate('+100 / −20'))
        self.assertEqual(groups[1]['lines'], 120)
        self.assertEqual(parse_line_estimate('+100 / -20'), 120)

    def test_plan_v6_zero_estimate_and_damaged_records(self):
        groups = chunk_assignments(self.plan_with_estimate('+0 / −0'))
        self.assertEqual(groups[1]['lines'], 0)
        for damaged in ('+100', '100 / −20', '+-10 / −5', '++100 / −20', '+100 / −', '+100/−20/−1'):
            with self.subTest(estimate=damaged):
                with self.assertRaises(ValueError):
                    chunk_assignments(self.plan_with_estimate(damaged))

    def test_plan_v7_numeric_estimate_keeps_previous_result(self):
        groups = chunk_assignments(self.plan_with_estimate('120').replace('plan v6', 'plan v7'))
        self.assertEqual(groups[1]['lines'], 120)
        with self.assertRaises(ValueError):
            chunk_assignments(self.plan_with_estimate('-5'))


if __name__ == '__main__':
    unittest.main()
