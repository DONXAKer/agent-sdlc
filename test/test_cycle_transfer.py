"""Проверки переноса chunk patch на новую Git-базу."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / 'implementations/claude-code/skills/sdlc-verify/tools'
sys.path.insert(0, str(TOOLS))
import cycle_transfer
import snapshot_base


class CycleTransferTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.git('init', '-q')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('config', 'user.name', 'Test')
        (self.root / 'app.txt').write_text('base\n', encoding='utf-8')
        self.git('add', '.')
        self.git('commit', '-qm', 'base')
        self.old_base = self.git('rev-parse', 'HEAD').stdout.strip()

    def git(self, *args):
        return subprocess.run(['git', *args], cwd=self.root, check=True, capture_output=True, text=True,
                              encoding='utf-8', errors='replace')

    def make_source(self, attempt_patch):
        source = self.root / '.sdlc/source'
        source.mkdir(parents=True)
        (source / 'plan.md').write_text(
            '## files_to_touch\n| Путь | Что делаем |\n|---|---|\n| app.txt | правка |\n', encoding='utf-8')
        patch_bytes = attempt_patch.encode('utf-8')
        (source / f'chunk-1-attempt-1-chunk.patch').write_bytes(patch_bytes)
        (source / f'chunk-1-attempt-1-diff.patch').write_bytes(patch_bytes)
        tests = 'PASS\n'
        (source / 'chunk-1-attempt-1-tests.txt').write_bytes(tests.encode('utf-8'))
        evidence = {
            'slug': 'source',
            'chunk': 1,
            'attempt': 1,
            'base': {'kind': 'git', 'id': self.old_base},
            'base_sha': self.old_base,
            'tests_exit': 0,
            'diff_sha256': hashlib.sha256(attempt_patch.encode()).hexdigest(),
            'tests_sha256': hashlib.sha256(tests.encode()).hexdigest(),
            'preconditions': {'receipt_sha256': 'a' * 64},
            'chunk_diff': {'path': 'chunk-1-attempt-1-chunk.patch',
                           'sha256': hashlib.sha256(attempt_patch.encode()).hexdigest()},
        }
        (source / 'chunk-1-attempt-1-evidence.json').write_text(json.dumps(evidence), encoding='utf-8')
        return source

    def make_target_snapshot(self, final):
        target = self.root / '.sdlc/target'
        target.mkdir(parents=True)
        plan = target / 'plan.md'
        plan.write_text('- **Вид базы:** snapshot\n\n## files_to_touch\n| Путь | Что делаем |\n|---|---|\n| app.txt | перенос |\n', encoding='utf-8')
        (target / 'intent.md').write_text('intent\n', encoding='utf-8')
        (target / 'readiness.md').write_text('ready\n', encoding='utf-8')
        (target / 'locator.md').write_text('app.txt\n', encoding='utf-8')
        (target / 'chunk-1-journal.md').write_text('journal\n', encoding='utf-8')
        (self.root / 'other.txt').write_text('unrelated\n', encoding='utf-8')
        self.git('add', 'other.txt')
        self.git('commit', '-qm', 'unrelated commit')
        new_base = self.git('rev-parse', 'HEAD').stdout.strip()
        snapshot_base.create(self.root, target, git_base=new_base, planned_paths=['app.txt'])
        self.assertEqual((self.root / 'app.txt').read_text(encoding='utf-8'), final)
        return target, new_base

    def test_transfer_filters_outside_files_and_matches_current_tree(self):
        (self.root / 'app.txt').write_text('task\n', encoding='utf-8')
        (self.root / 'outside.txt').write_text('unrelated task\n', encoding='utf-8')
        self.git('add', 'outside.txt')
        source_patch = self.git('diff', '--binary', self.old_base).stdout
        self.make_source(source_patch)
        target, new_base = self.make_target_snapshot('task\n')
        with patch.object(cycle_transfer.chunk_preconditions, 'errors', return_value=[]):
            tree, metadata = cycle_transfer.prepare_transfer(
                self.root, 'source', 1, 1, 'target', 1, new_base)
        self.assertEqual(tree['app.txt'][0], b'base\n')
        self.assertEqual(metadata['paths'], ['app.txt'])
        self.assertNotIn('outside.txt', metadata['paths'])
        self.assertEqual(metadata['new_git_base'], new_base)

    def test_snapshot_marks_new_path_absent_even_when_candidate_exists(self):
        target = self.root / '.sdlc/target'
        target.mkdir(parents=True)
        (target / 'plan.md').write_text('- **Вид базы:** snapshot\n', encoding='utf-8')
        (self.root / 'new.txt').write_text('task\n', encoding='utf-8')
        snapshot_base.create(self.root, target, git_base=self.old_base,
                             planned_paths=['new.txt'], new_paths={'new.txt'})
        _, tree = snapshot_base.load(self.root, target)
        self.assertNotIn('new.txt', tree)
        self.git('add', 'new.txt')
        patch_text = self.git('diff', '--binary', self.old_base).stdout
        cycle_transfer._apply_and_compare(self.root, patch_text, tree, {'new.txt'})

    def test_transfer_compares_absent_file_after_deletion(self):
        (self.root / 'app.txt').unlink()
        patch_text = self.git('diff', '--binary', self.old_base).stdout
        cycle_transfer._apply_and_compare(
            self.root, patch_text, {'app.txt': (b'base\n', 0o644)}, {'app.txt'})

    def test_patch_can_cover_subset_of_plan(self):
        (self.root / 'app.txt').write_text('task\n', encoding='utf-8')
        patch_text = self.git('diff', '--binary', self.old_base).stdout
        self.assertEqual(cycle_transfer._filter_patch(patch_text, {'app.txt', 'other.txt'}), patch_text)

    def test_transfer_rejects_mismatched_source_patch_hash(self):
        (self.root / 'app.txt').write_text('task\n', encoding='utf-8')
        source_patch = self.git('diff', '--binary', self.old_base).stdout
        self.make_source(source_patch)
        target, new_base = self.make_target_snapshot('task\n')
        evidence_path = self.root / '.sdlc/source/chunk-1-attempt-1-evidence.json'
        evidence = json.loads(evidence_path.read_text(encoding='utf-8'))
        evidence['chunk_diff']['sha256'] = '0' * 64
        evidence_path.write_text(json.dumps(evidence), encoding='utf-8')
        with patch.object(cycle_transfer.chunk_preconditions, 'errors', return_value=[]):
            with self.assertRaisesRegex(ValueError, 'chunk patch'):
                cycle_transfer.prepare_transfer(self.root, 'source', 1, 1, 'target', 1, new_base)

    def test_transfer_rejects_wrong_new_git_base(self):
        target, _ = self.make_target_snapshot('base\n')
        with self.assertRaisesRegex(ValueError, 'совпадать с текущим HEAD'):
            cycle_transfer.prepare_transfer(self.root, 'missing', 1, 1, 'target', 1, '0' * 40)

    def test_transfer_rejects_non_ancestor_source_base(self):
        (self.root / 'app.txt').write_text('task\n', encoding='utf-8')
        source_patch = self.git('diff', '--binary', self.old_base).stdout
        self.make_source(source_patch)
        target, new_base = self.make_target_snapshot('task\n')
        evidence_path = self.root / '.sdlc/source/chunk-1-attempt-1-evidence.json'
        evidence = json.loads(evidence_path.read_text(encoding='utf-8'))
        evidence['base']['id'] = '0' * 40
        evidence_path.write_text(json.dumps(evidence), encoding='utf-8')
        with patch.object(cycle_transfer.chunk_preconditions, 'errors', return_value=[]):
            with self.assertRaisesRegex(ValueError, 'Новая база не является потомком'):
                cycle_transfer.prepare_transfer(self.root, 'source', 1, 1, 'target', 1, new_base)

    def test_transfer_rejects_current_file_drift_after_source_patch(self):
        (self.root / 'app.txt').write_text('task\n', encoding='utf-8')
        source_patch = self.git('diff', '--binary', self.old_base).stdout
        self.make_source(source_patch)
        target, new_base = self.make_target_snapshot('task\n')
        (self.root / 'app.txt').write_text('changed after patch\n', encoding='utf-8')
        with patch.object(cycle_transfer.chunk_preconditions, 'errors', return_value=[]):
            with self.assertRaisesRegex(ValueError, 'Рабочий файл не совпадает'):
                cycle_transfer.prepare_transfer(self.root, 'source', 1, 1, 'target', 1, new_base)


if __name__ == '__main__':
    unittest.main()
