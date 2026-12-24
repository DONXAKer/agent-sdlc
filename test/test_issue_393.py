"""Независимость рецензента не выводится только из разных тегов одного семейства весов."""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QUALITY = (ROOT / "process-quality.md").read_text(encoding="utf-8")
CONTRACT = (ROOT / "implementation-contract.md").read_text(encoding="utf-8")
SDLC = (ROOT / "SDLC.md").read_text(encoding="utf-8")


class Issue393Test(unittest.TestCase):
    def test_reviewer_independence_records_weight_family_and_reasoning_effort(self):
        for text in (QUALITY, CONTRACT, SDLC):
            self.assertIn("семейств", text)
            self.assertIn("reasoning_effort", text)
        self.assertIn("коррелированн", QUALITY)
        self.assertIn("коррелированн", CONTRACT)


if __name__ == "__main__":
    unittest.main()
