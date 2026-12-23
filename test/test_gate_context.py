"""Контекст команды не должен зависеть от окружения родительского процесса."""

import json
import shutil
import unittest
from unittest.mock import patch
import test_snapshot_base as fixtures
import gate_evidence
import sdlc_common as common
from sdlc_common import gate_context


class GateContextTests(unittest.TestCase):
    setUp = fixtures.SnapshotTests.setUp
    git = fixtures.SnapshotTests.git
    tool = fixtures.SnapshotTests.tool

    def test_committed_candidate_supplies_applicable_chunk_for_legacy_gate(self):
        self.plan.unlink()
        (self.root / 'app.py').write_bytes(b'answer = 1\r\nanswer += 2\r\n')
        self.git('commit', '-qam', 'Кандидат')
        head = self.git('rev-parse', 'HEAD').stdout.strip()
        state = dict(schema_version='agent-sdlc/state/v2', step='candidate',
                     baseline=dict(revision=self.base), candidate=dict(revision=head, paths=['app.py']),
                     contract=dict(allowed=['app.py']))
        (self.d / 'state.json').write_text(json.dumps(state), encoding='utf-8')
        name = 'Scope: файлы вне плана'
        cmd = 'py -3 "C:/Example/skills/sdlc-verify/tools/gates/scope.py" outside . "$SLUG" "$PATCH"'
        self.contract({'SLUG': 'slug', 'PATCH': 'chunk_patch'}, cmd)
        (self.root / '.sdlc/gates.md').write_text(f'| {name} | да | этап 6 | `{cmd}` |', encoding='utf-8')

        def run(mode, *args):
            return self.tool('attempt-evidence.py', mode, self.root, self.d.name, 1, 1, *args)
        for result in (run('write', '--tests-cmd', 'git --version'), run('verify'),
                       run('run-gate', '--gate', name)):
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        patch = self.d / 'chunk-1-attempt-1-chunk.patch'
        self.git('apply', '--reverse', '--check', str(patch))
        original = patch.read_bytes()
        patch.write_bytes(b'')
        self.assertNotEqual(run('verify').returncode, 0)
        patch.write_bytes(original)
        (self.root / 'app.py').write_bytes(b'changed')
        self.assertNotEqual(run('run-gate', '--gate', name).returncode, 0)
        self.git('restore', 'app.py')
        self.git('commit', '--allow-empty', '-qm', 'Чужая редакция')
        self.assertNotEqual(run('verify').returncode, 0)
        state['candidate']['revision'] = self.git('rev-parse', 'HEAD').stdout.strip()
        (self.d / 'state.json').write_text(json.dumps(state), encoding='utf-8')
        self.assertNotEqual(run('run-gate', '--gate', name).returncode, 0)

    def test_runner_attempt_identity_requires_supported_version_and_patch(self):
        patch = self.d / 'chunk-1-attempt-1-diff.patch'
        patch.write_bytes(b'patch')
        digest = gate_evidence.snapshot_base.digest(patch.read_bytes())
        evidence = self.d / 'chunk-1-attempt-1-evidence.json'
        record = dict(tool='sdlc-runner', version=2, chunk=1, attempt=1, slug=self.d.name,
                      tests_changed_tree=False, diff_sha256=digest, pre_test_diff_sha256=digest,
                      tests_sha256='0' * 64, base_sha='a' * 40)
        def identity(changes):
            evidence.write_text(json.dumps({**record, **changes}), encoding='utf-8')
            return gate_evidence.identity(self.d, 1, 1, 'lint', 'lint')
        self.assertEqual(identity({})['patch_sha256'], digest)
        for changes in [dict(tool='unknown'), dict(version=1), dict(version=3), dict(chunk=2),
                        dict(attempt=2), dict(slug='other'), dict(tests_sha256=None), dict(diff_sha256='0' * 64)]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                identity(changes)

    def contract(self, inputs, command='git --version'):
        (self.root / '.sdlc/gate-context.json').write_text(json.dumps({
            'version': 1, 'commands': [{'command': command, 'inputs': inputs}]}), encoding='utf-8')

    def test_separate_copy_uses_both_gate_files_from_the_approved_source(self):
        old = 'outdated-tool --patch "$PATCH"'
        current = 'git --version "$PATCH"'
        config = self.root / '.sdlc'
        header = '| Гейт | Вкл | Где отчитывается | Чем реализован |\n|---|---|---|---|\n'
        rows = [f'| {name} | да | этап 6 | `{old}` |' for name in common.MANDATORY_GATES]
        (config / 'gates.md').write_text(header + '\n'.join(rows), encoding='utf-8')
        self.contract({'PATCH': 'chunk_patch'}, old)
        self.git('add', '-f', '.sdlc/gates.md', '.sdlc/gate-context.json')
        self.git('commit', '-qm', 'Исходный набор гейтов')
        tree = self.root / 'linked'
        self.git('clone', '--quiet', '--no-hardlinks', '.', str(tree))
        target = tree / '.sdlc'
        (config / 'gates.md').write_text(header + '\n'.join(rows).replace(old, current), encoding='utf-8')
        self.contract({'PATCH': 'chunk_patch'}, current)

        def preflight():
            return self.tool('gates-preflight.py', tree, '--gate-source', self.root, '--json')

        drift = preflight()
        self.assertEqual(drift.returncode, 1)
        self.assertEqual([row['status'] for row in json.loads(drift.stdout)['rows']], ['drift', 'drift'])
        shutil.copyfile(config / 'gates.md', target / 'gates.md')
        partial = preflight()
        self.assertEqual(partial.returncode, 1)
        self.assertIn('gate-context.json', json.loads(partial.stdout)['rows'][0]['detail'])
        self.assertEqual(json.loads((target / 'gate-context.json').read_text('utf-8'))['commands'][0]['command'], old)
        shutil.copyfile(config / 'gate-context.json', target / 'gate-context.json')
        complete = preflight()
        self.assertEqual(complete.returncode, 0, complete.stdout + complete.stderr)
        self.assertTrue(all(row['status'] == 'ok' for row in json.loads(complete.stdout)['rows']))

    def test_worktree_without_optional_context_rejects_a_stale_local_copy(self):
        target = self.root / 'linked'
        config = target / '.sdlc'
        config.mkdir(parents=True)
        shutil.copyfile(self.root / '.sdlc/gates.md', config / 'gates.md')
        command = ('gates-preflight.py', target, '--gate-source', self.root, '--json')
        regular = self.tool('gates-preflight.py', target, '--json')
        matched = self.tool(*command)
        self.assertEqual((matched.returncode, matched.stdout), (regular.returncode, regular.stdout))
        stale = config / 'gate-context.json'
        stale.write_text('{"version":1,"commands":[]}', encoding='utf-8')
        result = self.tool(*command)
        self.assertEqual(result.returncode, 1)
        self.assertIn('gate-context.json', json.loads(result.stdout)['rows'][0]['detail'])
        self.assertTrue(stale.is_file())

    def test_context_comes_from_explicit_values(self):
        self.contract({'TASK': 'slug', 'PATCH': 'patch', 'LAYER': 'layer'})
        (self.d / 'chunk-2-attempt-3-diff.patch').write_text('патч', encoding='utf-8')
        value = gate_context(self.root, self.d, 'git --version', 2, 3, 'unit')
        self.assertEqual(value['TASK'], 'T-1')
        self.assertEqual(value['PATCH'], str(self.d / 'chunk-2-attempt-3-diff.patch'))
        self.assertEqual(value['LAYER'], 'unit')

    def test_missing_layer_does_not_create_attempt(self):
        self.contract({'LAYER': 'layer'})
        self.plan.write_text(self.plan.read_text(encoding='utf-8').replace('snapshot', 'git'), encoding='utf-8')
        result = self.tool('attempt-evidence.py', 'write', self.root, 'T-1', 1, 1)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('отсутствует подтверждённый вход layer', result.stdout)
        self.assertEqual(list(self.d.glob('chunk-*-attempt-*')), [])

    def test_unknown_source_and_missing_patch_are_configuration_errors(self):
        for inputs in ({'VALUE': 'guess'}, {'PATCH': 'patch'}):
            self.contract(inputs)
            with self.assertRaises(ValueError):
                gate_context(self.root, self.d, 'git --version')

    def test_verify_gate_receives_values_and_preflight_does_not_run_it(self):
        script = self.root / 'check.py'
        script.write_text("import os\nfrom pathlib import Path\n"
                          "assert os.environ['TASK'] == 'T-1'\n"
                          "assert os.environ['LAYER'] == 'integration'\n"
                          "Path('executed.txt').write_text(os.environ['PATCH'])\n", encoding='utf-8')
        command = 'python check.py'
        self.contract({'TASK': 'slug', 'PATCH': 'patch', 'LAYER': 'layer'}, command)
        (self.d / 'chunk-2-attempt-4-diff.patch').write_text('патч', encoding='utf-8')
        args = (self.root, 'T-1', 2, 4, '--command', command, '--layer', 'integration')
        result = self.tool('attempt-evidence.py', 'preflight', *args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.root / 'executed.txt').exists())
        result = self.tool('attempt-evidence.py', 'run-gate', *args)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / 'executed.txt').exists())

    def test_verify_rejects_missing_patch_and_invalid_attempt(self):
        self.contract({'PATCH': 'patch'})
        for n, k in ((1, 1), ('../escape', 1), (1, '0')):
            with self.assertRaises(ValueError):
                gate_context(self.root, self.d, 'git --version', n, k)

    def test_chunk_patch_is_fixed_to_safe_attempt_path(self):
        self.contract({'PATCH': 'chunk_patch'})
        for n, k in ((1, 1), ('../escape', 1), (1, '0')):
            with self.assertRaises(ValueError):
                gate_context(self.root, self.d, 'git --version', n, k)
        patch = self.d / 'chunk-2-attempt-3-chunk.patch'
        patch.write_text('патч', encoding='utf-8')
        self.assertEqual(gate_context(self.root, self.d, 'git --version', 2, 3)['PATCH'], str(patch))
        for name in gate_evidence.PATCH_GATES:
            context = gate_evidence.configured_context(self.root, self.d, name, 'git --version', 2, 3, None)
            self.assertEqual(context['PATCH'], str(patch))
        self.contract({'PATCH': 'patch'})
        (self.d / 'chunk-2-attempt-3-diff.patch').write_text('полный патч', encoding='utf-8')
        for name in gate_evidence.PATCH_GATES:
            with self.assertRaisesRegex(ValueError, 'chunk_patch'):
                gate_evidence.configured_context(self.root, self.d, name, 'git --version', 2, 3, None)
        self.contract({'PATCH': 'chunk_patch'})
        outside = self.root / 'outside.patch'
        outside.write_text('вне витка', encoding='utf-8')
        patch.unlink()
        try:
            patch.symlink_to(outside)
        except OSError:
            self.skipTest('Среда не разрешает файловые ссылки')
        with self.assertRaisesRegex(ValueError, 'выходит за каталог'):
            gate_context(self.root, self.d, 'git --version', 2, 3)

    def test_gate_preflight_and_run_gate_share_chunk_patch_contract(self):
        scope = 'Scope: файлы вне плана'
        command = 'git --version scope'
        rows = ['| Гейт | Вкл | Где отчитывается | Чем реализован |', '|---|---|---|---|']
        rows.extend(f'| {name} | да | этап 6 | `{command if name == scope else "git --version"}` |'
                    for name in common.MANDATORY_GATES)
        gates = self.root / '.sdlc/gates.md'
        gates.write_text('\n'.join(rows), encoding='utf-8')
        self.contract({'PATCH': 'patch'}, command)
        preflight = self.tool('gates-preflight.py', self.root, '--json')
        result = json.loads(preflight.stdout)
        scope_row = next(row for row in result['rows'] if row['gate'] == scope)
        self.assertEqual(preflight.returncode, 1)
        self.assertEqual(scope_row['status'], 'invalid-command')
        self.assertIn('chunk_patch', scope_row['detail'])

        self.contract({'PATCH': 'chunk_patch', 'UNKNOWN': 'stale_patch'}, command)
        preflight = self.tool('gates-preflight.py', self.root, '--json')
        scope_row = next(row for row in json.loads(preflight.stdout)['rows'] if row['gate'] == scope)
        self.assertEqual(scope_row['status'], 'invalid-command')
        self.assertIn('неизвестный вход', scope_row['detail'])

        self.contract({'PATCH': 'chunk_patch'}, command)
        fixed = command + ' .sdlc/T-1/chunk-2-attempt-3-review.patch'
        gates.write_text(gates.read_text(encoding='utf-8').replace(command, fixed), encoding='utf-8')
        self.contract({'PATCH': 'chunk_patch'}, fixed)
        preflight = self.tool('gates-preflight.py', self.root, '--json')
        result = json.loads(preflight.stdout)
        scope_row = next(row for row in result['rows'] if row['gate'] == scope)
        self.assertEqual(scope_row['status'], 'invalid-command')
        self.assertIn('фиксированный путь', scope_row['detail'])

        case_fixed = command + ' .sdlc/T-1/chunk-2-attempt-3-review.PATCH'
        self.contract({'PATCH': 'chunk_patch'}, case_fixed)
        with self.assertRaisesRegex(ValueError, 'фиксированный'):
            gate_evidence.configured_context(self.root, self.d, scope, case_fixed, 2, 3, None)

        gates.write_text('\n'.join(rows), encoding='utf-8')
        self.contract({'PATCH': 'chunk_patch'}, command)
        preflight = self.tool('gates-preflight.py', self.root, '--json')
        result = json.loads(preflight.stdout)
        self.assertEqual(next(row for row in result['rows'] if row['gate'] == scope)['status'], 'ok')
        checked = self.tool('attempt-evidence.py', 'preflight', self.root, 'T-1', 2, 3,
                            '--gate', scope, '--phase', 'chunk')
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertEqual(json.loads(checked.stdout)['inputs']['PATCH'],
                         str(self.d / 'chunk-2-attempt-3-chunk.patch'))

        self.contract({'PATCH': 'patch'}, command)
        (self.d / 'chunk-2-attempt-3-diff.patch').write_text('патч', encoding='utf-8')
        failed = self.tool('attempt-evidence.py', 'run-gate', self.root, 'T-1', 2, 3, '--gate', scope)
        self.assertEqual(failed.returncode, 1)
        self.assertIn('chunk_patch', failed.stdout)
        self.assertFalse(list(self.d.glob('.chunk-2-gate-runs/**/receipt.json')))

    def test_preflight_validates_inputs_for_every_named_gate(self):
        scope = 'Scope: файлы вне плана'
        tests = 'Тесты'
        scope_command = 'git --version scope'
        tests_command = 'git --version tests'
        rows = ['| Гейт | Вкл | Где отчитывается | Чем реализован |', '|---|---|---|---|']
        rows.extend(f'| {name} | да | этап 6 | `{scope_command if name == scope else tests_command if name == tests else "git --version"}` |'
                    for name in common.MANDATORY_GATES)
        (self.root / '.sdlc/gates.md').write_text('\n'.join(rows), encoding='utf-8')
        contract = {'version': 1, 'commands': [
            {'command': scope_command, 'inputs': {'PATCH': 'chunk_patch'}},
            {'command': tests_command, 'inputs': {'UNKNOWN': 'stale_patch'}},
        ]}
        (self.root / '.sdlc/gate-context.json').write_text(json.dumps(contract), encoding='utf-8')

        preflight = self.tool('gates-preflight.py', self.root, '--json')
        result = json.loads(preflight.stdout)
        tests_row = next(row for row in result['rows'] if row['gate'] == tests)
        self.assertEqual(preflight.returncode, 1)
        self.assertEqual(tests_row['status'], 'invalid-command')
        self.assertIn('неизвестный вход', tests_row['detail'])

    def test_gate_context_bom_is_accepted_by_preflight_and_runtime(self):
        scope = 'Scope: файлы вне плана'
        command = 'git --version scope'
        rows = ['| Гейт | Вкл | Где отчитывается | Чем реализован |', '|---|---|---|---|']
        rows.extend(f'| {name} | да | этап 6 | `{command if name == scope else "git --version"}` |'
                    for name in common.MANDATORY_GATES)
        (self.root / '.sdlc/gates.md').write_text('\n'.join(rows), encoding='utf-8')
        contract = {'version': 1, 'commands': [
            {'command': command, 'inputs': {'PATCH': 'chunk_patch'}},
        ]}
        path = self.root / '.sdlc/gate-context.json'
        path.write_bytes(b'\xef\xbb\xbf' + json.dumps(contract).encode('utf-8'))

        preflight = self.tool('gates-preflight.py', self.root, '--json')
        scope_row = next(row for row in json.loads(preflight.stdout)['rows'] if row['gate'] == scope)
        self.assertEqual(scope_row['status'], 'ok')
        patch = self.d / 'chunk-2-attempt-3-chunk.patch'
        patch.write_text('patch', encoding='utf-8')
        runtime = gate_evidence.configured_context(self.root, self.d, scope, command, 2, 3, None)
        self.assertEqual(runtime['PATCH'], str(patch))

        for encoding in ('utf-16', 'utf-32'):
            path.write_bytes(json.dumps(contract).encode(encoding))
            preflight = self.tool('gates-preflight.py', self.root, '--json')
            scope_row = next(row for row in json.loads(preflight.stdout)['rows'] if row['gate'] == scope)
            self.assertEqual(scope_row['status'], 'invalid-command')
            with self.assertRaises(UnicodeDecodeError):
                gate_evidence.configured_context(self.root, self.d, scope, command, 2, 3, None)

    def test_text_preflight_shows_invalid_command_detail(self):
        scope = 'Scope: файлы вне плана'
        command = 'git --version scope'
        rows = ['| Гейт | Вкл | Где отчитывается | Чем реализован |', '|---|---|---|---|']
        rows.extend(f'| {name} | да | этап 6 | `{command if name == scope else "git --version"}` |'
                    for name in common.MANDATORY_GATES)
        (self.root / '.sdlc/gates.md').write_text('\n'.join(rows), encoding='utf-8')
        contract = {'version': 1, 'commands': [
            {'command': command, 'inputs': {'PATCH': 'patch'}},
        ]}
        (self.root / '.sdlc/gate-context.json').write_text(json.dumps(contract), encoding='utf-8')

        result = self.tool('gates-preflight.py', self.root)
        self.assertEqual(result.returncode, 1)
        self.assertIn('chunk_patch', result.stdout)

    def test_named_tests_gate_distinguishes_reused_and_fresh_report(self):
        reports = self.root / 'reports'
        reports.mkdir()
        report = reports / 'check.xml'
        report.write_text('предыдущий отчёт', encoding='utf-8')
        command = 'git --version'
        (self.d.parent / 'test-results.json').write_text(json.dumps({
            'version': 1, 'command': command, 'directory': 'reports',
            'suffix': '.xml', 'minimum_results': 1}), encoding='utf-8')
        identity = {'base': 'base', 'patch_sha256': 'patch'}
        with patch.object(gate_evidence, 'identity', return_value=identity):
            def run():
                return gate_evidence.run(self.root, self.d, 1, 1, 'Тесты', command, {}, None,
                                         lambda: ('base', 'patch'))

            with patch.object(gate_evidence, 'run_shell', return_value=(0, 'OK')):
                code, _, _ = run()
            self.assertNotEqual(code, 0)

        def fresh(*args, **kwargs):
            report.write_text('новый отчёт', encoding='utf-8')
            return 0, 'OK'

        with patch.object(gate_evidence, 'identity', return_value={'base': 'base', 'patch_sha256': 'patch'}), \
             patch.object(gate_evidence, 'run_shell', side_effect=fresh):
            code, _, receipt = run()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(receipt.read_bytes())['test_results']['fresh'], ['check.xml'])


if __name__ == '__main__':
    unittest.main()
