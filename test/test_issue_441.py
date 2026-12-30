#!/usr/bin/env python3
"""C v2 сохраняет исходный порядок критериев и явно разбирает зависимости."""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = (ROOT / "implementation-contract.md").read_text(encoding="utf-8")
RUN = (ROOT / "implementations/codex/skills/sdlc-run/SKILL.md").read_text(encoding="utf-8")
SDLC = (ROOT / "SDLC.md").read_text(encoding="utf-8")


class Issue441Test(unittest.TestCase):
    def test_methodology_covers_dependency_order_cases(self):
        for text in (CONTRACT, RUN, SDLC):
            self.assertIn("исходный порядок", text)
            self.assertIn("уточнен", text.casefold())
        self.assertIn("Независимый критерий", CONTRACT)
        self.assertIn("Ссылка на предыдущий критерий допустима", CONTRACT)
        self.assertIn("Ссылка вперёд", CONTRACT)
        self.assertIn("неизвестный ID", CONTRACT)
        self.assertIn("цикл", CONTRACT)
        self.assertIn("Не удаляй зависимость", CONTRACT)
        self.assertIn("запроси решение владельца", CONTRACT)

    def test_forward_reference_is_not_silently_reordered(self):
        self.assertIn("не переставляй", CONTRACT.casefold() + RUN.casefold())
        self.assertNotIn("переставь критерии", CONTRACT)


if __name__ == "__main__":
    unittest.main()
