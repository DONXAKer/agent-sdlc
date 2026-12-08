"""Паритет копий инструментов в gates-preflight: устаревшая vendored-копия блокирует старт витка."""

import importlib.util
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

spec = importlib.util.spec_from_file_location('preflight_parity', TOOLS / 'gates-preflight.py')
preflight = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preflight)


def make_tools(directory: Path, version):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'attempt-evidence.py').write_text(f'VERSION = {version}\n', encoding='utf-8')
    (directory / 'flow-verdict.py').write_text('# инструмент\n', encoding='utf-8')


class CopyParity(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.personal = self.base / 'personal'
        self.vendored = self.base / 'vendored'
        make_tools(self.personal, 3)

    def rows(self):
        return preflight.copy_parity_rows([self.vendored], personal_dir=self.personal)

    def test_same_version_is_ok(self):
        make_tools(self.vendored, 3)
        rows = self.rows()
        self.assertEqual([row['status'] for row in rows], ['ok'])

    def test_same_version_flow_verdict_drift_warns_before_verify(self):
        make_tools(self.vendored, 3)
        flow = self.vendored / 'flow-verdict.py'
        flow.write_text('# другой инструмент\n', encoding='utf-8')
        root = self.base / 'project'
        (root / '.sdlc').mkdir(parents=True)
        (root / '.sdlc/gates.md').write_text(
            '| Гейт | Вкл | Где отчитывается | Чем реализован |\n'
            '|---|---|---|---|\n'
            f'| Тесты | да | этап 6 | `python "{flow.as_posix()}"` |\n', encoding='utf-8')
        with patch.object(preflight, 'PERSONAL_TOOLS', self.personal):
            rows = preflight.preflight(root)
        parity = [row for row in rows if row['gate'] == 'Паритет копий инструментов']
        self.assertEqual([row['status'] for row in parity], ['drift-warn'])
        self.assertIn('flow-verdict.py', parity[0]['detail'])

    def test_line_endings_do_not_warn(self):
        make_tools(self.vendored, 3)
        flow = self.vendored / 'flow-verdict.py'
        flow.write_bytes((self.personal / 'flow-verdict.py').read_bytes().replace(b'\r\n', b'\n'))
        self.assertEqual([row['status'] for row in self.rows()], ['ok'])

    def test_stale_version_is_drift(self):
        make_tools(self.vendored, 2)
        rows = self.rows()
        self.assertEqual([row['status'] for row in rows], ['drift'])
        self.assertIn('версия 2', rows[0]['detail'])
        self.assertIn('версия 3', rows[0]['detail'])
        self.assertIn('инфраструктурным коммитом', rows[0]['detail'])

    def test_stale_version_with_behavioral_arbiter_is_warning(self):
        make_tools(self.vendored, 2)
        rows = preflight.copy_parity_rows([self.vendored], personal_dir=self.personal,
                                          arbitrated=True)
        self.assertEqual([row['status'] for row in rows], ['drift-warn'])
        self.assertIn('регрессия методологии', rows[0]['detail'])

    def test_missing_personal_copy_skips_check(self):
        make_tools(self.vendored, 2)
        self.assertEqual(preflight.copy_parity_rows([self.vendored],
                                                    personal_dir=self.base / 'absent'), [])

    def test_directory_without_tools_is_ignored(self):
        self.vendored.mkdir()
        (self.vendored / 'helper.py').write_text('# не набор инструментов\n', encoding='utf-8')
        self.assertEqual(self.rows(), [])

    def test_same_directory_as_personal_is_skipped(self):
        self.assertEqual(preflight.copy_parity_rows([self.personal],
                                                    personal_dir=self.personal), [])

    def test_cli_reports_drift_as_configuration_error(self):
        make_tools(self.vendored, 2)
        root = self.base / 'project'
        (root / '.sdlc').mkdir(parents=True)
        command = f'`python3 {self.vendored.as_posix()}/attempt-evidence.py`'
        rows = ['| Гейт | Вкл | Где отчитывается | Чем реализован |', '|---|---|---|---|',
                f'| Сборка | да — минимум | этап 6 | {command} |']
        (root / '.sdlc/gates.md').write_text('\n'.join(rows), encoding='utf-8')
        with patch.object(preflight, 'PERSONAL_TOOLS', self.personal):
            result = preflight.preflight(root)
        drift = [row for row in result if row['status'] == 'drift']
        self.assertEqual(len(drift), 1)
        self.assertEqual(drift[0]['gate'], 'Паритет копий инструментов')


if __name__ == '__main__':
    unittest.main()
