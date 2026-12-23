import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
sys.path.insert(0, str(ROOT / "test"))
from test_proof_v2 import ProofTest

import jsonschema

tools = __import__("runpy").run_path(str(TOOL))
validate = tools["validate"]


class LayerContractTest(ProofTest):
    def test_create_paths_must_be_writable_and_unique(self):
        self.s["contract"]["allowed"] = ["guide.md", "src/new-part.txt"]
        self.s["contract"]["create"] = ["src/new-part.txt"]
        validate(self.s, self.root)

        bad_variants = [
            ["guide.md", "src/new-part.txt", "src/new-part.txt"],
            ["src/not-allowed.txt"],
            ["guide.md", 42],
            "src/new-part.txt",
        ]
        for bad in bad_variants:
            self.s["contract"]["create"] = bad
            with self.assertRaises(ValueError):
                validate(self.s, self.root)

    def test_required_writable_must_be_changed_and_writable(self):
        self.s["contract"]["allowed"] = ["guide.md", "extra.md"]
        self.s["contract"]["requiredWritable"] = ["guide.md"]
        validate(self.s, self.root)

        self.s["contract"]["requiredWritable"] = ["guide.md", "extra.md"]
        with self.assertRaisesRegex(ValueError, "Обязательные файлы контракта не изменены"):
            validate(self.s, self.root)

        self.s["candidate"]["paths"] = ["guide.md", "extra.md"]
        validate(self.s, self.root)

        self.s["candidate"]["paths"] = []
        with self.assertRaisesRegex(ValueError, "Обязательные файлы контракта не изменены"):
            validate(self.s, self.root)
        self.s["candidate"]["paths"] = ["guide.md"]

        for bad in ([], ["missing.txt"], ["rules.md"], ["guide.md", "guide.md"], "guide.md"):
            self.s["contract"]["requiredWritable"] = bad
            with self.assertRaises(ValueError):
                validate(self.s, self.root)

    def test_entry_points_must_belong_to_snapshot(self):
        self.s["contract"]["files"] = ["docs/ref.md"]
        self.s["contract"]["entryPoints"] = ["guide.md", "docs/ref.md"]
        validate(self.s, self.root)

        for bad in ([], ["src/absent.py"], "guide.md"):
            self.s["contract"]["entryPoints"] = bad
            with self.assertRaises(ValueError):
                validate(self.s, self.root)

    def test_state_schema_types_layer_fields(self):
        schema = json.loads(
            (ROOT / "implementations/runner-contract/schemas/agent-sdlc-state-v2.schema.json").read_text(encoding="utf8")
        )
        self.s["contract"]["create"] = ["new/part.txt"]
        self.s["contract"]["allowed"].append("new/part.txt")
        self.s["contract"]["requiredWritable"] = ["guide.md"]
        self.s["contract"]["entryPoints"] = ["guide.md"]
        validate(self.s, self.root)
        jsonschema.validate(self.s, schema)

        bad = json.loads(json.dumps(self.s))
        bad["contract"]["requiredWritable"] = "guide.md"
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(bad, schema)

        dup = json.loads(json.dumps(self.s))
        dup["contract"]["requiredWritable"] = ["guide.md", "guide.md"]
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(dup, schema)


if __name__ == "__main__":
    unittest.main()
