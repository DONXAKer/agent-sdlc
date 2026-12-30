#!/usr/bin/env python3
"""C v2 сверяет числовые требования по величине, единице и направлению."""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = (ROOT / "implementation-contract.md").read_text(encoding="utf-8")
SDLC = (ROOT / "SDLC.md").read_text(encoding="utf-8")
REVIEWER = (ROOT / "implementations/claude-code/agents/sdlc-reviewer.md").read_text(encoding="utf-8")
CODEX = (ROOT / "implementations/codex/agents/sdlc-reviewer.toml").read_text(encoding="utf-8")


class Issue444Test(unittest.TestCase):
    def test_rule_covers_quantity_unit_and_direction(self):
        for text in (CONTRACT, SDLC, REVIEWER, CODEX):
            self.assertIn("величин", text)
            self.assertIn("единиц", text)
            self.assertIn("уточнен", text.casefold())
        self.assertIn("оплаты и полученного результата", CONTRACT)
        self.assertIn("одного и того же показателя", CONTRACT)
        self.assertIn("Пример склада", CONTRACT)
        self.assertIn("Пример лаборатории", CONTRACT)
        self.assertNotIn("PixelCity", CONTRACT)
        self.assertNotIn("pixelcity", CONTRACT.casefold())

    def test_same_metric_conflict_still_blocks_acceptance(self):
        self.assertIn("блокируют приёмку", CONTRACT)
        self.assertIn("одинаковых условиях", CONTRACT)


if __name__ == "__main__":
    unittest.main()
