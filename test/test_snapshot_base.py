"""Регрессии issue №6: единая неизменяемая dirty-база и сохранение Git-режима."""

import errno
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / 'implementations/claude-code/skills/sdlc-verify/tools'
sys.path.insert(0, str(TOOLS))
import chunk_preconditions
import snapshot_base
from sdlc_common import execution_lock
sys.path.insert(0, str(ROOT))
from test.evidence_fixtures import parser_receipt


class SnapshotTests(unittest.TestCase):
    def setUp(self, subdirectory=None):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        if subdirectory:
            self.root /= subdirectory
            self.root.mkdir()
        self.git('init', '-q')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('config', 'user.name', 'Тест')
        self.git('config', 'core.autocrlf', 'false')
        (self.root / 'app.py').write_bytes(b'answer = 1\r\n')
        (self.root / '.gitignore').write_text('*.log\n.sdlc/\n', encoding='utf-8')
        self.git('add', '.')
        self.git('commit', '-qm', 'Исходная фикстура')
        self.base = self.git('rev-parse', 'HEAD').stdout.strip()
        self.d = self.root / '.sdlc/T-1'
        self.d.mkdir(parents=True)
        self.plan = self.d / 'plan.md'
        self.plan.write_text(f'- **База:** {self.base}\n- **Вид базы:** snapshot\n\n'
                             '- **Одобрение:** Оператор · 2026-11-09\n'
                             'Покрытие: claim-1.\n'
                             '## files_to_touch\n| Путь | Что делаем |\n|---|---|\n| app.py | правка |\n',
                             encoding='utf-8')
        (self.d / 'intent.md').write_text('**Контур:** мелкий\n| claim-1 | Ответ | Проверить ответ |\n', encoding='utf-8')
        (self.d / 'readiness.md').write_text('**Вердикт прогона 1:** готова\n**Вердикт прогона 2:** готова\n', encoding='utf-8')
        (self.root / '.sdlc/gates.md').write_text('| Тесты | да | этап 6 | `git --version` |', encoding='utf-8')

    def git(self, *args, cwd=None):
        return subprocess.run(['git', *args], cwd=cwd or self.root, check=True, capture_output=True,
                              text=True, encoding='utf-8')

    def tool(self, name, *args, env=None):
        return subprocess.run([sys.executable, str(TOOLS / name), *map(str, args)], cwd=self.root,
                              capture_output=True, text=True, encoding='utf-8', errors='replace', env=env)

    def snapshot(self):
        result = self.tool('attempt-evidence.py', 'snapshot', self.root, 'T-1')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def write(self, k=1, extra=()):
        result = self.tool('attempt-evidence.py', 'write', self.root, 'T-1', 1, k, *extra)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return self.d / f'chunk-1-attempt-{k}-diff.patch'

    def test_version_declares_snapshot_and_prepare_capabilities(self):
        result = self.tool('attempt-evidence.py', '--version')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        contract = json.loads(result.stdout)
        self.assertEqual(contract['tool'], 'attempt-evidence.py')
        self.assertIsInstance(contract['version'], int)
        self.assertLessEqual({'snapshot', 'prepare'}, set(contract['capabilities']))
        self.assertFalse(list(self.d.glob('chunk-*')))

    def test_prepare_rejects_missing_edit_and_accepts_declared_creation(self):
        with self.plan.open('a', encoding='utf-8') as plan:
            plan.write('| new.py | правка |\n')
        (self.d / 'locator.md').write_text('Проверена область правки.', encoding='utf-8')
        (self.d / 'chunk-1-journal.md').write_text('Подготовка.', encoding='utf-8')
        self.snapshot()

        def prepare():
            return self.tool('attempt-evidence.py', 'prepare', self.root, 'T-1', 1, '--locator', 'locator.md')

        failure = prepare()
        self.assertNotEqual(failure.returncode, 0)
        self.assertIn('Путь плана не существует: new.py', failure.stderr + failure.stdout)
        self.assertFalse((self.d / '.chunk-1-preconditions.json').exists())
        plan = self.plan.read_text(encoding='utf-8')
        self.plan.write_text(plan.replace('| new.py | правка |', '| new.py | [new] создать |'), encoding='utf-8')
        result = prepare()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_prepare_retries_incomplete_blob_and_reuses_project_store(self):
        binary = b'\x00\xff' * 128
        (self.root / 'asset.bin').write_bytes(binary)
        self.git('add', 'asset.bin')
        self.git('commit', '-qm', 'Добавить бинарный файл')
        base = self.git('rev-parse', 'HEAD').stdout.strip()
        plan = self.plan.read_text(encoding='utf-8').replace(self.base, base).replace('snapshot', 'git')
        self.plan.write_text(plan, encoding='utf-8')
        (self.d / 'locator.md').write_text('Проверена область.', encoding='utf-8')
        (self.d / 'chunk-1-journal.md').write_text('Подготовка.', encoding='utf-8')
        second = shutil.copytree(self.d, self.d.with_name('T-2'))
        store = self.d.parent / '.chunk-blobs'
        binary_sha = snapshot_base.digest(binary)
        script = TOOLS / 'attempt-evidence.py'
        args = ('prepare', str(self.root), self.d.name, '1', '--locator', 'locator.md')
        write_bytes = Path.write_bytes

        def interrupted_write(path, raw):
            if path.name == binary_sha:
                write_bytes(path, raw[:1])
                raise OSError(errno.ENOSPC, 'Нет места для объекта')
            return write_bytes(path, raw)

        with patch.object(Path, 'write_bytes', interrupted_write), patch.object(sys, 'argv', [str(script), *args]):
            with self.assertRaises(OSError) as failure:
                runpy.run_path(str(script), run_name='__main__')
        self.assertEqual(failure.exception.errno, errno.ENOSPC)
        self.assertFalse((store / binary_sha).exists())
        self.assertFalse((self.d / '.chunk-blobs' / binary_sha).exists())
        self.assertFalse(list(store.glob('.prepare-*')))
        self.assertFalse(chunk_preconditions.receipt_path(self.d, 1).exists())

        result = self.tool(script.name, *args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        stamp = (store / binary_sha).stat().st_mtime_ns
        result = self.tool(script.name, 'prepare', self.root, second.name, 1, '--locator', 'locator.md')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((store / binary_sha).stat().st_mtime_ns, stamp)
        self.assertEqual(list(self.d.parent.rglob(binary_sha)), [store / binary_sha])
        for directory in (self.d, second):
            self.assertEqual(chunk_preconditions.errors(self.root, directory, 1), [])
            tree = chunk_preconditions.load_tree(self.root, directory, 1)
            self.assertEqual(tree['asset.bin'][0], binary)

    def test_prepare_reads_legacy_cycle_objects(self):
        (self.d / 'locator.md').write_text('Проверена область.', encoding='utf-8')
        (self.d / 'chunk-1-journal.md').write_text('Подготовка.', encoding='utf-8')
        self.snapshot()
        result = self.tool('attempt-evidence.py', 'prepare', self.root, self.d.name, 1, '--locator', 'locator.md')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        receipt = chunk_preconditions.receipt_path(self.d, 1)
        historical = json.loads(receipt.read_bytes())
        del historical['tree']['storage']
        receipt.write_text(json.dumps(historical), encoding='utf-8')
        (self.d.parent / '.chunk-blobs').rename(self.d / '.chunk-blobs')
        self.assertEqual(chunk_preconditions.errors(self.root, self.d, 1), [])
        self.assertIn('app.py', chunk_preconditions.load_tree(self.root, self.d, 1))

    def test_readiness_amendment_preserves_receipt_and_rejects_silent_changes(self):
        (self.d / 'locator.md').write_text('Проверена область.', encoding='utf-8')
        journal = self.d / 'chunk-1-journal.md'
        journal.write_text('Подготовка.', encoding='utf-8')
        self.snapshot()
        result = self.tool('attempt-evidence.py', 'prepare', self.root, 'T-1', 1, '--locator', 'locator.md')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        (self.root / 'app.py').write_bytes(b'answer = 2\n')
        self.write()
        receipt = self.d / '.chunk-1-preconditions.json'
        original_receipt = receipt.read_bytes()
        readiness = self.d / 'readiness.md'
        initial = readiness.read_bytes()
        replacement = self.d / 'replacement.md'
        equivalent = initial.replace(b'\r\n', b'\n').rstrip(b'\n') + b'\n\n'
        args = (self.root, 'T-1', 1, replacement, '--owner', 'Оператор', '--reason', 'Формат строк')
        verify = (self.root, 'T-1', 1, 1)
        replacement.write_bytes(equivalent.replace('готова'.encode(), 'не готова'.encode()))
        result = self.tool('attempt-evidence.py', 'amend-readiness', *args)
        self.assertNotEqual(result.returncode, 0)
        readiness.write_bytes(equivalent)
        self.assertNotEqual(self.tool('attempt-evidence.py', 'verify', *verify).returncode, 0)
        readiness.write_bytes(initial)
        replacement.write_bytes(equivalent)
        result = self.tool('attempt-evidence.py', 'amend-readiness', *args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = self.tool('attempt-evidence.py', 'verify', *verify)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(receipt.read_bytes(), original_receipt)
        self.assertIn(snapshot_base.digest(initial), journal.read_text(encoding='utf-8'))
        self.assertIn(snapshot_base.digest(equivalent), journal.read_text(encoding='utf-8'))

    def test_live_project_gate_lock_blocks_another_writer(self):
        self.snapshot()
        with execution_lock(self.d.parent / '.gate-run.lock'):
            result = self.tool('attempt-evidence.py', 'write', self.root, 'T-1', 1, 1)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Уже выполняется операция', result.stdout)
        self.assertFalse(list(self.d.glob('chunk-1-attempt-1-evidence.json')))

    def test_closed_owner_pipe_stops_test_command_before_evidence(self):
        self.snapshot()
        (self.d / 'locator.md').write_text('Проверена область.', encoding='utf-8')
        (self.d / 'chunk-1-journal.md').write_text('Подготовка.', encoding='utf-8')
        marker = self.d / 'running'
        program = self.d / 'sleep.py'
        program.write_text("from pathlib import Path\nimport time\n"
                           "root = Path(__file__).parent\n"
                           "(root / 'running').touch()\n"
                           "time.sleep(30)\n"
                           "(root / 'finished').touch()\n", encoding='utf-8')
        tests_command = f'"{Path(sys.executable).as_posix()}" .sdlc/T-1/sleep.py'
        (self.d.parent / 'gates.md').write_text(f'| Тесты | да | этап 6 | `{tests_command}` |', encoding='utf-8')
        result = self.tool('attempt-evidence.py', 'prepare', self.root, 'T-1', 1, '--locator', 'locator.md')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        command = [sys.executable, str(TOOLS / 'runner-lite.py'), 'check',
                   str(self.root), 'T-1', '1', '1', '--executor-model', 'тест', '--owner-stdin']
        with subprocess.Popen(command, cwd=self.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT) as process:
            try:
                deadline = time.monotonic() + 15
                while not marker.is_file() and process.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                output, _ = process.communicate(timeout=12)
                self.assertTrue(marker.is_file(), output.decode('utf-8'))
                self.assertNotEqual(process.returncode, 0)
                self.assertIn('Родительская сессия закрылась', output.decode('utf-8'))
            finally:
                if process.poll() is None:
                    process.stdin.close()
                    process.wait(timeout=12)
        self.assertFalse((self.d / 'finished').exists())
        self.assertFalse(list(self.d.glob('chunk-1-attempt-1-evidence.json')))

    def test_dirty_layers_scope_untracked_and_crlf_roundtrip(self):
        (self.root / 'app.py').write_bytes(b'answer = 10\r\n')
        (self.root / 'foreign.txt').write_bytes(b'foreign\r\n')
        (self.root / 'ignored.log').write_bytes(b'noise')
        self.snapshot()
        (self.root / 'app.py').write_bytes(b'answer = 11\r\n')
        patch = self.write()
        raw = patch.read_bytes()
        self.assertIn(b'-answer = 10\r\n+answer = 11\r\n', raw)
        self.assertNotIn(b'-answer = 1\r\n', raw)
        self.assertNotIn(b'foreign.txt', raw)
        self.assertNotIn(b'ignored.log', raw)
        for tool, args in [('attempt-evidence.py', ('verify', self.root, 'T-1', 1, 1)),
                           ('gates/scope.py', ('outside', self.root, 'T-1', patch)),
                           ('gates/untracked.py', (self.root, 'T-1'))]:
            result = self.tool(tool, *args)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        _, files = snapshot_base.load(self.root, self.d)
        target = self.root / '.sdlc/apply'
        target.mkdir()
        snapshot_base.materialize(files, target)
        self.git('init', '-q', cwd=target)
        self.git('apply', '--binary', str(patch), cwd=target)
        self.assertEqual((target / 'app.py').read_bytes(), b'answer = 11\r\n')
        (self.root / 'foreign.txt').write_bytes(b'changed\r\n')
        patch = self.write(2)
        self.assertIn(b'foreign.txt', patch.read_bytes())
        self.assertEqual(self.tool('gates/scope.py', 'outside', self.root, 'T-1', patch).returncode, 1)
        self.assertEqual(self.tool('gates/untracked.py', self.root, 'T-1').returncode, 1)

    def test_missing_or_modified_snapshot_rejects_verification(self):
        self.snapshot()
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        self.write()
        manifest = self.d / 'base-snapshot/manifest.json'
        raw = manifest.read_bytes()
        manifest.write_bytes(raw + b' ')
        self.assertEqual(self.tool('attempt-evidence.py', 'verify', self.root, 'T-1', 1, 1).returncode, 1)
        manifest.write_bytes(raw)
        data = json.loads(raw)
        blob = self.d / 'base-snapshot/blobs' / data['files']['app.py']['sha256']
        original = blob.read_bytes()
        blob.write_bytes(b'corrupted')
        self.assertEqual(self.tool('attempt-evidence.py', 'verify', self.root, 'T-1', 1, 1).returncode, 1)
        blob.write_bytes(original)
        blob.unlink()
        self.assertEqual(self.tool('attempt-evidence.py', 'verify', self.root, 'T-1', 1, 1).returncode, 1)

    def test_snapshot_prepare_write_verify_without_git_base(self):
        self.plan.write_text(self.plan.read_text(encoding='utf-8').replace(
            f'- **База:** {self.base}\n', ''), encoding='utf-8')
        (self.d / 'locator.md').write_text('Точка правки: app.py.\n', encoding='utf-8')
        (self.d / 'chunk-1-journal.md').write_text('Подготовка до первой правки.\n', encoding='utf-8')
        self.snapshot()
        prepared = self.tool('attempt-evidence.py', 'prepare', self.root, 'T-1', 1, '--locator', 'locator.md')
        self.assertEqual(prepared.returncode, 0, prepared.stdout + prepared.stderr)
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        self.write()
        verified = self.tool('attempt-evidence.py', 'verify', self.root, 'T-1', 1, 1)
        self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
        record = json.loads((self.d / 'chunk-1-attempt-1-evidence.json').read_bytes())
        self.assertIsNone(record['base_sha'])
        self.assertEqual(record['preconditions']['errors'], [])
        (self.d / 'base-snapshot/manifest.json').write_bytes(b'{}')
        self.assertEqual(self.tool('attempt-evidence.py', 'verify', self.root, 'T-1', 1, 1).returncode, 1)

    def test_explicit_selection_and_history_cannot_be_replaced(self):
        self.plan.write_text(self.plan.read_text(encoding='utf-8').replace('snapshot', 'git'), encoding='utf-8')
        self.assertEqual(self.tool('attempt-evidence.py', 'snapshot', self.root, 'T-1').returncode, 1)
        (self.root / 'app.py').write_bytes(b'answer = 10\r\n')
        patch = self.write()
        self.assertIn(b'-answer = 1\r\n', patch.read_bytes())
        self.plan.write_text(self.plan.read_text(encoding='utf-8').replace('git\n', 'snapshot\n'), encoding='utf-8')
        self.assertEqual(self.tool('attempt-evidence.py', 'snapshot', self.root, 'T-1').returncode, 1)

    def test_attempts_keep_same_snapshot_and_previous_bytes(self):
        self.snapshot()
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        first = self.write()
        first_bytes = first.read_bytes()
        self.assertEqual(self.tool('attempt-evidence.py', 'snapshot', self.root, 'T-1').returncode, 1)
        (self.root / 'app.py').write_bytes(b'answer = 3\r\n')
        self.write(2)
        self.assertEqual(first.read_bytes(), first_bytes)
        records = [json.loads((self.d / f'chunk-1-attempt-{k}-evidence.json').read_text(encoding='utf-8')) for k in (1, 2)]
        self.assertEqual(records[0]['base'], records[1]['base'])
        self.plan.write_text(self.plan.read_text(encoding='utf-8').replace('snapshot\n', 'git\n'), encoding='utf-8')
        self.assertEqual(self.tool('attempt-evidence.py', 'write', self.root, 'T-1', 1, 3).returncode, 1)
        self.assertEqual(self.tool('attempt-evidence.py', 'verify', self.root, 'T-1', 1, 2).returncode, 1)
        patch = self.d / 'chunk-1-attempt-2-diff.patch'
        self.assertEqual(self.tool('gates/scope.py', 'outside', self.root, 'T-1', patch).returncode, 1)
        self.assertEqual(self.tool('base-check.py', self.root, 'T-1', 1, 2).returncode, 1)
        self.assertEqual(self.tool('gates/untracked.py', self.root, 'T-1').returncode, 1)

    def test_binary_untracked_addition_and_deletion(self):
        (self.root / 'old.bin').write_bytes(b'\x00old\xff')
        self.snapshot()
        (self.root / 'old.bin').unlink()
        (self.root / 'new.bin').write_bytes(b'\x00new\xff')
        raw = self.write().read_bytes()
        self.assertIn(b'GIT binary patch', raw)
        self.assertIn(b'deleted file mode', raw)
        self.assertIn(b'new file mode', raw)
        self.assertEqual(self.tool('attempt-evidence.py', 'verify', self.root, 'T-1', 1, 1).returncode, 0)

    def test_flow_and_scope_reject_missing_or_replaced_base(self):
        self.snapshot()
        plan = self.plan.read_text(encoding='utf-8')
        pin = plan.split('- **Хэш снимка:**', 1)[1].strip()
        shutil.copytree(ROOT / 'test/flow-verdict-corpus/green/.sdlc/green', self.d, dirs_exist_ok=True)
        shutil.copyfile(ROOT / 'test/flow-verdict-corpus/green/.sdlc/gates.md', self.root / '.sdlc/gates.md')
        self.plan.write_text(self.plan.read_text(encoding='utf-8') +
                             f'\n- **Вид базы:** snapshot\n- **Хэш снимка:** {pin}\n', encoding='utf-8')
        parser_receipt(self.d)
        for suffix in ('diff.patch', 'tests.txt'):
            (self.d / f'chunk-1-attempt-1-{suffix}').unlink()
        (self.root / 'example.txt').write_text('Проверка.\n', encoding='utf-8')
        self.write(extra=('--tests-cmd', 'git --version'))
        result = self.tool('flow-verdict.py', '--at', 'verify', self.root, 'T-1')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        evidence = self.d / 'chunk-1-attempt-1-evidence.json'
        evidence.write_text(json.dumps({'base': {'kind': 'snapshot', 'id': '0' * 64}}), encoding='utf-8')
        self.assertEqual(self.tool('flow-verdict.py', '--at', 'verify', self.root, 'T-1').returncode, 1)
        manifest = self.d / 'base-snapshot/manifest.json'
        manifest.unlink()
        self.assertEqual(self.tool('flow-verdict.py', '--at', 'verify', self.root, 'T-1').returncode, 1)
        patch = self.d / 'chunk-1-attempt-1-diff.patch'
        self.assertEqual(self.tool('gates/scope.py', 'outside', self.root, 'T-1', patch).returncode, 1)
        self.assertEqual(self.tool('base-check.py', self.root, 'T-1', 1, 1).returncode, 1)

    def test_attributes_do_not_normalize_snapshot_bytes(self):
        (self.root / '.gitattributes').write_text('*.txt text eol=lf\n', encoding='utf-8')
        (self.root / 'data.txt').write_bytes(b'before\r\n')
        self.snapshot()
        (self.root / 'data.txt').write_bytes(b'after\r\n')
        patch = self.write().read_bytes()
        self.assertIn(b'-before\r\n+after\r\n', patch)

    def test_new_ignore_rule_keeps_original_untracked_bytes(self):
        foreign = self.root / 'foreign.txt'
        foreign.write_bytes(b'original\r\n')
        self.snapshot()
        ignore = self.root / '.gitignore'
        ignore.write_text(ignore.read_text(encoding='utf-8') + 'foreign.txt\n', encoding='utf-8')
        self.assertNotIn(b'diff --git a/foreign.txt', self.write().read_bytes())
        foreign.write_bytes(b'changed\r\n')
        self.assertIn(b'diff --git a/foreign.txt', self.write(2).read_bytes())
        foreign.unlink()
        self.assertIn(b'deleted file mode', self.write(3).read_bytes())

    def test_git_format_config_does_not_hide_outside_scope(self):
        self.snapshot()
        (self.root / 'outside.txt').write_text('outside\n', encoding='utf-8')
        env = dict(os.environ, GIT_CONFIG_COUNT='2', GIT_CONFIG_KEY_0='diff.noprefix',
                   GIT_CONFIG_VALUE_0='true', GIT_CONFIG_KEY_1='color.ui', GIT_CONFIG_VALUE_1='always')
        result = self.tool('attempt-evidence.py', 'write', self.root, 'T-1', 1, 1, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        patch = self.d / 'chunk-1-attempt-1-diff.patch'
        self.assertIn(b'diff --git a/outside.txt b/outside.txt', patch.read_bytes())
        self.assertEqual(self.tool('gates/scope.py', 'outside', self.root, 'T-1', patch).returncode, 1)

    def test_base_check_uses_dirty_snapshot_not_git_commit(self):
        tests = self.root / 'tests'
        tests.mkdir()
        script = tests / 'test_app.py'
        script.write_text('import unittest\nimport app\nclass Test(unittest.TestCase):\n'
                          ' def test_answer(self): self.assertEqual(app.answer, 10)\n', encoding='utf-8')
        (self.root / 'app.py').write_text('answer = 10\n', encoding='utf-8')
        self.snapshot()
        (self.root / 'app.py').write_text('answer = 11\n', encoding='utf-8')
        script.write_text(script.read_text(encoding='utf-8').replace('10)', '11)'), encoding='utf-8')
        command = f'"{Path(sys.executable).as_posix()}" -m unittest discover -s tests'
        self.write(extra=('--tests-cmd', command))
        result = self.tool('base-check.py', self.root, 'T-1', 1, 1, '--tests-cmd', command)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        info = next(json.loads(line) for line in result.stdout.splitlines() if line.startswith('{"base_exit"'))
        self.assertEqual(info['base_exit'], 0)
        self.assertNotEqual(info['tests_on_base'], 0)


if __name__ == '__main__':
    unittest.main()
