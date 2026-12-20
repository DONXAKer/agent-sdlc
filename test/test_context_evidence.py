"""Свидетельства долга и программная готовность chunk: положительные и отрицательные контроли."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test import test_snapshot_base as fixtures
import chunk_preconditions
import sdlc_common
import gate_evidence


class ContextEvidenceTests(unittest.TestCase):
    setUp = fixtures.SnapshotTests.setUp
    git = fixtures.SnapshotTests.git
    tool = fixtures.SnapshotTests.tool
    snapshot = fixtures.SnapshotTests.snapshot
    write = fixtures.SnapshotTests.write

    def prepare(self, n=1, env=None):
        journal = self.d / f'chunk-{n}-journal.md'
        if not journal.exists():
            journal.write_text('**Подтвердил:** Оператор\n## Попытки\n', encoding='utf-8')
        locator = self.d / f'locator-{n}.md'
        locator.write_text('Точка правки: app.py, answer.\n', encoding='utf-8')
        return self.tool('attempt-evidence.py', 'prepare', self.root, 'T-1', n, '--locator', locator.name, env=env)

    def test_prepare_in_selected_worktree(self):
        primary = self.root
        with tempfile.TemporaryDirectory() as temp:
            checkout = Path(temp) / 'selected'
            self.git('worktree', 'add', '-b', 'sdlc/selected', str(checkout))
            shutil.copytree(primary / '.sdlc', checkout / '.sdlc')
            self.root = checkout
            self.d = checkout / '.sdlc/T-1'
            self.plan = self.d / 'plan.md'
            self.plan.write_text('<!-- sdlc-template: plan v7 -->\n' + self.plan.read_text(encoding='utf-8'),
                                 encoding='utf-8')
            intent = self.d / 'intent.md'
            intent.write_text('- **Ветка витка:** sdlc/selected\n' + intent.read_text(encoding='utf-8'),
                              encoding='utf-8')
            self.snapshot()
            receipt = chunk_preconditions.receipt_path(self.d, 1)
            self.git('switch', '-c', 'sdlc/other')
            denied = self.prepare()
            self.assertIn('ветку задачи', denied.stdout + denied.stderr)
            self.assertFalse(receipt.exists())
            self.git('switch', 'sdlc/selected')
            result = self.prepare()
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            original = receipt.read_bytes()
            self.assertEqual(json.loads(original)['worktree_root'], str(checkout.resolve()))
            self.assertEqual(chunk_preconditions.errors(checkout, self.d, 1), [])
            self.assertNotEqual(self.prepare().returncode, 0)
            self.assertEqual(receipt.read_bytes(), original)
            self.assertFalse(chunk_preconditions.receipt_path(primary / '.sdlc/T-1', 1).exists())
            (self.d / '.chunk-1-baseline.json').write_bytes(b'{}')
            self.assertTrue(chunk_preconditions.errors(checkout, self.d, 1))

    def test_prepare_checks_approval_and_planned_size_before_receipt(self):
        self.snapshot()
        plan = self.plan.read_text(encoding='utf-8')
        expanded = plan + ''.join(f'| file-{i}.py | [new] создать |\n' for i in range(8))
        for invalid in (plan.replace('Оператор · 2026-11-09', 'ожидается решение'), expanded,
                        expanded + '\nПочему этот chunk больше ориентира: нет\n'):
            self.plan.write_text(invalid, encoding='utf-8')
            self.assertEqual(self.prepare().returncode, 1)
            self.assertFalse(chunk_preconditions.receipt_path(self.d, 1).exists())
        self.plan.write_text(expanded + '\nПочему этот chunk больше ориентира: общий контракт.\n', encoding='utf-8')
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_prepare_deferred_claims_do_not_waive_chunk_size(self):
        """Перенос пунктов в следующий chunk не уменьшает этот (урок lesson-1 A3 #117).

        Раньше prepare пропускал превышение по наличию строки «Уходит следующим
        chunk'ам … claim-N», тогда как flow-verdict на Verify мерил фактический
        патч и падал. Одно правило не может иметь два разных условия.
        """
        self.snapshot()
        plan = self.plan.read_text(encoding='utf-8')
        expanded = plan + ''.join(f'| file-{i}.py | [new] создать |\n' for i in range(8))
        deferred = expanded + "- **Уходит следующим chunk'ам:** claim-1, chunk 2\n"
        self.plan.write_text(deferred, encoding='utf-8')
        result = self.prepare()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertFalse(chunk_preconditions.receipt_path(self.d, 1).exists())
        self.assertIn('размера не уменьшает', result.stdout + result.stderr)
        self.plan.write_text(deferred + '\nПочему этот chunk больше ориентира: общий контракт.\n',
                             encoding='utf-8')
        result = self.prepare()
        self.assertEqual(result.returncode, 1)
        self.assertIn('Назначь пути', result.stdout + result.stderr)

    def test_prepare_reports_conflicting_operations_for_missing_path(self):
        self.snapshot()
        plan = self.plan.read_text(encoding='utf-8') + '| future.py | [new] создать |\n'
        self.plan.write_text(plan + '| future.py | [edit] изменить |\n', encoding='utf-8')
        result = self.prepare()
        self.assertEqual(result.returncode, 1)
        self.assertIn('Конфликт строк плана', result.stdout)
        self.assertFalse(chunk_preconditions.receipt_path(self.d, 1).exists())
        self.plan.write_text(plan, encoding='utf-8')
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_early_receipt_accepts_git_and_dirty_snapshot(self):
        for kind in ('git', 'snapshot'):
            with self.subTest(kind=kind):
                self.setUp()
                if kind == 'git':
                    self.plan.write_text(self.plan.read_text(encoding='utf-8').replace('snapshot', 'git'), encoding='utf-8')
                else:
                    (self.root / 'app.py').write_bytes(b'answer = 10\r\n')
                    self.snapshot()
                result = self.prepare()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                (self.root / 'app.py').write_bytes(b'answer = 20\r\n')
                self.write()
                rec = json.loads((self.d / 'chunk-1-attempt-1-evidence.json').read_text(encoding='utf-8'))
                self.assertEqual(rec['preconditions']['errors'], [])
                self.assertEqual(chunk_preconditions.errors(self.root, self.d, 1, rec['preconditions']['receipt_sha256']), [])

    def test_write_rejects_stale_prepare_before_running_tests(self):
        self.snapshot()
        self.assertEqual(self.prepare().returncode, 0)
        plan = self.plan.read_text(encoding='utf-8')
        self.plan.write_text(plan + '\nchanged\n', encoding='utf-8')
        marker = self.root / 'test-ran'
        command = 'echo ran > test-ran'
        before = {path.name: path.read_bytes() for path in self.d.iterdir() if path.is_file()}

        result = self.tool('attempt-evidence.py', 'write', self.root, 'T-1', 1, 1, '--tests-cmd', command)

        self.assertFalse(marker.exists())
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('База или план изменились после квитанции', result.stdout + result.stderr)
        after = {path.name: path.read_bytes() for path in self.d.iterdir()
                 if path.is_file() and path.name != '.chunk-1-attempt-1.lock'}
        self.assertEqual(after, before)

        self.plan.write_text(plan, encoding='utf-8')
        self.write(extra=('--tests-cmd', command))
        self.assertTrue(marker.exists())
        evidence = json.loads((self.d / 'chunk-1-attempt-1-evidence.json').read_text(encoding='utf-8'))
        self.assertEqual(evidence['preconditions']['errors'], [])

    def test_write_records_prepare_drift_during_tests(self):
        self.snapshot()
        self.assertEqual(self.prepare().returncode, 0)

        self.write(extra=('--tests-cmd', 'echo changed >> .sdlc/T-1/plan.md'))

        evidence = json.loads((self.d / 'chunk-1-attempt-1-evidence.json').read_text(encoding='utf-8'))
        self.assertIn('База или план изменились после квитанции', evidence['preconditions']['errors'])

    def test_scope_snapshot_uses_chunk_patch_and_verifies_its_evidence(self):
        self.snapshot()
        self.assertEqual(self.prepare().returncode, 0)
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        self.write()
        patch = self.d / 'chunk-1-attempt-1-chunk.patch'
        self.assertTrue(patch.is_file())

        command = 'python3 tools/gates/scope.py outside . "$FIXTURE_SDLC_CHUNK_PATCH"'
        (self.root / '.sdlc/gate-context.json').write_text(json.dumps({
            'version': 1, 'commands': [{'command': command,
                                        'inputs': {'FIXTURE_SDLC_CHUNK_PATCH': 'chunk_patch'}}]}),
            encoding='utf-8')
        context = gate_evidence.configured_context(
            self.root, self.d, 'Scope: файлы вне плана', command, 1, 1, None)
        self.assertEqual(context['FIXTURE_SDLC_CHUNK_PATCH'], str(patch))
        for name in gate_evidence.PATCH_GATES:
            identity = gate_evidence.identity(self.d, 1, 1, name, command)
            self.assertEqual(identity['chunk_patch_sha256'], fixtures.snapshot_base.digest(patch.read_bytes()))
        result = self.tool('gates/scope.py', 'outside', self.root, 'T-1', patch)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        evidence_path = self.d / 'chunk-1-attempt-1-evidence.json'
        evidence = json.loads(evidence_path.read_text(encoding='utf-8'))
        evidence['chunk_diff']['sha256'] = '0' * 64
        evidence_path.write_text(json.dumps(evidence), encoding='utf-8')
        for name in gate_evidence.PATCH_GATES:
            with self.assertRaisesRegex(ValueError, 'SHA-256 chunk patch'):
                gate_evidence.identity(self.d, 1, 1, name, command)
        result = self.tool('gates/scope.py', 'outside', self.root, 'T-1', patch)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        evidence['chunk_diff']['sha256'] = fixtures.snapshot_base.digest(patch.read_bytes())
        evidence['chunk_diff']['path'] = '../outside.patch'
        evidence_path.write_text(json.dumps(evidence), encoding='utf-8')
        result = self.tool('gates/scope.py', 'outside', self.root, 'T-1', patch)
        self.assertEqual(result.returncode, 1)
        patch.rename(self.d / 'missing-chunk.patch')
        result = self.tool('gates/scope.py', 'outside', self.root, 'T-1', patch)
        self.assertNotEqual(result.returncode, 0)

    def test_scaffold_uses_only_latest_matching_gate_receipt(self):
        name = 'Контроль результата'
        command = f'"{Path(sys.executable).as_posix()}" gate.py'
        (self.root / 'gate.py').write_text(
            "import json\nfrom pathlib import Path\n"
            "status, code, name = json.loads(Path('.sdlc/control.json').read_bytes())\n"
            "print(json.dumps(dict(gate=name, status='pass') if status == 'partial' else "
            "dict(gate=name, status=status, evidence=[], detail='OK', missing_tool=None)))\n"
            "raise SystemExit(code)\n", encoding='utf-8')
        (self.d.parent / 'gates.md').write_text(
            f'| Гейт | Вкл | Где отчитывается | Чем реализован |\n|---|---|---|---|\n'
            f'| {name} | да | этап 6 | `{command}` |\n', encoding='utf-8')
        self.snapshot()
        self.write(extra=('--tests-cmd', 'git --version'))

        def report():
            result = self.tool('scaffold.py', self.root, 'verification-report', 'T-1',
                               '--chunk', 1, '--attempt', 1, '--force')
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return (self.d / 'verification-report-1-attempt-1.md').read_text(encoding='utf-8')

        blank = f'| {name} | ‹✅/❌/⏭› |'
        self.assertIn(blank, report())
        for status, code, label, expected in [('pass', 0, name, '✅'), ('fail', 1, name, '❌'),
                                               ('skip', 3, name, '⏭'), ('pass', 1, name, None),
                                               ('pass', 0, 'Чужой гейт', None), ('partial', 0, name, None),
                                               ('pass', 0, name, '✅')]:
            with self.subTest(status=status, code=code, label=label):
                (self.d.parent / 'control.json').write_text(json.dumps([status, code, label]), encoding='utf-8')
                ran = self.tool('attempt-evidence.py', 'run-gate', self.root, 'T-1', 1, 1, '--gate', name)
                self.assertEqual(ran.returncode, code, ran.stdout + ran.stderr)
                text = report()
                if expected is None:
                    self.assertIn(blank, text)
                else:
                    self.assertIn(f'| {name} | {expected} | `{command}` · код {code}', text)
                    self.assertIn('/receipt.json`', text)
                    self.assertIn('/output.txt`', text)
                if label != name or status == 'partial':
                    self.assertTrue(gate_evidence.errors(self.root, self.d, 1, 1, name))
        latest = sorted(self.d.glob('.chunk-1-gate-runs/attempt-1/*/run-*/output.txt'))[-1]
        latest.write_bytes(b'changed')
        self.assertIn(blank, report())

    def test_scaffold_report_prefers_latest_receipt_after_forced_rewrite(self):
        """#196: fail старше, pass новее (после write --force) — отчёт берёт последнюю квитанцию.

        Статус строки, код возврата и путь берутся из квитанции с максимальным временем
        прогона (имя run-* несёт time_ns), а не из первой (исторической, failed). Прежняя
        квитанция остаётся в каталоге, но не определяет статус строки. Полевое воспроизведение
        наблюдалось на устаревшей vendored-копии инструментов (дрейф версий, см. #194).
        """
        name = 'Сверка тестов с claims'
        command = f'"{Path(sys.executable).as_posix()}" gate.py'
        (self.root / 'gate.py').write_text(
            "import json\nfrom pathlib import Path\n"
            "ok = 'fixed' in Path('app.py').read_text(encoding='utf-8')\n"
            "print(json.dumps(dict(gate='Сверка тестов с claims', status='pass' if ok else 'fail',"
            " evidence=[], detail='OK' if ok else 'тест без claim-id', missing_tool=None)))\n"
            "raise SystemExit(0 if ok else 1)\n", encoding='utf-8')
        (self.d.parent / 'gates.md').write_text(
            '| Гейт | Вкл | Где отчитывается | Чем реализован |\n|---|---|---|---|\n'
            f'| {name} | да | этап 6 | `{command}` |\n', encoding='utf-8')
        self.snapshot()
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        self.write(extra=('--tests-cmd', 'git --version'))
        first = self.tool('attempt-evidence.py', 'run-gate', self.root, 'T-1', 1, 1, '--gate', name)
        self.assertEqual(first.returncode, 1, first.stdout + first.stderr)
        self.assertTrue(gate_evidence.errors(self.root, self.d, 1, 1, name))
        # Исправляем причину и переписываем попытку — патч меняется (write --force).
        (self.root / 'app.py').write_bytes(b'answer = 2  # fixed\r\n')
        forced = self.tool('attempt-evidence.py', 'write', self.root, 'T-1', 1, 1,
                           '--force', '--tests-cmd', 'git --version')
        self.assertEqual(forced.returncode, 0, forced.stdout + forced.stderr)
        second = self.tool('attempt-evidence.py', 'run-gate', self.root, 'T-1', 1, 1, '--gate', name)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        runs = sorted((self.d / '.chunk-1-gate-runs/attempt-1').glob('*/run-*'))
        self.assertEqual(len(runs), 2)  # первая (fail) квитанция сохранена рядом
        # Авторитетная квитанция — последняя (pass); её же читает flow-verdict.
        self.assertEqual(gate_evidence.errors(self.root, self.d, 1, 1, name), [])
        result = self.tool('scaffold.py', self.root, 'verification-report', 'T-1',
                           '--chunk', 1, '--attempt', 1, '--force')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = (self.d / 'verification-report-1-attempt-1.md').read_text(encoding='utf-8')
        self.assertIn(f'| {name} | ✅ | `{command}` · код 0 ·', report)
        self.assertNotIn(f'| {name} | ❌', report)
        self.assertIn(runs[-1].name, report)  # путь указывает на последнюю квитанцию

    def test_preflight_run_gate_receipt_uses_current_chunk_patch(self):
        self.snapshot()
        command = f'"{Path(sys.executable).as_posix()}" check_patch.py'
        script = self.root / 'check_patch.py'
        script.write_text("import hashlib\nimport os\nfrom pathlib import Path\n"
                          "print(hashlib.sha256(Path(os.environ['PATCH']).read_bytes()).hexdigest())\n",
                          encoding='utf-8')
        names = sdlc_common.MANDATORY_GATES
        scope, anti = 'Scope: файлы вне плана', 'Анти-обход тест-гейта'
        commands = {scope: command + ' scope', anti: command + ' anti'}
        contract = {'version': 1, 'commands': [
            {'command': commands[name], 'inputs': {'PATCH': 'chunk_patch'}} for name in (scope, anti)]}
        (self.root / '.sdlc/gate-context.json').write_text(json.dumps(contract), encoding='utf-8')
        gates = ['| Гейт | Вкл | Где отчитывается | Чем реализован |', '|---|---|---|---|']
        gates.extend(f'| {name} | да | этап 6 | `{commands.get(name, "git --version")}` |' for name in names)
        (self.root / '.sdlc/gates.md').write_text('\n'.join(gates), encoding='utf-8')
        self.assertEqual(self.prepare().returncode, 0)
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        self.write()

        checked = self.tool('gates-preflight.py', self.root, '--json')
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        inputs = self.tool('attempt-evidence.py', 'preflight', self.root, 'T-1', 1, 1,
                           '--gate', scope, '--phase', 'verify')
        self.assertEqual(inputs.returncode, 0, inputs.stdout + inputs.stderr)
        patch = self.d / 'chunk-1-attempt-1-chunk.patch'
        self.assertEqual(json.loads(inputs.stdout)['inputs']['PATCH'], str(patch))

        ran = self.tool('attempt-evidence.py', 'run-gate', self.root, 'T-1', 1, 1, '--gate', scope)
        self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
        receipt = next(self.d.glob('.chunk-1-gate-runs/attempt-1/*/run-*/receipt.json'))
        record = json.loads(receipt.read_text(encoding='utf-8'))
        self.assertEqual(record['chunk_patch_sha256'], fixtures.snapshot_base.digest(patch.read_bytes()))
        self.assertEqual(record['context']['PATCH'], patch.name)
        self.assertEqual(ran.stdout.strip(), record['chunk_patch_sha256'])

    def test_test_side_effect_outside_plan_remains_visible_to_scope(self):
        self.snapshot()
        self.assertEqual(self.prepare().returncode, 0)
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        self.write(extra=('--tests-cmd', "printf 'report\\n' > unexpected.json"))
        evidence = json.loads((self.d / 'chunk-1-attempt-1-evidence.json').read_text(encoding='utf-8'))
        self.assertTrue(evidence['tests_changed_tree'])
        patch = self.d / 'chunk-1-attempt-1-chunk.patch'
        self.assertIn('unexpected.json', patch.read_text(encoding='utf-8'))
        result = self.tool('gates/scope.py', 'outside', self.root, 'T-1', patch)
        self.assertEqual(result.returncode, 1)
        self.assertIn('unexpected.json', result.stdout)
        verified = self.tool('attempt-evidence.py', 'verify', self.root, 'T-1', '1', '1')
        self.assertEqual(verified.returncode, 1, verified.stdout + verified.stderr)
        result = json.loads(verified.stdout)
        self.assertTrue(result['diff_matches_tree'])
        self.assertFalse(result['tests_match_patch'])

    def test_late_prepare_rejects_changed_paths_and_preserves_deviation(self):
        self.snapshot()
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        result = self.prepare()
        self.assertEqual(result.returncode, 1)
        self.assertIn('порядок не доказан', result.stdout)
        journal = self.d / 'chunk-1-journal.md'
        journal.write_text('**Подтвердил:** Оператор\nОтклонение: locator вызван после правок.\n', encoding='utf-8')
        self.write()
        result = self.tool('flow-verdict.py', '--at', 'verify', self.root, 'T-1')
        self.assertEqual(result.returncode, 1)
        self.assertIn('Нет программной квитанции', result.stdout)
        self.assertIn('Отклонение:', journal.read_text(encoding='utf-8'))
        self.assertEqual(self.prepare().returncode, 1)

    def test_receipt_detects_changed_locator_baseline_plan_and_pin(self):
        self.snapshot()
        self.assertEqual(self.prepare().returncode, 0)
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        self.write()
        rec = json.loads((self.d / 'chunk-1-attempt-1-evidence.json').read_text(encoding='utf-8'))
        for path in (self.d / 'locator-1.md', self.d / '.chunk-1-baseline.json', self.plan,
                     chunk_preconditions.receipt_path(self.d, 1)):
            before = path.read_bytes()
            path.write_bytes(before + b' ')
            self.assertTrue(chunk_preconditions.errors(self.root, self.d, 1, rec['preconditions']['receipt_sha256']), path.name)
            path.write_bytes(before)

    def test_claim_2_locator_restore_preserves_receipt(self):
        self.snapshot()
        self.assertEqual(self.prepare().returncode, 0)
        locator = self.d / 'locator-1.md'
        original_locator = locator.read_bytes()
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        self.write()

        receipt = chunk_preconditions.receipt_path(self.d, 1)
        evidence = self.d / 'chunk-1-attempt-1-evidence.json'
        original_receipt = receipt.read_bytes()
        original_evidence = evidence.read_bytes()
        rec = json.loads(original_evidence)

        locator.write_bytes(original_locator + b'Late evidence.\n')
        errors = chunk_preconditions.errors(
            self.root, self.d, 1, rec['preconditions']['receipt_sha256'])
        self.assertIn('Отчёт locator изменился после квитанции', errors)

        locator.write_bytes(original_locator)
        self.assertEqual(
            chunk_preconditions.errors(self.root, self.d, 1, rec['preconditions']['receipt_sha256']), [])
        self.assertEqual(receipt.read_bytes(), original_receipt)
        self.assertEqual(evidence.read_bytes(), original_evidence)

    def test_claim_3_changed_locator_stays_blocked(self):
        self.snapshot()
        self.assertEqual(self.prepare().returncode, 0)
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        self.write()

        locator = self.d / 'locator-1.md'
        receipt = chunk_preconditions.receipt_path(self.d, 1)
        evidence = self.d / 'chunk-1-attempt-1-evidence.json'
        original_receipt = receipt.read_bytes()
        original_evidence = evidence.read_bytes()
        rec = json.loads(original_evidence)
        locator.write_bytes(locator.read_bytes() + b'Unresolved drift.\n')

        errors = chunk_preconditions.errors(
            self.root, self.d, 1, rec['preconditions']['receipt_sha256'])
        self.assertIn('Отчёт locator изменился после квитанции', errors)
        self.assertEqual(receipt.read_bytes(), original_receipt)
        self.assertEqual(evidence.read_bytes(), original_evidence)

    def test_next_chunk_requires_unchanged_previous_evidence(self):
        self.snapshot()
        self.assertEqual(self.prepare().returncode, 0)
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        self.write()
        (self.root / 'app.py').write_bytes(b'answer = 3\r\n')
        self.assertEqual(self.prepare(2).returncode, 1)
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        result = self.prepare(2)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_git_diff_preferences_cannot_hide_late_preparation(self):
        self.plan.write_text(self.plan.read_text(encoding='utf-8').replace('snapshot', 'git'), encoding='utf-8')
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        (self.d / 'locator.md').write_text('Точка правки: app.py.\n', encoding='utf-8')
        (self.d / 'chunk-1-journal.md').write_text('**Подтвердил:** Оператор\n', encoding='utf-8')
        env = dict(os.environ, GIT_CONFIG_COUNT='1', GIT_CONFIG_KEY_0='diff.noprefix', GIT_CONFIG_VALUE_0='true')
        result = self.tool('attempt-evidence.py', 'prepare', self.root, 'T-1', 1, '--locator', 'locator.md', env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn('порядок не доказан', result.stdout)

    def test_approved_next_plan_preserves_historical_receipt(self):
        self.snapshot()
        self.assertEqual(self.prepare().returncode, 0)
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        self.write()
        previous = json.loads((self.d / 'chunk-1-attempt-1-evidence.json').read_text(encoding='utf-8'))
        self.plan.write_text(self.plan.read_text(encoding='utf-8') +
                             '\n- **Одобрение:** Оператор · 2026-11-09\nНовая согласованная редакция.\n', encoding='utf-8')
        result = self.prepare(2)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(chunk_preconditions.errors(self.root, self.d, 1))
        self.assertEqual(chunk_preconditions.errors(self.root, self.d, 1,
                         previous['preconditions']['receipt_sha256'], historical=True), [])
        self.assertEqual(chunk_preconditions.errors(self.root, self.d, 2), [])
        verified = self.tool('attempt-evidence.py', 'verify', self.root, 'T-1', 1, 1)
        self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
        archived = self.d / '.chunk-1-plan.md'
        archived.write_bytes(archived.read_bytes() + b' ')
        self.assertTrue(chunk_preconditions.errors(self.root, self.d, 1, historical=True))

    def test_two_git_chunks_use_same_diff_format_under_preferences(self):
        self.plan.write_text(self.plan.read_text(encoding='utf-8').replace('snapshot', 'git'), encoding='utf-8')
        env = dict(os.environ, GIT_CONFIG_COUNT='1', GIT_CONFIG_KEY_0='diff.noprefix', GIT_CONFIG_VALUE_0='true')
        self.assertEqual(self.prepare(env=env).returncode, 0)
        (self.root / 'app.py').write_bytes(b'answer = 2\r\n')
        result = self.tool('attempt-evidence.py', 'write', self.root, 'T-1', 1, 1, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.tool('attempt-evidence.py', 'verify', self.root, 'T-1', 1, 1, env=env).returncode, 0)
        result = self.prepare(2, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_staged_rename_cannot_hide_late_preparation(self):
        self.plan.write_text(self.plan.read_text(encoding='utf-8').replace('snapshot', 'git'), encoding='utf-8')
        self.git('mv', 'app.py', 'moved.py')
        result = self.prepare()
        self.assertEqual(result.returncode, 1)
        self.assertIn('порядок не доказан', result.stdout)

    def gates(self, row):
        minimum = '\n'.join(f'| {name} | да — минимум | этап 6 | `true` |' for name in sdlc_common.MANDATORY_GATES)
        (self.root / '.sdlc/gate-context.json').write_text(json.dumps({
            'version': 1, 'commands': [{'command': 'true', 'inputs': {'PATCH': 'chunk_patch'}}]}),
            encoding='utf-8')
        return ('| Гейт | Вкл | Где отчитывается | Чем реализован |\n|---|---|---|---|\n' + minimum +
                '\n| Дополнительная проверка | нет | этап 6 | н/п |\n\n## Долг\n\n'
                '| Гейт | Где должен стоять | Как закрывается | Дата | Кто | Область | Свидетельство / условие пересмотра |\n'
                '|---|---|---|---|---|---|---|\n' + row)

    def test_debt_current_foreign_portable_and_legacy(self):
        (self.d / 'manual.md').write_text('Проверка выполнена.\n', encoding='utf-8')
        prefix = '| Дополнительная проверка | этап 6 | проверяет руками: результат сохранён | 2026-11-09 | Оператор |'
        def problems(row):
            return sdlc_common.gate_configuration_errors(self.gates(row), self.root, 'T-1')
        self.assertEqual(problems(prefix + ' виток:T-1 | artifact:manual.md |'), [])
        (self.root / '.sdlc/gates.md').write_text(self.gates(prefix + ' виток:T-1 | artifact:manual.md |'), encoding='utf-8')
        self.assertEqual(self.tool('gates-preflight.py', self.root, '--builtin-review').returncode, 1)
        self.assertEqual(self.tool('gates-preflight.py', self.root, '--builtin-review', '--slug', 'T-1').returncode, 0)
        self.assertEqual(self.tool('gates-preflight.py', self.root, '--builtin-review', '--slug', 'next').returncode, 1)
        self.assertTrue(problems(prefix + ' виток:previous | artifact:manual.md |'))
        self.assertTrue(problems(prefix + ' виток:T-1 | artifact:missing.md |'))
        self.assertTrue(problems(prefix + ' виток:T-1 | artifact:../previous/manual.md |'))
        self.assertTrue(problems(prefix))
        risk = '| Дополнительная проверка | этап 6 | риск принят: профиль не использует эту возможность | 2026-11-09 | Оператор | проект |'
        self.assertEqual(problems(risk + ' пересмотр: изменение профиля |'), [])
        self.assertTrue(problems(risk + ' безусловно |'))
        self.assertTrue(problems(risk + ' пересмотр: использовать artifact:previous.md |'))

    def test_flow_checks_current_debt_scope_and_legacy_receipt(self):
        source = Path(__file__).resolve().parent / 'flow-verdict-corpus/green/.sdlc'
        shutil.copytree(source, self.root / '.sdlc', dirs_exist_ok=True)
        d = self.root / '.sdlc/green'
        gates = self.root / '.sdlc/gates.md'
        original = gates.read_text(encoding='utf-8').replace('\n\n## Долг',
            '\n| Дополнительная проверка | нет | этап 6 | н/п |\n\n## Долг', 1)
        header = ('\n\n| Гейт | Где должен стоять | Как закрывается | Дата | Кто | Область | Свидетельство / условие пересмотра |\n'
                  '|---|---|---|---|---|---|---|\n')
        (d / 'manual.md').write_text('Проверка выполнена.\n', encoding='utf-8')
        current = '| Дополнительная проверка | этап 6 | проверяет руками: выполнено | 2026-11-09 | Оператор | виток:green | artifact:manual.md |'
        gates.write_text(original + header + current, encoding='utf-8')
        result = self.tool('flow-verdict.py', '--at', 'verify', self.root, 'green')
        self.assertEqual(result.returncode, 1)
        self.assertIn('Провалено: 1', result.stdout)
        self.assertIn('Устаревшее, отсутствующее или повреждённое evidence', result.stdout)
        gates.write_text(original + header + current.replace('виток:green', 'виток:previous'), encoding='utf-8')
        result = self.tool('flow-verdict.py', '--at', 'verify', self.root, 'green')
        self.assertEqual(result.returncode, 1)
        self.assertIn('Закрытие долга относится к другому витку: previous', result.stdout)
        risk = '| Дополнительная проверка | этап 6 | риск принят: возможность не используется | 2026-11-09 | Оператор | проект | пересмотр: изменение профиля |'
        gates.write_text(original + header + risk, encoding='utf-8')
        result = self.tool('flow-verdict.py', '--at', 'verify', self.root, 'green')
        self.assertEqual(result.returncode, 1)
        self.assertIn('Провалено: 1', result.stdout)
        chunk_preconditions.receipt_path(d, 1).unlink()
        result = self.tool('flow-verdict.py', '--at', 'verify', self.root, 'green')
        self.assertEqual(result.returncode, 1)
        self.assertIn('Нет программной квитанции', result.stdout)


if __name__ == '__main__':
    unittest.main()
