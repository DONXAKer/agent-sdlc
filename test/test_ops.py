import json
import os
import time
from unittest.mock import patch
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1]/'implementations/claude-code/skills/sdlc-verify/tools'
sys.path.insert(0,str(TOOLS))
import ops_trace
import chunk_preconditions


class OpsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root/'trace.jsonl'

    def cli(self, op, *args, **kwargs):
        return subprocess.run([sys.executable, str(TOOLS/'sdlc-ops.py'), op, '--root', str(self.root),
                               '--slug', 'trial', *args], capture_output=True, encoding='utf-8', **kwargs)

    def test_paths_and_retry(self):
        subprocess.run(['git','init','-q'], cwd=self.root, check=True)
        subprocess.run(['git','-c','user.name=A','-c','user.email=a@example.test','commit',
                        '--allow-empty','-qm','base'], cwd=self.root, check=True)
        d = self.root/'.sdlc/trial'
        d.mkdir(parents=True)
        document = 'x'*9000 + 'retry_instruction: verify evidence'
        for name in ('intent.md','chunk-1-attempt-1-review.md'):
            (d/name).write_text(document, encoding='utf-8')
        with tempfile.TemporaryDirectory() as other:
            for op in ('context','retry-context'):
                run = self.cli(op,'--output','logs',cwd=other)
                self.assertEqual(run.returncode,0,run.stderr)
                self.assertIn(document,json.loads(run.stdout)['context'].values())
            (self.root/'sample.jsonl').touch()
            run = self.cli('import-qwen','--source','sample.jsonl','--output','profile',cwd=other)
            self.assertEqual(run.returncode,0,run.stdout)
            self.assertTrue((self.root/'profile/index.html').is_file())
            self.assertTrue((self.root/'logs/trace.jsonl').is_file())
            self.assertFalse(list(Path(other).iterdir()))

    def test_required_tools(self):
        roles = [arg for role in ('claims','reviewer','locator','methodologist')
                 for arg in ('--available-role', 'sdlc-'+role)]
        for args, env, missing in (([], dict(os.environ,PATH=''), 'git'),
                                    (['--require-tool','absent-app-765'],os.environ,'absent-app-765')):
            run = self.cli('doctor','--output','logs',*roles,*args,env=env)
            self.assertEqual(run.returncode,2,run.stdout)
            data = json.loads(run.stdout)
            self.assertFalse(data['ready'])
            self.assertIn(missing,data['missing_tools'])
        (self.root/'.sdlc').mkdir()
        (self.root/'.sdlc/gates.md').touch()
        run = self.cli('doctor','--output','logs',*roles)
        self.assertEqual(json.loads(run.stdout)['preflight'],'blocked')

    def test_status_never_signals_a_process(self):
        with patch('os.kill',side_effect=AssertionError), patch.object(ops_trace,'HEARTBEAT_SECONDS',.01):
            with ops_trace.span(self.path,'test','step'):
                for _ in range(100):
                    row = ops_trace.events(self.path)[0]
                    if row.get('lower_bound_ms'):
                        break
                    time.sleep(.01)
                self.assertEqual(row['status'],'running')
                self.assertGreater(row['lower_bound_ms'],0)
            self.assertEqual(ops_trace.events(self.path)[0]['status'],'passed')
            row['pid'] = os.getpid()
            (self.root/(row['span_id']+'.lock')).touch()
            ops_trace.write(self.path,row)
            rows = ops_trace.events(self.path)
            self.assertEqual(rows[0]['status'],'interrupted')
            stats = ops_trace.profile(rows)
            self.assertTrue(stats['times_are_lower_bounds'])
            self.assertEqual(stats['active_ms'],row['lower_bound_ms'])
            del row['lease'],row['lower_bound_ms']
            ops_trace.write(self.path,row)
            rows = ops_trace.events(self.path)
            self.assertEqual(rows[0]['status'],'unconfirmed')
            self.assertEqual(ops_trace.report(rows,self.root)['incomplete_count'],1)
            self.assertIn('—',(self.root/'optimization-report.md').read_text(encoding='utf-8'))

    def test_intervals(self):
        rows = [dict(start_ms=x,duration_ms=y) for x,y in [(15,20),(10,10),(11,3),(40,1)]]
        self.assertEqual(ops_trace.occupied(rows),26)

    def test_batch_and_nested_steps(self):
        rows = [dict(span_id='p',category='batch',status='passed',start_ms=50,duration_ms=30),
                dict(span_id='s',category='step',status='passed',start_ms=51,duration_ms=12)]
        self.assertEqual(ops_trace.profile(rows)['active_ms'],30)

    def test_amend_preserves_attempts(self):
        d = self.root
        chunk_preconditions.receipt_path(d,1).write_bytes(b'{}')
        (d/'chunk-1-journal.md').write_bytes(b'journal')
        patch = d/'chunk-1-attempt-1-diff.patch'
        patch.write_bytes(b'patch')
        chunk_preconditions.supersede_prepare(d,1,'operator','reason')
        self.assertEqual(patch.read_bytes(),b'patch')

    def test_interrupted(self):
        with self.assertRaises(KeyboardInterrupt):
            with ops_trace.span(self.path,'test','step'):
                raise KeyboardInterrupt
        self.assertEqual([x['status'] for x in ops_trace.events(self.path)],['interrupted'])

    def test_import(self):
        source = self.root/'session.jsonl'
        event = {'event.name':'qwen-code.tool_call','event.timestamp':'2026-01-01T10:00:00Z',
                 'function_name':'run_shell_command','function_args':{'command':'git secret-sample'},
                 'response_id':'r','call_id':'a','duration_ms':100,'success':True}
        source.write_text(json.dumps({'systemPayload':{'uiEvent':event}}))
        ops_trace.import_qwen(source,self.path)
        self.assertNotIn('secret-sample',self.path.read_text(encoding='utf-8'))
        self.assertEqual(ops_trace.events(self.path)[0]['operation'],'git')

    def test_failure_stops_batch(self):
        cmd = [sys.executable,str(TOOLS/'sdlc-ops.py'),'review-pack','--slug','test',
               '--output',str(self.root),'--root',str(self.root),'--source','missing']
        result = subprocess.run(cmd,capture_output=True,text=True,encoding='utf-8',errors='replace')
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(json.loads(result.stdout)['status'],'failed')
        rows = ops_trace.events(self.path)
        self.assertEqual([r['status'] for r in rows],['failed','failed'])
        self.assertEqual(rows[1]['parent_span_id'],rows[0]['span_id'])

    def test_missing_role(self):
        result = subprocess.run([sys.executable,str(TOOLS/'sdlc-ops.py'),'doctor','--slug','test',
                                 '--output',str(self.root)],capture_output=True,text=True,
                                encoding='utf-8',errors='replace')
        self.assertEqual(result.returncode,2)
        self.assertIn('sdlc-reviewer',json.loads(result.stdout)['missing_runtime_roles'])

    def test_old_output_is_not_replaced(self):
        self.path.write_text('{"trace_id":"keep","span_id":"1","start_ms":1,"status":"passed"}\n')
        source = self.root/'empty.jsonl'
        source.touch()
        result = subprocess.run([sys.executable,str(TOOLS/'sdlc-ops.py'),'import-qwen','--slug','test',
                                 '--output',str(self.root),'--source',str(source)],capture_output=True)
        self.assertNotEqual(result.returncode,0)
        self.assertIn('keep',self.path.read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
