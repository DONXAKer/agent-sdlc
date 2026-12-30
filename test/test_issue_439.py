#!/usr/bin/env python3
"""C 2.4 выявляет устаревший локальный комплект навыков до записи состояния."""

import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
tools = runpy.run_path(str(TOOL))
import test_proof_v2


def write_kit(root, contract, skill_text, marker="kit"):
    skills = Path(root)
    tool = skills / "sdlc-verify/tools/proof_cycle.py"
    tool.parent.mkdir(parents=True)
    tool.write_text('CURRENT_CONTRACT = "' + contract + '"\n# ' + marker + "\n", encoding="utf-8")
    skill = skills / "sdlc-run/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(skill_text, encoding="utf-8")
    return skills


class Issue439Test(unittest.TestCase):
    def test_current_codex_kit_reports_path_and_contract(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name) / "home"
        project = Path(temporary.name) / "project"
        write_kit(home / ".agents/skills", "2.4", "актуальный комплект", "current")
        write_kit(project / ".agents/skills", "2.4", "актуальный комплект", "current")
        report = tools["check_kit"](project, active=project / ".agents/skills/sdlc-verify/tools/proof_cycle.py",
                                    home=home)
        self.assertTrue(report["compatible"])
        self.assertEqual(report["contract"], "2.4")
        self.assertIn(str((project / ".agents/skills").resolve()), report["reason"])

    def test_stale_local_kit_next_to_current_user_kit_is_rejected_before_state(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        home = Path(temporary.name) / "home"
        project = Path(temporary.name) / "ledger"
        write_kit(home / ".agents/skills", "2.4", "актуальный комплект", "current")
        write_kit(project / ".agents/skills", "2.3", "устаревший комплект", "stale")
        report = tools["check_kit"](project, active=home / ".agents/skills/sdlc-verify/tools/proof_cycle.py",
                                    home=home)
        self.assertFalse(report["compatible"])
        self.assertIn("локальный комплект расходится", report["reason"])
        self.assertIn("Обновите:", report["reason"])
        self.assertIn("install-codex.py --project", report["update"])
        self.assertFalse((project / ".sdlc").exists())

    def test_deferred_controls_work_after_current_validator(self):
        fixture = test_proof_v2.ProofTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        state = fixture.as_v24(json.loads(json.dumps(fixture.s)))
        state["step"] = "controls"
        state["contract"]["claims"][0]["status"] = "UNVERIFIED"
        for key in ("baseline", "candidate", "evidence", "gates", "review", "decision", "application"):
            state.pop(key, None)
        deferred = dict(status="deferred-to-candidate",
                        reviewerReason="Нужна редакция кандидата",
                        acceptanceAssertions=["Сверить формат"])
        state["controls"] = {"format": deferred}
        tools["validate"](state, fixture.root)
        self.assertTrue(tools["is_deferred_control"](state["controls"]["format"]))
        self.assertNotIn("good", state["controls"]["format"])
        current = json.loads(json.dumps(state))
        current["step"] = "baseline"
        current["baseline"] = dict(revision="old", results={"format": fixture.s["baseline"]["results"]["format"]})
        tools["validate"](current, fixture.root)


if __name__ == "__main__":
    unittest.main()
