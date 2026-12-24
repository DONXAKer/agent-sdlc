"""Закрытие задачи C v2 требует подтверждённого push, а не только --check-completed."""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = (ROOT / "implementation-contract.md").read_text(encoding="utf-8")
SDLC = (ROOT / "SDLC.md").read_text(encoding="utf-8")


class Issue382Test(unittest.TestCase):
    def test_push_is_required_before_closing(self):
        self.assertIn("не выполняет `git push`", CONTRACT)
        self.assertIn("pushVerified", CONTRACT)
        self.assertIn("git ls-remote", CONTRACT)
        self.assertIn("origin/<default>", CONTRACT)
        self.assertIn("`--check-completed` не выполняет `git push`", SDLC)
        self.assertIn("Не считай локальный promote публикацией", SDLC)


if __name__ == "__main__":
    unittest.main()
