"""Обязательные слои create/requiredWritable и правила миграций и DTO."""

import json
import runpy
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = (ROOT / "implementation-contract.md").read_text(encoding="utf-8")
tools = runpy.run_path(str(ROOT / "implementations/runner-contract/tools/proof_cycle.py"))
TEMPLATE = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))


class Issue385Test(unittest.TestCase):
    def test_layer_rules_are_documented(self):
        for needle in ("requiredWritable", "мастер-файле", "HTTP-границы", "не является правом записи"):
            self.assertIn(needle, CONTRACT)

    def test_required_writable_must_change_on_candidate(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = json.loads(json.dumps(TEMPLATE))
        state["contract"]["create"] = ["guide.md"]
        state["contract"]["requiredWritable"] = ["guide.md"]
        tools["validate"](state, Path(tmp.name))
        state["step"] = "candidate"
        state["candidate"] = {"revision": "abc", "paths": []}
        with self.assertRaisesRegex(ValueError, "Обязательные файлы контракта не изменены"):
            tools["validate"](state, Path(tmp.name))
        state["contract"]["create"] = ["other.md"]
        with self.assertRaisesRegex(ValueError, "create вне области записи"):
            tools["validate"](json.loads(json.dumps(TEMPLATE)) | {"contract": {**TEMPLATE["contract"], "create": ["other.md"]}},
                              Path(tmp.name))


if __name__ == "__main__":
    unittest.main()
