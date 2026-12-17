"""Две параллельные ветви соединяются после ожидания. Дочерние шаги входят в пакет."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / 'implementations/claude-code/skills/sdlc-verify/tools'
sys.path.insert(0, str(TOOLS))
import ops_trace as trace


def fixture():
    def row(name, category, start, duration, *deps, **extra):
        return dict(trace_id='sample', chunk=2, attempt=1, span_id=name, operation=name,
                    category=category, start_ms=start, duration_ms=duration,
                    status='passed', depends_on=list(deps), **extra)
    return [row('request', 'model', 0, 10),
            row('left', 'batch', 10, 25, 'request'),
            row('right', 'batch', 10, 50, 'request'),
            row('child', 'step', 11, 48, parent_span_id='right'),
            row('wait', 'wait', 60, 6, 'left', 'right'),
            row('join', 'batch', 70, 5, 'wait')]


class CriticalPathTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / 'trace.jsonl'

    def cli(self, op, *args):
        return subprocess.run([sys.executable, str(TOOLS / 'sdlc-ops.py'), op, '--root', str(self.root),
                               '--slug', 'sample', '--output', str(self.root), *args],
                              capture_output=True, encoding='utf-8')

    def test_control_cli_and_html(self):
        for row in fixture():
            trace.write(self.path, row)
        result = self.cli('profile')
        self.assertEqual(result.returncode, 0, result.stderr)
        stats = json.loads(result.stdout)
        self.assertEqual(stats['wall_ms'], 75)
        self.assertEqual(stats['critical_paths'], [
            dict(task_id='sample', chunk=2, attempt=1, status='measured', duration_ms=71,
                 wait_ms=6, span_ids=['request', 'right', 'wait', 'join'])])
        html = (self.root / 'index.html').read_text(encoding='utf-8')
        self.assertIn(json.dumps(stats['critical_paths']), html)
        self.assertIn("a.href='#detail'", html)

    def test_unknown_cycle_or_invalid_dependencies(self):
        for problem in ('cycle', 'unknown', 'missing_dependency', 'overlap'):
            rows = fixture()
            if problem == 'cycle':
                rows[0]['depends_on'] = ['join']
            elif problem == 'unknown':
                rows[1].pop('duration_ms')
            elif problem == 'missing_dependency':
                rows[2]['attempt'] = 2
            else:
                rows[2]['start_ms'] = 8
            self.assertEqual(trace.critical_paths(rows)[0]['status'], problem)
        old = fixture()[0]
        old.pop('depends_on')
        self.assertEqual(trace.critical_paths([old])[0]['status'], 'unknown')

    def test_dependency_has_to_finish_within_attempt(self):
        roles = [arg for role in ('claims', 'reviewer', 'locator', 'methodologist')
                 for arg in ('--available-role', 'sdlc-' + role)]
        first = self.cli('doctor', '--request-id', 'private-value', *roles)
        key = json.loads(first.stdout)['span_id']
        self.assertNotEqual(self.cli('doctor', '--attempt', '2', '--after', key, *roles).returncode, 0)
        second = self.cli('doctor', '--after', key, *roles)
        self.assertEqual(second.returncode, 0, second.stderr)
        rows = trace.events(self.path)
        self.assertEqual(rows[1]['depends_on'], [key])
        self.assertEqual(rows[0]['request_id'], trace.digest('private-value'))
        self.assertNotIn('private-value', self.path.read_text())
        self.assertEqual(trace.critical_paths(rows)[0]['span_ids'], [key, rows[1]['span_id']])

    def test_approval_and_absent_duration(self):
        src = self.root / 'session.jsonl'
        event = {'event.name': 'qwen-code.tool_call', 'event.timestamp': '2026-01-01T10:00:00Z',
                 'function_name': 'write_file', 'decision': 'accept', 'response_id': 'r',
                 'call_id': 'a', 'success': True}
        def measure(**kwargs):
            src.write_text(json.dumps({'systemPayload': {'uiEvent': dict(event, **kwargs)}}))
            trace.import_qwen(src, self.path)
            return trace.profile(trace.events(self.path))
        self.assertEqual(measure()['incomplete_count'], 1)
        self.assertIsNone(measure(duration_ms=80)['approval_wait_ms'])
        self.assertIsNone(measure(duration_ms=80, approval_wait_ms=81)['approval_wait_ms'])
        end = trace.epoch(event['event.timestamp'])
        self.assertEqual(measure(duration_ms=80, approval_started_at_ms=end-70,
                                 approval_finished_at_ms=end-5)['approval_wait_ms'], 65)


if __name__ == '__main__':
    unittest.main()
