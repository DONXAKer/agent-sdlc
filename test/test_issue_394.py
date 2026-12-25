"""regression и compatibility обязаны проходить на базе и не зависеть от create."""

import json
import runpy
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = (ROOT / "implementation-contract.md").read_text(encoding="utf-8")
tools = runpy.run_path(str(ROOT / "implementations/runner-contract/tools/proof_cycle.py"))
TEMPLATE = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))


class Issue394Test(unittest.TestCase):
    def test_baseline_rule_is_documented(self):
        for needle in (
            "завершается кодом 0 на ревизии базы",
            "зелёный результат на базе",
            "baselineChecks",
            "не применимо к базе",
            "ненулевой код возврата",
        ):
            self.assertIn(needle, CONTRACT)

    def test_nonzero_baseline_exit_is_rejected(self):
        state = json.loads(json.dumps(TEMPLATE))
        state["contract"]["baselineChecks"][0]["exitCode"] = 1
        state["contract"]["baselineChecks"][0]["passed"] = False
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "не прошла на базе"):
                tools["validate"](state, Path(tmp))

    def test_create_path_in_check_is_rejected_with_name_and_path(self):
        state = json.loads(json.dumps(TEMPLATE))
        state["contract"]["create"] = ["guide.md"]
        state["contract"]["regression"][0]["command"] = "python check.py guide.md"
        state["contract"]["baselineChecks"][0]["command"] = "python check.py guide.md"
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, r"регрессия.*guide\.md"):
                tools["validate"](state, Path(tmp))

    def test_not_applicable_status_is_distinct_from_failed(self):
        state = json.loads(json.dumps(TEMPLATE))
        state["contract"]["baselineChecks"][1]["status"] = "не применимо к базе"
        state["contract"]["baselineChecks"][1]["passed"] = False
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "не применима к базе"):
                tools["validate"](state, Path(tmp))

    def test_green_baseline_template_still_validates(self):
        with tempfile.TemporaryDirectory() as tmp:
            tools["validate"](json.loads(json.dumps(TEMPLATE)), Path(tmp))


if __name__ == "__main__":
    unittest.main()
