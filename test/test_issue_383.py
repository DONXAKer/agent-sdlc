"""Спецификация отделяет отказ компиляции кандидата от REFUTED."""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = (ROOT / "implementation-contract.md").read_text(encoding="utf-8")
SDLC = (ROOT / "SDLC.md").read_text(encoding="utf-8")


class Issue383Test(unittest.TestCase):
    def test_compile_failure_is_not_refuted(self):
        self.assertIn("Сборочный гейт до open/hidden", CONTRACT)
        self.assertIn("compileDiagnostics", CONTRACT)
        self.assertIn("не требует повторного базового прогона", CONTRACT)
        self.assertIn("Ошибка компиляции кандидата не является `REFUTED`", SDLC)


if __name__ == "__main__":
    unittest.main()
