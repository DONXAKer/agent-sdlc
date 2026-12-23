import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
import runpy
import sys
sys.path.insert(0, str(ROOT / "test"))
tools = runpy.run_path(str(ROOT / "implementations/runner-contract/tools/proof_cycle.py"))
from test_proof_v2 import ProofTest


class Issue363Test(ProofTest):
    def checks_state(self):
        self.s["step"] = "checks"
        for key in ("review", "decision", "application"):
            self.s.pop(key, None)
        return json.loads(json.dumps(self.s))

    def test_env_retry_keeps_revision_and_attempts(self):
        old = self.checks_state()
        old["contract"]["claims"][0]["status"] = "BLOCKED_ENV"
        new = json.loads(json.dumps(old))
        new["envRetries"] = 1
        tools["transition"](old, new, self.root)
        self.assertEqual(new["attempts"], old["attempts"])
        self.assertEqual(new["candidate"]["revision"], old["candidate"]["revision"])

    def test_repeated_hypothesis_is_rejected(self):
        old = self.checks_state()
        new = json.loads(json.dumps(old))
        new["step"] = "candidate"
        for key in ("evidence", "gates"):
            new.pop(key, None)
        new["attempts"].append(dict(old["attempts"][-1]))
        with self.assertRaisesRegex(ValueError, "Повтор гипотезы"):
            tools["transition"](old, new, self.root)

    def test_third_review_of_same_revision_is_rejected(self):
        old = json.loads(json.dumps(self.s))
        old["step"] = "checks"
        for key in ("review", "decision", "application"):
            old.pop(key, None)
        first = json.loads(json.dumps(self.s))
        first["step"] = "review"
        for key in ("decision", "application"):
            first.pop(key, None)
        first["reviewCounts"] = {first["candidate"]["revision"]: 1}
        tools["transition"](old, first, self.root)
        second_from = json.loads(json.dumps(first))
        # Return to candidate with a new attempt, then checks, then second review.
        candidate = json.loads(json.dumps(second_from))
        candidate["step"] = "candidate"
        for key in ("evidence", "gates", "review"):
            candidate.pop(key, None)
        candidate["candidate"]["revision"] = "third"
        candidate["attempts"].append(dict(inputs="again", hypothesis="ещё раз", revision="third"))
        tools["transition"](second_from, candidate, self.root)
        # Rebuild checks/review for the new revision is heavy; simulate counts on same revision instead.
        review_old = json.loads(json.dumps(old))
        review_old["reviewCounts"] = {review_old["candidate"]["revision"]: 2}
        third = json.loads(json.dumps(self.s))
        third["step"] = "review"
        for key in ("decision", "application"):
            third.pop(key, None)
        third["reviewCounts"] = {third["candidate"]["revision"]: 3}
        with self.assertRaisesRegex(ValueError, "лимит оценок ревью"):
            tools["transition"](review_old, third, self.root)


if __name__ == "__main__":
    unittest.main()
