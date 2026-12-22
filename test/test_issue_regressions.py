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
    def test_preparation_preserves_early_readiness_refusal(self):
        first = '**Вердикт прогона 1:** не готова — нужен ответ.\n'
        for second, expected in [('готова', True), ('не готова', False), ('', False)]:
            with self.subTest(second=second):
                readiness = first + (f'**Вердикт прогона 2:** {second}\n' if second else '')
                checks = flow.preparation_checks('', '', readiness, small=True)
                self.assertIn((True, 'readiness: прогон 1 — историческая диагностика',
                               'вердикт: не готова — нужен ответ.; допуск определяет прогон 2'), checks)
                self.assertEqual(next(ok for ok, name, _ in checks if name.startswith('readiness: прогон 2')), expected)

    def test_preparation_requires_first_readiness_run(self):
        readiness = ('**Вердикт прогона 1:** ‹…›\n'
                     '**Вердикт прогона 2:** готова — ответ получен.\n')
        checks = flow.preparation_checks('', '', readiness, small=True)
        first = next(ok for ok, name, _ in checks if name.startswith('readiness: прогон 1'))
        second = next(ok for ok, name, _ in checks if name.startswith('readiness: прогон 2'))
        self.assertFalse(first)
        self.assertTrue(second)
        checks = flow.preparation_checks('', '', '**Вердикт прогона 2:** готова\n', small=True)
        first = next(ok for ok, name, _ in checks if name.startswith('readiness: прогон 1'))
        self.assertFalse(first)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def current_fixture(self):
        source = ROOT / 'test/flow-verdict-corpus/snapshot-valid'
        shutil.copytree(source, self.root, dirs_exist_ok=True, ignore=shutil.ignore_patterns('expected.txt', 'case.json'))
        subprocess.run(['git', 'init', '-q'], cwd=self.root, check=True)
        return self.root / '.sdlc/snapshot-valid'

    def refresh_fixture_plan(self, d):
        parser_receipt(d)
        evidence = d / 'chunk-1-attempt-1-evidence.json'
        data = json.loads(evidence.read_bytes())
        data['preconditions']['receipt_sha256'] = snapshot_base.digest(chunk_preconditions.receipt_path(d, 1).read_bytes())
        evidence.write_bytes(json.dumps(data).encode('utf-8'))

    def test_verify_requires_signed_inapplicability_for_each_skipped_gate(self):
        slug = self.current_fixture().name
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
        slug = self.current_fixture().name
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
                    self.refresh_fixture_plan(artifacts / slug)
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
        self.assertEqual(flow.deferred_claim_chunks(grouped), {'claim-2': {2}, 'claim-4': {2}})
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

    def test_grouped_claims_are_assigned_to_each_target_chunk(self):
        plan = """### Шаг 1 — подготовка
- закрывает: claim-1.
- **Уходит следующим chunk'ам:** claim-2, claim-3 — chunk 2 и chunk 3
- **Уходит следующим chunk'ам:** claim-4 — chunk 3
"""
        claims = {f'claim-{i}' for i in range(1, 5)}
        self.assertEqual(flow.claims_for_chunk(plan, 1, claims), ({'claim-1'}, []))
        self.assertEqual(flow.claims_for_chunk(plan, 2, claims), ({'claim-2', 'claim-3'}, []))
        self.assertEqual(flow.claims_for_chunk(plan, 3, claims), ({'claim-2', 'claim-3', 'claim-4'}, []))
        self.assertTrue(flow.claims_for_chunk(plan, 1, claims | {'claim-5'})[1])

    def test_archived_later_chunk_keeps_its_own_claims(self):
        plan = """### Шаг 1 — проверка
- закрывает: claim-2.
- **Уходит следующим chunk'ам:** claim-3 — chunk 3
"""
        self.assertEqual(flow.claims_for_chunk(plan, 2, {'claim-2', 'claim-3'}, local_plan=True),
                         ({'claim-2'}, []))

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
        d = self.current_fixture()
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
        self.refresh_fixture_plan(d)

        def verdict():
            with contextlib.redirect_stdout(io.StringIO()) as output:
                result = flow.main(self.root, d.name, 'verify')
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
                                    str(self.root), d.name, '1', '1', str(answer)],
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
        d = self.current_fixture()
        plan = d / 'plan.md'
        plan.write_text(re.sub(r'(?m)^.*\*\*Одобрение:\*\*.*$',
                              '- **Одобрение:** Пользователь поручил вести цель через $sdlc-run; '
                              'отдельное повторное согласование не требуется.', plan.read_text(encoding='utf-8')),
                        encoding='utf-8')
        self.refresh_fixture_plan(d)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(flow.main(self.root, d.name, 'verify'), 0)
        intent = d / 'intent.md'
        intent.write_text(intent.read_text(encoding='utf-8') + '\nПробел: ‹уточнить›\n', encoding='utf-8')
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(flow.main(self.root, d.name, 'verify'), 1)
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


class PlanSymbolTypePlacementTests(unittest.TestCase):
    """#209: новый тип верхнего уровня — отдельный файл; член существующего типа — camelCase."""

    MARKER = ('Новый тип верхнего уровня объявляй отдельным файлом по имени типа; '
              'добавление в существующий тип — член этого типа (camelCase-метод или поле), '
              'а не второе имя типа в том же файле.')

    def test_rule_present_in_canon_reference_copies_and_plan_skill(self):
        canon = [ROOT / 'archive/v1/SDLC.md',
                 *(ROOT / 'implementations').glob('*/skills/*/references/archive/v1/SDLC.md')]
        for path in canon:
            with self.subTest(path=path):
                self.assertIn(self.MARKER, path.read_text(encoding='utf-8'))
        skill = ROOT / 'implementations/claude-code/skills/sdlc-plan/SKILL.md'
        self.assertIn(self.MARKER, skill.read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
