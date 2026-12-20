"""Проверки прямого маршрута без платных вызовов."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / 'implementations/claude-code/skills/sdlc-verify/tools'
sys.path.insert(0, str(TOOLS))
import ops_budget


class BudgetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.root = self.folder / 'sample'
        self.root.mkdir()
        for cmd in (['init', '-q'], ['-c', 'user.name=A', '-c', 'user.email=a@example.test',
                                    'commit', '--allow-empty', '-qm', 'init']):
            subprocess.run(['git', *cmd], cwd=self.root, check=True)
        self.session = self.folder / 'a.jsonl'
        self.fresh = self.folder / 'b.jsonl'
        self.journal(self.fresh, 0)

    def journal(self, path, used, limit=100):
        goal = dict(goalId=path.stem, tokensUsed=used, tokenBudget=limit, objective='private-sample')
        path.write_text(json.dumps(dict(sessionId=path.stem, subtype='goal_state',
                                        systemPayload=dict(snapshot=dict(goal=goal)))) + '\n')
        event = {'event.name':'qwen-code.api_response', 'response_id':'r',
                 'input_token_count':20, 'cached_content_token_count':16, 'output_token_count':5}
        path.with_suffix('.telemetry.json').write_text(json.dumps(
            dict(sessionId=path.stem, systemPayload=dict(uiEvent=event))) + '\n')

    def cli(self, path, *args, op='inspect', slug='trial', owner=None, code=0):
        env = {k:v for k,v in os.environ.items() if not k.startswith('SDLC_')}
        if path:
            env['SDLC_QWEN_SESSION'] = str(path)
        if owner:
            env['SDLC_OWNER_RESTART'] = owner
        run = subprocess.run([sys.executable, str(TOOLS / 'sdlc-ops.py'), op, '--slug', slug, *args],
                             env=env, cwd=self.root, text=True, encoding='utf-8', capture_output=True)
        self.assertEqual(run.returncode, code, run.stdout + run.stderr)
        return json.loads(run.stdout)

    def test_cli_failure_keeps_utf8_diagnostic(self):
        with self.assertRaisesRegex(AssertionError, 'Недопустимый адрес попытки'):
            self.cli(None, slug='../invalid')

    def test_runtime_session_is_automatic_and_not_the_most_recent(self):
        chats = self.folder/'.qwen/projects/fixture/chats'
        chats.mkdir(parents=True)
        self.journal(chats/'active.jsonl', 81)
        self.journal(chats/'other.jsonl', 0)
        with patch.dict(os.environ, {'HOME': str(self.folder), 'USERPROFILE': str(self.folder),
                                     'QWEN_CODE_SESSION_ID': 'active'}):
            result = self.cli(None, code=2)
            self.assertEqual(result['budget']['action'], 'transfer')
            self.cli(self.fresh, code=1)

    def test_sidecar_can_contain_older_measurements(self):
        for path, used, size, minute in ((self.session, 100, 91, '01'),
                                         (self.session.with_suffix('.telemetry.json'), 10, 4, '00')):
            stamp = f'2026-01-01T10:{minute}:00Z'
            event = {'event.name': 'qwen-code.api_response', 'response_id': minute,
                     'event.timestamp': stamp, 'input_token_count': size, 'output_token_count': 1}
            goal = dict(goalId='a', tokensUsed=used, tokenBudget=100)
            path.write_text(json.dumps(dict(sessionId='a', timestamp=stamp, subtype='goal_state',
                                            systemPayload=dict(snapshot=dict(goal=goal), uiEvent=event))) + '\n')
        stats = ops_budget.measure(self.session, 100)
        self.assertEqual((stats['action'], stats['used'], stats['last_request_tokens']), ('owner', 100, 92))

    def test_thresholds_unknown_limit_and_cache(self):
        for used, action in [(49,'continue'), (50,'warn'), (70,'checkpoint'), (80,'transfer'), (100,'owner')]:
            self.journal(self.session, used)
            stats = ops_budget.measure(self.session, None)
            self.assertEqual(stats['action'], action)
            self.assertEqual((stats['cached'], stats['fresh'], stats['output']), (16,4,5))
            self.assertEqual(stats['remaining'], 100-used)
            self.assertEqual(stats['next_request_at_risk'], used > 75)
        self.journal(self.session, 99, None)
        self.assertEqual(ops_budget.measure(self.session, None)['action'], 'unknown')
        self.assertEqual(ops_budget.measure(self.session, 50)['action'], 'warn')

    def test_task_switch_and_resume(self):
        self.journal(self.session, 70)
        first = self.cli(self.session)
        self.assertTrue(first['checkpoint']['completed'])
        self.assertNotIn('private-sample', json.dumps(first))
        self.cli(self.session, slug='other', code=1)
        self.cli(None, code=1)
        self.journal(self.session, 80)
        stop = self.cli(self.session, code=2)
        args = ['--resume-context', stop['resume_context']]
        self.cli(self.fresh, *args, '--attempt', '2', code=1)
        result = self.cli(self.fresh, *args)
        self.assertEqual(result['resumed']['snapshot']['last_completed']['operation'], 'inspect')
        self.cli(self.fresh, *args, code=2)

    def test_fresh_window_does_not_reset_goal_or_loop(self):
        self.journal(self.session, 80)
        stop = self.cli(self.session, code=2)
        def same_goal(used):
            self.journal(self.fresh, used)
            self.fresh.write_text(self.fresh.read_text().replace('"goalId": "b"', '"goalId": "a"'))
        same_goal(82)
        result = self.cli(self.fresh, '--resume-context', stop['resume_context'])
        self.assertEqual(result['budget']['remaining'], 18)
        same_goal(90)
        self.assertEqual(self.cli(self.fresh)['budget']['action'], 'checkpoint')
        self.assertEqual(self.cli(self.fresh, '--context-limit', '30', code=2)['budget']['action'], 'transfer')
        same_goal(100)
        self.assertEqual(self.cli(self.fresh, code=2)['budget']['action'], 'owner')

    def test_revision_and_approval_drift(self):
        self.journal(self.session, 80)
        d = self.root / '.sdlc/trial'
        d.mkdir(parents=True)
        (self.root / '.gitignore').write_text('.sdlc/\n')
        (d / 'plan.md').write_text('v1')
        stop = self.cli(self.session, code=2)
        for file in (self.root / 'sample', d / 'plan.md'):
            file.write_text('v2')
            self.cli(self.fresh, '--resume-context', stop['resume_context'], code=1)
            if file.name == 'sample':
                file.unlink()

    def test_exhaustion_requires_new_goal_and_owner(self):
        self.journal(self.session, 100)
        stop = self.cli(self.session, code=2)
        key = stop['resume_context']
        self.cli(self.fresh, '--resume-context', key, code=1)
        self.cli(self.session, '--resume-context', key, owner=key, code=1)
        self.cli(self.fresh, '--resume-context', key, owner=key)

    def test_early_handoff_and_replaced_goal(self):
        self.journal(self.session, 20)
        self.cli(self.session)
        self.cli(self.fresh, code=2)
        first = self.cli(self.session, op='handoff')
        self.cli(self.fresh, '--resume-context', first['resume_context'])
        self.fresh.write_text(self.fresh.read_text().replace('"goalId": "b"', '"goalId": "c"'))
        self.assertEqual(self.cli(self.fresh, code=2)['budget']['action'], 'owner')

    def test_interrupted_verification(self):
        self.journal(self.session, 80)
        trace = self.root / '.git/sdlc-ops/trial/trace.jsonl'
        trace.parent.mkdir(parents=True)
        entries = [dict(start_ms=i, span_id=str(i), category='step', trace_id='trial', operation=op, status=status)
                   for i, (op,status) in enumerate([('build','passed'), ('tests','interrupted')])]
        trace.write_text(''.join(json.dumps(r)+'\n' for r in entries))
        stop = self.cli(self.session, '--executor-model', 'local', op='check', code=2)
        self.assertEqual(stop['checkpoint']['snapshot']['last_completed']['operation'], 'build')
        entries[-1]['status'] = 'passed'
        trace.write_text(''.join(json.dumps(r)+'\n' for r in entries))
        self.cli(self.fresh, '--executor-model', 'local', '--resume-context', stop['resume_context'],
                 op='check', code=1)


if __name__ == '__main__':
    unittest.main()
