import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
tools = __import__("runpy").run_path(str(TOOL))
import test_proof_v2


class Issue368Test(unittest.TestCase):
    def setUp(self):
        fixture = test_proof_v2.ProofTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.root = fixture.root
        self.s = fixture.s

    def test_interactive_and_isolated_profiles_are_recorded(self):
        independence = self.s["contract"]["independence"]
        self.assertEqual(independence["profile"], "isolated")
        tools["validate"](self.s, self.root)
        independence["profile"] = "interactive"
        tools["validate"](self.s, self.root)
        for name in ("open", "additional", "hidden"):
            for field in ("context", "model", "isolation", "inputAccess", "oracleIndependent", "hostCheck"):
                self.assertIn(field, independence["levels"][name])

    def test_author_visible_scenario_is_not_hidden(self):
        self.s["contract"]["independence"]["levels"]["hidden"]["inputAccess"] = "author"
        with self.assertRaisesRegex(ValueError, "скрытым"):
            tools["validate"](self.s, self.root)

    def test_local_analog_is_not_external_stand(self):
        independence = self.s["contract"]["independence"]
        independence["externalValidation"] = "local-analog"
        independence["externalStand"] = True
        with self.assertRaisesRegex(ValueError, "Локальный аналог"):
            tools["validate"](self.s, self.root)
        independence["externalStand"] = False
        independence["externalValidation"] = "passed"
        tools["validate"](self.s, self.root)

    def test_pending_blocks_verified(self):
        self.s["contract"]["independence"]["externalValidation"] = "pending"
        with self.assertRaisesRegex(ValueError, "pending"):
            tools["validate"](self.s, self.root)


if __name__ == "__main__":
    unittest.main()
