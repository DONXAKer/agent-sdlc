import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
SCHEMA = ROOT / "implementations/runner-contract/schemas/agent-sdlc-state-v2.schema.json"
TEMPLATE = ROOT / "templates/initial-v2.json"


class Issue360Test(unittest.TestCase):
    def test_template_and_schema_require_independent_profile(self):
        template = json.loads(TEMPLATE.read_text(encoding="utf8"))
        contract = template["contract"]
        self.assertEqual(contract["verificationProfile"], "independent-v1")
        for field in ("coverage", "protectedChecks", "regression", "compatibility"):
            self.assertIn(field, contract)
        self.assertIsNone(template.get("usage"))
        schema = json.loads(SCHEMA.read_text(encoding="utf8"))
        properties = schema["properties"]["contract"]["properties"]
        for field in ("verificationProfile", "coverage", "protectedChecks", "regression",
                      "compatibility", "persistence"):
            self.assertIn(field, properties)
        attempts = schema["properties"]["attempts"]["items"]
        self.assertEqual(attempts["properties"]["inputs"]["type"], "string")
        self.assertEqual(attempts["properties"]["hypothesis"]["type"], "string")
        self.assertEqual(attempts["properties"]["revision"]["type"], "string")

    def test_attempts_dict_inputs_are_rejected_with_field_name(self):
        tools = __import__("runpy").run_path(str(TOOL))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = json.loads(TEMPLATE.read_text(encoding="utf8"))
            state["attempts"] = [{"inputs": {"a": 1}, "hypothesis": "h", "revision": "r1"}]
            with self.assertRaisesRegex(ValueError, "inputs"):
                tools["validate"](state, root)

    def test_cli_rejects_unhashable_attempt_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = json.loads(TEMPLATE.read_text(encoding="utf8"))
            state["attempts"] = [{"inputs": {"a": 1}, "hypothesis": "h", "revision": "r1"}]
            path = root / "next.json"
            path.write_text(json.dumps(state), encoding="utf8")
            proc = subprocess.run([sys.executable, str(TOOL), str(path)],
                                  capture_output=True, text=True, encoding="utf8")
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("inputs", proc.stderr)
            self.assertNotIn("unhashable", proc.stderr)

    def test_legacy_package_without_profile_still_validates_early_step(self):
        tools = __import__("runpy").run_path(str(TOOL))
        with tempfile.TemporaryDirectory() as tmp:
            state = json.loads(TEMPLATE.read_text(encoding="utf8"))
            for key in ("contractVersion", "sourceTextRef", "seriesId", "verificationProfile", "coverage", "uncovered", "protectedChecks",
                        "regression", "compatibility"):
                state["contract"].pop(key, None)
            tools["validate"](state, Path(tmp))


if __name__ == "__main__":
    unittest.main()
