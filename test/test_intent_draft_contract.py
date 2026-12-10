"""Проверки инструкций Intent перед передачей черновика владельцу."""
import unittest
from pathlib import Path


class IntentDraftContractTests(unittest.TestCase):
    def test_supported_skills_cover_the_active_form(self):
        implementations = Path(__file__).resolve().parents[1] / 'implementations'
        for client in ('claude-code', 'codex', 'cursor', 'kimi-code', 'opencode', 'qwen-code'):
            with self.subTest(client=client):
                skill = implementations / client / 'skills/sdlc-intent/SKILL.md'
                text = skill.read_text(encoding='utf-8')
                self.assertIn('каждый обязательный раздел активной формы', text)
                self.assertIn('дословно повторяются', text)
                self.assertIn('процедура не содержит шагов проверки', text)
                self.assertIn('отложи одобрение', text.casefold())
                checks = text.split('Для Runner preparation v3', 1)[1].split('\n\n', 1)[0]
                for field in ('sdlc-json:acceptance', 'sdlc-json:basis', 'id', 'behavior',
                              'procedure', 'expected', 'basis', 'scenario', 'counterexample', 'claim-N'):
                    self.assertIn(f'`{field}`', checks)
                self.assertIn('совпадение наборов ID', checks)


if __name__ == '__main__':
    unittest.main()
