"""Полный пакет на синтетической базе с ранее падающим тестом."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test import test_context_evidence as fixtures


class BatchBaselineTest(unittest.TestCase):
    setUp = fixtures.ContextEvidenceTests.setUp
    git = fixtures.ContextEvidenceTests.git
    tool = fixtures.ContextEvidenceTests.tool
    snapshot = fixtures.ContextEvidenceTests.snapshot
    prepare = fixtures.ContextEvidenceTests.prepare

    def test_comparison_does_not_replace_failed_gate(self):
        (self.root/'run.py').write_text('print("FAILED tests/sample.py::test_total")\nraise SystemExit(1)\n')
        self.git('add', 'run.py')
        self.git('commit', '-qm', 'red fixture')
        command = f'"{Path(sys.executable).as_posix()}" run.py'
        (self.d.parent/'gates.md').write_text(f'| Тесты | да | этап 6 | `{command}` |', encoding='utf-8')
        self.snapshot()
        prepared = self.prepare()
        self.assertEqual(prepared.returncode, 0, prepared.stdout)
        (self.root/'app.py').write_text('answer = 2\n')
        target = self.root/'.git/report'
        result = self.tool('sdlc-ops.py', 'check', '--slug', 'T-1', '--output', target, '--executor-model', 'test')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('сравнение с базой', result.stdout, result.stdout + result.stderr)
        logs = [p.read_text(encoding='utf-8') for p in target.glob('*.log')]
        comparisons = [json.loads(log) for log in logs if 'observed_on_both' in log]
        self.assertEqual(len(comparisons), 1)
        self.assertEqual(comparisons[0]['observed_on_both'], ['tests/sample.py::test_total'])


if __name__ == '__main__':
    unittest.main()
