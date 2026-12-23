"""Контракт C: нативный массив замен, границы уточнений и классификация компиляции."""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = (ROOT / "implementation-contract.md").read_text(encoding="utf-8")


class Issue386Test(unittest.TestCase):
    def test_native_patch_schema_and_compile_classification(self):
        for needle in (
            "массивом объектов `{old, new}`",
            "приоритетом новых уточнений",
            "без повторного полного `expected`",
            "не списывает `budget.used`",
            "INCONCLUSIVE`/`FORM`",
        ):
            self.assertIn(needle, CONTRACT)


if __name__ == "__main__":
    unittest.main()
