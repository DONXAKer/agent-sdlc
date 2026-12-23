import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
tools = __import__("runpy").run_path(str(TOOL))
import test_proof_v2


class Issue373Test(unittest.TestCase):
    def setUp(self):
        self.fixture = test_proof_v2.ProofTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def controls_state(self):
        state = json.loads(json.dumps(self.fixture.s))
        state["step"] = "controls"
        for key in ("baseline", "candidate", "evidence", "gates", "review", "decision", "application"):
            state.pop(key, None)
        state["attempts"] = []
        state["contract"]["claims"][0]["status"] = "UNVERIFIED"
        return state

    def patch_control(self, kind, channel, patch):
        ref = self.fixture.s["controls"]["format"][kind]
        pair = json.loads((self.fixture.root / ref["path"]).read_text(encoding="utf8"))
        pair[channel].update(patch)
        self.fixture.store(ref, pair)

    def test_blocked_env_and_empty_run_are_rejected(self):
        state = self.controls_state()
        tools["validate"](state, self.fixture.root)
        for kind, patch in (
            ("bad", {"outcome": "BLOCKED_ENV", "passed": False}),
            ("bad", {"assertionsRun": 0, "executedChecks": 0, "actual": {"suiteFailedAtStartup": True, "assertionsRun": 0}}),
            ("good", {"executedChecks": 0, "outcome": "PASSED"}),
        ):
            original = {ch: json.loads((self.fixture.root / self.fixture.s["controls"]["format"][kind]["path"]).read_text())[ch]
                        for ch in ("open", "hidden")}
            self.patch_control(kind, "hidden", patch)
            with self.assertRaises(ValueError):
                tools["validate"](state, self.fixture.root)
            ref = self.fixture.s["controls"]["format"][kind]
            pair = json.loads((self.fixture.root / ref["path"]).read_text(encoding="utf8"))
            pair.update(original)
            self.fixture.store(ref, pair)
        tools["validate"](state, self.fixture.root)

    def test_semantic_controls_reach_applied_without_v1_markdown(self):
        tools["validate"](self.fixture.s, self.fixture.root)
        self.assertFalse((self.fixture.root / "intent.md").exists())
        self.assertFalse((self.fixture.root / "plan.md").exists())
        state = self.controls_state()
        entry = self.fixture.root / "next.json"
        entry.write_text(json.dumps(state), encoding="utf8")
        proc = subprocess.run([sys.executable, str(TOOL), str(entry)],
                              capture_output=True, text=True, encoding="utf8")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("controls", proc.stdout)


if __name__ == "__main__":
    unittest.main()
