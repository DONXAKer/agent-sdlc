"""Регрессии метрик, одобрения, размера, журнала, контура и стоимости snapshot diff."""

import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from test import test_snapshot_base as fixtures
from test.evidence_fixtures import parser_receipt
import snapshot_base
import chunk_preconditions
from test.snapshot_diff_reference import full_snapshot_diff

spec = importlib.util.spec_from_file_location('issue_flow', fixtures.TOOLS / 'flow-verdict.py')
flow = importlib.util.module_from_spec(spec)
spec.loader.exec_module(flow)


class ParserRegressions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_verify_requires_signed_inapplicability_for_each_skipped_gate(self):
        slug = 'green'
        shutil.copytree(ROOT / 'test/flow-verdict-corpus' / slug, self.root, dirs_exist_ok=True)
        path = self.root / '.sdlc' / slug / 'verification-report-1-attempt-1.md'
        report = path.read_text(encoding='utf-8').replace('| Тесты | ✅ |', '| Тесты | ⏭ |')
        table = '| Гейт | Почему бессмыслен для этого diff\'а | Утвердил (человек) |\n|---|---|---|\n'
        for rows, expected in (('', 1), ('| Сборка | Нет исполняемого кода | Оператор |', 1),
                               ('| Тесты | Нет исполняемого кода | — |', 1),
                               ('| Тесты | Нет исполняемого кода | Оператор |', 0)):
            with self.subTest(rows=rows):
                path.write_text(report.replace('строк неприменимости нет', table + rows), encoding='utf-8')
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(flow.main(self.root, slug, at='verify'), expected, output.getvalue())
        body = report.replace('| Тесты | ⏭ |', '| Тесты | ✅ |').replace(
            '| claim-1 | пример работает | ✅ |', '| claim-1 | пример работает | ⏭ |')
        path.write_text(body.replace('строк неприменимости нет', table + '| claim-1 | Причина | Оператор |'),
                        encoding='utf-8')
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(flow.main(self.root, slug, at='verify'), 1, output.getvalue())
        self.assertIn('⏭ без подписанной неприменимости', output.getvalue())

    def test_early_gate_pass_requires_an_existing_local_artifact(self):
        report = ('## Гейты\n\n### Гейты ранних этапов\n\n'
                  '| Вывод claims | 2 | ✅ | [Отчёт](exploration-report.md#результат) |\n')
        self.assertEqual(flow.early_gate_status(self.root, report, 'Вывод claims', '2'), set())
        (self.root / 'exploration-report.md').write_text('# Результат\n', encoding='utf-8')
        self.assertEqual(flow.early_gate_status(self.root, report, 'Вывод claims', '2'), {'✅'})
        (self.root / 'exploration-report.md').write_text('- **Гейт «Вывод claims»:** ❌ — ошибка\n',
                                                       encoding='utf-8')
        self.assertEqual(flow.early_gate_status(self.root, report, 'Вывод claims', '2'), set())
        (self.root / 'intent.md').write_text('# Задача\n', encoding='utf-8')
        wrong_reference = report.replace('exploration-report.md', 'intent.md')
        self.assertEqual(flow.early_gate_status(
            self.root, wrong_reference, 'Вывод claims', '2', 'exploration-report.md'), set())

    def test_verify_requires_early_gate_result_and_matching_plan_status(self):
        slug = 'green'
        shutil.copytree(ROOT / 'test/flow-verdict-corpus' / slug, self.root, dirs_exist_ok=True)
        artifacts = self.root / '.sdlc'
        gates = artifacts / 'gates.md'
        gates.write_text(gates.read_text(encoding='utf-8').replace(
            '## Долг', '| Полнота приёмочного листа | да | этап 4 | План |\n\n## Долг'), encoding='utf-8')
        report = artifacts / slug / 'verification-report-1-attempt-1.md'
        plan = artifacts / slug / 'plan.md'
        early = ('### Гейты ранних этапов\n\n| Гейт | Этап | Статус | Где виден |\n'
                 '|---|---|---|---|\n| Полнота приёмочного листа | 4 | ✅ | plan.md |\n\n')
        body = report.read_text(encoding='utf-8')
        for show_report, show_plan, expected in ((False, False, 1), (True, False, 1), (True, True, 0)):
            with self.subTest(report=show_report, plan=show_plan):
                if show_report:
                    report.write_text(body.replace('## 1. Пункты', early + '## 1. Пункты'), encoding='utf-8')
                if show_plan:
                    with plan.open('a', encoding='utf-8') as stream:
                        stream.write('\n## Полнота листа\n\n- **Статус:** ✅ — проверено\n')
                    parser_receipt(artifacts / slug)
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(flow.main(self.root, slug, at='verify'), expected, output.getvalue())

    def test_preparation_rejects_duplicate_claim_ids(self):
        intent = '| claim-1 | Первый | Проверка |\n| `claim-1` [edge] | Второй | Проверка |\n'
        checks = flow.preparation_checks(intent, '| claim-1 | Проверка |', '', small=True)
        self.assertIn((False, 'claim-ID уникальны', 'повторные ID: claim-1'), checks)

    def test_plans_document_required_size_explanation(self):
        templates = [ROOT / 'templates/plan.template.md',
                     *(ROOT / 'implementations').glob('*/skills/*/templates/plan.template.md')]
        marker = '- **Почему этот chunk больше ориентира:** ‹конкретная причина превышения›'
        for template in templates:
            with self.subTest(template=template):
                text = template.read_text(encoding='utf-8')
                self.assertIn(marker, text)
                self.assertFalse(flow.size_explained(text))
                self.assertFalse(flow.size_explained(text.replace('‹конкретная причина превышения›', 'н/п')))
                self.assertTrue(flow.size_explained(
                    text.replace('‹конкретная причина превышения›', 'Доказательства требуют одного сквозного теста.')))

    def test_handoff_detects_chunks_from_report_paths(self):
        first_report = Path('verification-report-1-attempt-2.md')
        second_report = Path('verification-report-2-attempt-1.md')
        self.assertFalse(flow.multi_chunk_context(self.root, '', [first_report]))
        self.assertTrue(flow.multi_chunk_context(self.root, '', [first_report, second_report]))

    def test_handoff_detects_two_digit_archived_chunk_before_its_report(self):
        (self.root / '.chunk-10-plan.md').write_text('', encoding='utf-8')
        first_report = Path('verification-report-1-attempt-1.md')
        self.assertTrue(flow.multi_chunk_context(self.root, '', [first_report]))

    def test_verify_rejects_success_for_patch_changed_by_tests(self):
        slug = 'snapshot-valid'
        shutil.copytree(ROOT / 'test/flow-verdict-corpus' / slug, self.root, dirs_exist_ok=True)
        path = self.root / '.sdlc' / slug / 'chunk-1-attempt-1-evidence.json'
        evidence = json.loads(path.read_text(encoding='utf-8'))
        evidence['tests_changed_tree'] = True
        path.write_text(json.dumps(evidence), encoding='utf-8')
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(flow.main(self.root, slug, at='verify'), 1)
        self.assertIn('команда тестов изменила дерево', output.getvalue())

    def test_metrics_ignore_absence_and_count_distinct_cycles(self):
        def metrics(classes):
            for n, value in enumerate(classes):
                d = self.root / '.sdlc' / str(n)
                d.mkdir(parents=True, exist_ok=True)
                (d / 'intent.md').write_text('Задача', encoding='utf-8')
                (d / 'handoff.md').write_text(value, encoding='utf-8')
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(flow.do_metrics(self.root), 0)
            return output.getvalue()
        absent = '- **Имя:** нет\n- **Класс:** н/п\n'
        real = '- **Имя:** Ошибка\n- **Класс:** неверная граница\n'
        self.assertIn('Класс»: 0 · повторившихся на ≥2 витках: 0', metrics([absent, absent]))
        self.assertIn('Класс»: 1 · повторившихся на ≥2 витках: 1', metrics([absent + real, real]))
        result = metrics([real + real, absent])
        self.assertIn('повторившихся на ≥2 витках: 0', result)
        self.assertNotIn('ПОВТОР «н/п»', result)

    def test_verify_claims_are_limited_to_plan_step_and_keep_id_validation(self):
        plan = '''### Шаг 1 — изменить первый модуль
- закрывает: claim-1, claim-3.
### Шаг 2 — изменить второй модуль
- закрывает: claim-2.
### Шаг 3 — добавить итоговую проверку
- закрывает: claim-4.
- **Уходит следующим chunk'ам:** claim-2 — chunk 2; claim-4 — chunk 3
'''
        self.assertEqual(flow.claims_for_chunk(plan, 1), ({'claim-1', 'claim-3'}, []))
        grouped = plan.replace("claim-2 — chunk 2; claim-4 — chunk 3", "claim-2, claim-4 — chunk 2")
        self.assertEqual(flow.deferred_claim_chunks(grouped), {'claim-2': 2, 'claim-4': 2})
        expected = {'claim-1', 'claim-3'}
        report = '''## 1. Пункты приёмки
| claim-1 | Первый пункт | ✅ | проверка | н/п |
| claim-3 | Третий пункт | ✅ | проверка | н/п |
'''
        self.assertEqual(flow.acceptance_claim_errors(report, expected), [])
        self.assertEqual(flow.acceptance_claim_errors(report.replace('| claim-3 |', '| claim-2 |'), expected),
                         ['неизвестные ID: claim-2', 'отсутствуют ID: claim-3'])
        duplicate = report + '| claim-1 | Дубликат | ✅ | проверка | н/п |\n'
        self.assertEqual(flow.acceptance_claim_errors(duplicate, expected), ['повторные ID: claim-1'])
        self.assertTrue(flow.claims_for_chunk(plan, 4)[1])
        self.assertEqual(flow.claims_for_chunk(plan, 1, {'claim-1', 'claim-2', 'claim-3', 'claim-4', 'claim-5'}),
                         (expected, ['план не назначает ID: claim-5']))

    def test_verify_allows_chunk_with_no_claims_until_later_chunk(self):
        closes = "\u0437\u0430\u043a\u0440\u044b\u0432\u0430\u0435\u0442"
        plan = (
            "### Шаг 1 \u2014 preparation\n"
            f"- {closes}: \u043d\u0435\u0442\n"
            "### Шаг 2 \u2014 final checks\n"
            f"- {closes}: claim-1\n"
            "- **Уходит следующим chunk'ам:** claim-1 — chunk 2\n"
        )
        claims = {"claim-1"}
        self.assertEqual(flow.claims_for_chunk(plan, 1, claims), (set(), []))
        self.assertEqual(flow.claims_for_chunk(plan, 2, claims), ({"claim-1"}, []))

    def test_verify_checks_only_current_chunk_claims_end_to_end(self):
        shutil.copytree(ROOT / 'test/flow-verdict-corpus/green', self.root, dirs_exist_ok=True)
        d = self.root / '.sdlc/green'
        plan = d / 'plan.md'
        plan.write_text(plan.read_text(encoding='utf-8') +
                        '\n### Шаг 1 — первый\n- закрывает: claim-1, claim-3.\n'
                        '### Шаг 2 — второй\n- закрывает: claim-2.\n'
                        "- **Уходит следующим chunk'ам:** claim-2 — chunk 2\n", encoding='utf-8')
        report = next(d.glob('verification-report-*.md'))
        original = report.read_text(encoding='utf-8')
        current = '\n'.join(line for line in original.splitlines()
                            if not (line.startswith('| claim-') and not
                                    (line.startswith('| claim-1') or line.startswith('| claim-3')))) + '\n'
        current += '\n## Продолжение\nclaim-2 перейдёт в chunk-2.\n'
        report.write_text(current, encoding='utf-8')
        parser_receipt(d)

        def verdict():
            with contextlib.redirect_stdout(io.StringIO()) as output:
                result = flow.main(self.root, 'green', 'verify')
            return result, output.getvalue()

        result, output = verdict()
        self.assertEqual(result, 0, output)
        report.write_text(current.replace('| claim-3 |', ''), encoding='utf-8')
        result, output = verdict()
        self.assertEqual(result, 1)
        self.assertIn('отсутствуют ID: claim-3', output)
        report.write_text(current.replace('| claim-3 |',
                                           '| claim-1 | Дубликат | ✅ | проверка | н/п |\n| claim-3 |'),
                           encoding='utf-8')
        result, output = verdict()
        self.assertEqual(result, 1)
        self.assertIn('повторные ID: claim-1', output)
        report.write_text(current.replace('| claim-3 |', '| claim-2 |'), encoding='utf-8')
        result, output = verdict()
        self.assertEqual(result, 1)
        self.assertIn('неизвестные ID: claim-2', output)

        (d / 'chunk-1-attempt-1-diff.patch').write_text(
            'diff --git a/example.txt b/example.txt\n--- a/example.txt\n+++ b/example.txt\n'
            '@@ -1 +1 @@\n-before\n+after\n', encoding='utf-8')
        answer = self.root / 'review.json'
        answer.write_text(json.dumps({
            'claims': [{'id': claim, 'status': 'passed',
                        'evidence': [{'path': 'example.txt', 'anchor': 'hunk'}], 'remediation': ''}
                       for claim in ('claim-1', 'claim-3')],
            'findings': [], 'scope': [], 'invariants': [],
            'invariants_semantics': 'confirmed-only', 'regressions': [], 'retry_instruction': ''}),
            encoding='utf-8')
        validated = subprocess.run([sys.executable, str(fixtures.TOOLS / 'review-validate.py'),
                                    str(self.root), 'green', '1', '1', str(answer)],
                                   capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(validated.returncode, 0, validated.stdout + validated.stderr)
        receipt = json.loads((d / '.review-validation-1-attempt-1.json').read_text(encoding='utf-8'))
        self.assertEqual(receipt['claim_ids'], ['claim-1', 'claim-3'])

    def test_handoff_keeps_full_claim_status_list_without_future_reports(self):
        plan = '''### Шаг 1 — текущий
- закрывает: claim-1, claim-3.
### Шаг 2 — следующий
- закрывает: claim-2.
- **Уходит следующим chunk'ам:** claim-2 — chunk 2
'''
        intent = '| claim-1 | A |\n| claim-2 | B |\n| claim-3 | C |\n'
        report = '''## 1. Пункты приёмки
| claim-1 | A | ✅ | доказательство | н/п |
| claim-3 | C | ✅ | доказательство | н/п |
'''
        d = self.root / '.sdlc/handoff-history'
        d.mkdir(parents=True)
        (d / 'plan.md').write_text('### Шаг 1 — новая версия\n- закрывает: claim-2.\n', encoding='utf-8')
        (d / 'intent.md').write_text(intent + '| claim-4 | D |\n', encoding='utf-8')
        (d / '.chunk-1-plan.md').write_text(plan, encoding='utf-8')
        (d / '.chunk-1-intent.md').write_text(intent, encoding='utf-8')
        self.assertEqual(flow.handoff_claim_errors(
            d, [(Path('verification-report-1-attempt-1.md'), report)]), [])
        handoff = '''## Сводка claims
| Claim | Статус | Основание и продолжение |
|---|---|---|
| claim-1 | passed | тест выполнен |
| claim-2 | manual | нужна ручная проверка |
| claim-3 | uncertain | проверить при следующем запуске |
| claim-4 | manual | следующая сессия |
'''
        older = '''## Виток 1 — старый
| Claim | Статус | Основание и продолжение |
|---|---|---|
| claim-1 | passed | устаревшая сводка |
'''
        latest = '''## Виток 2 — текущий
''' + handoff
        self.assertEqual(flow.handoff_claim_status_errors(older + latest, intent + '| claim-4 | D |\n', True), [])
        self.assertTrue(flow.handoff_claim_status_errors(
            older + latest.replace('| claim-2 |', '| claim-1 |'), intent + '| claim-4 | D |\n', True))
        self.assertTrue(flow.handoff_claim_status_errors(
            older + latest.replace('| claim-3 |', ''), intent + '| claim-4 | D |\n', True))
        for version, expected in ((4, []), (5, ['handoff не содержит полной таблицы claims'])):
            with self.subTest(version=version):
                document = f'<!-- sdlc-template: handoff v{version} -->\n' + older.split('|')[0]
                self.assertEqual(flow.handoff_claim_status_errors(document, intent, True), expected)

    def test_review_invariants_are_nonblocking_but_real_categories_block(self):
        d = self.root / '.sdlc/review-regression'
        d.mkdir(parents=True)
        report_path = d / 'verification-report-1-attempt-1.md'
        report = '| Ревью независимым агентом | ✅ | подтверждённое ревью |\n'
        (d / 'chunk-1-attempt-1-diff.patch').write_text('diff --git a/app.py b/app.py\n', encoding='utf-8')
        (d / 'intent.md').write_text('| claim-1 | текущий пункт |\n| claim-2 | будущий пункт |\n', encoding='utf-8')
        archived_plan = ('### Шаг 1 — текущий\n- закрывает: claim-1.\n'
                         '### Шаг 2 — следующий\n- закрывает: claim-2.\n'
                         "- **Уходит следующим chunk'ам:** claim-2 — chunk 2\n")
        (d / '.chunk-1-plan.md').write_text(archived_plan, encoding='utf-8')
        (d / '.chunk-1-intent.md').write_text((d / 'intent.md').read_text(encoding='utf-8'), encoding='utf-8')
        (d / 'plan.md').write_text('### Шаг 2 — новая версия\n- закрывает: claim-2.\n', encoding='utf-8')

        def check(section):
            review_path = d / 'chunk-1-attempt-1-review.md'
            raw = json.dumps({'claims': [{'id': 'claim-1', 'status': 'passed'}],
                              'invariants_semantics': 'confirmed-only',
                              'findings': [], 'scope': [], 'invariants': [],
                              'regressions': [], 'retry_instruction': '', **section}, ensure_ascii=False).encode()
            review_path.write_bytes(raw)
            record = {'version': 2, 'tool': 'review-validate.py', 'slug': d.name,
                      'chunk': 1, 'attempt': 1,
                      'review_sha256': fixtures.snapshot_base.digest(raw),
                      'patch_sha256': fixtures.snapshot_base.digest(
                          (d / 'chunk-1-attempt-1-diff.patch').read_bytes()),
                      'review_path': review_path.name, 'source_review_path': 'review.json'}
            (d / '.review-validation-1-attempt-1.json').write_text(json.dumps(record), encoding='utf-8')
            with patch.object(flow, 'gate_passed', return_value=True):
                return flow.review_report_errors(d, report_path, report)

        self.assertEqual(check({'invariants': [{'kind': 'invariant', 'summary': 'подтверждено'}]}), [])
        self.assertEqual(check({'invariants': [{'kind': 'invariant',
                                                'summary': 'Инвариант не нарушен.'}]}), [])
        # Критерий Git-результата остаётся uncertain до разрешённой Git-операции.
        (d / 'intent.md').write_text('| claim-1 [git-result:parents] | tree | git check |\n| claim-2 | future | manual |\n', encoding='utf-8')
        (d / '.chunk-1-intent.md').write_text((d / 'intent.md').read_text(encoding='utf-8'), encoding='utf-8')
        (d / 'git-operation.json').write_text(json.dumps({'deferred': {'claim-1': 'parents'}}), encoding='utf-8')
        self.assertEqual(check({'claims': [{'id': 'claim-1', 'status': 'uncertain'}]}), [])
        self.assertTrue(check({'claims': [{'id': 'claim-1', 'status': 'manual'}]}))
        passed_report = report + '**passed:** true\n'
        report = passed_report
        self.assertTrue(check({'claims': [{'id': 'claim-1', 'status': 'uncertain'}]}))
        report = report.split('**passed:** true')[0]
        (d / 'git-operation.json').unlink()
        self.assertTrue(check({'claims': [{'id': 'claim-1', 'status': 'uncertain'}]}))
        archived_intent = d / '.chunk-1-intent.md'
        original_intent = archived_intent.read_text(encoding='utf-8')
        archived_intent.write_text(original_intent.replace('[git-result:parents]', '[manual]'), encoding='utf-8')
        self.assertEqual(check({'claims': [{'id': 'claim-1', 'status': 'manual'}]}), [])
        archived_intent.write_text(original_intent.replace('claim-1 [git-result:parents]', '`claim-1 [manual]`'),
                                   encoding='utf-8')
        self.assertEqual(check({'claims': [{'id': 'claim-1', 'status': 'manual'}]}), [])
        self.assertTrue(check({'claims': [{'id': 'claim-1', 'status': 'failed'}]}))
        archived_intent.write_text(original_intent, encoding='utf-8')

        for summary in ('Инвариант не выполняется', 'Нарушений нет', 'No violations found',
                        'Failure handling preserves the invariant',
                        'Invariant not violated; another invariant broken'):
            with self.subTest(legacy_summary=summary):
                self.assertTrue(check({'invariants': [{'kind': 'invariant', 'summary': summary}],
                                      'invariants_semantics': None}))
        self.assertTrue(check({'claims': [{'id': 'claim-1', 'status': 'passed'},
                                          {'id': 'claim-2', 'status': 'uncertain'}]}))
        self.assertTrue(check({'claims': []}))
        self.assertTrue(check({'claims': [{'id': 'claim-1', 'status': 'passed'},
                                          {'id': 'claim-1', 'status': 'passed'}]}))
        for category in ('findings', 'scope', 'regressions'):
            with self.subTest(category=category):
                self.assertTrue(check({category: [{'summary': 'найдено'}]}))
        for status in ('failed', 'uncertain', 'manual'):
            with self.subTest(status=status):
                self.assertTrue(check({'claims': [{'id': 'claim-1', 'status': status}]}))
        self.assertTrue(check({'claims': [{'id': 'claim-1', 'status': 'unknown'}]}))

        validator = flow.review_validator()
        response = {'claims': [], 'findings': [], 'scope': [], 'invariants': [],
                    'regressions': [], 'retry_instruction': '',
                    'invariants_semantics': 'confirmed-only'}
        self.assertEqual(validator.validate(response, set(), set())[0], [])
        response['invariants_semantics'] = 'legacy'
        self.assertTrue(validator.validate(response, set(), set())[0])

    def test_delegated_approval_and_negative_controls(self):
        prefix = '- **Одобрение:** '
        positive = ('Пользователь поручил вести цель через $sdlc-run, задача задаёт scope, '
                    'техническая приёмка делегирована; отдельное повторное согласование не требуется.')
        self.assertTrue(flow.plan_approved(prefix + positive))
        self.assertTrue(flow.plan_approved(prefix + 'Пользователь делегировал выполнение текущего плана через AGENTS.md.'))
        for value in ('', 'не одобрен — вернуться после 2026-11-10',
                      'ожидается решение к 2026-11-10', 'делегировано, основание неизвестно',
                      'Пользователь не поручил работу через $sdlc-run',
                      'Пользователь поручил изучить AGENTS.md.',
                      'Пользователь разрешил только чтение AGENTS.md.',
                      'Пользователь поручил выполнить аудит AGENTS.md.',
                      'Пользователь поручил выполнить анализ AGENTS.md.',
                      positive + ' Ожидается решение человека.',
                      'Пользователь поручил работу через $sdlc-run?'):
            self.assertFalse(flow.plan_approved(prefix + value), value)

    def test_size_marker_case_and_limits_with_missing_reason(self):
        source = ROOT / 'test/flow-verdict-corpus/chunk-oversize'
        shutil.copytree(source, self.root, dirs_exist_ok=True)
        slug = 'chunk-oversize'
        d = self.root / '.sdlc' / slug
        plan = d / 'plan.md'
        original = plan.read_text(encoding='utf-8')
        for marker in ('почему этот chunk больше ориентира', 'Почему этот chunk больше ориентира', None):
            plan.write_text(original + ('\n' + marker + ': связанные изменения.\n' if marker else ''), encoding='utf-8')
            with contextlib.redirect_stdout(io.StringIO()) as output:
                flow.main(self.root, slug, 'verify')
            self.assertEqual('размер chunk-1 в ориентире или объяснён**' in output.getvalue(), marker is None)
            self.assertNotIn('размер chunk-2 в ориентире или объяснён**', output.getvalue())

    def test_small_scope_uses_union_and_keeps_historical_deviation(self):
        d = self.root / '.sdlc/T-1'
        d.mkdir(parents=True)
        def write(paths, attempt=1):
            (d / f'chunk-1-attempt-{attempt}-diff.patch').write_text(''.join(
                f'diff --git a/{p} b/{p}\n--- a/{p}\n+++ b/{p}\n@@ -1 +1 @@\n-a\n+b\n' for p in paths), encoding='utf-8')
        small = '**Контур:** мелкий'
        write(['app.py'])
        self.assertEqual(flow.small_scope_errors(d, small), [])
        write(['README.md', 'config.toml'])
        self.assertEqual(flow.small_scope_errors(d, small), [])
        write(['app.py', 'test_app.py', 'README.md'])
        self.assertTrue(flow.small_scope_errors(d, small))
        self.assertEqual(flow.small_scope_errors(d, '**Контур:** полный'), [])
        (d / '.chunk-1-preconditions.json').write_text(json.dumps({'contour': 'мелкий'}), encoding='utf-8')
        self.assertTrue(flow.small_scope_errors(d, '**Контур:** полный'))
        write(['app.py'])
        write(['test_app.py'], 2)
        self.assertTrue(flow.small_scope_errors(d, small))

    def test_approval_does_not_hide_intent_placeholder(self):
        source = ROOT / 'test/flow-verdict-corpus/green'
        shutil.copytree(source, self.root, dirs_exist_ok=True)
        d = self.root / '.sdlc/green'
        plan = d / 'plan.md'
        plan.write_text(re.sub(r'(?m)^.*\*\*Одобрение:\*\*.*$',
                              '- **Одобрение:** Пользователь поручил вести цель через $sdlc-run; '
                              'отдельное повторное согласование не требуется.', plan.read_text(encoding='utf-8')),
                        encoding='utf-8')
        parser_receipt(d)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(flow.main(self.root, 'green', 'verify'), 0)
        intent = d / 'intent.md'
        intent.write_text(intent.read_text(encoding='utf-8') + '\nПробел: ‹уточнить›\n', encoding='utf-8')
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(flow.main(self.root, 'green', 'verify'), 1)
        self.assertIn('нет ‹…› в intent.md**', output.getvalue())
        self.assertNotIn('одобрение плана записано**', output.getvalue())

    def test_mode_binary_and_rename_are_paths_of_small_scope(self):
        d = self.root / '.sdlc/T-1'
        d.mkdir(parents=True)
        small = '**Контур:** мелкий'
        bodies = [
            'diff --git a/tool.py b/tool.py\nold mode 100644\nnew mode 100755\n',
            'diff --git a/data.bin b/data.bin\nGIT binary patch\nliteral 1\nA\n',
            'diff --git a/old.py b/new.py\nsimilarity index 100%\nrename from old.py\nrename to new.py\n',
        ]
        for body in bodies:
            with self.subTest(body=body):
                (d / 'chunk-1-attempt-1-diff.patch').write_text(body +
                    'diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n@@ -1 +1 @@\n-a\n+b\n', encoding='utf-8')
                self.assertTrue(flow.small_scope_errors(d, small))
        self.assertEqual(chunk_preconditions.contour('**Контур:** мелкий / полный'), 'полный')

    def test_contour_parser_is_shared_with_claim_structure(self):
        shutil.copytree(ROOT / 'test/flow-verdict-corpus/green', self.root, dirs_exist_ok=True)
        d = self.root / '.sdlc/green'
        intent = d / 'intent.md'
        text = re.sub(r'(?m)^\|\s*claim-[23]\b[^\n]*\n?', '', intent.read_text(encoding='utf-8'))
        intent.write_text(text + '\n**Контур:** мелкий / полный\n', encoding='utf-8')
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(flow.main(self.root, 'green', 'verify'), 1)
        self.assertIn('полный контур: ≥3 пунктов, ≥2 [edge]**', output.getvalue())

    def test_timely_switch_to_full_keeps_earlier_small_scope_valid(self):
        d = self.root / '.sdlc/T-1'
        d.mkdir(parents=True)
        (d / '.chunk-1-preconditions.json').write_text(json.dumps({'contour': 'мелкий'}), encoding='utf-8')
        (d / '.chunk-2-preconditions.json').write_text(json.dumps({'contour': 'полный'}), encoding='utf-8')
        first = 'diff --git a/app.py b/app.py\nold mode 100644\nnew mode 100755\n'
        second = first + 'diff --git a/test_app.py b/test_app.py\nnew file mode 100644\n'
        (d / 'chunk-1-attempt-1-diff.patch').write_text(first, encoding='utf-8')
        (d / 'chunk-2-attempt-1-diff.patch').write_text(second, encoding='utf-8')
        self.assertEqual(flow.small_scope_errors(d, '**Контур:** полный'), [])
        (d / 'chunk-1-attempt-1-diff.patch').write_text(second, encoding='utf-8')
        self.assertTrue(flow.small_scope_errors(d, '**Контур:** полный'))

    def test_unknown_configuration_requires_review_bound_to_patch(self):
        d = self.root / '.sdlc/T-1'
        d.mkdir(parents=True)
        small = '**Контур:** мелкий'
        patch_path = d / 'chunk-1-attempt-1-diff.patch'
        def write(paths):
            patch_path.write_text(''.join(f'diff --git a/{p} b/{p}\nold mode 100644\nnew mode 100755\n' for p in paths), encoding='utf-8')
        write(['settings.properties', 'local.properties', 'settings.xml', '.env.local'])
        self.assertEqual(flow.small_scope_errors(d, small), [])
        write(['settings.custom', 'README.md'])
        self.assertTrue(flow.small_scope_errors(d, small))
        review = d / 'chunk-1-attempt-1-review.md'
        review.write_text(f'**SHA-256 патча классификации:** {snapshot_base.digest(patch_path.read_bytes())}\n'
                          '**Классификацию подтвердил:** Рецензент\n**Источник классификации:** независимый рецензент\n'
                          '| settings.custom | конфигурация | Пары ключей и значений; исполняемых команд нет. |\n', encoding='utf-8')
        self.assertEqual(flow.small_scope_errors(d, small), [])
        accepted = review.read_text(encoding='utf-8')
        for signer in ('', 'не подтверждено', 'нет', 'н/п', 'ожидается решение', '‹имя›'):
            review.write_text(accepted.replace('подтвердил:** Рецензент', 'подтвердил:** ' + signer), encoding='utf-8')
            self.assertTrue(flow.small_scope_errors(d, small), signer)
        review.write_text(accepted, encoding='utf-8')
        write(['settings.custom', 'README.md', 'app.py'])
        self.assertTrue(flow.small_scope_errors(d, small))
        write(['docs/setup.html', 'docs/usage.html'])
        review.write_text(f'**SHA-256 патча классификации:** {snapshot_base.digest(patch_path.read_bytes())}\n'
                          '**Классификацию подтвердил:** Рецензент\n**Источник классификации:** независимый рецензент\n'
                          '| docs/setup.html | документация | Статическая справка без скриптов. |\n'
                          '| docs/usage.html | документация | Статическая справка без скриптов. |\n', encoding='utf-8')
        self.assertEqual(flow.small_scope_errors(d, small), [])


class JournalRegressions(unittest.TestCase):
    setUp = fixtures.SnapshotTests.setUp
    git = fixtures.SnapshotTests.git
    tool = fixtures.SnapshotTests.tool
    snapshot = fixtures.SnapshotTests.snapshot
    write = fixtures.SnapshotTests.write

    def test_missing_late_and_early_journal(self):
        self.snapshot()
        (self.d / 'locator.md').write_text('Точка правки: app.py.\n', encoding='utf-8')
        args = ('prepare', self.root, 'T-1', 1, '--locator', 'locator.md')
        self.assertEqual(self.tool('attempt-evidence.py', *args).returncode, 1)
        self.assertFalse(chunk_preconditions.receipt_path(self.d, 1).exists())
        journal = self.d / 'chunk-1-journal.md'
        journal.write_text('**Подтвердил:** Оператор\n', encoding='utf-8')
        result = self.tool('attempt-evidence.py', *args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        self.write()
        record = json.loads((self.d / 'chunk-1-attempt-1-evidence.json').read_text(encoding='utf-8'))
        journal.write_text(journal.read_text(encoding='utf-8') + '\n| 1 | Сегодня | Проверено |\n', encoding='utf-8')
        os.utime(journal, (1, 1))
        self.assertEqual(chunk_preconditions.errors(self.root, self.d, 1, record['preconditions']['receipt_sha256']), [])
        archived = self.d / '.chunk-1-initial-journal.md'
        archived.write_bytes(archived.read_bytes() + b'changed')
        self.assertTrue(chunk_preconditions.errors(self.root, self.d, 1))

    def test_late_journal_cannot_repair_old_receipt_or_attempt(self):
        self.snapshot()
        self.write()
        journal = self.d / 'chunk-1-journal.md'
        journal.write_text('Отклонение: журнал создан после попытки.\n', encoding='utf-8')
        (self.d / 'locator.md').write_text('Точка правки: app.py.\n', encoding='utf-8')
        self.assertEqual(self.tool('attempt-evidence.py', 'prepare', self.root, 'T-1', 1,
                                   '--locator', 'locator.md').returncode, 1)
        parser_receipt(self.d)
        receipt = chunk_preconditions.receipt_path(self.d, 1)
        rec = json.loads(receipt.read_text(encoding='utf-8'))
        del rec['journal']
        receipt.write_text(json.dumps(rec), encoding='utf-8')
        self.assertIn('порядок его создания не доказан', '; '.join(chunk_preconditions.errors(self.root, self.d, 1)))
        result = self.tool('flow-verdict.py', '--at', 'verify', self.root, 'T-1')
        self.assertEqual(result.returncode, 1)
        self.assertIn('порядок его создания не доказан', result.stdout)
        self.assertIn('Отклонение:', journal.read_text(encoding='utf-8'))


class ContinuationBudgetRegressions(unittest.TestCase):
    setUp = fixtures.SnapshotTests.setUp
    git = fixtures.SnapshotTests.git
    tool = fixtures.SnapshotTests.tool
    snapshot = fixtures.SnapshotTests.snapshot

    def test_attempt_numbering_continues_across_chunks(self):
        prior = '| K | Result |\n|---|---|\n' + ''.join(
            f'| {number} | completed |\n' for number in range(1, 8))
        current = '| K | Result |\n|---|---|\n| 8 | completed |\n'
        self.assertEqual(flow.attempt_numbering_errors([('1', prior), ('2', current)]), [])
        restarted = '| K | Result |\n|---|---|\n| 1 | completed |\n'
        self.assertEqual(
            flow.attempt_numbering_errors([('1', prior), ('2', restarted)]),
            [('2', [1], [8])],
        )
        resumed = current + '| 8 | blocked_env |\n'
        self.assertEqual(flow.attempt_numbering_errors([('1', prior), ('2', resumed)]), [])

    def test_review_evidence_does_not_consume_attempt_budget(self):
        self.prepare_first()
        self.evidence(1, 1)
        self.assertEqual(chunk_preconditions.consumed_attempts(self.d), 1)
        self.assertEqual(chunk_preconditions.unknown_attempts(self.d), 0)
        review = self.d / 'chunk-1-attempt-1-review-evidence.json'
        review.write_text(json.dumps({'version': 1, 'revision': {'diff_sha256': '0' * 64}}), encoding='utf-8')
        self.assertEqual(chunk_preconditions.consumed_attempts(self.d), 1)
        self.assertEqual(chunk_preconditions.unknown_attempts(self.d), 0)
        self.evidence(1, 2)
        review2 = self.d / 'chunk-1-attempt-2-review-evidence.json'
        review2.write_text(json.dumps({'version': 1, 'revision': {'diff_sha256': '1' * 64}}), encoding='utf-8')
        self.assertEqual(chunk_preconditions.consumed_attempts(self.d), 2)
        self.assertEqual(chunk_preconditions.unknown_attempts(self.d), 0)

    def evidence(self, chunk, attempt):
        path = self.d / f'chunk-{chunk}-attempt-{attempt}-evidence.json'
        base, _ = snapshot_base.load(self.root, self.d)
        path.write_text(json.dumps({'fix_id': chunk_preconditions.fix_id(self.d), 'base': base}), encoding='utf-8')

    def prepare_first(self):
        (self.d / 'locator.md').write_text('Проверена область изменения.', encoding='utf-8')
        journal = self.d / 'chunk-1-journal.md'
        journal.write_text('**Бюджет попыток:** 3\nПодготовка.', encoding='utf-8')
        self.snapshot()
        result = self.tool('attempt-evidence.py', 'prepare', self.root, 'T-1', 1,
                           '--locator', 'locator.md')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def first_attempt(self):
        self.prepare_first()
        (self.root / 'app.py').write_text('answer = 2\n', encoding='utf-8')
        result = self.tool('attempt-evidence.py', 'write', self.root, 'T-1', 1, 1,
                           '--tests-cmd', 'python -c "print(\'ok\')"')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_owner_decision_adds_finite_budget_and_is_idempotent(self):
        self.snapshot()
        args = ('authorize-continuation', self.root, 'T-1', '--additional-attempts', 2,
                '--chunk', 1, '--decision-id', 'owner-2026-01', '--owner-decision', 'Подтверждение владельца')
        first = self.tool('attempt-evidence.py', *args)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        receipt = self.d / '.continuation-owner-2026-01.json'
        before = receipt.read_bytes()
        repeated = self.tool('attempt-evidence.py', *args)
        self.assertEqual(repeated.returncode, 0, repeated.stdout + repeated.stderr)
        self.assertEqual(receipt.read_bytes(), before)
        base, _ = snapshot_base.load(self.root, self.d)
        self.assertEqual(chunk_preconditions.authorized_budget(self.root, self.d, base, 3), 5)

    def test_new_chunk_does_not_reset_consumed_attempts_and_stale_decision_is_ignored(self):
        self.snapshot()
        command = ('authorize-continuation', self.root, 'T-1', '--additional-attempts', 1,
                   '--chunk', 1, '--decision-id', 'owner-1', '--owner-decision', 'Подтверждение владельца')
        result = self.tool('attempt-evidence.py', *command)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.evidence(1, 1)
        self.evidence(2, 1)
        self.assertEqual(chunk_preconditions.consumed_attempts(self.d), 2)
        base, _ = snapshot_base.load(self.root, self.d)
        self.assertEqual(chunk_preconditions.authorized_budget(self.root, self.d, base, 3), 4)
        self.plan.write_text(self.plan.read_text(encoding='utf-8') + '\nИзменённый scope.\n', encoding='utf-8')
        changed_base, _ = snapshot_base.load(self.root, self.d)
        self.assertEqual(chunk_preconditions.authorized_budget(self.root, self.d, changed_base, 3), 3)
        self.assertEqual(chunk_preconditions.consumed_attempts(self.d), 2)
        renewed = self.tool('attempt-evidence.py', 'authorize-continuation', self.root, 'T-1',
                            '--additional-attempts', 2, '--chunk', 2, '--decision-id', 'owner-2',
                            '--owner-decision', 'Новое решение для изменённого scope')
        self.assertEqual(renewed.returncode, 0, renewed.stdout + renewed.stderr)
        self.assertEqual(chunk_preconditions.authorized_budget(self.root, self.d, changed_base, 3), 5)
        self.assertEqual(chunk_preconditions.consumed_attempts(self.d), 2)

    def test_write_rejects_exhausted_budget_before_creating_attempt_artifacts(self):
        self.snapshot()
        for attempt in range(1, 4):
            self.evidence(1, attempt)
        denied = self.tool('attempt-evidence.py', 'write', self.root, 'T-1', 1, 4)
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn('исчерпан', denied.stderr + denied.stdout)
        self.assertFalse((self.d / 'chunk-1-attempt-4-evidence.json').exists())
        allowed = self.tool('attempt-evidence.py', 'authorize-continuation', self.root, 'T-1',
                             '--additional-attempts', 1, '--chunk', 1, '--decision-id', 'owner-2',
                             '--owner-decision', 'Подтверждение владельца')
        self.assertEqual(allowed.returncode, 0, allowed.stdout + allowed.stderr)
        resumed = self.tool('attempt-evidence.py', 'write', self.root, 'T-1', 1, 4)
        self.assertEqual(resumed.returncode, 0, resumed.stdout + resumed.stderr)
        evidence = self.d / 'chunk-1-attempt-4-evidence.json'
        original = evidence.read_bytes()
        record = json.loads(original)
        self.assertEqual({key: record['fix_budget'][key] for key in ('initial', 'authorized', 'consumed_before')},
                         {'initial': 3, 'authorized': 4, 'consumed_before': 3})
        self.assertEqual(record['fix_budget']['continuations'][0]['decision_id'], 'owner-2')
        forced = self.tool('attempt-evidence.py', 'write', self.root, 'T-1', 1, 4, '--force')
        self.assertNotEqual(forced.returncode, 0)
        self.assertEqual(evidence.read_bytes(), original)
        decision = self.d / '.continuation-owner-2.json'
        receipt = json.loads(decision.read_text(encoding='utf-8'))
        receipt['additional_attempts'] = 100
        decision.write_text(json.dumps(receipt), encoding='utf-8')
        verified = self.tool('attempt-evidence.py', 'verify', self.root, 'T-1', 1, 4)
        self.assertNotEqual(verified.returncode, 0)
        self.assertIn('continuations_match_evidence', verified.stdout)

    def test_denied_force_with_verification_policy_does_not_spend_attempt(self):
        self.first_attempt()
        (self.d / 'verification-policy.json').write_text('{}\n', encoding='utf-8')
        evidence = self.d / 'chunk-1-attempt-1-evidence.json'
        original = evidence.read_bytes()
        denied = self.tool('attempt-evidence.py', 'write', self.root, 'T-1', 1, 1, '--force')
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn('запрещает --force', denied.stderr + denied.stdout)
        self.assertEqual(evidence.read_bytes(), original)
        self.assertEqual(chunk_preconditions.consumed_attempts(self.d), 1)
        self.assertFalse(list(self.d.glob('.attempt-history-*')))

    def test_snapshot_to_git_base_change_keeps_historical_evidence_authorized(self):
        self.first_attempt()
        old_evidence = json.loads((self.d / 'chunk-1-attempt-1-evidence.json').read_text(encoding='utf-8'))
        old_base = old_evidence['base']
        self.assertEqual(old_base['kind'], 'snapshot')
        plan = self.plan.read_text(encoding='utf-8')
        plan = re.sub(r'^- \*\*Хэш снимка:\*\*.*\n', '', plan, flags=re.M)
        plan = plan.replace('**Вид базы:** snapshot', '**Вид базы:** git')
        self.plan.write_text(plan, encoding='utf-8')
        current_base, _ = snapshot_base.load(self.root, self.d)
        self.assertEqual(current_base['kind'], 'git')
        self.assertFalse(chunk_preconditions.historical_base_authorized(
            self.root, self.d, old_base, current_base, 1))
        decision = self.tool('attempt-evidence.py', 'authorize-continuation', self.root, 'T-1',
                             '--additional-attempts', 1, '--chunk', 2, '--decision-id', 'base-switch',
                             '--owner-decision', 'Подтверждена смена snapshot на git')
        self.assertEqual(decision.returncode, 0, decision.stdout + decision.stderr)
        self.assertTrue(chunk_preconditions.historical_base_authorized(
            self.root, self.d, old_base, current_base, 1))
        (self.d / 'locator-2.md').write_text('Проверена область второго chunk.', encoding='utf-8')
        (self.d / 'chunk-2-journal.md').write_text('Подготовка второго chunk.', encoding='utf-8')
        prepared = self.tool('attempt-evidence.py', 'prepare', self.root, 'T-1', 2,
                             '--locator', 'locator-2.md')
        self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
        written = self.tool('attempt-evidence.py', 'write', self.root, 'T-1', 2, 1,
                            '--tests-cmd', 'python -c "print(\'ok\')"')
        self.assertEqual(written.returncode, 0, written.stdout + written.stderr)

    def test_journal_edit_cannot_raise_budget_after_prepare(self):
        self.prepare_first()
        for attempt in range(1, 4):
            self.evidence(1, attempt)
        journal = self.d / 'chunk-1-journal.md'
        journal.write_text(journal.read_text(encoding='utf-8') + '\nБюджет попыток: 100\n', encoding='utf-8')
        self.assertEqual(chunk_preconditions.initial_budget(self.d), 3)
        denied = self.tool('attempt-evidence.py', 'write', self.root, 'T-1', 1, 4)
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn('исчерпан', denied.stderr + denied.stdout)

    def test_prepare_pins_continuation_hash_and_chunk(self):
        (self.d / 'locator.md').write_text('Проверена область изменения.', encoding='utf-8')
        (self.d / 'chunk-1-journal.md').write_text('Подготовка.', encoding='utf-8')
        self.snapshot()
        allowed = self.tool('attempt-evidence.py', 'authorize-continuation', self.root, 'T-1',
                            '--additional-attempts', 2, '--chunk', 1, '--decision-id', 'owner-pin',
                            '--owner-decision', 'Подтверждение владельца')
        self.assertEqual(allowed.returncode, 0, allowed.stdout + allowed.stderr)
        result = self.tool('attempt-evidence.py', 'prepare', self.root, 'T-1', 1, '--locator', 'locator.md')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        receipt = self.d / '.continuation-owner-pin.json'
        record = json.loads(receipt.read_text(encoding='utf-8'))
        self.assertEqual(record['chunk'], 1)
        self.assertEqual(chunk_preconditions.errors(self.root, self.d, 1), [])
        record['additional_attempts'] = 100
        receipt.write_text(json.dumps(record), encoding='utf-8')
        self.assertIn('изменена после фиксации', '; '.join(chunk_preconditions.errors(self.root, self.d, 1)))

    def test_late_continuation_is_pinned_before_attempt_write(self):
        self.prepare_first()
        for attempt in range(1, 4):
            self.evidence(1, attempt)
        allowed = self.tool('attempt-evidence.py', 'authorize-continuation', self.root, 'T-1',
                            '--additional-attempts', 1, '--chunk', 1, '--decision-id', 'late-owner',
                            '--owner-decision', 'Подтверждён дополнительный лимит')
        self.assertEqual(allowed.returncode, 0, allowed.stdout + allowed.stderr)
        self.assertEqual(chunk_preconditions.errors(self.root, self.d, 1), [])
        receipt = self.d / '.continuation-late-owner.json'
        record = json.loads(receipt.read_text(encoding='utf-8'))
        record['additional_attempts'] = 100
        receipt.write_text(json.dumps(record), encoding='utf-8')
        rejected = self.tool('attempt-evidence.py', 'write', self.root, 'T-1', 1, 4)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertTrue('исчерпан' in rejected.stdout + rejected.stderr
                        or 'изменена после фиксации' in rejected.stdout + rejected.stderr)
        self.assertFalse((self.d / 'chunk-1-attempt-4-evidence.json').exists())

    def test_authorize_after_write_preserves_previous_evidence(self):
        self.first_attempt()
        allowed = self.tool('attempt-evidence.py', 'authorize-continuation', self.root, 'T-1',
                            '--additional-attempts', 1, '--chunk', 1, '--decision-id', 'post-write-owner',
                            '--owner-decision', 'Подтверждён следующий шаг')
        self.assertEqual(allowed.returncode, 0, allowed.stdout + allowed.stderr)
        verified = self.tool('attempt-evidence.py', 'verify', self.root, 'T-1', 1, 1)
        self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)

    def test_duplicate_plan_approval_does_not_increase_budget(self):
        self.first_attempt()
        old_plan = self.plan.read_text(encoding='utf-8')
        approval = next(line for line in old_plan.splitlines() if '**Одобрение:**' in line)
        changed = old_plan.replace('| app.py | правка |', '| app.py | правка |\n| new.py | [new] создание |')
        self.plan.write_text(changed + '\n' + approval + '  \n', encoding='utf-8')
        (self.d / 'locator-2.md').write_text('Проверена область второго chunk.', encoding='utf-8')
        (self.d / 'chunk-2-journal.md').write_text('Подготовка второго chunk.', encoding='utf-8')
        prepared = self.tool('attempt-evidence.py', 'prepare', self.root, 'T-1', 2,
                             '--locator', 'locator-2.md')
        self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
        base, _ = snapshot_base.load(self.root, self.d)
        self.assertEqual(chunk_preconditions.authorized_budget(self.root, self.d, base, 3, 2), 3)
        continuation = next(self.d.glob('.continuation-plan-chunk-2-*.json'))
        self.assertEqual(json.loads(continuation.read_text(encoding='utf-8'))['additional_attempts'], 0)

    def test_blocked_env_does_not_spend_budget_and_same_attempt_can_resume(self):
        self.snapshot()
        missing = self.tool('attempt-evidence.py', 'write', self.root, 'T-1', 1, 1,
                            '--tests-cmd', 'definitely-missing-sdlc-test-tool')
        self.assertEqual(missing.returncode, 0, missing.stdout + missing.stderr)
        before = json.loads((self.d / 'chunk-1-attempt-1-evidence.json').read_text(encoding='utf-8'))
        self.assertTrue(before['missing_tool'])
        self.assertEqual(chunk_preconditions.consumed_attempts(self.d), 0)
        resumed = self.tool('attempt-evidence.py', 'write', self.root, 'T-1', 1, 1, '--resume',
                            '--tests-cmd', 'python -c "print(\'ok\')"')
        self.assertEqual(resumed.returncode, 0, resumed.stdout + resumed.stderr)
        after = json.loads((self.d / 'chunk-1-attempt-1-evidence.json').read_text(encoding='utf-8'))
        self.assertIsNone(after['missing_tool'])
        self.assertEqual(chunk_preconditions.consumed_attempts(self.d), 1)
        self.assertTrue(after['superseded_blocked_env'])

    def test_scope_edit_before_next_prepare_is_rejected(self):
        self.first_attempt()
        (self.root / 'rogue.py').write_text('value = 9\n', encoding='utf-8')
        (self.d / 'locator-2.md').write_text('Проверена область второго chunk.', encoding='utf-8')
        (self.d / 'chunk-2-journal.md').write_text('Подготовка второго chunk.', encoding='utf-8')
        result = self.tool('attempt-evidence.py', 'prepare', self.root, 'T-1', 2,
                           '--locator', 'locator-2.md')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('файлы вне утверждённого scope', result.stderr + result.stdout)

    def test_first_prepare_uses_foreign_changes_as_baseline(self):
        self.snapshot()
        (self.root / 'foreign.txt').write_text('Существующий посторонний файл.\n', encoding='utf-8')
        (self.d / 'locator.md').write_text('Проверена область изменения.', encoding='utf-8')
        (self.d / 'chunk-1-journal.md').write_text('Подготовка первого chunk.', encoding='utf-8')
        result = self.tool('attempt-evidence.py', 'prepare', self.root, 'T-1', 1,
                           '--locator', 'locator.md')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_plan_change_requires_new_decision_even_if_old_approval_remains(self):
        self.first_attempt()
        plan = self.plan.read_text(encoding='utf-8')
        self.plan.write_text(plan.replace('| app.py | правка |', '| app.py | правка |\n| new.py | [new] создание |'),
                             encoding='utf-8')
        (self.d / 'locator-2.md').write_text('Проверена область второго chunk.', encoding='utf-8')
        (self.d / 'chunk-2-journal.md').write_text('Подготовка второго chunk.', encoding='utf-8')
        result = self.tool('attempt-evidence.py', 'prepare', self.root, 'T-1', 2,
                           '--locator', 'locator-2.md')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('требуется новое решение владельца', result.stderr + result.stdout)
        decision = self.tool('attempt-evidence.py', 'authorize-continuation', self.root, 'T-1',
                             '--additional-attempts', 1, '--chunk', 2, '--decision-id', 'owner-new-plan',
                             '--owner-decision', 'Подтверждён изменённый plan')
        self.assertEqual(decision.returncode, 0, decision.stdout + decision.stderr)
        approved = self.tool('attempt-evidence.py', 'prepare', self.root, 'T-1', 2,
                             '--locator', 'locator-2.md')
        self.assertEqual(approved.returncode, 0, approved.stdout + approved.stderr)


class SparseSnapshotRegressions(unittest.TestCase):
    setUp = fixtures.SnapshotTests.setUp
    git = fixtures.SnapshotTests.git
    tool = fixtures.SnapshotTests.tool
    snapshot = fixtures.SnapshotTests.snapshot

    def test_patch_equal_and_only_changed_paths_materialized(self):
        (self.root / 'old.bin').write_bytes(b'\x00old\xff')
        (self.root / 'keep.bin').write_bytes(b'\x00keep\xff' * 1000)
        self.snapshot()
        _, files = snapshot_base.load(self.root, self.d)
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        (self.root / 'old.bin').unlink()
        (self.root / 'new.bin').write_bytes(b'\x00new\xff')
        expected = full_snapshot_diff(self.root, files)
        calls = []
        original = snapshot_base.materialize
        def counted(records, destination):
            calls.append(set(records))
            original(records, destination)
        with patch.object(snapshot_base, 'materialize', side_effect=counted):
            actual = snapshot_base.snapshot_diff(self.root, files)
        self.assertEqual(actual.encode('utf-8', errors='surrogateescape'), expected.encode('utf-8', errors='surrogateescape'))
        self.assertEqual(calls, [{'app.py', 'old.bin'}, {'app.py', 'new.bin'}])
        self.assertIn('GIT binary patch', actual)

    def test_unchanged_tree_does_not_materialize_files(self):
        self.snapshot()
        _, files = snapshot_base.load(self.root, self.d)
        with patch.object(snapshot_base, 'materialize', wraps=snapshot_base.materialize) as materialize:
            self.assertEqual(snapshot_base.snapshot_diff(self.root, files), '')
        self.assertTrue(all(not call.args[0] for call in materialize.call_args_list))

    def test_unchanged_attributes_preserve_binary_and_nested_diff(self):
        (self.root / '.gitattributes').write_text('*.txt -diff\n', encoding='utf-8')
        nested = self.root / 'nested'
        nested.mkdir()
        (nested / '.gitattributes').write_text('*.txt diff\n', encoding='utf-8')
        for path in (self.root / 'data.txt', nested / 'data.txt'):
            path.write_bytes(b'before\r\n')
        self.snapshot()
        _, files = snapshot_base.load(self.root, self.d)
        for path in (self.root / 'data.txt', nested / 'data.txt'):
            path.write_bytes(b'after\r\n')
        expected = full_snapshot_diff(self.root, files)
        with patch.object(snapshot_base, 'materialize', wraps=snapshot_base.materialize) as materialize:
            actual = snapshot_base.snapshot_diff(self.root, files)
        self.assertEqual(actual, expected)
        self.assertIn('GIT binary patch', actual)
        self.assertIn('-before\r\n+after\r\n', actual)
        self.assertTrue(all('.gitattributes' not in call.args[0] and 'nested/.gitattributes' not in call.args[0]
                            for call in materialize.call_args_list))

    def test_unchanged_blob_keeps_abbreviated_git_hash_unique(self):
        (self.root / 'keep.bin').write_bytes(b'20738')
        (self.root / 'data.txt').write_bytes(b'old')
        self.snapshot()
        _, files = snapshot_base.load(self.root, self.d)
        (self.root / 'data.txt').write_bytes(b'37901')
        actual = snapshot_base.snapshot_diff(self.root, files)
        self.assertEqual(actual, full_snapshot_diff(self.root, files))
        self.assertIn('index 489ce0f..65ba8cac', actual)

    def test_unchanged_blob_still_validated(self):
        (self.root / 'keep.bin').write_bytes(b'unchanged')
        self.snapshot()
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        manifest = json.loads((self.d / 'base-snapshot/manifest.json').read_bytes())
        blob = self.d / 'base-snapshot/blobs' / manifest['files']['keep.bin']['sha256']
        blob.write_bytes(b'corrupted')
        with self.assertRaisesRegex(ValueError, 'Байты снимка изменены: keep.bin'):
            snapshot_base.load(self.root, self.d)

    @unittest.skipIf(os.name == 'nt', 'Windows не сохраняет executable bit; требуется POSIX')
    def test_mode_only_patch_equals_full_algorithm(self):
        self.snapshot()
        _, files = snapshot_base.load(self.root, self.d)
        (self.root / 'app.py').chmod(0o755)
        actual = snapshot_base.snapshot_diff(self.root, files)
        self.assertEqual(actual, full_snapshot_diff(self.root, files))
        self.assertIn('old mode 100644\nnew mode 100755', actual)


if __name__ == '__main__':
    unittest.main()
