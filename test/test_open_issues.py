"""Положительные и отрицательные контроли ранней подготовки, доказательств и завершения."""

import contextlib
import copy
import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from test import test_context_evidence as fixtures
from test.test_issue_regressions import flow
import chunk_preconditions
import gate_evidence
import snapshot_base
import review_evidence
import git_operation
from sdlc_common import diffstat, preparation_checks, readiness_ok

spec = importlib.util.spec_from_file_location('primary_review', fixtures.fixtures.TOOLS / 'review-validate.py')
review_validator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review_validator)


class OpenIssueTests(fixtures.ContextEvidenceTests):
    def test_verify_checks_only_latest_attempt_evidence_against_tree(self):
        self.snapshot()
        self.assertEqual(self.prepare().returncode, 0)
        journal = self.d / 'chunk-1-journal.md'
        app = self.root / 'app.py'
        for attempt in (1, 2):
            app.write_text(f'answer = {attempt}\n', encoding='utf-8')
            with journal.open('a', encoding='utf-8') as output:
                output.write(f'| {attempt} | Проверка |\n')
            self.write(attempt, ('--tests-cmd', 'git --version'))
        result = self.tool('flow-verdict.py', '--at', 'verify', self.root, 'T-1')
        self.assertIn('✅ evidence последней попытки соответствует дереву', result.stdout)
        app.write_text('answer = 3\n', encoding='utf-8')
        result = self.tool('flow-verdict.py', '--at', 'verify', self.root, 'T-1')
        self.assertEqual(result.returncode, 1)
        self.assertIn('Устаревшее, отсутствующее или повреждённое evidence', result.stdout)
        path = self.d / 'chunk-1-attempt-2-evidence.json'
        app.write_text('answer = 2\n', encoding='utf-8')
        original = json.loads(path.read_bytes())
        for corrupt in ([], {**original, 'attempt': 1}, {**original, 'preconditions': [1]}):
            path.write_text(json.dumps(corrupt), encoding='utf-8')
            result = self.tool('flow-verdict.py', '--at', 'verify', self.root, 'T-1')
            self.assertEqual(result.returncode, 1)
            self.assertIn('Устаревшее, отсутствующее или повреждённое evidence', result.stdout)
            self.assertNotIn('Traceback', result.stderr)
        path.unlink()
        result = self.tool('flow-verdict.py', '--at', 'verify', self.root, 'T-1')
        self.assertIn('Устаревшее, отсутствующее или повреждённое evidence', result.stdout)

    def test_run_and_explore_route_contract_in_codex_and_qwen(self):
        for variant in ('codex', 'qwen-code'):
            with self.subTest(variant=variant):
                skills = ROOT / 'implementations' / variant / 'skills'
                run = (skills / 'sdlc-run/references/archive/v1/run.md').read_text(encoding='utf-8')
                explore = (skills / 'sdlc-explore/SKILL.md').read_text(encoding='utf-8')
                for clause in ('Явный выбор в текущем запросе имеет приоритет',
                               'новый свободный skills slug', 'не запускай Agent-SDLC Runner и runner-lite.py',
                               'Если пользователь явно выбрал Runner', 'Если пользователь не выбрал маршрут'):
                    self.assertIn(clause, run)
                for clause in ('Не меняй маршрут по локальным признакам состояния', '`<slug>-skills`',
                               'Не копируй Runner state', 'не создавай skills slug'):
                    self.assertIn(clause, explore)
                chunk = (skills / 'sdlc-chunk/SKILL.md').read_text(encoding='utf-8')
                self.assertIn('На маршруте Runner используй runner-lite.py prepare', chunk)
                self.assertIn('На прямом маршруте следуй проверкам готовности', chunk)
                verify = (skills / 'sdlc-verify/SKILL.md').read_text(encoding='utf-8')
                self.assertIn('На маршруте Runner проверь свидетельства через runner-lite.py check', verify)
                self.assertIn('На прямом маршруте используй attempt-evidence.py verify', verify)

    def test_explore_limits_plan_input_and_reports_missing_sources(self):
        for variant in ('codex', 'qwen-code'):
            with self.subTest(variant=variant):
                path = ROOT / 'implementations' / variant / 'skills/sdlc-explore/SKILL.md'
                skill = path.read_text(encoding='utf-8')
                for rule in ('инструкции, историю, intent, карту требований, отчёт и передаваемые фрагменты',
                             'contextWindow - max_tokens - max(10% contextWindow, 4096 токенов)',
                             'Сохрани выбранный профиль и параметры модели', 'только показанные кандидаты',
                             'точные ID требований', 'конец диапазона не должен превышать число строк',
                             'После исчерпания попыток', 'недостающие доказательства и причину'):
                    self.assertIn(rule, skill)

    def test_content_preview_contract_is_shipped_in_all_handoff_skills(self):
        manual = (ROOT / 'archive/v1/SDLC.md').read_text(encoding='utf-8')
        section = manual.split('### Предпросмотр контента\n')[1].split('\n##', 1)[0]
        for clause in ('Покажи фактический предпросмотр владельцу, затем запроси решение',
                       'После правок покажи обновлённую редакцию', 'оставь приёмку открытой',
                       'Для правок кода без контента', 'решение владельца'):
            self.assertIn(clause, section)
        for variant in ('claude-code', 'codex', 'cursor', 'kimi-code', 'opencode', 'qwen-code'):
            skill = ROOT / 'implementations' / variant / 'skills/sdlc-handoff/SKILL.md'
            self.assertGreater(skill.read_text(encoding='utf-8').find('До запроса приёмки контентной задачи'), 0)

    def test_auxiliary_step_connects_existing_claim_without_closing_it(self):
        intent = (self.d / 'intent.md').read_text(encoding='utf-8')
        readiness = (self.d / 'readiness.md').read_text(encoding='utf-8')
        plan = ('### Шаг 1 — восстановить сборку\n- файл: build.toml\n- закрывает: нет\n'
                '- обеспечивает проверку: claim-1\n- проверка: компиляция тестов\n'
                '### Шаг 2 — проверить экспорт\n- файл: tests/test_export.py\n'
                '- закрывает: claim-1\n- зависит от: 1\n')
        verdict = lambda text: {name: ok for ok, name, _ in preparation_checks(intent, text, readiness, True)}
        self.assertTrue(all(verdict(plan).values()))
        self.assertTrue(all(verdict(plan.replace('закрывает: нет', 'закрывает: нет  ')).values()))
        self.assertFalse(verdict(plan.replace('проверку: claim-1', 'проверку: claim-99'))['claims intent == plan'])
        step = 'вспомогательные шаги обеспечивают проверку'
        self.assertFalse(verdict(plan.split('### Шаг 2')[0])[step])
        self.assertFalse(verdict(plan.replace('закрывает: нет', 'закрывает: claim-1'))[step])
        deferred = plan.split('### Шаг 2')[0] + '- **Уходит следующим chunk\'ам:** claim-1, chunk 2\n'
        self.assertTrue(verdict(deferred)[step])

    def test_prepare_receipt_versions_preserve_historical_files(self):
        self.snapshot()
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        path = chunk_preconditions.receipt_path(self.d, 1)
        record = json.loads(path.read_bytes())
        self.assertEqual(record['version'], 2)
        self.assertEqual(record['contour'], 'мелкий')
        self.assertEqual(chunk_preconditions.errors(self.root, self.d, 1), [])
        record['version'] = 1
        path.write_text(json.dumps(record), encoding='utf-8')
        self.assertEqual(chunk_preconditions.errors(self.root, self.d, 1), [])
        del record['contour']
        old = json.dumps(record).encode('utf-8')
        path.write_bytes(old)
        self.assertIn('v1 без contour несовместима', chunk_preconditions.errors(self.root, self.d, 1)[0])
        self.assertEqual(path.read_bytes(), old)

    def test_snapshot_prepare_reports_two_comparisons(self):
        (self.root / 'app.py').write_bytes(b'answer = 7\r\n')
        self.snapshot()
        late = self.root / 'new.py'
        late.write_text('value = 1\n', encoding='utf-8')
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('от Git HEAD: 2', result.stdout)
        self.assertIn('относительно снимка: 1 путей: new.py', result.stdout)
        self.assertNotIn('чужих', result.stdout)
        record = json.loads(chunk_preconditions.receipt_path(self.d, 1).read_bytes())
        self.assertEqual(record['base']['kind'], 'snapshot')
        self.assertEqual(chunk_preconditions.errors(self.root, self.d, 1), [])

    def test_prepare_refuses_invalid_defect_class_before_recording_receipt(self):
        self.snapshot()
        gates = self.d.parent / 'gates.md'
        with gates.open('a', encoding='utf-8') as output:
            output.write('\n## Классы дефектов проекта\n\n- класс без даты\n')
        result = self.prepare()
        self.assertEqual(result.returncode, 1)
        self.assertIn('Классы дефектов проекта', result.stdout)
        self.assertIn('- класс без даты', result.stdout)
        self.assertFalse(chunk_preconditions.receipt_path(self.d, 1).exists())

    def test_retry_blocks_verify_route_until_same_report_is_corrected(self):
        source = ROOT / 'test/flow-verdict-corpus/green/.sdlc'
        archive = self.root / '.sdlc/green'
        shutil.copytree(source / 'green', archive)
        shutil.copyfile(source / 'gates.md', archive.parent / 'gates.md')
        report = archive / 'verification-report-1-attempt-1.md'
        text = report.read_text(encoding='utf-8').replace('**passed:** true', '**passed:** false').replace('**action:** continue', '**action:** retry')
        for value in ('', 'н/п / н/п', 'н/п/н/п', 'TODO', '‹что делать›'):
            report.write_text(text + f'\n- **retry_instruction:** {value}\n', encoding='utf-8')
            result = self.tool('flow-verdict.py', '--at', 'verify', self.root, 'green')
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn('Заполни retry_instruction', result.stdout)
            result = self.tool('flow-verdict.py', '--print', 'action', self.root, 'green')
            self.assertEqual(result.returncode, 1)
            self.assertIn(report.name, result.stderr)
        report.write_text(text + '\n- **retry_instruction:** Сохрани сортировку экспортированных строк.\n', encoding='utf-8')
        result = self.tool('flow-verdict.py', '--at', 'verify', self.root, 'green')
        self.assertEqual(result.returncode, 1)
        self.assertIn('Провалено: 1', result.stdout)
        self.assertIn('Устаревшее, отсутствующее или повреждённое evidence', result.stdout)
        result = self.tool('flow-verdict.py', '--print', 'action', self.root, 'green')
        self.assertEqual((result.returncode, result.stdout.strip()), (0, 'retry'))
        self.assertEqual(list(archive.glob('verification-report-*.md')), [report])

    def test_metrics_separate_accepted_aborted_and_missing_handoff(self):
        for slug in ('accepted', 'aborted', 'missing', 'unconfirmed'):
            d = self.d.parent / slug
            d.mkdir()
            (d / 'intent.md').write_text('Задача\n', encoding='utf-8')
            report = d / 'verification-report-1-attempt-1.md'
            report.write_text('- **passed:** true\n', encoding='utf-8')
            if slug != 'unconfirmed':
                flow.verify_receipt(d, report, 0)
            if slug != 'missing':
                verdict = 'aborted' if slug == 'aborted' else 'passed'
                handoff = ('## Виток 1\n- **Приёмка:** принял Оператор · 2026-08-01\n\n'
                           '## Состояние (машиночитаемое)\n\n```yaml\n'
                           f'chunk: 1\nattempts: 1\nverdict: {verdict}\n```\n')
                (d / 'handoff.md').write_text(handoff, encoding='utf-8')
        result = self.tool('flow-verdict.py', '--metrics', self.root)
        # T-1 из общей фикстуры тоже ещё без handoff.
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('успешно завершено: 1 · незавершённых: 4', result.stdout)
        self.assertIn('Незавершённых с handoff: 2 · без handoff: 2', result.stdout)

    def test_handoff_accepts_both_name_and_verb_orders(self):
        report = self.d / 'verification-report-1-attempt-1.md'
        report.write_text('- **passed:** true\n', encoding='utf-8')
        flow.verify_receipt(self.d, report, 0)
        state = ('## Состояние (машиночитаемое)\n\n```yaml\n'
                 'chunk: 1\nattempts: 1\nverdict: passed\n```\n')
        for line in ('- **Приёмка:** принял Оператор · 2026-08-01',
                     '- **Приёмка:** Оператор принял · 2026-08-01'):
            with self.subTest(line=line):
                (self.d / 'handoff.md').write_text(f'## Виток 1\n{line}\n\n{state}', encoding='utf-8')
                self.assertEqual(flow.handoff_status(self.d, (self.d / 'handoff.md').read_text(encoding='utf-8'),
                                                     [report]), 'accepted')

    def test_template_or_substituted_report_is_not_success(self):
        report = self.d / 'verification-report-1-attempt-1.md'
        report.write_text('- **passed:** true / false\n', encoding='utf-8')
        self.assertFalse(flow.report_passed(report.read_text(encoding='utf-8')))
        flow.verify_receipt(self.d, report, 0)
        self.assertFalse(flow.confirmed_verify(self.d, report))
        report.write_text('- **passed:** true\n', encoding='utf-8')
        self.assertTrue(flow.report_passed(report.read_text(encoding='utf-8')))
        self.assertFalse(flow.confirmed_verify(self.d, report))

    def test_metrics_do_not_double_count_conflicting_cycle_copies(self):
        copy_root = Path(self.tmp.name).parent / f'{self.root.name}-copy'
        self.git('worktree', 'add', '-b', 'sdlc/copy-tree', str(copy_root))
        self.addCleanup(lambda: self.git('worktree', 'remove', '--force', str(copy_root)))
        copy_cycle = copy_root / '.sdlc/T-1'
        copy_cycle.mkdir(parents=True)
        (copy_cycle / 'intent.md').write_text('Другая история\n', encoding='utf-8')
        (copy_cycle / 'plan.md').write_text('другой план\n', encoding='utf-8')
        result = self.tool('flow-verdict.py', '--metrics', self.root)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Витков: 1', result.stdout)
        self.assertIn('конфликт копий витка с разной историей', result.stdout)

    def test_unapproved_plan_waits_instead_of_invalidating(self):
        self.plan.write_text(self.plan.read_text(encoding='utf-8').replace(
            'Оператор · 2026-11-09', 'не одобрен — этап 5 не начинается'), encoding='utf-8')
        result = self.tool('flow-verdict.py', '--print', 'approval', self.root, 'T-1')
        self.assertEqual((result.returncode, result.stdout.strip()), (0, 'waiting'))
        approved = self.tool('flow-verdict.py', '--print', 'approved', self.root, 'T-1')
        self.assertEqual(approved.stdout.strip(), 'no')

    def test_terminal_escalation_transfers_same_slug_before_retro(self):
        skill = (ROOT / 'implementations/codex/skills/sdlc-run/references/archive/v1/run.md').read_text(encoding='utf-8')
        self.assertRegex(skill, r'`passed: false` и `action: escalate`[^\n]*`\$sdlc-handoff` для этого slug')
        self.assertIn('Ретроспективу запускай после сохранения handoff', skill)
        self.assertIn('При `action: retry` продолжай текущий chunk', skill)

    def test_stage_skills_follow_explicit_route_selected_by_sdlc_run(self):
        skills = ROOT / 'implementations/codex/skills'
        run = (skills / 'sdlc-run/references/archive/v1/run.md').read_text(encoding='utf-8')
        self.assertIn('Явный выбор в текущем запросе имеет приоритет', run)
        self.assertIn('Передавай явный выбор маршрута и выбранный slug каждому этапному навыку', run)
        for stage in ('ask', 'chunk', 'explore', 'handoff', 'intent', 'plan', 'retro', 'seed', 'verify'):
            with self.subTest(stage=stage):
                skill = (skills / f'sdlc-{stage}/SKILL.md').read_text(encoding='utf-8')
                self.assertIn('Следуй явному маршруту и slug, переданным sdlc-run.', skill)
                self.assertNotIn('остановись и направь продолжение в Runner', skill)

    def test_handoff_v5_preserves_live_v4_without_migration(self):
        template = (ROOT / 'templates/handoff.template.md').read_text(encoding='utf-8')
        self.assertTrue(template.startswith('<!-- sdlc-template: handoff v5 -->'))
        self.assertIn('### Полный список пунктов приёмки', template)
        skill = (ROOT / 'implementations/codex/skills/sdlc-handoff/SKILL.md').read_text(encoding='utf-8')
        self.assertIn('Существующий `handoff v4` дочитывай без автоматической миграции', skill)
        self.assertNotIn('handoff v4` замени', skill)

    def test_handoff_checks_review_pass_for_each_historical_attempt(self):
        source = ROOT / 'test/flow-verdict-corpus/handoff-green/.sdlc'
        slug = 'handoff-green'
        d = self.root / '.sdlc' / slug
        shutil.copytree(source / slug, d)
        shutil.copyfile(source / 'gates.md', d.parent / 'gates.md')
        for name in ('verification-report-1-attempt-1.md', 'chunk-1-attempt-1-diff.patch', 'chunk-1-attempt-1-tests.txt'):
            shutil.copyfile(d / name, d / name.replace('attempt-1', 'attempt-2'))
        journal = d / 'chunk-1-journal.md'
        with journal.open('a', encoding='utf-8') as output:
            output.write('\n| 2 | 2026-08-01 | Изменена проверка | Свидетельство | passed=true |\n')
        first = d / 'verification-report-1-attempt-1.md'
        body = first.read_text(encoding='utf-8').replace('**passed:** true', '**passed:** false').replace(
            '**action:** continue', '**action:** retry') + '\n- **retry_instruction:** Исправь ошибку в проверке.\n'
        first.write_text(body + '- **По каким условиям упал:** блокирующее замечание независимого ревью\n', encoding='utf-8')
        checked = self.tool('flow-verdict.py', '--at', 'handoff', self.root, slug)
        self.assertEqual(checked.returncode, 1)
        self.assertIn('Отчёт называет независимое ревью причиной', checked.stdout)
        first.write_text(body.replace('| Тесты | ✅', '| Тесты | ❌') +
                         '- **По каким условиям упал:** Тесты вернули отказ, Ревью независимым агентом прошло.\n', encoding='utf-8')
        checked = self.tool('flow-verdict.py', '--at', 'handoff', self.root, slug)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        patch = d / 'chunk-1-attempt-1-diff.patch'
        patch.write_text('diff --git a/example.txt b/example.txt\n--- a/example.txt\n+++ b/example.txt\n@@ -1 +1 @@\n-before\n+after\n', encoding='utf-8')
        ref = [{'path': diffstat(patch.read_text(encoding='utf-8'))['paths'][0], 'anchor': 'путь'}]
        answer = d / 'review-raw.json'
        answer.write_text(json.dumps({'claims': [{'id': f'claim-{n}', 'status': 'passed', 'evidence': ref} for n in (1, 2, 3)],
                                     'scope': [{'kind': 'scope', 'summary': 'Нарушение области правок', 'evidence': ref}]}), encoding='utf-8')
        result = self.tool('review-validate.py', self.root, slug, 1, 1, answer)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        checked = self.tool('flow-verdict.py', '--at', 'handoff', self.root, slug)
        self.assertEqual(checked.returncode, 1)
        self.assertIn(f'статус независимого ревью ({first.name})', checked.stdout)
        self.assertIn('Квитанция этой попытки подтверждает ответ с блокирующей находкой', checked.stdout)
        first.write_text(first.read_text(encoding='utf-8').replace('| Ревью независимым агентом | ✅', '| Ревью независимым агентом | ❌'), encoding='utf-8')
        checked = self.tool('flow-verdict.py', '--at', 'handoff', self.root, slug)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)

    def test_verify_requires_current_patch_and_project_gate_receipts(self):
        source = ROOT / 'test/flow-verdict-corpus/green/.sdlc'
        for path in (source / 'green').glob('*.md'):
            if not path.name.startswith('.'):
                shutil.copyfile(path, self.d / path.name)
        self.plan.write_text(self.plan.read_text(encoding='utf-8').replace('1234567', self.base).replace('example.txt', 'app.py'), encoding='utf-8')
        path = self.root / 'gate_fixture.py'
        path.write_text('import os\nimport sys\nfrom pathlib import Path\n'
                        'kind = sys.argv[1]\n'
                        'if kind in ("scope", "anti"):\n'
                        '    print(Path(os.environ["FIXTURE_PATCH"]).read_bytes().decode())\n'
                        'if kind == "rewrite":\n'
                        '    Path("app.py").write_bytes(b"answer = 999\\r\\n")\n'
                        'if kind == "fail":\n'
                        '    raise SystemExit(3)\n'
                        'print(kind)\n', encoding='utf-8')
        scope, anti = 'Scope: файлы вне плана', 'Анти-обход тест-гейта'
        project = 'Проектные инварианты как ассерты'
        commands = {name: f'"{sys.executable}" gate_fixture.py {mode}'
                    for name, mode in ((scope, 'scope'), (anti, 'anti'), (project, 'project'))}
        contract = {'version': 1, 'commands': [{'command': commands[name], 'inputs': {'FIXTURE_PATCH': 'chunk_patch'}}
                                                for name in (scope, anti)]}
        (self.d.parent / 'gate-context.json').write_text(json.dumps(contract), encoding='utf-8')
        gates = (source / 'gates.md').read_text(encoding='utf-8')
        gates = gates.replace('встроенная реализация', f'`{commands[scope]}`', 1).replace('встроенная реализация', f'`{commands[anti]}`', 1)
        gates = gates.replace('\n## Долг', f'| {project} | да | этап 6 | `{commands[project]}` |\n\n## Долг')
        (self.d.parent / 'gates.md').write_text(gates, encoding='utf-8')
        report = self.d / 'verification-report-1-attempt-1.md'
        body = report.read_text(encoding='utf-8').replace('\nстрок неприменимости нет', f'| {project} | ✅ | Отметка |\n\nстрок неприменимости нет')
        report.unlink()
        ready = self.prepare()
        self.assertEqual(ready.returncode, 0, ready.stdout + ready.stderr)
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        self.write()
        report.write_text(body, encoding='utf-8')

        def verify():
            return self.tool('flow-verdict.py', '--at', 'verify', self.root, 'T-1')

        def run_gate(name, attempt):
            result = self.tool('attempt-evidence.py', 'run-gate', self.root, 'T-1', 1, attempt, '--gate', name)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return result

        missing = verify()
        self.assertEqual(missing.returncode, 1)
        for name in commands:
            self.assertIn(f'Гейт «{name}», chunk 1, попытка 1: нет квитанции', missing.stdout)
        for name in commands:
            run_gate(name, 1)
        result = verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        with (self.d / 'chunk-1-journal.md').open('a', encoding='utf-8') as journal:
            journal.write('\n| 2 | 2026-08-01 | Правка | Исправлено | passed=true |\n')
        (self.root / 'app.py').write_bytes(b'answer = 3\r\n')
        self.write(2)
        (self.d / 'verification-report-1-attempt-2.md').write_text(body.replace('attempt-1', 'attempt-2'), encoding='utf-8')
        for name in (scope, anti):
            shutil.copytree(gate_evidence.directory(self.d, 1, 1, name), gate_evidence.directory(self.d, 1, 2, name))
        stale = verify()
        self.assertEqual(stale.returncode, 1)
        for name in (scope, anti):
            self.assertIn(f'Гейт «{name}», chunk 1, попытка 2: квитанция относится', stale.stdout)
            self.assertIn('+answer = 3', run_gate(name, 2).stdout)
        project_runs = gate_evidence.directory(self.d, 1, 2, project)
        app = self.root / 'app.py'
        app.write_bytes(b'answer = 999\r\n')
        result = self.tool('attempt-evidence.py', 'run-gate', self.root, 'T-1', 1, 2, '--gate', project)
        self.assertEqual(result.returncode, 1)
        self.assertIn('рабочее дерево отличается', result.stdout)
        self.assertEqual(list(project_runs.glob('run-*')), [])
        app.write_bytes(b'answer = 3\r\n')

        gates_path = self.d.parent / 'gates.md'
        command = commands[project]
        gates_path.write_text(gates.replace(command, command.removesuffix('project') + 'rewrite'), encoding='utf-8')
        result = self.tool('attempt-evidence.py', 'run-gate', self.root, 'T-1', 1, 2, '--gate', project)
        self.assertEqual(result.returncode, 1)
        self.assertIn('изменил рабочее дерево', result.stdout)
        self.assertEqual(list(project_runs.glob('run-*')), [])
        app.write_bytes(b'answer = 3\r\n')

        gates_path.write_text(gates.replace(command, command.removesuffix('project') + 'fail'), encoding='utf-8')
        result = self.tool('attempt-evidence.py', 'run-gate', self.root, 'T-1', 1, 2, '--gate', project)
        self.assertEqual(result.returncode, 3)
        self.assertIn('код выхода команды: 3', verify().stdout)

        gates_path.write_text(gates, encoding='utf-8')
        run_gate(project, 2)
        result = verify()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        output = sorted(project_runs.glob('run-*/output.txt'))[-1]
        output.write_bytes(output.read_bytes() + b'changed')
        tampered = verify()
        self.assertEqual(tampered.returncode, 1)
        self.assertIn('SHA-256 вывода команды не совпадает', tampered.stdout)

        command = commands[scope] + ' .sdlc/T-1/chunk-1-attempt-1-review.patch'
        contract['commands'][0]['command'] = command
        (self.d.parent / 'gate-context.json').write_text(json.dumps(contract), encoding='utf-8')
        (self.d.parent / 'gates.md').write_text(gates.replace(commands[scope], command), encoding='utf-8')
        result = self.tool('attempt-evidence.py', 'run-gate', self.root, 'T-1', 1, 2, '--gate', scope)
        self.assertEqual(result.returncode, 1)
        self.assertIn('убери фиксированный путь', result.stdout)

    def test_chunk_commands_reuse_verified_evidence_tool(self):
        skill = (ROOT / 'implementations/claude-code/skills/sdlc-chunk/SKILL.md').read_text(encoding='utf-8')
        body = skill.split('Зафиксируй путь совместимой копии как `<attempt-evidence>`', 1)[1]
        self.assertNotIn('python ~/.claude/skills/sdlc-verify/tools/attempt-evidence.py', body)
        for mode in ('compare', 'snapshot', 'baseline', 'prepare', 'write'):
            self.assertIn(f'python <attempt-evidence> {mode}', body)

    def test_verify_acceptance_rows_are_unique_and_known_in_both_contours(self):
        for contour, claims in (('полный', ('claim-1', 'claim-2')), ('мелкий', ('claim-1',))):
            with self.subTest(contour=contour):
                rows = ['## 1. Пункты приёмки'] + [f'| {cid} | Поведение | ⚠ | нет результата процедуры | чинить |'
                                                  for cid in claims]
                self.assertEqual(flow.acceptance_claim_errors('\n'.join(rows), set(claims)), [])
                rows.insert(2, '| claim-1 | Повтор | ✅ | app.py | н/п |')
                rows.append('| claim-99 | Несогласованный сценарий | ✅ | app.py | н/п |')
                problems = flow.acceptance_claim_errors('\n'.join(rows), set(claims))
                self.assertIn('повторные ID: claim-1', problems)
                self.assertIn('неизвестные ID: claim-99', problems)
                self.assertFalse(any('⚠' in problem for problem in problems))

    def test_prepare_rejects_missing_mapping_and_invalid_forms_in_both_modes(self):
        for kind in ('git', 'snapshot'):
            for broken in ('mapping', 'unknown', 'list', 'missing_verdict', 'negative_verdict', 'abbreviated'):
                with self.subTest(kind=kind, broken=broken):
                    self.setUp()
                    if kind == 'git':
                        self.plan.write_text(self.plan.read_text(encoding='utf-8').replace('snapshot', 'git'), encoding='utf-8')
                    else:
                        self.snapshot()
                    if broken == 'mapping':
                        self.plan.write_text(self.plan.read_text(encoding='utf-8').replace('claim-1', 'claim-2'), encoding='utf-8')
                    elif broken == 'unknown':
                        self.plan.write_text(self.plan.read_text(encoding='utf-8') + '\nclaim-99\n', encoding='utf-8')
                    elif broken == 'list':
                        (self.d / 'intent.md').write_text('**Контур:** мелкий\n- claim-1: Ответ, проверить ответ.\n', encoding='utf-8')
                    elif broken == 'abbreviated':
                        (self.d / 'intent.md').write_text('**Контур:** мелкий\n| claim-1 | Ответ | Проверить |\n| claim-2 | Второй | Проверить |\n', encoding='utf-8')
                        self.plan.write_text(self.plan.read_text(encoding='utf-8').replace('claim-1.', 'claim-1/2.'), encoding='utf-8')
                    else:
                        (self.d / 'readiness.md').write_text('**Вердикт прогона 1:** готова\n' +
                            ('**Вердикт прогона 2:** не готова\n' if broken == 'negative_verdict' else ''), encoding='utf-8')
                    result = self.prepare()
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertFalse(chunk_preconditions.receipt_path(self.d, 1).exists())

    def test_prepared_documents_cannot_change_and_full_plan_allows_partial_steps(self):
        (self.d / 'intent.md').write_text('**Контур:** мелкий\n| claim-1 | Ответ | Проверить |\n| claim-2 | Другой | Проверить |\n', encoding='utf-8')
        self.plan.write_text(self.plan.read_text(encoding='utf-8') + '\nШаг 1: claim-1.\nШаг 2: claim-2.\n', encoding='utf-8')
        self.snapshot()
        prepared = self.prepare()
        self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
        before = chunk_preconditions.receipt_path(self.d, 1).read_bytes()
        for name in ('intent.md', 'readiness.md'):
            path = self.d / name
            original = path.read_bytes()
            path.write_bytes(original + b' ')
            self.assertTrue(chunk_preconditions.errors(self.root, self.d, 1))
            path.write_bytes(original)
        self.assertEqual(chunk_preconditions.receipt_path(self.d, 1).read_bytes(), before)

    def test_chunk_size_excludes_foreign_baseline_and_measures_next_chunk(self):
        for kind in ('git', 'snapshot'):
            with self.subTest(kind=kind):
                self.setUp()
                self.plan.write_text(self.plan.read_text(encoding='utf-8').replace('snapshot', kind).replace(
                    '| app.py | правка |', '| app.py | правка |\n| second.py | [new] создать |'), encoding='utf-8')
                for n in range(26):
                    (self.root / f'foreign-{n}.txt').write_text('Чужая строка\n' * 20, encoding='utf-8')
                if kind == 'snapshot':
                    self.snapshot()
                result = self.prepare()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
                self.write()
                rec = json.loads((self.d / 'chunk-1-attempt-1-evidence.json').read_bytes())
                self.assertEqual(rec['chunk_diff']['diffstat']['files'], 1)
                self.assertEqual(rec['chunk_diff']['diffstat']['added'], 1)
                self.assertEqual(rec['chunk_diff']['diffstat']['deleted'], 1)
                self.assertEqual(self.prepare(2).returncode, 0)
                first = (self.d / 'chunk-1-attempt-1-chunk.patch').read_bytes()
                (self.root / 'app.py').write_bytes(b'answer = 1\r\n')
                (self.root / 'second.py').write_bytes(b'answer = 3\r\n')
                result = self.tool('attempt-evidence.py', 'write', self.root, 'T-1', 2, 1)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                rec = json.loads((self.d / 'chunk-2-attempt-1-evidence.json').read_bytes())
                self.assertEqual(rec['chunk_diff']['diffstat']['files'], 2)
                self.assertEqual((self.d / 'chunk-1-attempt-1-chunk.patch').read_bytes(), first)
                (self.root / 'foreign-0.txt').write_bytes(b'changed')
                self.write(2)
                patch = self.d / 'chunk-1-attempt-2-diff.patch'
                self.assertEqual(self.tool('gates/scope.py', 'outside', self.root, 'T-1', patch).returncode, 1)

    def test_real_chunk_overflow_and_corrupt_patch_are_rejected(self):
        self.snapshot()
        self.assertEqual(self.prepare().returncode, 0)
        (self.root / 'app.py').write_text('answer = 2\n' * 401, encoding='utf-8')
        self.write()
        with contextlib.redirect_stdout(io.StringIO()) as output:
            flow.main(self.root, 'T-1', 'verify')
        self.assertIn('**размер chunk-1 в ориентире или объяснён**', output.getvalue())
        patch = self.d / 'chunk-1-attempt-1-chunk.patch'
        patch.write_bytes(patch.read_bytes() + b'changed')
        with contextlib.redirect_stdout(io.StringIO()) as output:
            flow.main(self.root, 'T-1', 'verify')
        self.assertIn('Патч chunk изменён', output.getvalue())

    def test_luau_pending_literals_comments_and_real_protections(self):
        cases = [
            ('qa_check.luau', ['local result = {nativeInput="pending"}', 'assert(result.nativeInput == "pending")'], 0),
            ('qa_check.luau', ['-- pending', 'local text = [=[pending]=]', 'assert(true)'], 0),
            ('qa_spec.rb', ['pending "ожидание"'], 1),
            ('qa_spec.rb', ['xit "пример" do'], 1),
        ]
        patch = self.d / 'probe.patch'
        for name, lines, expected in cases:
            patch.write_text(f'diff --git a/{name} b/{name}\nnew file mode 100644\n--- /dev/null\n+++ b/{name}\n@@ -0,0 +1,{len(lines)} @@\n' +
                             ''.join('+' + line + '\n' for line in lines), encoding='utf-8')
            result = self.tool('gates/anti_bypass.py', patch, '--test-path', name)
            self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        patch.write_text('diff --git a/qa_check.luau b/qa_check.luau\n--- a/qa_check.luau\n+++ b/qa_check.luau\n@@ -1,2 +1 @@\n-assert(true)\n assert(true)\n', encoding='utf-8')
        self.assertEqual(self.tool('gates/anti_bypass.py', patch, '--test-path', '*.luau').returncode, 1)
        patch.write_text('diff --git a/qa_check.luau b/qa_check.luau\ndeleted file mode 100644\n--- a/qa_check.luau\n+++ /dev/null\n@@ -1 +0,0 @@\n-assert(true)\n', encoding='utf-8')
        self.assertEqual(self.tool('gates/anti_bypass.py', patch, '--test-path', '*.luau').returncode, 1)

    def primary(self):
        self.snapshot()
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        self.write()
        path = self.d / 'result.json'
        path.write_bytes(b'{"value": 2}\r\n')
        return {'files': [{'path': '.sdlc/T-1/result.json', 'claims': ['claim-1'], 'kind': 'observation',
                           'source': 'Снимок проверяемого процесса', 'sha256': snapshot_base.digest(path.read_bytes()),
                           'revision': review_evidence.candidate(self.root, self.d, 1, 1)}]}

    def test_primary_package_roundtrip_and_negative_controls(self):
        manifest = self.primary()
        name = manifest['files'][0]['path']
        for mutation in ('hash', 'missing', 'revision', 'escape', 'narrative'):
            changed = copy.deepcopy(manifest)
            item = changed['files'][0]
            if mutation == 'hash':
                item['sha256'] = '0' * 64
            elif mutation == 'missing':
                item['path'] = 'missing.json'
            elif mutation == 'revision':
                item['revision']['head_sha'] = '0' * 40
            elif mutation == 'escape':
                item['path'] = '../outside.json'
            else:
                item['kind'] = 'narrative'
            with self.assertRaises((ValueError, OSError)):
                review_evidence.prepare(self.root, self.d, 1, 1, changed)
        source = self.root / name
        original = source.read_bytes()
        disguised = copy.deepcopy(manifest)
        source.write_text(json.dumps({'schema_version': 'agent-sdlc/verify-review/v1', 'claims': [], 'findings': []}), encoding='utf-8')
        disguised['files'][0]['sha256'] = snapshot_base.digest(source.read_bytes())
        with self.assertRaises(ValueError):
            review_evidence.prepare(self.root, self.d, 1, 1, disguised)
        source.write_text(json.dumps({'messages': ['event started'], 'state': 'ready'}), encoding='utf-8')
        disguised['files'][0]['sha256'] = snapshot_base.digest(source.read_bytes())
        self.assertIn(name, review_evidence.checked(self.root, self.d, disguised,
                                                  review_evidence.candidate(self.root, self.d, 1, 1)))
        source.write_bytes(original)
        self.assertEqual(review_evidence.prepare(self.root, self.d, 1, 1, manifest), {name})
        self.assertEqual(review_evidence.verify(self.root, self.d, 1, 1), {name})
        path = self.root / name
        raw = path.read_bytes()
        path.write_bytes(raw.replace(b'\r\n', b'\n'))
        with self.assertRaises(ValueError):
            review_evidence.verify(self.root, self.d, 1, 1)
        path.write_bytes(raw)
        package, _ = review_evidence.paths(self.d, 1, 1)
        package.write_bytes(package.read_bytes() + b'changed')
        with self.assertRaises(ValueError):
            review_evidence.verify(self.root, self.d, 1, 1)

    def test_finding_requires_object_address_and_pinned_additional_proof(self):
        ref = lambda path: {'path': path, 'anchor': 'проверяемый символ'}
        review = {'claims': [{'id': 'claim-1', 'status': 'passed', 'evidence': [ref('app.py')]}],
                  'findings': [{'kind': 'uncovered_behavior', 'summary': 'Ошибка',
                                'evidence': [ref('app.py'), ref('.sdlc/T-1/result.json')]}]}
        validate = lambda value, pins=(): review_validator.validate(copy.deepcopy(value), {'claim-1'}, {'app.py'}, pins)[0]
        self.assertTrue(validate(review))
        self.assertEqual(validate(review, {'.sdlc/T-1/result.json'}), [])
        review['findings'][0]['evidence'] = [ref('.sdlc/T-1/result.json')]
        self.assertTrue(validate(review, {'.sdlc/T-1/result.json'}))
        review['findings'][0]['evidence'] = [ref('plan.md')]
        self.assertEqual(validate(review), [])
        review['findings'][0]['evidence'] = [ref('.sdlc/T-1/plan.md')]
        errors, _ = review_validator.validate(copy.deepcopy(review), {'claim-1'}, {'app.py'},
                                              artifact_paths=review_validator.artifact_aliases('T-1'))
        self.assertEqual(errors, [])

    def test_verify_receipts_bind_attempt_report_and_final_machine_result(self):
        report = self.d / 'verification-report-1-attempt-1.md'
        report.write_text('**passed:** true\n', encoding='utf-8')
        self.assertFalse(flow.confirmed_verify(self.d, report))
        flow.verify_receipt(self.d, report, 1)
        self.assertFalse(flow.confirmed_verify(self.d, report))
        second = self.d / 'verification-report-2-attempt-1.md'
        second.write_bytes(report.read_bytes())
        flow.verify_receipt(self.d, second, 0)
        self.assertTrue(flow.confirmed_verify(self.d, second))
        self.assertFalse(flow.confirmed_verify(self.d, report))
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(flow.do_metrics(self.root), 0)
        self.assertIn('Подтверждённый verify с первой попытки: 0/1', output.getvalue())
        self.assertIn('Подтверждённый успешный verify: 1/1', output.getvalue())
        second.write_bytes(second.read_bytes() + b' ')
        self.assertFalse(flow.confirmed_verify(self.d, second))
        second.write_bytes(report.read_bytes())
        receipt = self.d / 'verify-result-2-attempt-1-run-1.json'
        rec = json.loads(receipt.read_bytes())
        rec['attempt'] = 2
        receipt.write_text(json.dumps(rec), encoding='utf-8')
        self.assertFalse(flow.confirmed_verify(self.d, second))
        flow.verify_receipt(self.d, second, 0)
        self.assertTrue(flow.confirmed_verify(self.d, second))
        flow.verify_receipt(self.d, second, 1)
        self.assertFalse(flow.confirmed_verify(self.d, second))
        self.assertEqual(len(list(self.d.glob('verify-result-*.json'))), 4)

    def test_handoff_requires_complete_record_for_confirmed_uncovered_behavior(self):
        review = self.d / 'chunk-1-attempt-1-review.md'
        reference = {'path': 'app.py', 'anchor': 'answer'}
        review.write_text(json.dumps({'claims': [{'id': 'claim-1', 'status': 'passed', 'evidence': [reference]}],
            'findings': [{'kind': 'uncovered_behavior', 'summary': 'Неучтённое поведение', 'evidence': [reference]}]}), encoding='utf-8')
        (self.d / 'chunk-1-attempt-1-diff.patch').write_text('diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-a\n+b\n', encoding='utf-8')
        self.assertTrue(flow.defect_record_errors(self.d, '- **Имя:** нет\n- **Действие:** н/п\n'))
        source = review.name + '#' + snapshot_base.digest('Неучтённое поведение'.encode('utf-8'))[:16]
        block = f'''- **Имя:** Неучтённое поведение
- **Источник дефекта:** {source}
- **Класс:** пропуск приёмочного листа
- **Повтор:** нет
- **Что проскочило:** Пропущенная ветка.
- **Какой гейт должен был поймать и почему не поймал:** Тесты — не покрывает класс
- **Действие:** проверка
- **Кто утвердил:** Оператор · явный ответ в текущем витке
- **Где реализовано:** app.py:answer
- **Чем закреплено:** test_answer.py:test_branch, FAIL до исправления, PASS после
'''
        for spelling in (source, f'`{source}`', f'`{source}`.'):
            self.assertEqual(flow.defect_record_errors(self.d, block.replace(source, spelling)), [])
        agent_classification = block.replace('Оператор · явный ответ в текущем витке',
                                             '**(не утверждено — классификация агента по умолчанию)**')
        self.assertEqual(flow.defect_record_errors(self.d, agent_classification), [])
        self.assertTrue(flow.defect_record_errors(self.d, agent_classification.replace(
            '**Действие:** проверка', '**Действие:** принятие риска')))
        for field in ('Класс', 'Действие', 'Кто утвердил', 'Чем закреплено'):
            bad = '\n'.join(line for line in block.splitlines() if not line.startswith('- **' + field + ':'))
            self.assertTrue(flow.defect_record_errors(self.d, bad))
        review.unlink()
        (self.d / 'verification-report-1-attempt-1.md').write_text('**passed:** false\nОшибка формата отчёта.\n', encoding='utf-8')
        self.assertEqual(flow.defect_record_errors(self.d, '- **Имя:** нет\n'), [])

    def test_git_admission_defers_only_git_results_and_preserves_permissions(self):
        config = {'authorization': 'Явное решение пользователя о commit', 'deferred': {'claim-2': 'parents'},
                  'expected': {'parents': ['a' * 40]}}
        intent = '| claim-1 | Поведение | Проверить |\n| claim-2 [git-result:parents] | Родители | Проверить Git |\n'
        review = {'claims': [{'id': 'claim-1', 'status': 'passed'}, {'id': 'claim-2', 'status': 'uncertain'}]}
        gates = '| Тесты | да | этап 6 | `tests` |\n'
        report = '| Тесты | ✅ | Проверено |\n**passed:** false\n'
        self.assertEqual(git_operation.admission_errors(config, intent, review, gates, report), [])
        review['invariants'] = [{'kind': 'invariant', 'summary': 'подтверждённый инвариант', 'evidence': []}]
        self.assertTrue(git_operation.admission_errors(config, intent, review, gates, report))
        review['invariants_semantics'] = 'confirmed-only'
        self.assertEqual(git_operation.admission_errors(config, intent, review, gates, report), [])
        review['findings'] = [{'kind': 'mismatch'}]
        self.assertTrue(git_operation.admission_errors(config, intent, review, gates, report))
        review.pop('findings')
        review.pop('invariants_semantics')
        review.pop('invariants')
        changed = copy.deepcopy(config)
        changed['authorization'] = ''
        self.assertTrue(git_operation.admission_errors(changed, intent, review, gates, report))
        for changed_intent in (intent.replace('[git-result:parents]', ''), intent.replace('[git-result:parents]', '[manual]')):
            self.assertTrue(git_operation.admission_errors(config, changed_intent, review, gates, report))
        review['claims'][0]['status'] = 'uncertain'
        self.assertTrue(git_operation.admission_errors(config, intent, review, gates, report))
        (self.d / 'git-operation.json').write_text('{}', encoding='utf-8')
        self.assertTrue(git_operation.completion_errors(self.root, self.d))

    def test_git_operation_checks_staged_candidate_and_actual_result(self):
        source = ROOT / 'test/flow-verdict-corpus/green/.sdlc'
        for path in (source / 'green').glob('*.md'):
            if not path.name.startswith('.'):
                shutil.copy(path, self.d / path.name)
        gate_commands = {'Scope: файлы вне плана': 'git apply --stat "$FIXTURE_PATCH"',
                         'Анти-обход тест-гейта': 'git apply --numstat "$FIXTURE_PATCH"'}
        gates = (source / 'gates.md').read_text(encoding='utf-8')
        for command in gate_commands.values():
            gates = gates.replace('встроенная реализация', f'`{command}`', 1)
        (self.d.parent / 'gates.md').write_text(gates, encoding='utf-8')
        (self.d.parent / 'gate-context.json').write_text(json.dumps({'version': 1, 'commands': [
            {'command': command, 'inputs': {'FIXTURE_PATCH': 'chunk_patch'}} for command in gate_commands.values()
        ]}), encoding='utf-8')
        report = self.d / 'verification-report-1-attempt-1.md'
        body = report.read_text(encoding='utf-8').replace('**passed:** true', '**passed:** false')
        report.unlink()
        self.plan.write_text(self.plan.read_text(encoding='utf-8').replace('1234567', self.base).replace('example.txt', 'app.py'), encoding='utf-8')
        intent = self.d / 'intent.md'
        intent.write_text(intent.read_text(encoding='utf-8').replace('| claim-3', '| claim-3 [git-result:parents]'), encoding='utf-8')
        (self.root / 'foreign.txt').write_bytes(b'foreign baseline\r\n')
        self.assertEqual(self.prepare().returncode, 0)
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        self.write()
        for name in gate_commands:
            result = self.tool('attempt-evidence.py', 'run-gate', self.root, self.d.name, 1, 1, '--gate', name)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report.write_text(body, encoding='utf-8')
        reference = {'path': 'app.py', 'anchor': 'answer'}
        review = {'claims': [{'id': f'claim-{n}', 'status': 'uncertain' if n == 3 else 'passed',
                             'evidence': [reference]} for n in (1, 2, 3)]}
        review_path = self.d / 'chunk-1-attempt-1-review.md'
        review_path.write_text(json.dumps(review), encoding='utf-8')
        config = {'authorization': 'Явное решение пользователя о commit', 'deferred': {'claim-3': 'parents'},
                  'expected': {'parents': [self.base]}}
        (self.d / 'git-operation.json').write_text(json.dumps(config), encoding='utf-8')
        self.git('add', 'app.py')
        (self.root / 'app.py').write_bytes(b'answer = 3\r\n')
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(ValueError):
                git_operation.prepare(self.root, self.d, 1, 1)
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        with contextlib.redirect_stdout(io.StringIO()) as output:
            admitted = git_operation.prepare(self.root, self.d, 1, 1)
        self.assertFalse(admitted['passed'], output.getvalue())
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(git_operation.prepare(self.root, self.d, 1, 1), admitted)
        self.assertNotIn('foreign.txt', admitted['candidate_tree'])
        self.assertFalse(git_operation.postcheck(self.root, self.d)['passed'])
        self.git('commit', '-qm', 'Проверяемый результат')
        result = git_operation.postcheck(self.root, self.d)
        self.assertTrue(result['passed'], result)
        self.assertTrue(git_operation.completion_errors(self.root, self.d))
        final = self.d / 'verification-report-1-attempt-2.md'
        final.write_text('**passed:** false\n', encoding='utf-8')
        self.assertTrue(git_operation.completion_errors(self.root, self.d))
        final.write_text('**passed:** true\n', encoding='utf-8')
        final_review = self.d / 'chunk-1-attempt-2-review.md'
        final_review.write_text(json.dumps({'claims': [{'id': f'claim-{n}', 'status': 'passed'} for n in (1, 2, 3)]}), encoding='utf-8')
        self.assertTrue(git_operation.completion_errors(self.root, self.d))
        for item in review['claims']:
            item['status'] = 'passed'
        final_review.write_text(json.dumps(review), encoding='utf-8')
        review['claims'][2]['status'] = 'uncertain'
        final_review.write_text(json.dumps(review), encoding='utf-8')
        self.assertTrue(git_operation.completion_errors(self.root, self.d))
        review['claims'][2]['status'] = 'passed'
        final_review.write_text(json.dumps(review), encoding='utf-8')
        self.assertEqual(git_operation.completion_errors(self.root, self.d), [])
        (self.root / 'app.py').write_bytes(b'answer = 99\r\n')
        self.git('add', 'app.py')
        self.git('commit', '-qm', 'Другой результат')
        result = git_operation.postcheck(self.root, self.d)
        self.assertFalse(result['passed'])
        self.assertFalse(result['checks']['candidate_tree'])

    def test_validated_review_history_survives_new_claims_and_rejects_tampering(self):
        manifest = self.primary()
        review_evidence.prepare(self.root, self.d, 1, 1, manifest)
        path = self.d / 'chunk-1-attempt-1-review.md'
        refs = [{'path': 'app.py', 'anchor': 'answer'}, {'path': '.sdlc/T-1/result.json', 'anchor': 'value'}]
        path.write_text(json.dumps({'claims': [{'id': 'claim-1', 'status': 'passed', 'evidence': refs}],
            'findings': [{'kind': 'uncovered_behavior', 'summary': 'Историческая находка', 'evidence': refs}]}), encoding='utf-8')
        result = self.tool('review-validate.py', self.root, 'T-1', 1, 1, path)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        intent = self.d / 'intent.md'
        intent.write_text(intent.read_text(encoding='utf-8') + '| claim-2 | Новый | Проверить |\n', encoding='utf-8')
        self.assertIn('Нет обязательных записей', ';'.join(flow.defect_record_errors(self.d, '- **Имя:** нет\n')))
        original = path.read_bytes()
        path.write_bytes(b'{"findings":null}')
        self.assertIn('История подтверждённого ревью повреждена', ';'.join(flow.defect_record_errors(self.d, '- **Имя:** нет\n')))
        path.write_bytes(original)
        path.unlink()
        self.assertIn('История подтверждённого ревью повреждена', ';'.join(flow.defect_record_errors(self.d, '- **Имя:** нет\n')))

    def test_metrics_do_not_infer_first_attempt_from_missing_history(self):
        report = self.d / 'verification-report-2-attempt-1.md'
        report.write_text('**passed:** true\n', encoding='utf-8')
        flow.verify_receipt(self.d, report, 0)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            flow.do_metrics(self.root)
        self.assertIn('Подтверждённый verify с первой попытки: 0/1', output.getvalue())
        first = self.d / 'verification-report-1-attempt-1.md'
        first.write_bytes(report.read_bytes())
        flow.verify_receipt(self.d, first, 0)
        flow.verify_receipt(self.d, first, 0)
        receipt = self.d / 'verify-result-1-attempt-1-run-1.json'
        record = json.loads(receipt.read_bytes())
        record['slug'] = 'OTHER'
        receipt.write_text(json.dumps(record), encoding='utf-8')
        self.assertTrue(flow.confirmed_verify(self.d, first))
        self.assertFalse(flow.first_verify_succeeded(self.d, first))

    def test_git_prepare_supports_unchanged_gitlink(self):
        self.plan.write_text(self.plan.read_text(encoding='utf-8').replace('snapshot', 'git'), encoding='utf-8')
        (self.root / 'vendor/module').mkdir(parents=True)
        self.git('update-index', '--add', '--cacheinfo', '160000,' + self.base + ',vendor/module')
        self.git('commit', '-qm', 'Зафиксирован gitlink')
        self.plan.write_text(self.plan.read_text(encoding='utf-8').replace(
            self.base, self.git('rev-parse', 'HEAD').stdout.strip()) + '| vendor/module | правка |\n', encoding='utf-8')
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        self.write()
        rec = json.loads((self.d / 'chunk-1-attempt-1-evidence.json').read_bytes())
        self.assertEqual(rec['chunk_diff']['diffstat']['files'], 1)

    def test_corpus_receipt_pin_survives_git_text_normalization(self):
        d = ROOT / 'test/flow-verdict-corpus/snapshot-valid/.sdlc/snapshot-valid'
        raw = (d / '.chunk-1-preconditions.json').read_bytes()
        saved = json.loads((d / 'chunk-1-attempt-1-evidence.json').read_bytes())
        self.assertEqual(saved['preconditions']['receipt_sha256'], snapshot_base.digest(raw))
        canonical = raw.replace(b'\r\n', b'\n')
        self.assertEqual(saved['preconditions']['receipt_sha256'], snapshot_base.digest(canonical))


    def test_handoff_requires_verification_report_only_for_final_attempt(self):
        """#291: retry без verify не требует verification-report на каждую K."""
        source = ROOT / 'test/flow-verdict-corpus/handoff-green/.sdlc'
        slug = 'handoff-green'
        d = self.root / '.sdlc' / slug
        shutil.copytree(source / slug, d)
        shutil.copyfile(source / 'gates.md', d.parent / 'gates.md')
        for name in ('chunk-1-attempt-1-diff.patch', 'chunk-1-attempt-1-tests.txt'):
            shutil.copyfile(d / name, d / name.replace('attempt-1', 'attempt-2'))
        report = d / 'verification-report-1-attempt-1.md'
        final = d / 'verification-report-1-attempt-2.md'
        final.write_text(report.read_text(encoding='utf-8').replace('attempt-1', 'attempt-2'), encoding='utf-8')
        report.unlink()
        journal = d / 'chunk-1-journal.md'
        with journal.open('a', encoding='utf-8') as output:
            output.write('| 2 | 2026-08-02 | доработка | н/п | passed=true |\n')
        checked = self.tool('flow-verdict.py', '--at', 'handoff', self.root, slug)
        self.assertNotIn('отчёт приёмки chunk-1 попытки 1 сохранён', checked.stdout)
        self.assertIn('отчёт приёмки chunk-1 попытки 2 сохранён', checked.stdout)
        self.assertNotIn('❌ **отчёт приёмки chunk-1 попытки 2 сохранён**', checked.stdout)



    def test_signed_attempt_artifact_loss_unblocks_missing_files(self):
        """#289: подписанная утрата снимает вечный провал «файла нет»."""
        source = ROOT / 'test/flow-verdict-corpus/handoff-green/.sdlc'
        slug = 'handoff-green'
        d = self.root / '.sdlc' / slug
        shutil.copytree(source / slug, d)
        shutil.copyfile(source / 'gates.md', d.parent / 'gates.md')
        (d / 'chunk-1-attempt-1-diff.patch').unlink()
        (d / 'chunk-1-attempt-1-tests.txt').unlink()
        missing = self.tool('flow-verdict.py', '--at', 'handoff', self.root, slug)
        self.assertEqual(missing.returncode, 1)
        self.assertIn('diff chunk-1 попытки 1 сохранён', missing.stdout)
        self.assertIn('файла нет', missing.stdout)
        (d / 'attempt-artifact-loss.md').write_text(
            '# Утрата артефактов попыток\n\n'
            '| Артефакт | Дата | Причина | Дефект инструмента | Утвердил (человек) |\n'
            '|---|---|---|---|---|\n'
            '| chunk-1-attempt-1-diff.patch | 2026-08-01 | прервана запись | agent-sdlc#289 | Тест-Оператор · 2026-08-01 |\n'
            '| chunk-1-attempt-1-tests.txt | 2026-08-01 | прервана запись | agent-sdlc#289 | Тест-Оператор · 2026-08-01 |\n',
            encoding='utf-8')
        recovered = self.tool('flow-verdict.py', '--at', 'handoff', self.root, slug)
        self.assertIn('✅ diff chunk-1 попытки 1 учтен как утраченный', recovered.stdout)
        self.assertIn('✅ вывод тестов chunk-1 попытки 1 учтен как утраченный', recovered.stdout)
        self.assertNotIn('❌ **diff chunk-1 попытки 1', recovered.stdout)

    def test_chunk_size_refuses_cumulative_without_previous_evidence(self):
        """#290: без chunk_diff и без prev evidence кумулятив не выдаётся за размер chunk."""
        source = ROOT / 'test/flow-verdict-corpus/chunk-oversize/.sdlc/chunk-oversize'
        d = self.root / '.sdlc' / 'T-1'
        for name in ('intent.md', 'plan.md', 'readiness.md', 'chunk-2-journal.md',
                     'chunk-2-attempt-1-diff.patch', 'chunk-2-attempt-1-tests.txt',
                     'chunk-2-attempt-1-evidence.json'):
            shutil.copyfile(source / name, d / name)
        (self.root / '.sdlc' / 'gates.md').write_text(
            (ROOT / 'test/flow-verdict-corpus/green/.sdlc/gates.md').read_text(encoding='utf-8'),
            encoding='utf-8')
        evidence = json.loads((d / 'chunk-2-attempt-1-evidence.json').read_text(encoding='utf-8'))
        evidence.pop('chunk_diff', None)
        # кумулятив заведомо больше ориентира
        evidence['diffstat'] = {'added': 800, 'deleted': 500, 'files': 20, 'paths': ['app.py']}
        (d / 'chunk-2-attempt-1-evidence.json').write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        with contextlib.redirect_stdout(io.StringIO()) as output:
            flow.main(self.root, 'T-1', 'verify')
        text = output.getvalue()
        self.assertIn('размер chunk-2 измерим', text)
        self.assertIn('кумулятивный diff', text)


class ReadinessVerdictDictionaryTests(unittest.TestCase):
    """#72: вердикт прогона — только словарные формы; контракт совпадает с Runner readinessVerdict."""

    LINE = '**Вердикт прогона 1:** {}'

    def test_accepted_dictionary_forms(self):
        for value in ('готова', 'готова.', 'готова!', '✅ готова', 'Готова', 'ГОТОВА',
                      'готова — закрыть вопрос 2', 'готова – пояснение', 'готова - пояснение',
                      '  готова  ', '**готова**', '`готова`', 'готова   —   пояснение'):
            self.assertTrue(readiness_ok(self.LINE.format(value), 1), value)

    def test_rejected_free_prose_and_weakened_forms(self):
        for value in ('не готова', 'не готова — причины', 'готова для разведки',
                      'готова к утверждённому плану', 'готова к плану — вопросов нет',
                      'почти готова', 'частично готова', 'условно готова', 'готова с оговорками',
                      'задача готова', 'готова / не готова', '‹готова / не готова›',
                      '', 'Не вычислен', 'готова; готова к плану'):
            self.assertFalse(readiness_ok(self.LINE.format(value), 1), value)

    def test_missing_verdict_line_is_not_ready(self):
        self.assertFalse(readiness_ok('', 1))
        self.assertFalse(readiness_ok('## Прогон 1\n- **Дата:** 2026-11-16\n', 1))


class MethodologyPracticeTests(unittest.TestCase):
    """#79–#82: общие определения PDSA, вариации, андон/Кано и переноса уроков."""

    def setUp(self):
        self.constants = json.loads((ROOT / 'sdlc-constants.json').read_text(encoding='utf-8'))
        self.sdlc = (ROOT / 'archive/v1/SDLC.md').read_text(encoding='utf-8')
        self.sdlc += '\n' + (ROOT / 'process-quality.md').read_text(encoding='utf-8')
        self.guided = (ROOT / 'profiles/guided.md').read_text(encoding='utf-8')

    def test_prediction_calibration_has_three_outcomes_and_does_not_change_verdict(self):
        self.assertEqual(self.constants['prediction_outcomes'], {
            'fulfilled': 'сбывшийся', 'not_fulfilled': 'несбывшийся', 'unmeasured': 'не измерено'})
        for text in (self.sdlc, self.guided):
            self.assertIn('`passed=true`', text)
            self.assertIn('`passed=false`', text)
            self.assertIn('той же редакции требований и кода', text)
            self.assertIn('не меняет `passed` и `action`', text)
        self.assertIn('сбывшиеся / (сбывшиеся + несбывшиеся)', self.guided)
        self.assertIn('Пустой знаменатель означает `не измерено`', self.guided)
        self.assertIn('Прогноз без проверки не считай ни сбывшимся, ни несбывшимся', self.guided)

    def test_stability_uses_explicit_p_chart_minimum_and_recorded_series(self):
        self.assertEqual(self.constants['stability_states'], ['годна', 'не годна', 'нестабильна'])
        chart = self.constants['p_chart']
        self.assertEqual(chart, {'minimum_n': 20, 'subgroup_size': 1,
                                 'control_limit_sigmas': 3, 'one_side_run_length': 8})
        self.assertIn('**20 измеримых прогонов**', self.sdlc)
        self.assertIn('`nᵢ=1`', self.sdlc)
        self.assertIn('`p̄ ± 3 · √(p̄ · (1 − p̄) / nᵢ)`', self.sdlc)
        self.assertIn('Восемь точек подряд', self.sdlc)
        self.assertIn('`blocked_env` и андон не входят в знаменатель', self.sdlc)
        self.assertIn('зелёный после красного не сохраняется', self.sdlc)
        self.assertIn('При меньшем `n` состояние стабильности не присваивай', self.sdlc)
        self.assertNotIn('Контрольные карты и Six Sigma здесь не применяются', self.sdlc)

    def test_andon_and_kano_preserve_scope_gates_and_human_attention(self):
        self.assertEqual(self.constants['andon'], {
            'action': 'andon', 'outcome': 'честная остановка',
            'consumes_repair_budget': False, 'model_failure': False})
        self.assertEqual(self.constants['kano_classes']['values'], ['must-be', 'performance', 'delighters'])
        intent = (ROOT / 'templates/intent.template.md').read_text(encoding='utf-8')
        handoff = (ROOT / 'templates/handoff.template.md').read_text(encoding='utf-8')
        self.assertNotIn('| Класс Кано |', intent)
        intent_rules = self.sdlc.split('## intent\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('Предложения ИИ добавляй в приёмку только после явного одобрения', intent_rules)
        self.assertIn('**честная остановка**', handoff)
        handoff_rules = self.sdlc.split('## handoff\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('не расходует бюджет ремонтов, не является отказом модели', handoff_rules)
        example_handoff = (ROOT / 'example/handoff.md').read_text(encoding='utf-8')
        self.assertIn("виток продолжается\n  следующей попыткой chunk'а 1\n- **Андон:** н/п", example_handoff)
        self.assertIn('Нельзя скрывать исключения `must-be` ради снижения метрики human-required', self.sdlc)
        self.assertIn('не устанавливает `passed=true`, не обходит гейты', self.sdlc)
        self.assertIn('не расширяет приёмку и scope', self.sdlc)

    def test_a3_requires_systemic_cause_and_yokoten_on_unrelated_task(self):
        template = (ROOT / 'templates/retro-a3.template.md').read_text(encoding='utf-8')
        for heading in ('## Фон', '## Текущее состояние', '## Цель',
                        '## Анализ: пять почему до системной причины',
                        '## Контрмеры и план', '## Проверка переноса (ёкотэн)', '## Реестр уроков'):
            self.assertIn(heading, template)
        for n in range(1, 6):
            self.assertIn(f'**Почему {n}:**', template)
        rules = self.sdlc.split('## retro-a3\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('класс дефекта → системная корневая причина → контрмера', rules)
        self.assertIn('Несвязанная задача', rules)
        self.assertIn('открыт / перенесён', template)
        self.assertNotIn('legacy-no-change', template)
        self.assertNotIn('legacy-verify-text', template)
        self.assertIn('**Первый персистентный отчёт серии:**', template)
        self.assertIn('## Отклонённые находки', template)
        self.assertIn('Добавь подтверждённые открытые уроки из проверенных отчётов', rules)
        self.assertIn('не открывай его заново без нового дефекта', rules)
        self.assertIn('не закрывает автоматически прежние задачи', rules)
        for name in ('codex', 'claude-code'):
            skill = (ROOT / f'implementations/{name}/skills/sdlc-retro/SKILL.md').read_text(encoding='utf-8')
            self.assertIn('retro-a3.template.md', skill)
            self.assertIn('несвязанной задаче', skill)
            self.assertIn('системная корневая', skill)
            self.assertIn('подтверждённые открытые уроки из проверенных отчётов', skill)
            self.assertIn('не открывай', skill.casefold())

    def test_readme_links_only_documented_practices(self):
        readme = (ROOT / 'README.md').read_text(encoding='utf-8')
        section = readme.split('## Какие подходы применяются', 1)[1].split('## Реализации', 1)[0]
        for label in ('PDSA', 'SoPK', 'вариации', 'андон', 'A3', 'пять почему', 'Ёкотэн', 'Кано',
                      'Fagan', 'Синго', 'Теория ограничений', 'ISO/IEC 25010'):
            self.assertIn(label, section)
        self.assertIn('(templates/retro-a3.template.md)', section)
        self.assertIn('(process-quality.md#стабильность-вердиктов-по-сериям)', section)
        self.assertIn('Six Sigma и формальное соответствие ISO 9001/CMMI проект не заявляет', section)


class BlockedEnvExternalCriterionTests(unittest.TestCase):
    """#100: blocked_env разрешён для обязательного критерия на подтверждённо недоступной внешней среде."""

    def setUp(self):
        self.sdlc = (ROOT / 'archive/v1/SDLC.md').read_text(encoding='utf-8')

    def test_mandatory_external_criterion_allows_blocked_env_with_full_diagnostics(self):
        for fragment in ('Ошибка кода и отсутствие среды требуют разных действий',
                         'Обязательный claim требует внешней среды',
                         'Сохрани диагностику среды',
                         'Укажи непроверенный claim или гейт, первичное свидетельство и условие продолжения',
                         'Для открытого claim сохрани ⚠ и passed=false',
                         'Остальные проверки, включая ревью, scope и инварианты, успешны'):
            self.assertIn(fragment, self.sdlc)


class PlanChecksVsProjectGatesTests(unittest.TestCase):
    """#83: проверки плана и проектные гейты — независимые обязательства; слабое звено роняет вердикт."""

    def setUp(self):
        self.sdlc = (ROOT / 'archive/v1/SDLC.md').read_text(encoding='utf-8')
        self.plan = (ROOT / 'templates/plan.template.md').read_text(encoding='utf-8')
        self.example = (ROOT / 'example/plan-checks-and-gates.md').read_text(encoding='utf-8')

    def test_contract_states_two_independent_obligations_and_weak_link_verdict(self):
        for fragment in ('два независимых обязательства',
                         'зелёный гейт не подтверждает пункт и не отменяет его процедуру',
                         'Итог определяется слабым звеном',
                         'красная либо отсутствующая проверка плана',
                         'остаётся\nв `⚠`, опровергнутый — `❌`',
                         'example/plan-checks-and-gates.md'):
            self.assertIn(fragment, self.sdlc)
        self.assertIn('Проверки плана и проектные гейты', self.sdlc)
        self.assertIn('реальную команду проверки с каталогом её запуска', self.sdlc)

    def test_templates_pin_command_environment_and_result(self):
        self.assertIn('‹команда проекта› из ‹каталог запуска от корня›', self.plan)
        for fragment in ('фактически выполненную команду, код возврата и счёт',
                         'каталог её запуска',
                         'версия инструмента'):
            self.assertIn(fragment, self.sdlc.split('## verification-report\n', 1)[1])

    def test_example_with_two_stacks_shows_commands_and_acceptance_reasons(self):
        for fragment in ('ledger-svc', 'cabinet-web',
                         './tools/gw :ledger-svc:test', 'npm run validate --workspace cabinet-web',
                         'passed: false', 'passed: true', '11 из 12', '12/12',
                         'Зелёный гейт другого стека пункт не подтверждает'):
            self.assertIn(fragment, self.example)


class TerminalEvidenceCheckSeparationTests(unittest.TestCase):
    """#84: терминальная проверка версии инструмента исключена из промпта управляемого Chunk."""

    def setUp(self):
        self.sdlc = (ROOT / 'archive/v1/SDLC.md').read_text(encoding='utf-8')

    def test_version_check_block_wrapped_in_runner_skip(self):
        block = ('<!-- runner:skip -->\n'
                 'До старта Chunk выполни `attempt-evidence.py --version` и проверь JSON `capabilities`.\n'
                 'Для snapshot-плана обязательны возможности `snapshot` и `prepare`. '
                 'Старую копию обнови штатным установщиком текущей реализации либо явно выбери '
                 'совместимую копию из проверенной поставки и повтори проверку.\n'
                 'Все последующие вызовы инструмента в этом Chunk выполняй той же проверенной копией.\n'
                 'При отказе проверки остановись с диагностикой. '
                 'Не заменяй snapshot-план Git-diff и не переходи к непроверенной копии инструмента.\n'
                 '<!-- /runner:skip -->')
        self.assertIn(block, self.sdlc)

    def test_managed_chunk_receives_runner_check_state(self):
        for fragment in ('Runner проверяет версию инструмента свидетельств `attempt-evidence.py` '
                         'и передаёт её состояние.',
                         'Получи состояние от Runner и переходи к изменению кода '
                         'без локального вызова скрипта.'):
            self.assertIn(fragment, self.sdlc)


class PublishedFormContractsTests(unittest.TestCase):
    def test_closing_actions_default_to_no_and_required_files_to_empty(self):
        intent = (ROOT / 'templates/intent.template.md').read_text(encoding='utf-8')
        for field in ('Коммит', 'Публикация', 'Закрытие в трекере'):
            self.assertEqual(intent.count(f'- **{field}:** нет'), 1)
        start = '<!-- sdlc-close-files/v1:start -->'
        end = '<!-- sdlc-close-files/v1:end -->'
        self.assertEqual(intent.count(start), 1)
        self.assertEqual(intent.count(end), 1)
        body = intent.split(start, 1)[1].split(end, 1)[0]
        self.assertEqual(json.loads(body), [])

    def test_handoff_closing_readiness_defaults_to_not_applicable(self):
        handoff = (ROOT / 'templates/handoff.template.md').read_text(encoding='utf-8')
        heading = '## Готовность к закрытию в трекере'
        self.assertEqual(handoff.count(heading), 1)
        section = handoff.split(heading, 1)[1].split('\n## ', 1)[0]
        self.assertIn('- **Применимость:** н/п', section)
        self.assertIn('- **Готово:** н/п', section)
        for field in ('HEAD', 'Remote SHA', 'Открытые критерии', 'Блокировки'):
            self.assertIn(f'- **{field}:**', section)


class FormVersionLiveFlowTests(unittest.TestCase):
    """#126: подъём версии формы решает судьбу живого витка; перенос и файлы без маркера описаны."""

    def setUp(self):
        self.claude = (ROOT / 'CLAUDE.md').read_text(encoding='utf-8')
        self.sdlc = (ROOT / 'archive/v1/SDLC.md').read_text(encoding='utf-8')

    def test_both_canons_answer_what_happens_to_live_flow(self):
        for text in (self.claude, self.sdlc):
            self.assertIn('судьбу', text)
            for outcome in ('перенос', 'закрытие', 'дочитывание'):
                self.assertIn(outcome, text.casefold())
        self.assertIn('Версия формы и живой виток', self.claude)
        self.assertIn('## Версия формы и живой виток', self.sdlc)
        self.assertIn('Без записанного решения подъём версии не публикуется', self.sdlc)

    def test_transfer_procedure_preserves_acceptance_verbatim(self):
        section = self.sdlc.split('## Версия формы и живой виток', 1)[1].split('\n# ', 1)[0]
        for fragment in ('все claim-id прежнего артефакта присутствуют в новом',
                         'формулировки пунктов и решений человека совпадают дословно',
                         'новых плейсхолдеров',
                         'старая версия → новая версия',
                         'Перенос не меняет смысл приёмочного листа',
                         'Поле решения человека агент за человека не заполняет'):
            self.assertIn(fragment, section)

    def test_transfer_does_not_carry_plan_edition_approval(self):
        # перенос формы плана — новая редакция: старую подпись не переноси (правило раскладки)
        section = self.sdlc.split('## Версия формы и живой виток', 1)[1].split('\n# ', 1)[0]
        self.assertIn('Поле «Одобрение» плана — одобрение редакции, а не историческое решение', section)
        self.assertIn('старую подпись не переноси и получи новое одобрение', section)
        self.assertIn('исторические решения человека в приёмке', section)

    def test_adoption_marks_actual_version_without_content_edit(self):
        section = self.sdlc.split('### Файлы, заведённые до маркера', 1)[1].split('\n# ', 1)[0]
        for fragment in ('без правки содержимого',
                         'только если содержимое соответствует этой форме',
                         'журнал изменений набора',
                         'Маркер не меняет таблицу и поля файла'):
            self.assertIn(fragment, section)

    def test_adoption_requires_human_and_renews_flow_baselines(self):
        # проставление маркера в живой артефакт меняет байты: канон требует человека и переснимка
        section = self.sdlc.split('### Файлы, заведённые до маркера', 1)[1].split('\n# ', 1)[0]
        self.assertIn('Проставление маркера подтверждает человек', section)
        self.assertIn('новый снимок секций задачи и новое одобрение, привязанное к байтам', section)


class FormVersionConsistencyTests(unittest.TestCase):
    """#126: check-consistency ловит рассинхрон версий форм между эталоном и комплектами."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name in ('templates', 'implementations', 'example', 'profiles', 'archive/v1'):
            shutil.copytree(ROOT / name, self.root / name,
                            ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        (self.root / 'test').mkdir()
        shutil.copytree(ROOT / 'test' / 'flow-verdict-corpus', self.root / 'test' / 'flow-verdict-corpus')
        for name in ('SDLC.md', 'README.md', 'CLAUDE.md', 'process-quality.md',
                     'implementation-contract.md', 'sdlc-constants.json', 'check.py',
                     'test/README.md', 'test/test_history_compatibility.py', 'tools/check-consistency.py'):
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, target)

    def run_check(self):
        return subprocess.run([sys.executable, str(self.root / 'tools' / 'check-consistency.py')],
                              cwd=self.root, capture_output=True, text=True,
                              encoding='utf-8', errors='replace')

    def test_synced_tree_is_green(self):
        result = self.run_check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_stale_copy_after_canon_bump_is_red(self):
        canon = self.root / 'templates' / 'intent.template.md'
        text = canon.read_text(encoding='utf-8')
        version = int(re.search(r'v(\d+)', text.splitlines()[0]).group(1))
        canon.write_text(text.replace(f'intent v{version}', f'intent v{version + 1}', 1), encoding='utf-8')
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('версия формы', result.stdout)
        self.assertIn(f'intent v{version + 1}', result.stdout)

    def test_diverged_copy_version_is_red(self):
        copy = self.root / 'implementations' / 'codex' / 'skills' / 'sdlc-verify' / 'templates' / 'intent.template.md'
        text = copy.read_text(encoding='utf-8')
        version = int(re.search(r'v(\d+)', text.splitlines()[0]).group(1))
        copy.write_text(text.replace(f'intent v{version}', f'intent v{version - 1}', 1), encoding='utf-8')
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('версия формы', result.stdout)

    def test_missing_copy_is_red(self):
        (self.root / 'implementations' / 'kimi-code' / 'skills' / 'sdlc-verify' / 'templates' / 'plan.template.md').unlink()
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('нет копии шаблона «plan»', result.stdout)

    def test_removed_rule_phrase_is_red(self):
        skill = self.root / 'implementations' / 'qwen-code' / 'skills' / 'sdlc-explore' / 'SKILL.md'
        text = skill.read_text(encoding='utf-8')
        m = re.search('однократно применяемые артефакты схемы', text, re.I)
        self.assertIsNotNone(m)
        skill.write_text(text[:m.start()] + 'изменённая формулировка' + text[m.end():], encoding='utf-8')
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('правило «однократно применяемые артефакты схемы» не найдено', result.stdout)

    def test_inverted_predicate_with_kept_topic_is_red(self):
        # тема правила сохранена, запрет вывернут: гейт обязан ловить предикат, а не только тему
        skill = self.root / 'implementations' / 'qwen-code' / 'skills' / 'sdlc-explore' / 'SKILL.md'
        text = skill.read_text(encoding='utf-8')
        self.assertIn('не редактируются', text)
        skill.write_text(text.replace('не редактируются', 'допускается править'), encoding='utf-8')
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('без запрета «не редактируются»', result.stdout)

    def test_inverted_storage_ban_is_red(self):
        # стем «умозрительн» сохранён, запрет заменён разрешением: гейт обязан ловить инверсию
        skill = self.root / 'implementations' / 'qwen-code' / 'skills' / 'sdlc-plan' / 'SKILL.md'
        text = skill.read_text(encoding='utf-8')
        self.assertIn('умозрительные имена запрещены', text)
        skill.write_text(text.replace('умозрительные имена запрещены', 'умозрительные имена допускаются'), encoding='utf-8')
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('без запрета «запрещ»', result.stdout)

    def test_profile_without_new_object_exception_is_red(self):
        profile = self.root / 'profiles' / 'preparation-v2.md'
        text = profile.read_text(encoding='utf-8')
        self.assertIn('создаваемый объект объяви новым', text.casefold())
        profile.write_text(text.replace('создаваемый объект объяви новым', 'создаваемый объект подтверди'), encoding='utf-8')
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('profiles/preparation-v2.md', result.stdout)
        self.assertIn('без запрета «объяви новым»', result.stdout)

    def test_profile_without_rule_is_red(self):
        profile = self.root / 'profiles' / 'guided.md'
        text = profile.read_text(encoding='utf-8')
        self.assertIn('Имена объектов хранилища', text)
        profile.write_text(text.replace('Имена объектов хранилища', 'Имена сущностей БД'), encoding='utf-8')
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('profiles/guided.md', result.stdout)

    def test_empty_template_fails_cleanly_without_traceback(self):
        (self.root / 'templates' / 'intent.template.md').write_bytes(b'')
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertNotIn('Traceback', result.stderr)
        self.assertIn('первая строка не', result.stdout)

    def test_implementation_without_skills_is_red(self):
        shutil.rmtree(self.root / 'implementations' / 'cursor' / 'skills')
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('implementations/cursor', result.stdout)
        self.assertIn('выпала из сверки', result.stdout)

    def test_missing_scenario_section_is_red(self):
        # #129: форма обязательных сценариев удалена из шаблона — гейт обязан покраснеть
        tpl = self.root / 'templates' / 'intent.template.md'
        text = tpl.read_text(encoding='utf-8')
        self.assertIn('## Обязательные сценарии', text)
        tpl.write_text(text.replace('## Обязательные сценарии', '## Сценарии'), encoding='utf-8')
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('нет формы обязательных сценариев', result.stdout)

    def test_skill_without_scenario_rule_is_red(self):
        # #130: правило удалено из скилла verify одной реализации
        skill = self.root / 'implementations' / 'qwen-code' / 'skills' / 'sdlc-verify' / 'SKILL.md'
        text = skill.read_text(encoding='utf-8')
        self.assertIn('обязательные сценарии', text.casefold())
        skill.write_text(re.sub('обязательные сценарии', 'сценарии приёмки', text, flags=re.I), encoding='utf-8')
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('правило «обязательные сценарии» не найдено', result.stdout)

    def test_scenario_rule_without_predicate_is_red(self):
        # тема сохранена, предикат свежести удалён: гейт сверяет и предикат
        skill = self.root / 'implementations' / 'codex' / 'skills' / 'sdlc-verify' / 'SKILL.md'
        text = skill.read_text(encoding='utf-8')
        self.assertIn('свежему результату', text)
        skill.write_text(text.replace('свежему результату', 'результату'), encoding='utf-8')
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('без предиката «свежему результату на кандидате»', result.stdout)

    def test_missing_scenario_example_is_red(self):
        (self.root / 'example' / 'mandatory-scenarios.md').unlink()
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('example/mandatory-scenarios.md', result.stdout)

    def test_profile_without_basis_source_is_red(self):
        profile = self.root / 'profiles' / 'preparation-v2.md'
        text = profile.read_text(encoding='utf-8')
        self.assertIn('Источник basis — маркер', text)
        profile.write_text(text.replace('Источник basis — маркер `sdlc-json:basis`, а не Markdown-секция.',
                                        'Источник basis — секция задачи.'), encoding='utf-8')
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('не назван источник basis', result.stdout)

    def test_profile_without_removed_table_note_is_red(self):
        profile = self.root / 'profiles' / 'preparation-v2.md'
        text = profile.read_text(encoding='utf-8')
        self.assertIn('Таблица «Основания и сценарии» выведена из формы', text)
        profile.write_text(text.replace('Таблица «Основания и сценарии» выведена из формы при переходе на JSON-маркеры;',
                                        'Таблица «Основания и сценарии» остаётся в форме;'), encoding='utf-8')
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('не зафиксирован вывод удалённой таблицы', result.stdout)

    def test_profile_allowing_requirements_wipe_is_red(self):
        profile = self.root / 'profiles' / 'preparation-v2.md'
        text = profile.read_text(encoding='utf-8')
        self.assertIn('затирать требования при пустом результате нельзя', text)
        profile.write_text(text.replace('затирать требования при пустом результате нельзя',
                                        'затирать требования при пустом результате допустимо'), encoding='utf-8')
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('нет запрета затирать требования', result.stdout)

    def test_canon_without_contract_agreement_rule_is_red(self):
        canon = self.root / 'archive/v1/SDLC.md'
        text = canon.read_text(encoding='utf-8')
        self.assertIn('контракт сначала согласовывается с реализацией', text)
        canon.write_text(text.replace('контракт сначала согласовывается с реализацией',
                                      'контракт публикуется сразу'), encoding='utf-8')
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('нет правила согласования машинночитаемого контракта', result.stdout)

    def test_inverted_skill_scenario_rule_is_red(self):
        # тема и первый предикат сохранены, направление правила вывернуто
        skill = self.root / 'implementations' / 'codex' / 'skills' / 'sdlc-plan' / 'SKILL.md'
        text = skill.read_text(encoding='utf-8')
        self.assertIn('Один успешный сценарий составной claim не закрывает', text)
        skill.write_text(text.replace('Один успешный сценарий составной claim не закрывает',
                                      'Один успешный сценарий составной claim закрывает'), encoding='utf-8')
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('без предиката «не закрывает»', result.stdout)

    def test_inverted_profile_scenario_rule_is_red(self):
        profile = self.root / 'profiles' / 'guided.md'
        text = profile.read_text(encoding='utf-8')
        phrase = 'привяжи к проверке и ожидаемому результату до одобрения'
        self.assertIn(phrase, text)
        profile.write_text(text.replace(phrase, 'можно не привязывать к проверке'), encoding='utf-8')
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('profiles/guided.md', result.stdout)

    def test_inverted_canon_scenario_rule_is_red(self):
        canon = self.root / 'archive/v1/SDLC.md'
        text = canon.read_text(encoding='utf-8')
        phrase = 'один успешный сценарий составной claim не закрывает'
        self.assertIn(phrase, text)
        canon.write_text(text.replace(phrase, 'один успешный сценарий составной claim закрывает'), encoding='utf-8')
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('SDLC.md', result.stdout)

    def test_reviewer_without_scenario_rule_is_red(self):
        agent = self.root / 'implementations' / 'qwen-code' / 'agents' / 'sdlc-reviewer.md'
        text = agent.read_text(encoding='utf-8')
        self.assertIn('все его обязательные сценарии из задачи', text)
        agent.write_text(text.replace('все его обязательные сценарии из задачи', 'хотя бы один сценарий'), encoding='utf-8')
        result = self.run_check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('sdlc-reviewer', result.stdout)


class AdoptionSnapshotTests(unittest.TestCase):
    """#126: маркер в живой intent меняет байты шапки — канон требует переснимка секций после adoption."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.d = self.root / '.sdlc' / 'T-1'
        self.d.mkdir(parents=True)
        self.tool = ROOT / 'implementations' / 'claude-code' / 'skills' / 'sdlc-verify' / 'tools' / 'intent-sections.py'

    def run_sections(self, mode):
        return subprocess.run([sys.executable, str(self.tool), mode, str(self.root), 'T-1'],
                              capture_output=True, text=True, encoding='utf-8', errors='replace')

    def test_marker_only_change_is_illegal_until_resnapshot(self):
        form = (ROOT / 'templates' / 'intent.template.md').read_text(encoding='utf-8')
        marker = form.splitlines()[0]
        legacy = form.replace(marker + '\n', '', 1)  # файл, заведённый до маркера
        intent = self.d / 'intent.md'
        intent.write_text(legacy, encoding='utf-8')
        self.assertEqual(self.run_sections('--snapshot').returncode, 0)
        # проставление маркера без переснимка ломает законность правок (дефект до исправления канона)
        intent.write_text(marker + '\n' + legacy, encoding='utf-8')
        result = self.run_sections('--check')
        self.assertEqual(result.returncode, 1)
        self.assertIn('"legal": false', result.stdout)
        # предписанный каноном путь: подтверждённый adoption + новый снимок секций
        self.assertEqual(self.run_sections('--snapshot').returncode, 0)
        result = self.run_sections('--check')
        self.assertEqual(result.returncode, 0)
        self.assertIn('"legal": true', result.stdout)


class AcceptanceProcedureSnapshotTests(unittest.TestCase):
    """#214: служебный блок процедур приёмки не считается правкой задачи при сверке снимка."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.d = self.root / '.sdlc' / 'T-1'
        self.d.mkdir(parents=True)
        self.tool = ROOT / 'implementations' / 'claude-code' / 'skills' / 'sdlc-verify' / 'tools' / 'intent-sections.py'

    def run_sections(self, mode):
        return subprocess.run([sys.executable, str(self.tool), mode, str(self.root), 'T-1'],
                              capture_output=True, text=True, encoding='utf-8', errors='replace')

    def test_acceptance_block_in_last_section_is_not_illegal_rewrite(self):
        base = ('# Задача\n\nКоротко.\n\n## Решения человека для handoff\n\n'
                '- Проверяет человек: да\n')
        intent = self.d / 'intent.md'
        intent.write_text(base, encoding='utf-8')
        self.assertEqual(self.run_sections('--snapshot').returncode, 0)
        # Оператор дописывает служебный блок процедур приёмки в тело последней секции.
        block = ('\n<!-- sdlc-acceptance-procedures/v1:start -->\n'
                 '{\n  "version": 1,\n  "claims": [{"claimId": "claim-1", "procedure": "run test", '
                 '"kind": "external-runtime", "adapter": "gradle-junit"}],\n  "publicContracts": []\n}\n'
                 '<!-- sdlc-acceptance-procedures/v1:end -->\n')
        intent.write_text(base + block, encoding='utf-8')
        result = self.run_sections('--check')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('"legal": true', result.stdout)
        self.assertIn('"illegal": []', result.stdout)

    def test_real_edit_outside_block_still_illegal(self):
        base = ('# Задача\n\nКоротко.\n\n## Решения человека для handoff\n\n'
                '- Проверяет человек: да\n')
        intent = self.d / 'intent.md'
        intent.write_text(base, encoding='utf-8')
        self.assertEqual(self.run_sections('--snapshot').returncode, 0)
        # Настоящая правка тела секции (вне блока) по-прежнему нелегальна.
        intent.write_text(base.replace('Проверяет человек: да', 'Проверяет человек: нет'), encoding='utf-8')
        result = self.run_sections('--check')
        self.assertEqual(result.returncode, 1)
        self.assertIn('"legal": false', result.stdout)


class OneShotSchemaArtifactsTests(unittest.TestCase):
    """#127: разведка и план предлагают новый файл схемы, а не правку применённого артефакта."""

    def setUp(self):
        self.sdlc = (ROOT / 'archive/v1/SDLC.md').read_text(encoding='utf-8')
        self.impls = sorted(p.name for p in (ROOT / 'implementations').iterdir() if (p / 'skills').is_dir())

    def test_canon_forbids_editing_applied_artifacts_in_explore_and_plan(self):
        self.assertIn('Однократно применяемые артефакты схемы — применённые миграции', self.sdlc)
        self.assertIn('Карта путей плана не противоречит действию шага', self.sdlc)
        explore_rules = self.sdlc.split('## exploration-report\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('однократно применяемые артефакты схемы', explore_rules.casefold())
        plan_rules = self.sdlc.split('## plan\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('однократно применяемые артефакты схемы', plan_rules.casefold())

    def test_every_implementation_skill_carries_the_rule(self):
        self.assertEqual(len(self.impls), 6)
        for impl in self.impls:
            for skill in ('sdlc-explore', 'sdlc-plan'):
                text = (ROOT / f'implementations/{impl}/skills/{skill}/SKILL.md').read_text(encoding='utf-8')
                with self.subTest(impl=impl, skill=skill):
                    self.assertIn('однократно применяемые артефакты схемы', text.casefold())
                    self.assertIn('следующей версии', text)
                    self.assertIn('не редактируются', text)


class StorageNamesFromEvidenceTests(unittest.TestCase):
    """#128: имена объектов хранилища в контракте шага — только из прочитанных свидетельств."""

    def setUp(self):
        self.sdlc = (ROOT / 'archive/v1/SDLC.md').read_text(encoding='utf-8')
        self.impls = sorted(p.name for p in (ROOT / 'implementations').iterdir() if (p / 'skills').is_dir())

    def test_canon_bans_speculative_names_and_checks_them_before_approval(self):
        self.assertIn('Имена объектов хранилища — таблицы, колонки, связи', self.sdlc)
        self.assertIn('Умозрительное имя запрещено', self.sdlc)
        self.assertIn('До одобрения сверь имена объектов хранилища в контрактах', self.sdlc)
        plan_rules = self.sdlc.split('## plan\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('имена объектов хранилища', plan_rules.casefold())
        self.assertIn('умозрительные имена запрещены', plan_rules.casefold())

    def test_readiness_run2_checks_storage_names(self):
        readiness = self.sdlc.split('## readiness\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('Прогон 2 проверяет критерии', readiness)
        self.assertIn('совместимы с ответами владельца', readiness)
        self.assertIn('Имена объектов хранилища, названные в задаче и карте разведки, подтверждены прочитанными свидетельствами с записанным адресом', readiness)
        example = (ROOT / 'example' / 'readiness.md').read_text(encoding='utf-8')
        self.assertIn('Имена объектов хранилища подтверждены прочитанными свидетельствами с адресом', example)

    def test_new_object_is_declared_instead_of_banned(self):
        # #127 предписывает новый файл схемы; #128 не должен блокировать имя создаваемого объекта
        self.assertIn('Объект, создаваемый задачей, объяви новым', self.sdlc)
        readiness = self.sdlc.split('## readiness\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('создаваемый объект объявлен новым с адресом создаваемого файла схемы', readiness)
        self.assertEqual(len(self.impls), 6)
        consumers = [f'implementations/{impl}/skills/sdlc-plan/SKILL.md' for impl in self.impls]
        consumers += ['profiles/guided.md', 'profiles/preparation-v2.md']
        for rel in consumers:
            text = (ROOT / rel).read_text(encoding='utf-8')
            with self.subTest(consumer=rel):
                self.assertIn('создаваемый объект объяви новым', text.casefold())
        for impl in self.impls:
            text = (ROOT / f'implementations/{impl}/skills/sdlc-plan/SKILL.md').read_text(encoding='utf-8')
            with self.subTest(impl=impl):
                self.assertIn('[new]', text)

    def test_evidence_kinds_agree_between_plan_and_readiness(self):
        # план допускает код с адресом, критерий готовности не должен требовать только файл схемы
        readiness = self.sdlc.split('## readiness\n', 1)[1].split('\n## ', 1)[0]
        self.assertIn('файлом схемы или кодом', readiness)
        self.assertIn('поиском по кодовой базе', self.sdlc)
        consumers = [f'implementations/{impl}/skills/sdlc-plan/SKILL.md' for impl in self.impls]
        consumers += ['profiles/guided.md', 'profiles/preparation-v2.md']
        for rel in consumers:
            text = (ROOT / rel).read_text(encoding='utf-8')
            with self.subTest(consumer=rel):
                self.assertIn('файла схемы или кода', text.casefold())

    def test_example_evidence_covers_every_named_storage_object(self):
        # в задаче названы payments и таблица ключей: свидетельство строки 6 покрывает оба имени
        example = (ROOT / 'example' / 'readiness.md').read_text(encoding='utf-8')
        report = (ROOT / 'example' / 'exploration-report.md').read_text(encoding='utf-8')
        intent = (ROOT / 'example' / 'intent.md').read_text(encoding='utf-8')
        self.assertIn('payments', intent)
        run2 = example.split('## Прогон 2', 1)[1]
        row = next(line for line in run2.splitlines() if line.startswith('| 6 |'))
        for address in ('src/main/java/com/acme/payments/domain/Payment.java',
                        'src/main/resources/db/migration/V31__idempotency_keys.sql'):
            self.assertIn(address, row)
            self.assertIn(address, report)

    def test_every_plan_skill_carries_the_rule(self):
        self.assertEqual(len(self.impls), 6)
        for impl in self.impls:
            text = (ROOT / f'implementations/{impl}/skills/sdlc-plan/SKILL.md').read_text(encoding='utf-8')
            with self.subTest(impl=impl):
                self.assertIn('имена объектов хранилища', text.casefold())
                self.assertIn('умозрительн', text.casefold())
                self.assertIn('files_to_touch', text)
        claude_plan = (ROOT / 'implementations/claude-code/skills/sdlc-plan/SKILL.md').read_text(encoding='utf-8')
        self.assertIn('имена объектов хранилища подтверждены', claude_plan)


class MandatoryScenarioTests(unittest.TestCase):
    """#129 и #130: составной claim раскладывается на обязательные сценарии; итог един для Verify и Handoff."""

    def setUp(self):
        self.sdlc = (ROOT / 'archive/v1/SDLC.md').read_text(encoding='utf-8')
        self.constants = json.loads((ROOT / 'sdlc-constants.json').read_text(encoding='utf-8'))
        self.impls = sorted(p.name for p in (ROOT / 'implementations').iterdir() if (p / 'skills').is_dir())

    def test_intent_form_carries_stable_scenario_identity(self):
        text = (ROOT / 'templates' / 'intent.template.md').read_text(encoding='utf-8')
        section = text.split('## Обязательные сценарии', 1)[1].split('\n## ', 1)[0]
        for column in ('| Сценарий |', 'Claim и текст требования', 'Действие', 'Ожидаемый результат'):
            self.assertIn(column, section)
        ids = re.findall(r'\bsc-\d+\b', section)
        self.assertTrue(ids)
        for sid in ids:
            self.assertRegex(sid, self.constants['scenario_id_pattern'])
        self.assertIn('Спорные границы сценариев', section)
        self.assertIn('«Открытых вопросах» и `clarification-report.md`', section)
        self.assertIn('[manual]', section)

    def test_scenario_ids_do_not_collide_with_claim_parsers(self):
        # сценарные строки не должны парситься как claims: иначе дубли ID и ослабленная квота листа
        tools = ROOT / 'implementations' / 'claude-code' / 'skills' / 'sdlc-verify' / 'tools'
        sys.path.insert(0, str(tools))
        try:
            import scaffold
            import sdlc_common
            intent = (ROOT / 'templates' / 'intent.template.md').read_text(encoding='utf-8')
            intent = intent.replace('claim-1 | ‹наблюдаемое поведение›', 'claim-1 | повтор не списывает баланс')
            self.assertEqual([cid for cid, _ in scaffold.claims(intent)], ['claim-1'])
            rows = [ln for ln in intent.splitlines()
                    if re.match(r'^\|\s*(claim-\d+)\b[^|]*\|', ln)]
            self.assertEqual(len(rows), 1)
        finally:
            sys.path.remove(str(tools))

    def test_plan_form_binds_scenario_to_check_before_approval(self):
        text = (ROOT / 'templates' / 'plan.template.md').read_text(encoding='utf-8')
        section = text.split('## Привязка обязательных сценариев', 1)[1].split('\n## ', 1)[0]
        for column in ('Проверка (команда/тест или ручная процедура, каталог запуска)',
                       'Ожидаемый результат', 'Согласовано'):
            self.assertIn(column, section)
        self.assertIn('до реализации', section)
        self.assertIn('не согласовано — план не одобряется', section)
        self.assertIn('[manual]', section)

    def test_verification_form_keeps_unproven_scenario_open(self):
        text = (ROOT / 'templates' / 'verification-report.template.md').read_text(encoding='utf-8')
        section = text.split('### Обязательные сценарии', 1)[1].split('\n## ', 1)[0]
        self.assertIn('Свежее свидетельство на кандидате', section)
        self.assertIn('Чувствительность проверки', section)
        self.assertIn('остаётся открытым', section)
        self.assertIn('один успешный сценарий составной claim не закрывает', section.casefold())
        self.assertIn('Кэш сборщика', section)
        self.assertIn('‹✅/❌/⚠/manual›', section)
        self.assertIn('`⏭` здесь не используется', section)
        self.assertIn('[manual]', section)

    def test_handoff_form_shares_single_outcome_with_verify(self):
        text = (ROOT / 'templates' / 'handoff.template.md').read_text(encoding='utf-8')
        self.assertIn('Обязательные сценарии — тот же итог, что в отчёте приёмки', text)
        self.assertIn('Итог сценариев совпадает с отчётом приёмки', text)

    def test_canon_requires_decomposition_and_single_outcome(self):
        for fragment in ('`sc-N`', 'до одобрения плана', 'один успешный сценарий',
                         'Итог обязательных сценариев един', 'свежий результат на кандидате',
                         'свидетельство чувствительности проверки',
                         '`⏭` в таблице сценариев не используется'):
            self.assertIn(fragment, self.sdlc)

    def test_every_implementation_skill_carries_scenario_rule(self):
        predicates = {'sdlc-intent': 'составной claim', 'sdlc-plan': 'один успешный сценарий',
                      'sdlc-verify': 'свежему результату на кандидате',
                      'sdlc-handoff': 'из отчёта приёмки дословно'}
        self.assertEqual(len(self.impls), 6)
        for impl in self.impls:
            for skill, predicate in predicates.items():
                text = (ROOT / f'implementations/{impl}/skills/{skill}/SKILL.md').read_text(encoding='utf-8').casefold()
                with self.subTest(impl=impl, skill=skill):
                    self.assertIn('обязательные сценарии', text)
                    self.assertIn(predicate, text)

    def test_scenario_rows_do_not_break_claim_gate_and_block_passed(self):
        # сценарные строки не дают повторных claim-ID, а открытый сценарий блокирует passed=true
        report = ('## 1. Пункты приёмки\n\n'
                  '| id | Пункт | passed | Чем подтверждён | Что чинить |\n'
                  '|---|---|---|---|---|\n'
                  '| claim-2 | повтор не списывает баланс | ⚠ | нет свежего результата | sc-1 |\n\n'
                  '### Обязательные сценарии\n\n'
                  '| Сценарий | Claim | Статус | Свежее свидетельство | Чувствительность | Причина |\n'
                  '|---|---|---|---|---|---|\n'
                  '| sc-1 | claim-2 | ⚠ | нет свежего результата | н/п | заблокирован средой |\n'
                  '| sc-2 | claim-2 | ✅ | запуск текущей ревизии | посев | н/п |\n')
        self.assertEqual(flow.acceptance_claim_errors(report, ['claim-2']), [])
        rows = [ln for ln in report.splitlines() if ln.strip().startswith('|')]
        self.assertTrue([ln for ln in rows if flow.row_glyphs(ln) & set('❌⚠')])
        self.assertFalse([ln for ln in rows if '⏭' in flow.row_glyphs(ln)])

    def test_example_shows_partial_pass_cache_and_blocked_dependency(self):
        text = (ROOT / 'example' / 'mandatory-scenarios.md').read_text(encoding='utf-8')
        for sid in ('sc-1', 'sc-2', 'sc-3'):
            self.assertIn(sid, text)
        self.assertIn('FROM-CACHE', text)
        self.assertIn('заблокирован средой', text)
        self.assertIn('**passed:** false', text)
        self.assertIn('**action:** retry', text)
        self.assertIn('всего 3 · подтверждено 1', text)
        self.assertIn('Итог сценариев совпадает с отчётом приёмки:** да', text)
        self.assertIn('составной claim не закрывает', text.casefold())
        self.assertIn('Участник примера · 2026-07-16', text)
        for gate in ('Scope: файлы вне плана', 'Анти-обход тест-гейта', 'Ревью независимым агентом'):
            self.assertIn(gate, text)
        scenario_rows = [ln for ln in text.splitlines() if re.match(r'^\|\s*sc-\d+\s*\|', ln)]
        self.assertGreaterEqual(len(scenario_rows), 9)
        self.assertFalse([ln for ln in scenario_rows if '⏭' in ln])


class BasisContractTests(unittest.TestCase):
    """#131: источник basis — JSON-маркер; подъём машинночитаемого контракта согласуется до публикации."""

    def test_profile_names_marker_as_basis_source(self):
        text = (ROOT / 'profiles' / 'preparation-v2.md').read_text(encoding='utf-8')
        self.assertIn('Источник basis — маркер `sdlc-json:basis`', text)
        self.assertIn('Таблица «Основания и сценарии» выведена из формы', text)
        self.assertIn('«Источники и утверждение критериев» и «Обязательные сценарии»', text)
        self.assertIn('затирать требования при пустом результате нельзя', text)

    def test_canon_requires_contract_agreement_before_bump_publication(self):
        text = (ROOT / 'archive/v1/SDLC.md').read_text(encoding='utf-8')
        self.assertIn('машинночитаемый контракт', text)
        self.assertIn('контракт сначала согласовывается с реализацией', text)
        self.assertIn('До согласования опубликованной остаётся прежняя форма', text)

    def test_intent_form_does_not_restore_removed_basis_table(self):
        text = (ROOT / 'templates' / 'intent.template.md').read_text(encoding='utf-8')
        self.assertNotIn('Основания и сценарии', text)
        self.assertIn('## Источники и утверждение критериев', text)
        self.assertIn('## Обязательные сценарии', text)


class GateEnvironmentAndInputTests(unittest.TestCase):
    """#132, #133, #134: предпосылки среды, обязательный вход гейта и читаемая запись о дефекте."""

    TOOLS = ROOT / 'implementations' / 'claude-code' / 'skills' / 'sdlc-verify' / 'tools'

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(cls.TOOLS))
        spec = importlib.util.spec_from_file_location('preflight_132', cls.TOOLS / 'gates-preflight.py')
        cls.preflight = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.preflight)
        import sdlc_common
        cls.common = sdlc_common

    @classmethod
    def tearDownClass(cls):
        sys.path.remove(str(cls.TOOLS))

    GATES = ('| Гейт | Вкл | Где отчитывается | Чем реализован |\n'
             '|---|---|---|---|\n'
             '| Сборка | да | этап 6 | `true` |\n'
             '| Тесты | да | этап 6 | `true` |\n'
             '| Scope: файлы вне плана | да | этап 6 | `true` |\n'
             '| Анти-обход тест-гейта | да | этап 6 | `true` |\n'
             '| Ревью независимым агентом | да | этап 6 | `true` |\n')

    def test_prerequisites_parsing_and_unknown_name(self):
        text = self.GATES + '\n## Предпосылки среды\n\n| Гейт | Предпосылки |\n|---|---|\n| Тесты | docker, jdk-21 |\n'
        mapping, errors = self.common.gate_prerequisites(text)
        self.assertEqual(mapping, {'Тесты': ['docker', 'jdk-21']})
        self.assertEqual(errors, [])
        unknown = text.replace('docker, jdk-21', 'docker, teleport')
        _, errors = self.common.gate_prerequisites(unknown)
        self.assertTrue(any('Неизвестная предпосылка «teleport»' in e for e in errors))
        stranger = (self.GATES + '\n## Предпосылки среды\n\n| Гейт | Предпосылки |\n|---|---|\n'
                    '| Чужой гейт | docker |\n')
        _, errors = self.common.gate_prerequisites(stranger)
        self.assertTrue(any('которого нет в наборе' in e for e in errors))
        self.assertEqual(self.common.gate_prerequisites(self.GATES), ({}, []))

    def test_preflight_blocks_on_unmet_prerequisite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'проект-кириллица'
            (root / '.sdlc').mkdir(parents=True)
            text = self.GATES + '\n## Предпосылки среды\n\n| Гейт | Предпосылки |\n|---|---|\n| Тесты | ascii-path |\n'
            (root / '.sdlc' / 'gates.md').write_text(text, encoding='utf-8')
            rows = self.preflight.preflight(root, 'этап 6')
            missing = [r for r in rows if r['status'] == 'missing']
            self.assertTrue(any(r['gate'] == 'Тесты' and r['token'] == 'ascii-path' for r in missing))
            ascii_root = Path(tmp) / 'ascii-project'
            (ascii_root / '.sdlc').mkdir(parents=True)
            (ascii_root / '.sdlc' / 'gates.md').write_text(text, encoding='utf-8')
            rows = self.preflight.preflight(ascii_root, 'этап 6')
            self.assertFalse([r for r in rows if r['status'] == 'missing'])

    def test_preflight_without_section_keeps_behaviour(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.sdlc').mkdir()
            (root / '.sdlc' / 'gates.md').write_text(self.GATES, encoding='utf-8')
            (root / '.sdlc' / 'gate-context.json').write_text(json.dumps({
                'version': 1, 'commands': [
                    {'command': 'true', 'inputs': {'PATCH': 'chunk_patch'}},
                ]}), encoding='utf-8')
            rows = self.preflight.preflight(root, 'этап 6')
            self.assertEqual(len(rows), 5)
            self.assertTrue(all(r['status'] == 'ok' for r in rows), rows)

    def run_gate(self, script, *args):
        return subprocess.run([sys.executable, str(self.TOOLS / 'gates' / script), *map(str, args)],
                              capture_output=True, text=True, encoding='utf-8')

    def test_missing_or_empty_patch_is_usage_error_not_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cycle = root / '.sdlc' / 'cycle-a'
            cycle.mkdir(parents=True)
            (cycle / 'plan.md').write_text('## files_to_touch\n\n| Путь | Что делаем |\n|---|---|\n| src/a.py | правка |\n', encoding='utf-8')
            (cycle / 'intent.md').write_text('| claim-1 | поведение | процедура |\n', encoding='utf-8')
            absent = root / '.sdlc' / 'net-takogo-fayla.patch'
            empty = root / 'empty.patch'
            empty.write_text('', encoding='utf-8')
            for script, args in (('scope.py', ('outside', root, 'cycle-a', absent)),
                                 ('tests_claims.py', (root, 'cycle-a', absent)),
                                 ('anti_bypass.py', (absent,)),
                                 ('scope.py', ('outside', root, 'cycle-a', empty)),
                                 ('tests_claims.py', (root, 'cycle-a', empty)),
                                 ('anti_bypass.py', (empty,)),
                                 ('scope.py', ('outside', root, 'net-takogo-vitka', empty)),
                                 ('tests_claims.py', (root, 'net-takogo-vitka', empty))):
                with self.subTest(script=script, args=args[-1]):
                    result = self.run_gate(script, *args)
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertNotIn('"status": "pass"', result.stdout)
                    self.assertIn('Ошибка использования', result.stdout)

    def test_valid_patch_still_reaches_pass_and_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cycle = root / '.sdlc' / 'cycle-a'
            cycle.mkdir(parents=True)
            plan = '## files_to_touch\n\n| Путь | Что делаем |\n|---|---|\n| src/a.py | правка |\n'
            (cycle / 'plan.md').write_text(plan, encoding='utf-8')
            (cycle / 'intent.md').write_text('| claim-1 | поведение | процедура |\n', encoding='utf-8')
            patch = root / 'chunk-1-attempt-1-diff.patch'
            patch.write_text('diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n'
                             '@@ -1 +1 @@\n-x = 1\n+x = 2\n', encoding='utf-8')
            for script, args in (('scope.py', ('outside', root, 'cycle-a', patch)),
                                 ('tests_claims.py', (root, 'cycle-a', patch)),
                                 ('anti_bypass.py', (patch,))):
                with self.subTest(script=script):
                    result = self.run_gate(script, *args)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn('"status": "pass"', result.stdout)
            (cycle / 'plan.md').write_text(plan.replace('| src/a.py |', '| src/gen/ |'), encoding='utf-8')
            result = self.run_gate('scope.py', 'outside', root, 'cycle-a', patch)
            self.assertEqual(result.returncode, 1)
            self.assertIn('files_to_touch называет каталоги', result.stdout)

    def test_compact_defect_record_is_reported_as_unreadable(self):
        with tempfile.TemporaryDirectory() as tmp:
            cycle = Path(tmp) / '.sdlc' / 'cycle-a'
            cycle.mkdir(parents=True)
            compact = ('- **ID:** `cycle-a:chunk-1:1` · **Класс:** неисполнимый гейт · '
                       '**Обнаружен:** 2026-11-28, этап 6\n')
            errors = flow.defect_record_errors(cycle, compact)
            self.assertTrue(any('вне блока' in e for e in errors), errors)
            clean = flow.defect_record_errors(cycle, '- записей о проскочивших дефектах нет\n')
            self.assertFalse([e for e in clean if 'вне блока' in e], clean)

    def metrics_output(self, root):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            flow.do_metrics(root)
        return buffer.getvalue()

    def test_repeats_counted_from_lesson_registry_by_unique_cycles(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for slug in ('cycle-a', 'cycle-b'):
                cycle = root / '.sdlc' / slug
                cycle.mkdir(parents=True)
                (cycle / 'intent.md').write_text('| claim-1 | поведение | процедура |\n', encoding='utf-8')
            retros = root / 'retros'
            retros.mkdir()
            table = ('## Текущее состояние\n\n'
                     '| ID | Виток | Класс дефекта | Наблюдаемый симптом | Свидетельство |\n'
                     '|---|---|---|---|---|\n')
            (retros / 'a3.md').write_text(
                table + '| lesson-1 | cycle-a | неисполнимый гейт | симптом | файл:1 |\n'
                        '| lesson-2 | cycle-b | неисполнимый гейт | симптом | файл:2 |\n', encoding='utf-8')
            out = self.metrics_output(root)
            self.assertIn('повторившихся на ≥2 витках: 1', out)
            self.assertIn('ПОВТОР «неисполнимый гейт»', out)
            (retros / 'a3.md').write_text(
                table + '| lesson-1 | cycle-a | неисполнимый гейт | симптом | файл:1 |\n'
                        '| lesson-2 | cycle-a | неисполнимый гейт | симптом | файл:2 |\n', encoding='utf-8')
            self.assertIn('повторившихся на ≥2 витках: 0', self.metrics_output(root))


class CompactAcceptanceInputTests(unittest.TestCase):
    """#135: компактная входная форма описана каноном, нормализация — работа раннера, форма артефакта не меняется."""

    def test_canon_describes_both_input_forms_and_runner_normalization(self):
        text = (ROOT / 'archive/v1/SDLC.md').read_text(encoding='utf-8')
        self.assertIn('`ID | Проверка и критерий`', text)
        self.assertIn('Нормализация формы входа — работа раннера, не оператора', text)
        self.assertIn('повтор текста ячейки в двух полях готовой приёмкой не считается', text)
        self.assertIn('Форма артефакта `intent.md` остаётся трёхколоночной', text)

    def test_intent_artifact_form_stays_three_column(self):
        text = (ROOT / 'templates' / 'intent.template.md').read_text(encoding='utf-8')
        self.assertIn('| id | Пункт | Как проверить (процедура + критерий) |', text)
        self.assertNotIn('| id | Проверка и критерий |', text)

    def test_rule_reaches_every_implementation_copy(self):
        impls = sorted(p.name for p in (ROOT / 'implementations').iterdir() if (p / 'skills').is_dir())
        self.assertEqual(len(impls), 6)
        for impl in impls:
            copies = list((ROOT / 'implementations' / impl).rglob('references/archive/v1/SDLC.md'))
            self.assertTrue(copies, impl)
            for copy in copies:
                with self.subTest(impl=impl, copy=str(copy)):
                    self.assertIn('повтор текста ячейки в двух полях готовой приёмкой не считается',
                                  copy.read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
