"""Спецификация C v2 фиксирует формат правки автора и отличие FORM от ENVIRONMENT."""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = (ROOT / "implementation-contract.md").read_text(encoding="utf-8")
SDLC = (ROOT / "SDLC.md").read_text(encoding="utf-8")


class Issue380Test(unittest.TestCase):
    def test_author_format_and_form_taxonomy_are_documented(self):
        for needle in (
            "Формат ответа автора и классификация отказов",
            "whole-file",
            "patch",
            "нативный JSON-массив замен",
            "отказ `FORM`",
            "BLOCKED_ENV",
        ):
            self.assertIn(needle, CONTRACT)
        self.assertIn("`FORM`", SDLC)
        self.assertIn("без списания бюджета решений", SDLC)


if __name__ == "__main__":
    unittest.main()
