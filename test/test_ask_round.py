"""Одинаковые сценарии согласования для всех шести поставок."""
from pathlib import Path
import runpy
import unittest

ROOT = Path(__file__).resolve().parents[1]
QUESTIONS = {'A': {}, 'B': {}, 'C': {}, 'D': {'A': 'yes'}, 'E': {'B': 'yes', 'C': 'yes'}}


class AskRoundTests(unittest.TestCase):
    def test_rounds(self):
        for client in ('claude-code', 'codex', 'cursor', 'kimi-code', 'opencode', 'qwen-code'):
            with self.subTest(client=client):
                tool = ROOT / 'implementations' / client / 'skills/sdlc-verify/tools/ask_round.py'
                next_round = runpy.run_path(str(tool))['next_round']
                for batch, expected in ((False, 5), (True, 2)):
                    answers = {}
                    rounds = []
                    while len(rounds) <= len(QUESTIONS):
                        result = next_round(QUESTIONS, answers)
                        if result['status'] == 'done':
                            break
                        ready = result['ready'] if batch else result['ready'][:1]
                        self.assertTrue(ready)
                        self.assertFalse(set(answers).intersection(ready))
                        rounds.append(ready)
                        answers.update(dict.fromkeys(ready, 'yes'))
                    self.assertEqual(len(rounds), expected)
                    self.assertEqual(answers.keys(), QUESTIONS.keys())
                    if batch:
                        self.assertEqual(rounds, [['A', 'B', 'C'], ['D', 'E']])
                self.assertEqual(next_round(QUESTIONS, answers), {'ready': [], 'status': 'done'})
                self.assertEqual(next_round({})['status'], 'done')
                partial = {'A': 'no', 'B': 'yes', 'C': 'yes'}
                self.assertEqual(next_round(QUESTIONS, partial)['ready'], ['E'])
                self.assertEqual(next_round(QUESTIONS, {'A': 'yes', 'B': ' ', 'C': None})['ready'],
                                 ['B', 'C', 'D'])
                chain = {'A': {}, 'D': {'A': 'yes'}, 'F': {'D': 'yes'}}
                self.assertEqual(next_round(chain, {'A': 'no', 'D': 'yes'})['status'], 'done')
                conflict = ['claim-1: в правиле 3 дня, владелец ответил 7 дней']
                self.assertEqual(next_round(QUESTIONS, answers, conflict),
                                 {'status': 'conflict', 'conflicts': conflict, 'ready': []})
                for broken in ({'A': {'B': 'yes'}}, {'A': {'A': 'yes'}}, {'A': {'A': ''}}):
                    with self.assertRaises(ValueError):
                        next_round(broken)


if __name__ == '__main__':
    unittest.main()
