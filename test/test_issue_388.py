"""Экспорт C v2 требует проверяемый источник решения владельца."""

import json
import unittest

import test_proof_v2 as proof_v2


class Issue388Tests(unittest.TestCase):
    def setUp(self):
        self.fixture = proof_v2.ProofTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_missing_owner_authorization_is_rejected(self):
        del self.fixture.s["decision"]["authorization"]
        with self.assertRaisesRegex(ValueError, "источника решения владельца"):
            proof_v2.validate(self.fixture.s, self.fixture.root)

    def test_authorization_source_must_match_hashed_file(self):
        source = dict(self.fixture.s["decision"]["authorization"]["source"])
        source["sha256"] = "0" * 64
        self.fixture.s["decision"]["authorization"]["source"] = source
        with self.assertRaises(ValueError):
            proof_v2.validate(self.fixture.s, self.fixture.root)

    def test_hashed_decision_file_is_rejected_as_authorization_source(self):
        decision = json.loads(json.dumps(self.fixture.s["decision"]))
        hashed = {key: decision[key] for key in ("path", "sha256", "revision")}
        self.fixture.s["decision"]["evidence"] = hashed
        self.fixture.s["decision"]["authorization"] = {"source": hashed}
        with self.assertRaisesRegex(ValueError, "сам файл решения"):
            proof_v2.validate(self.fixture.s, self.fixture.root)


if __name__ == "__main__":
    unittest.main()
