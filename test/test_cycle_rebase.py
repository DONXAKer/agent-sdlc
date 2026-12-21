"""Регрессии issue: проверяемый переход непринятого chunk на новую Git-базу."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / 'implementations/claude-code/skills/sdlc-verify/tools'


class CycleRebaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.git('init', '-q')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('config', 'user.name', 'Тест')
        self.git('config', 'core.autocrlf', 'false')
        (self.root / 'app.py').write_text('answer = 1\n', encoding='utf-8')
        (self.root / '.gitignore').write_text('.sdlc/\n', encoding='utf-8')
        self.git('add', '.')
        self.git('commit', '-qm', 'Исходная фикстура')
        self.base = self.git('rev-parse', 'HEAD').stdout.strip()
        self.d = self.root / '.sdlc/T-1'
        self.d.mkdir(parents=True)
        (self.d / 'plan.md').write_text(
            f'- **База:** {self.base}\n- **Вид базы:** git\n\n'
            '- **Одобрение:** Оператор · 2026-11-09\n'
            'Покрытие: claim-1.\n'
            '## files_to_touch\n| Путь | Что делаем |\n|---|---|\n| app.py | правка |\n',
            encoding='utf-8')
        (self.d / 'intent.md').write_text(
            '**Контур:** мелкий\n| claim-1 | Ответ | Проверить ответ |\n', encoding='utf-8')
        (self.d / 'readiness.md').write_text(
            '**Вердикт прогона 1:** готова\n**Вердикт прогона 2:** готова\n', encoding='utf-8')
        (self.d / 'locator.md').write_text('Проверена область правки.', encoding='utf-8')
        (self.d / 'chunk-1-journal.md').write_text('Подготовка.', encoding='utf-8')
        (self.root / '.sdlc/gates.md').write_text(
            '| Тесты | да | этап 6 | `git --version` |\n'
            '| Scope: файлы вне плана | да | этап 6 | `git --version` |\n',
            encoding='utf-8')
        self.prepare()
        (self.root / 'app.py').write_text('answer = 2\n', encoding='utf-8')
        self.write()
        self.source_receipt = (self.d / '.chunk-1-preconditions.json').read_bytes()
        self.source_evidence = (self.d / 'chunk-1-attempt-1-evidence.json').read_bytes()
        self.source_patch = (self.d / 'chunk-1-attempt-1-diff.patch').read_bytes()

    def git(self, *args):
        return subprocess.run(['git', *args], cwd=self.root, check=True, capture_output=True,
                              text=True, encoding='utf-8')

    def tool(self, name, *args):
        return subprocess.run([sys.executable, str(TOOLS / name), *map(str, args)], cwd=self.root,
                              capture_output=True, text=True, encoding='utf-8', errors='replace')

    def prepare(self):
        result = self.tool('attempt-evidence.py', 'prepare', self.root, 'T-1', 1, '--locator', 'locator.md')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def write(self, slug='T-1', k=1):
        result = self.tool('attempt-evidence.py', 'write', self.root, slug, 1, k, '--tests-cmd', 'git --version')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def commit_independent(self, name='repair.txt', content='repair\n'):
        (self.root / name).write_text(content, encoding='utf-8')
        self.git('add', name)
        self.git('commit', '-qm', 'Независимый коммит')
        return self.git('rev-parse', 'HEAD').stdout.strip()

    def rebase(self, new_slug='T-2', extra=()):
        return self.tool('attempt-evidence.py', 'rebase-cycle', self.root, 'T-1', 1, 1,
                         '--new-slug', new_slug, '--reason', 'новая база после независимого коммита',
                         *extra)

    def assert_source_intact(self):
        self.assertEqual((self.d / '.chunk-1-preconditions.json').read_bytes(), self.source_receipt)
        self.assertEqual((self.d / 'chunk-1-attempt-1-evidence.json').read_bytes(), self.source_evidence)
        self.assertEqual((self.d / 'chunk-1-attempt-1-diff.patch').read_bytes(), self.source_patch)

    def test_successful_rebase_keeps_source_and_excludes_independent_commit(self):
        new_base = self.commit_independent()
        result = self.rebase()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_source_intact()
        dest = self.root / '.sdlc/T-2'
        plan = (dest / 'plan.md').read_text(encoding='utf-8')
        self.assertIn(new_base, plan)
        self.assertNotIn(self.base, plan.split('files_to_touch')[0])
        receipt = json.loads((dest / '.chunk-1-preconditions.json').read_text(encoding='utf-8'))
        self.assertEqual(receipt['base']['id'], new_base)
        self.assertEqual(receipt['rebase']['source_slug'], 'T-1')
        self.assertEqual(receipt['rebase']['old_base'], self.base)
        self.assertEqual(receipt['rebase']['new_base'], new_base)
        rebase = json.loads((dest / 'rebase-receipt.json').read_text(encoding='utf-8'))
        self.assertEqual(rebase['source']['patch'], json.loads(self.source_evidence)['diff_sha256'])
        self.assertTrue((dest / 'rebase-receipt.json').is_file())
        self.write(slug='T-2')
        patch = (dest / 'chunk-1-attempt-1-diff.patch').read_text(encoding='utf-8')
        self.assertIn('app.py', patch)
        self.assertNotIn('repair.txt', patch)
        scope = self.tool('gates/scope.py', 'outside', self.root, 'T-2', dest / 'chunk-1-attempt-1-diff.patch')
        self.assertEqual(scope.returncode, 0, scope.stdout + scope.stderr)

    def test_prepare_without_rebase_rejects_dirty_plan_paths(self):
        self.commit_independent()
        other = self.root / '.sdlc/T-manual'
        other.mkdir()
        for name in ('plan.md', 'intent.md', 'readiness.md', 'locator.md', 'chunk-1-journal.md'):
            (other / name).write_bytes((self.d / name).read_bytes())
        plan = (other / 'plan.md').read_text(encoding='utf-8').replace(
            self.base, self.git('rev-parse', 'HEAD').stdout.strip())
        (other / 'plan.md').write_text(plan, encoding='utf-8')
        result = self.tool('attempt-evidence.py', 'prepare', self.root, 'T-manual', 1, '--locator', 'locator.md')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('До квитанции уже изменены пути плана', result.stderr + result.stdout)

    def test_rebase_rejects_changed_content_with_same_paths(self):
        self.commit_independent()
        (self.root / 'app.py').write_text('answer = 999\n', encoding='utf-8')
        result = self.rebase()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('отличается от перенесённого патча задачи', result.stderr + result.stdout)

    def test_rebase_rejects_changed_source_receipt(self):
        self.commit_independent()
        receipt = json.loads(self.source_receipt)
        receipt['status'] = 'invalid'
        (self.d / '.chunk-1-preconditions.json').write_text(json.dumps(receipt), encoding='utf-8')
        result = self.rebase()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('квитанция не подтверждена evidence', result.stderr + result.stdout)

    def test_rebase_preserves_preparation_tree_for_second_chunk(self):
        (self.d / 'chunk-2-journal.md').write_text('Подготовка.', encoding='utf-8')
        prepared = self.tool('attempt-evidence.py', 'prepare', self.root, 'T-1', 2, '--locator', 'locator.md')
        self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
        (self.root / 'app.py').write_text('answer = 3\n', encoding='utf-8')
        attempt = self.tool('attempt-evidence.py', 'write', self.root, 'T-1', 2, 1, '--tests-cmd', 'git --version')
        self.assertEqual(attempt.returncode, 0, attempt.stdout + attempt.stderr)
        self.commit_independent()
        result = self.tool('attempt-evidence.py', 'rebase-cycle', self.root, 'T-1', 2, 1,
                           '--new-slug', 'T-2', '--reason', 'независимое изменение базы')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        attempt = self.tool('attempt-evidence.py', 'write', self.root, 'T-2', 2, 1, '--tests-cmd', 'git --version')
        self.assertEqual(attempt.returncode, 0, attempt.stdout + attempt.stderr)
        patch = (self.root / '.sdlc/T-2/chunk-2-attempt-1-chunk.patch').read_text(encoding='utf-8')
        self.assertIn('-answer = 2', patch)
        self.assertIn('+answer = 3', patch)

    def test_snapshot_transfer_cli_preserves_patch(self):
        new_base = self.commit_independent()
        target = self.root / '.sdlc/T-2'
        target.mkdir()
        for name in ('intent.md', 'readiness.md', 'locator.md', 'chunk-1-journal.md'):
            (target / name).write_bytes((self.d / name).read_bytes())
        plan = (self.d / 'plan.md').read_text(encoding='utf-8')
        (target / 'plan.md').write_text(plan.replace(self.base, new_base).replace(
            'Вид базы:** git', 'Вид базы:** snapshot'), encoding='utf-8')
        result = self.tool('attempt-evidence.py', 'snapshot', self.root, 'T-2', '--git-base', new_base)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = self.tool('attempt-evidence.py', 'prepare', self.root, 'T-2', 1, '--locator', 'locator.md',
                           '--transfer-from', 'T-1', '--source-attempt', 1, '--new-git-base', new_base)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.write(slug='T-2')
        patch = (target / 'chunk-1-attempt-1-chunk.patch').read_text(encoding='utf-8')
        self.assertIn('-answer = 1', patch)
        self.assertIn('+answer = 2', patch)

    def test_unrelated_history_is_rejected(self):
        self.git('checkout', '--orphan', 'other')
        self.git('add', '-A')
        self.git('commit', '-qm', 'Чужая история')
        result = self.rebase()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('потомком', result.stderr + result.stdout)
        self.assertFalse((self.root / '.sdlc/T-2').exists())
        self.assert_source_intact()

    def test_incompatible_task_patch_is_rejected(self):
        (self.root / 'app.py').write_text('answer = 1\n', encoding='utf-8')
        (self.root / 'app.py').write_text('answer = 9\n', encoding='utf-8')
        self.git('add', 'app.py')
        self.git('commit', '-qm', 'Конфликт в том же файле')
        (self.root / 'app.py').write_text('answer = 2\n', encoding='utf-8')
        result = self.rebase()
        self.assertNotEqual(result.returncode, 0)
        combined = result.stderr + result.stdout
        self.assertTrue('не применяется' in combined or 'пересекаются' in combined, combined)
        self.assertFalse((self.root / '.sdlc/T-2').exists())
        self.assert_source_intact()

    def test_damaged_patch_hash_is_rejected(self):
        self.commit_independent()
        patch = self.d / 'chunk-1-attempt-1-diff.patch'
        patch.write_bytes(self.source_patch + b'\n')
        result = self.rebase()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Хэш патча', result.stderr + result.stdout)
        self.assertFalse((self.root / '.sdlc/T-2').exists())
        self.assertEqual((self.d / '.chunk-1-preconditions.json').read_bytes(), self.source_receipt)
        self.assertEqual((self.d / 'chunk-1-attempt-1-evidence.json').read_bytes(), self.source_evidence)

    def test_later_undeclared_edit_fails_scope(self):
        self.commit_independent()
        result = self.rebase()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        dest = self.root / '.sdlc/T-2'
        (self.root / 'other.py').write_text('extra = 1\n', encoding='utf-8')
        self.write(slug='T-2')
        scope = self.tool('gates/scope.py', 'outside', self.root, 'T-2', dest / 'chunk-1-attempt-1-diff.patch')
        self.assertNotEqual(scope.returncode, 0)
        self.assertIn('other.py', scope.stdout + scope.stderr)

    def test_version_declares_rebase_cycle(self):
        result = self.tool('attempt-evidence.py', '--version')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('rebase-cycle', json.loads(result.stdout)['capabilities'])


if __name__ == '__main__':
    unittest.main()
