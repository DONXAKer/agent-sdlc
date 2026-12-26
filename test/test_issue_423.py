#!/usr/bin/env python3
"""sdlc-run не допускает реализацию до нового витка и controls."""

import json
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
proof_cycle = runpy.run_path(str(ROOT / "implementations/runner-contract/tools/proof_cycle.py"))


def write_run(project, slug, allowed, step="evidencePlan"):
    run = project / ".sdlc" / slug
    run.mkdir(parents=True)
    state = {
        "step": step,
        "contract": {"allowed": allowed, "claims": [{"id": "limit", "status": "UNVERIFIED"}]},
    }
    (run / "state.json").write_text(json.dumps(state), encoding="utf8")
    return run, state


class PreCandidateGuardTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name)
        subprocess.run(["git", "init", "-q"], cwd=self.project, check=True)
        (self.project / "README.md").write_text("base\n", encoding="utf8")
        subprocess.run(["git", "add", "README.md"], cwd=self.project, check=True)
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com",
                        "commit", "-qm", "base"], cwd=self.project, check=True)

    def test_missing_new_run_is_rejected(self):
        run, state = write_run(self.project, "old-run", ["Old.java"])
        with self.assertRaisesRegex(ValueError, "Новый виток не создан"):
            proof_cycle["check_pre_candidate"](state, run, required_slug="new-run")

    def test_path_outside_allowed_is_rejected(self):
        run, state = write_run(self.project, "new-run", ["Old.java"])
        with self.assertRaisesRegex(ValueError, "Путь вне contract.allowed: AdaptivePractice.java"):
            proof_cycle["check_pre_candidate"](state, run, paths=["AdaptivePractice.java"])

    def test_product_edit_before_candidate_is_rejected(self):
        run, state = write_run(self.project, "new-run", ["AdaptivePractice.java"])
        (self.project / "AdaptivePractice.java").write_text("class AdaptivePractice {}\n", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "До candidate запрещены правки кода задачи"):
            proof_cycle["check_pre_candidate"](state, run, paths=["AdaptivePractice.java"])

    def test_clean_tree_and_allowed_path_pass(self):
        run, state = write_run(self.project, "new-run", ["AdaptivePractice.java"])
        self.assertTrue(proof_cycle["check_pre_candidate"](
            state, run, paths=["AdaptivePractice.java"], required_slug="new-run"))


if __name__ == "__main__":
    unittest.main()
