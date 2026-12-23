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


class Issue361Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cycle = self.root / ".sdlc" / "demo-v2"
        self.cycle.mkdir(parents=True)
        (self.cycle / "state.json").write_text(json.dumps(TEMPLATE), encoding="utf8")
        (self.root / "guide.md").write_text("ok\n", encoding="utf8")
        (self.root / "rules.md").write_text("rules\n", encoding="utf8")

    def write_patch(self, body):
        path = self.cycle / "change.patch"
        path.write_text(body, encoding="utf8")
        return path

    def test_v2_gates_run_without_markdown(self):
        patch = self.write_patch(
            "diff --git a/guide.md b/guide.md\n--- a/guide.md\n+++ b/guide.md\n@@ -1 +1 @@\n-old\n+new\n")
        code, payload, out = run("scope.py", "outside", self.root, "demo-v2", patch)
        self.assertEqual(code, 0, out)
        self.assertEqual(payload.get("status"), "pass")
        test_patch = self.write_patch(
            "diff --git a/test_format.py b/test_format.py\n--- /dev/null\n+++ b/test_format.py\n"
            "@@ -0,0 +1,2 @@\n+def test_format():\n+    assert True\n")
        code, payload, out = run("tests_claims.py", self.root, "demo-v2", test_patch)
        self.assertEqual(code, 0, out)
        self.assertEqual(payload.get("status"), "pass")

    def test_v2_scope_fails_outside_allowed(self):
        patch = self.write_patch(
            "diff --git a/rules.md b/rules.md\n--- a/rules.md\n+++ b/rules.md\n@@ -1 +1 @@\n-a\n+b\n")
        code, payload, out = run("scope.py", "outside", self.root, "demo-v2", patch)
        self.assertEqual(code, 1, out)
        self.assertEqual(payload.get("status"), "fail")

    def test_v2_tests_fail_without_claim_id(self):
        patch = self.write_patch(
            "diff --git a/test_other.py b/test_other.py\n--- /dev/null\n+++ b/test_other.py\n"
            "@@ -0,0 +1,2 @@\n+def test_other():\n+    assert True\n")
        code, payload, out = run("tests_claims.py", self.root, "demo-v2", patch)
        self.assertEqual(code, 1, out)
        self.assertEqual(payload.get("status"), "fail")

    def test_validator_rejects_false_gate_pass(self):
        tools = __import__("runpy").run_path(str(TOOL))
        sys.path.insert(0, str(ROOT / "test"))
        from test_proof_v2 import ProofTest
        case = ProofTest()
        case.setUp()
        self.addCleanup(case.doCleanups)
        gate = case.s["gates"]["scope"]
        path = case.root / gate["path"]
        path.write_text(json.dumps({"kind": "scope", "command": "scope", "exitCode": 1,
                                    "output": "fail", "passed": False, "status": "fail"}))
        gate["sha256"] = tools["digest"](path)
        gate["passed"] = True
        with self.assertRaisesRegex(ValueError, "scope"):
            tools["validate"](case.s, case.root)


if __name__ == "__main__":
    unittest.main()
