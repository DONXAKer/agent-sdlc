"""Спецификация C v2 фиксирует схему independent-v1 и формат /opt/proof/check."""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = (ROOT / "implementation-contract.md").read_text(encoding="utf-8")


class Issue379Test(unittest.TestCase):
    def test_contract_schema_and_observation_format_are_documented(self):
        for needle in (
            "Схема контракта independent-v1",
            "Формат вызова и JSON ответа /opt/proof/check",
            "`writable`",
            "`create`",
            "`requiredWritable`",
            "`entryPoints`",
            "`observationInterface`",
            "`postcondition`",
            "/opt/proof/check <channel> <state>",
            '"outcome":"PASSED"',
            '"failureKind":"criterion"',
            "pushVerified",
        ):
            self.assertIn(needle, CONTRACT)


if __name__ == "__main__":
    unittest.main()
