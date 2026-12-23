import json
import unittest

from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_proof_v2 import ProofTest
import runpy

ROOT = Path(__file__).resolve().parents[1]
tools = runpy.run_path(str(ROOT / "implementations/runner-contract/tools/proof_cycle.py"))


class Issue365Test(ProofTest):
    def approved_pair(self):
        old = json.loads(json.dumps(self.s))
        old["step"] = "verified"
        old.pop("decision", None)
        old.pop("application", None)
        return old, json.loads(json.dumps(self.s))

    def test_authorization_source_allows_approval(self):
        old, new = self.approved_pair()
        new["step"] = "approved"
        new.pop("application", None)
        tools["transition"](old, new, self.root)

    def test_invented_reason_without_source_is_rejected(self):
        old, new = self.approved_pair()
        new["step"] = "approved"
        new.pop("application", None)
        new["decision"].pop("authorization", None)
        new["decision"]["reason"] = "Ранее данное поручение"
        with self.assertRaisesRegex(ValueError, "источника решения владельца"):
            tools["validate"](new, self.root)

    def test_mismatched_source_hash_is_rejected(self):
        old, new = self.approved_pair()
        new["step"] = "approved"
        new.pop("application", None)
        new["decision"]["authorization"]["source"]["sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            tools["validate"](new, self.root)


if __name__ == "__main__":
    unittest.main()
