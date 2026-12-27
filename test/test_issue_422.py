#!/usr/bin/env python3
"""C v2 разрешает исправить invalid evidencePlan на текущем шаге."""

import copy
import hashlib
import runpy
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
proof_cycle = runpy.run_path(str(ROOT / "implementations/runner-contract/tools/proof_cycle.py"))


def state_with_invalid_plan():
    return {
        "step": "evidencePlan",
        "contract": {
            "task": "Daily offers",
            "claims": [{"id": "daily-utc", "status": "UNVERIFIED"}],
        },
        "attempts": [],
        "budget": {"limit": 3},
        "previousRuns": [],
        "evidencePlan": {
            "daily-utc": {"procedure": "????", "expected": "stable offer"},
        },
        "procedureRevisions": [],
    }


def corrected_state(old):
    state = copy.deepcopy(old)
    state["step"] = "evidencePlan"
    state.pop("controls", None)
    state["evidencePlan"]["daily-utc"]["procedure"] = (
        "Observe offers before and after 00:00Z, then reconnect and compare IDs."
    )
    state["procedureRevisions"] = [{
        "reason": "invalid-procedure",
        "detail": "Replace the corrupted procedure with a reproducible observation.",
        "previousSha256": hashlib.sha256(proof_cycle["canonical"](old).encode("utf8")).hexdigest(),
    }]
    return state


class ProcedureTransitionTest(unittest.TestCase):
    def transition(self, old, state, before=1, after=1):
        with patch.dict(proof_cycle["transition"].__globals__,
                        {"validate": lambda current, root, *, historical=False, stored_plan=False: before if current is old else after}):
            proof_cycle["transition"](old, state, ROOT)

    def test_invalid_evidence_plan_can_be_corrected_in_place(self):
        old = state_with_invalid_plan()
        self.transition(old, corrected_state(old))

    def test_revision_requires_the_exact_previous_state_hash(self):
        old = state_with_invalid_plan()
        state = corrected_state(old)
        state["procedureRevisions"][-1]["previousSha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "Нет подтверждённой причины возврата"):
            self.transition(old, state)

    def test_revision_cannot_change_the_contract(self):
        old = state_with_invalid_plan()
        state = corrected_state(old)
        state["contract"]["task"] = "Different task"
        state["procedureRevisions"][-1]["previousSha256"] = hashlib.sha256(
            proof_cycle["canonical"](old).encode("utf8")
        ).hexdigest()
        with self.assertRaisesRegex(ValueError, "Изменены границы или история"):
            self.transition(old, state)

    def test_revision_cannot_change_claims(self):
        old = state_with_invalid_plan()
        state = corrected_state(old)
        state["contract"]["claims"][0]["id"] = "other-claim"
        state["procedureRevisions"][-1]["previousSha256"] = hashlib.sha256(
            proof_cycle["canonical"](old).encode("utf8")
        ).hexdigest()
        with self.assertRaisesRegex(ValueError, "Изменены границы или история"):
            self.transition(old, state)

    def test_revision_must_change_the_procedure(self):
        old = state_with_invalid_plan()
        state = corrected_state(old)
        state["evidencePlan"] = copy.deepcopy(old["evidencePlan"])
        with self.assertRaisesRegex(ValueError, "Нет новой процедуры или изменена история"):
            self.transition(old, state)

    def test_revision_requires_a_non_empty_reason_detail(self):
        old = state_with_invalid_plan()
        state = corrected_state(old)
        state["procedureRevisions"][-1]["detail"] = "   "
        with self.assertRaisesRegex(ValueError, "Нет подтверждённой причины возврата"):
            self.transition(old, state)

    def test_later_step_return_to_evidence_plan_still_works(self):
        old = state_with_invalid_plan()
        old["step"] = "controls"
        old["controls"] = {"daily-utc": {"good": "ok"}}
        self.transition(old, corrected_state(old), before=2, after=1)


if __name__ == "__main__":
    unittest.main()
