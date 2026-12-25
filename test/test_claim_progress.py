"""Прогресс строится по попыткам без повторной оценки модели."""
from pathlib import Path
import runpy
import tempfile
import subprocess
import sys
import unittest

TOOLS = Path(__file__).resolve().parents[1] / 'implementations/claude-code/skills/sdlc-verify/tools'
flow = runpy.run_path(str(TOOLS / 'flow-verdict.py'))
scaffold = runpy.run_path(str(TOOLS / 'scaffold.py'))
PLAN = '<!-- sdlc-template: plan v7 -->\n'
INTENT = '- **Ветка витка:** sdlc/demo\n## Приёмочный лист\n| claim-1 | Запись | Проверить запись |\n'
REPORT = '''## 1. Пункты приёмки
| claim-1 | Запись | ✅ | тест → одна запись → получена одна → tests.txt | н/п |
## Вердикт
- **passed:** true
'''


class ProgressTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.d = self.root / '.sdlc' / 'demo'
        self.d.mkdir(parents=True)
        self.git('init', '-q', '-b', 'sdlc/demo')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                 'commit', '-q', '--allow-empty', '-m', 'base')
        self.plan = PLAN + '- **База:** ' + self.git('rev-parse', 'HEAD') + '\n'
        self.put('plan.md', self.plan)
        (self.root / 'file1').write_text('v1', encoding='utf-8')
        self.put('intent.md', INTENT)

    def git(self, *args):
        return subprocess.run(['git', *args], cwd=self.root, check=True, capture_output=True, text=True,
                              encoding='utf-8', errors='replace').stdout.strip()

    def put(self, name, data):
        path = self.d / name
        path.write_text(data, encoding='utf-8')
        return path

    def verify(self, report=REPORT, k=1, n=1):
        subprocess.run([sys.executable, str(TOOLS / 'attempt-evidence.py'), 'write',
                        str(self.root), 'demo', str(n), str(k), '--tests-cmd', 'git --version'],
                       check=True, capture_output=True)
        path = self.put(f'verification-report-{n}-attempt-{k}.md', report)
        flow['verify_receipt'](self.d, path, 0)
        return path

    def rows(self):
        return list(flow['progress_rows'](self.d))

    def test_handoff_matches_and_explains_single_claim(self):
        self.verify()
        text = scaffold['fill']('handoff', self.root, 'demo', '1', '1', '1')
        self.assertIn('получена одна', text)
        self.assertIn('attempt-1.md', (self.d / 'progress.md').read_text(encoding='utf-8'))
        self.assertFalse(flow['progress_errors'](self.d, text))
        for changed in [text.replace('| passed |', '| manual |'), text.replace('tests.txt', 'другой')]:
            self.assertTrue(flow['progress_errors'](self.d, changed))

    def test_retry_and_input_changes(self):
        path = self.verify()
        self.assertEqual(self.rows()[0][2], 'passed')
        path.write_text(REPORT + ' ', encoding='utf-8')
        self.assertEqual(self.rows()[0][2], 'uncertain')
        self.verify(k=2)
        self.put('intent.md', INTENT.replace('Запись', 'Повтор'))
        self.assertEqual(self.rows()[0][2], 'uncertain')
        self.verify(REPORT.replace('✅', '❌').replace('true', 'false'), k=10)
        self.assertEqual(self.rows()[0][2], 'failed')

    def test_current_tree_invalidates_handoff(self):
        self.verify()
        (self.root / 'file1').write_text('v2', encoding='utf-8')
        text = scaffold['fill']('handoff', self.root, 'demo', '1', '1', '1')
        self.assertIn('| claim-1 | uncertain |', text)
        self.assertNotIn('| claim-1 | Запись | passed |', (self.d / 'progress.md').read_text(encoding='utf-8'))

    def test_shared_claim_needs_all_chunks(self):
        cards = ''.join(f'### Шаг {n} — результат\n- файл: file{n}\n- chunk: {n}\n'
                        '- оценка строк: 1\n- закрывает: claim-1\n' for n in (1, 2))
        self.put('plan.md', self.plan + cards + '## files_to_touch\n| Путь | Что делаем |\n|---|---|\n'
                 '| file1 | создать |\n| file2 | создать |\n')
        report = self.verify()
        self.assertEqual(self.rows()[0][2], 'uncertain')
        report.write_text(REPORT.replace('✅', '❌').replace('true', 'false'), encoding='utf-8')
        flow['verify_receipt'](self.d, report, 0)
        self.verify(n=2)
        self.assertEqual(self.rows()[0][2], 'failed')
        self.assertIn('verification-report-1-', self.rows()[0][3])
        self.assertIn('verification-report-2-', self.rows()[0][3])

    def test_evidence_and_scenarios(self):
        parse = flow['report_results']
        self.assertTrue(parse(REPORT.replace(' → ', ' '), INTENT)[1])
        intent = INTENT + '| sc-1 | claim-1 — Запись | Ввод | Одна запись |\n'
        self.assertTrue(parse(REPORT, intent)[1])
        scenario = '| sc-1 | claim-1 | ✅ | тест записи |\n'
        self.assertFalse(parse(REPORT.replace('## Вердикт', scenario + '## Вердикт'), intent)[1])

    def test_step_and_two_chunks(self):
        self.put('intent.md', INTENT + '| claim-2 | Чтение | Проверить чтение |\n')
        self.put('plan.md', self.plan + ''.join(
            f'### Шаг {n} — результат\n- файл: file{n}\n- chunk: {n}\n- оценка строк: 1\n- закрывает: claim-{n}\n'
            for n in (1, 2)) + '## files_to_touch\n| Путь | Что делаем |\n|---|---|\n| file1 | создать |\n| file2 | создать |\n'
                 + '## Уточнения\n| ответ-1 | claim-1 | уточняет |\n')
        self.put('clarification-report.md', '| 1 | Лимит | да | ровно 7 | меняет лимит |\n')
        card = scaffold['step_context'](self.d, 1)
        self.assertIn('ровно 7', card)
        self.assertNotIn('claim-2', card)
        text = scaffold['fill']('verification-report', self.root, 'demo', '2', '1', '1')
        self.assertIn('| claim-2 |', text)
        self.assertNotIn('| claim-1 |', text)
        self.verify()
        self.assertEqual([r[2] for r in self.rows()], ['passed', 'uncertain'])
        self.verify(REPORT.replace('claim-1', 'claim-2'), n=2)
        self.assertEqual([r[2] for r in self.rows()], ['passed', 'passed'])

    def test_branch_must_match_task(self):
        self.git('switch', '-c', 'main')
        check = flow['chunk_preconditions'].branch_errors
        intent = '- **Ветка витка:** sdlc/demo'
        self.assertTrue(check(self.root, intent, PLAN))
        self.git('switch', 'sdlc/demo')
        self.assertFalse(check(self.root, intent, PLAN))
        self.assertTrue(check(self.root, intent + '-other', PLAN))

    def test_journal_preserves_previous_attempts(self):
        journal = self.put('chunk-1-journal.md', (TOOLS.parents[4] / 'templates/chunk-journal.template.md').read_text(encoding='utf-8'))
        record = runpy.run_path(str(TOOLS / 'attempt-evidence.py'))['record_attempt']
        record(self.d, '1', '1', {'generated_at': '2026-01-01'})
        report = self.verify()
        flow['verify_receipt'](self.d, report, 1)
        self.assertIn('проверка не пройдена', journal.read_text(encoding='utf-8'))
        flow['verify_receipt'](self.d, report, 0)
        before = journal.read_text(encoding='utf-8')
        self.assertIn('passed · verification-report-1-attempt-1.md', before)
        record(self.d, '1', '2', {'generated_at': '2026-01-02'})
        after = journal.read_text(encoding='utf-8')
        self.assertTrue(after.startswith(before))
        self.assertEqual(flow['attempt_nums'](after), [1, 2])

    def test_manual_and_interruption(self):
        self.put('intent.md', INTENT + '| claim-2 [manual] | Вид | Открыть форму |\n')
        self.assertEqual([r[2] for r in self.rows()], ['uncertain', 'manual'])
        self.put('progress.md', 'личные заметки')
        with self.assertRaises(ValueError):
            flow['write_progress'](self.d, self.rows())


if __name__ == '__main__':
    unittest.main()
