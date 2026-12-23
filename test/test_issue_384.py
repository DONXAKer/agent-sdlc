"""Спецификация и валидатор требуют подключение результата к точке входа."""

import json
import runpy
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = (ROOT / "implementation-contract.md").read_text(encoding="utf-8")
SDLC = (ROOT / "SDLC.md").read_text(encoding="utf-8")
tools = runpy.run_path(str(ROOT / "implementations/runner-contract/tools/proof_cycle.py"))
TEMPLATE = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))


class Issue384Test(unittest.TestCase):
    def test_wiring_rules_are_documented(self):
        self.assertIn("Подключение результата и пересмотр protectedChecks", CONTRACT)
        self.assertIn("unwiredApiRisk", CONTRACT)
        self.assertIn("штатной точки входа", SDLC)

    def test_entry_points_must_belong_to_snapshot(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = json.loads(json.dumps(TEMPLATE))
        state["contract"]["entryPoints"] = ["missing.py"]
        with self.assertRaisesRegex(ValueError, "Точки входа вне снимка"):
            tools["validate"](state, Path(tmp.name))
        state["contract"]["entryPoints"] = ["guide.md"]
        tools["validate"](state, Path(tmp.name))


if __name__ == "__main__":
    unittest.main()
