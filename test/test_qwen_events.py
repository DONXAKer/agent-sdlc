import json
from pathlib import Path
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1]/'implementations/claude-code/skills/sdlc-verify/tools'
sys.path.insert(0, str(TOOLS))
import qwen_events
import ops_trace


class TelemetryTest(unittest.TestCase):
    def test_split_and_mixed_journals(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)/'session.jsonl'
            side = src.with_suffix('.telemetry.json')
            result = Path(tmp)/'trace.jsonl'
            def event(key, session='session'):
                return (json.dumps(dict(sessionId=session, uuid=key, systemPayload=dict(uiEvent={
                    'event.name':'qwen-code.api_response', 'response_id':key, 'duration_ms':12,
                    'event.timestamp':'2026-01-01T12:00:00Z', 'status_code':200, 'prompt':'PRIVATE',
                })))+'\n').encode()
            src.write_bytes(event('one'))
            side.write_bytes(event('one')+event('two')+event('three', 'other')+b'{"partial":"\xd0')
            self.assertEqual([x['uuid'] for x in qwen_events.records(src)], ['one','two'])
            ops_trace.import_qwen(src, result)
            self.assertEqual(len(ops_trace.events(result)), 2)
            self.assertNotIn('PRIVATE', result.read_text())
            side.write_bytes(b'{\n')
            with self.assertRaises(ValueError):
                list(qwen_events.records(src))


if __name__ == '__main__':
    unittest.main()
