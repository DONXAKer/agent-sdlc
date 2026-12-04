"""Проверка профильного гейта через CLI и реальные установочные комплекты."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

import test_context_evidence as fixtures
from sdlc_common import MANDATORY_GATES

ROOT = Path(__file__).resolve().parents[1]
SCOPE = 'Scope: файлы вне плана'
COMMAND = 'profile-gate scope.py outside . $TASK $PATCH'


class RegisteredGateProfiles(unittest.TestCase):
    def setUp(self):
        fixtures.ContextEvidenceTests.setUp(self, subdirectory="project")

    git = fixtures.ContextEvidenceTests.git
    tool = fixtures.ContextEvidenceTests.tool
    snapshot = fixtures.ContextEvidenceTests.snapshot
    prepare = fixtures.ContextEvidenceTests.prepare
    write = fixtures.ContextEvidenceTests.write

    def configure(self, command=COMMAND, inputs=None):
        commands = {SCOPE: command, 'Анти-обход тест-гейта': 'git --version anti'}
        gates = ['| Гейт | Вкл | Где отчитывается | Чем реализован |', '|---|---|---|---|']
        gates.extend(f'| {name} | да | этап 6 | `{commands.get(name, "git --version")}` |' for name in MANDATORY_GATES)
        (self.root / '.sdlc/gates.md').write_text('\n'.join(gates), encoding='utf-8')
        entries = [{'command': command, 'inputs': inputs or {'TASK': 'slug', 'PATCH': 'chunk_patch'}},
                   {'command': 'git --version anti', 'inputs': {'PATCH': 'chunk_patch'}}]
        (self.root / '.sdlc/gate-context.json').write_text(json.dumps({'version': 1, 'commands': entries}), encoding='utf-8')

    def test_registered_profiles_bind_receipt_to_current_patch(self):
        self.configure()
        self.snapshot()
        self.assertEqual(self.prepare().returncode, 0)
        app = self.root / 'app.py'
        app.write_bytes(b'answer = 2\n')
        self.write()
        patch = self.d / 'chunk-1-attempt-1-chunk.patch'
        runs = self.d / '.chunk-1-gate-runs'
        roots = set()
        for variant, vendor in [('codex', '.agents'), ('qwen-code', '.qwen')]:
            with self.subTest(variant=variant):
                install = self.root.parent
                package = ROOT / 'implementations' / variant
                subprocess.run([sys.executable, str(package / f'install-{variant}.py'), '--project', install],
                               check=True, capture_output=True)
                tools = Path(install) / vendor / 'skills/sdlc-verify/tools'
                env = dict(os.environ, SDLC_PROFILE_MANIFEST=str(package / 'manifest.json'))

                def cli(tool, *args):
                    return subprocess.run([sys.executable, str(tools / tool), *map(str, args)],
                                          capture_output=True, text=True, encoding='utf-8', env=env)

                def run_gate():
                    return cli('attempt-evidence.py', 'run-gate', self.root, self.d.name, 1, 1, '--gate', SCOPE)

                preflight = cli('gates-preflight.py', self.root, '--json')
                self.assertEqual(preflight.returncode, 0, preflight.stdout + preflight.stderr)
                result = run_gate()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                receipt = max(runs.rglob('receipt.json'), key=lambda p: p.parent.name)
                recorded = json.loads(receipt.read_bytes())
                source = str((tools / 'gates/scope.py').resolve())
                roots.add(source)
                self.assertEqual(recorded['command_source']['resolved_path'], source)
                self.assertEqual(recorded['gate'], SCOPE)
                self.assertEqual(recorded['input_sha256']['PATCH'], hashlib.sha256(patch.read_bytes()).hexdigest())
                self.assertEqual(recorded['exit_code'], 0)
                self.assertEqual((receipt.parent / 'output.txt').read_text('utf-8'), result.stdout)
                count = len(list(runs.rglob('receipt.json')))
                app.write_bytes(b'answer = 3\n')
                self.assertNotEqual(run_gate().returncode, 0)
                app.write_bytes(b'answer = 2\n')
                for bad, fields in [('profile-gate ../other.py', None), (COMMAND, {'PATCH': 'chunk_patch'}),
                                    (COMMAND, {'TASK': 'slug', 'PATCH': 'patch'})]:
                    self.configure(bad, fields)
                    self.assertNotEqual(run_gate().returncode, 0)
                    self.assertNotEqual(cli('gates-preflight.py', self.root, '--json').returncode, 0)
                self.configure()
                self.assertEqual(len(list(runs.rglob('receipt.json'))), count)
        self.assertEqual(len(roots), 2)
        result = self.tool('attempt-evidence.py', 'run-gate', self.root, self.d.name, 1, 1, '--gate', SCOPE)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('зарегистрированном skill-профиле', result.stdout)


if __name__ == '__main__':
    unittest.main()
