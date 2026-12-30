#!/usr/bin/env python3
"""C 2.4 проверяет имя интерфейса и ссылки до записи положительного review."""

import json
import runpy
import unittest
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
tools = runpy.run_path(str(TOOL))
import test_proof_v2


class Issue443Test(unittest.TestCase):
    def setUp(self):
        fixture = test_proof_v2.ProofTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.root = fixture.root
        self.state = fixture.as_v24(json.loads(json.dumps(fixture.s)))
        self.state["step"] = "review"
        self.state["contract"]["claims"][0]["status"] = "UNVERIFIED"
        for key in ("decision", "application"):
            self.state.pop(key, None)

    def checks_before_review(self):
        old = deepcopy(self.state)
        old["step"] = "checks"
        old.pop("review", None)
        return old

    def test_positive_review_without_interface_stays_at_checks(self):
        old = self.checks_before_review()
        self.state["review"]["claims"]["format"]["reason"] = "Сверено без имени"
        with self.assertRaisesRegex(ValueError, "интерфейс format: ожидается document"):
            tools["transition"](old, self.state, self.root)

    def test_wrong_hidden_evidence_is_rejected_before_review_write(self):
        old = self.checks_before_review()
        self.state["review"]["claims"]["format"]["hiddenEvidence"] = json.dumps({"actual": "other"})
        with self.assertRaisesRegex(ValueError, "hiddenEvidence"):
            tools["transition"](old, self.state, self.root)

    def test_negative_review_with_confirmed_defect_can_return(self):
        self.state["review"]["claims"]["format"].update(
            approved=False,
            reason="Дефект подтверждён через document",
            confirmedFinding="Нет описания: " + self.state["evidence"]["format"]["open"]["path"])
        tools["validate"](self.state, self.root)
        nxt = deepcopy(self.state)
        nxt["step"] = "candidate"
        for key in ("evidence", "gates", "review"):
            nxt.pop(key, None)
        nxt["candidate"]["revision"] = "second"
        nxt["attempts"].append(dict(inputs="fix", hypothesis="Исправить", revision="second"))
        nxt["contract"]["claims"][0]["status"] = "UNVERIFIED"
        rejected = list(self.state.get("rejectedReviews", []))
        rejected.append(tools["hashlib"].sha256(tools["canonical"](self.state["review"]).encode("utf8")).hexdigest())
        nxt["rejectedReviews"] = rejected
        tools["transition"](self.state, nxt, self.root)

    def test_corrected_review_reaches_verified_without_new_attempt(self):
        old = self.checks_before_review()
        self.state["review"]["claims"]["format"]["reason"] = "Сверено через document"
        self.state["reviewCounts"] = {self.state["candidate"]["revision"]: 1}
        tools["transition"](old, self.state, self.root)
        verified = deepcopy(self.state)
        verified["step"] = "verified"
        verified["contract"]["claims"][0]["status"] = "PROVEN"
        verified["contract"]["independence"]["externalValidation"] = "local-analog"
        tools["validate"](verified, self.root)
        self.assertEqual(len(verified["attempts"]), 1)


if __name__ == "__main__":
    unittest.main()
