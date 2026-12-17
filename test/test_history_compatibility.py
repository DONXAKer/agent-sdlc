"""Пример архива без исторических переходов и проверки сохранности первичных решений."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test.test_state_contract import state_contract as contract, valid_state


class HistoryCompatibility(unittest.TestCase):
    def setUp(self):
        self.at = '2026-01-01T10:00:00Z'
        self.state = valid_state()
        self.state['stage'] = 'explore'
        self.state['verification'].update(passed=False, action='blocked_env')
        self.state['decisions'] = [dict(kind='approval', by='operator', at=self.at, value='yes')]
        self.raw = json.dumps(self.state).encode()
        self.marker = contract.history_marker(self.raw, self.at)

    def test_continue_archive_and_resume(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            current = path/'state.json'
            current.write_bytes(self.raw)
            self.assertFalse((path/'lifecycle-transitions.json').exists())
            (path/'snapshot.json').write_bytes(current.read_bytes())
            saved = path/'lifecycle-history-compatibility.json'
            saved.write_text(json.dumps(self.marker))
            self.assertEqual('history-unavailable', self.marker['mode'])
            for stage in ('explore', 'ask'):
                expected = dict(self.state, stage=stage)
                current.write_text(json.dumps(expected))
                result = contract.resume_historical_state((path/'snapshot.json').read_bytes(),
                                                          json.loads(saved.read_text()), current.read_bytes())
                self.assertEqual(expected, result)
                self.assertEqual(self.marker, json.loads(saved.read_text()))
            self.assertTrue(contract.validate_transition(self.marker))
            step = dict(schema_version=contract.TRANSITION_VERSION, slug=self.state['slug'],
                        kind='next', at=self.at, to='context-exploration')
            self.assertTrue(contract.validate_transition(dict(step, **{'from': 'intent-statement'})))
            self.assertFalse(contract.validate_transition(dict(step, **{'from': 'readiness-check'})))

    def test_marker_schema_registered(self):
        version = self.marker['schema_version']
        schema = contract.load(contract.SCHEMA_DIR / contract.SCHEMA_FILES[version])
        self.assertEqual(contract.schema_errors(self.marker, schema, schema, 'history'), [])
        with self.assertRaises(ValueError):
            contract.history_marker(self.raw, '2026-01-01T10:00:00')
        with self.assertRaises(ValueError):
            contract.history_marker(json.dumps(dict(self.state, stage='blocked')).encode(), self.at)

    def test_reject_drift_and_conflicts(self):
        for marker in (dict(self.marker, schema_version='v99'), dict(self.marker, slug='another'),
                       dict(self.marker, mode='derived'), dict(self.marker, current_stage='plan')):
            with self.assertRaises(ValueError):
                contract.resume_historical_state(self.raw, marker, self.raw)
        with self.assertRaises(ValueError):
            contract.resume_historical_state(self.raw+b' ', self.marker, self.raw)
        with self.assertRaises(ValueError):
            contract.resume_historical_state(self.raw, self.marker, self.raw, journal=[])


if __name__ == '__main__':
    unittest.main()
