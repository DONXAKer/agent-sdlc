import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATES = ROOT / "implementations/claude-code/skills/sdlc-verify/tools/gates"
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
TEMPLATE = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))


def run(script, *args):
    proc = subprocess.run([sys.executable, str(GATES / script), *map(str, args)],
                          capture_output=True, text=True, encoding="utf-8")
    last = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else "{}"
    try:
        payload = json.loads(last)
    except json.JSONDecodeError:
        payload = {}
    return proc.returncode, payload, proc.stdout + proc.stderr


class Issue372Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        subprocess.run(["git", "init"], cwd=self.root, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=self.root, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=self.root, check=True)
        (self.root / "guide.md").write_text("ok\n", encoding="utf8")
        (self.root / "rules.md").write_text("rules\n", encoding="utf8")
        subprocess.run(["git", "add", "guide.md", "rules.md"], cwd=self.root, check=True)
        subprocess.run(["git", "commit", "-m", "base"], cwd=self.root, check=True, capture_output=True)
        self.cycle = self.root / ".sdlc" / "demo-v2"
        self.cycle.mkdir(parents=True)
        state = json.loads(json.dumps(TEMPLATE))
        state["contract"]["allowed"] = []
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.root, text=True,
                                           encoding="utf-8").strip()
        state["step"] = "checks"
        state["baseline"] = {"revision": revision, "results": {}}
        state["candidate"] = {"paths": [], "revision": revision}
        (self.cycle / "state.json").write_text(json.dumps(state), encoding="utf8")
        self.patch = self.cycle / "empty.patch"
        self.patch.write_text("", encoding="utf8")

    def test_confirmed_unchanged_passes_scope_and_anti_bypass(self):
        code, payload, out = run("scope.py", "outside", self.root, "demo-v2", self.patch)
        self.assertEqual(code, 0, out)
        self.assertEqual(payload.get("status"), "pass")
        code, payload, out = run("anti_bypass.py", self.patch, "--root", self.root, "--slug", "demo-v2")
        self.assertEqual(code, 0, out)
        self.assertEqual(payload.get("status"), "pass")

    def test_clean_but_other_commit_is_not_the_verified_tree(self):
        subprocess.run(["git", "commit", "--allow-empty", "-m", "other"], cwd=self.root, check=True, capture_output=True)
        for script, args in (("scope.py", ("outside", self.root, "demo-v2", self.patch)),
                             ("anti_bypass.py", (self.patch, "--root", self.root, "--slug", "demo-v2"))):
            code, _, out = run(script, *args)
            self.assertNotEqual(code, 0, out)

    def test_plain_empty_patch_still_errors(self):
        other = self.root / ".sdlc" / "plain"
        other.mkdir()
        empty = other / "empty.patch"
        empty.write_text("", encoding="utf8")
        code, _, out = run("anti_bypass.py", empty)
        self.assertEqual(code, 2, out)

    def test_real_change_outside_allowed_fails(self):
        (self.root / "rules.md").write_text("changed\n", encoding="utf8")
        patch = self.cycle / "change.patch"
        patch.write_text(
            "diff --git a/rules.md b/rules.md\n--- a/rules.md\n+++ b/rules.md\n@@ -1 +1 @@\n-rules\n+changed\n",
            encoding="utf8")
        code, payload, out = run("scope.py", "outside", self.root, "demo-v2", patch)
        self.assertEqual(code, 1, out)
        self.assertEqual(payload.get("status"), "fail")

    def test_false_pass_with_exit_2_is_rejected(self):
        tools = __import__("runpy").run_path(str(TOOL))
        sys.path.insert(0, str(ROOT / "test"))
        import test_proof_v2
        case = test_proof_v2.ProofTest()
        case.setUp()
        self.addCleanup(case.doCleanups)
        gate = case.s["gates"]["scope"]
        path = case.root / gate["path"]
        path.write_text(json.dumps({"kind": "scope", "command": "scope", "exitCode": 2,
                                    "output": "empty", "passed": False, "status": "fail"}))
        gate["sha256"] = tools["digest"](path)
        gate["passed"] = True
        with self.assertRaisesRegex(ValueError, "scope"):
            tools["validate"](case.s, case.root)


if __name__ == "__main__":
    unittest.main()
