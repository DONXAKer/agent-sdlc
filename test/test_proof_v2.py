import json
import runpy
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
tools = runpy.run_path(str(ROOT / "implementations/runner-contract/tools/proof_cycle.py"))
validate = tools["validate"]


class ProofTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        s = self.s = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))
        s["contract"]["claims"][0]["status"] = "PROVEN"

        def ref(name, passed=True, revision="new"):
            p = self.root / name
            p.write_text(name)
            return dict(path=name, sha256=tools["digest"](p), passed=passed, revision=revision)

        s.update(step="applied", evidencePlan={"format":dict(procedure="Сверить текст")},
                 controls={"format":dict(good=ref("good"),bad=ref("bad",False))},
                 baseline=dict(revision="old",results={"format":ref("base",False,"old")}),
                 candidate=dict(paths=["guide.md"], revision="new"),
                 attempts=[dict(inputs="original",hypothesis="Уточнение",revision="new")],
                 evidence={"format":dict(open=ref("open"),hidden=ref("hidden"))},
                 gates={k:ref(k) for k in ("project","scope","secrets","regression","antiBypass")},
                 review=dict(revision="new",reviewer="other",claims={"format":dict(approved=True,reason="Сверено")}),
                 decision=dict(**ref("owner"),approved=True,reason="Согласовано"),
                 application=dict(**ref("applied"),base="old"))

    def test_steps(self):
        for index, step in enumerate(tools["STEPS"]):
            self.s["step"] = step
            self.assertEqual(validate(self.s,self.root), index)

    def test_reject(self):
        for section,key,value in [("candidate","paths",["rules.md"]),("review","reviewer","author"),
                                  ("review","claims",{}),("decision","approved",False),("application","base","stale"),
                                  ("application","passed",False),("decision","revision","other"),("budget","limit",0)]:
            s = json.loads(json.dumps(self.s))
            s[section][key] = value
            with self.assertRaises(ValueError):
                validate(s,self.root)
        (self.root/"hidden").write_text("different")
        with self.assertRaises(ValueError):
            validate(self.s,self.root)

    def test_compatibility(self):
        for version in ("agent-sdlc/state/v1","unknown"):
            self.s["schema_version"] = version
            with self.assertRaises(ValueError):
                validate(self.s,self.root)

    def test_transition(self):
        old = json.loads(json.dumps(self.s))
        old["step"] = "approved"
        del old["application"]
        tools["transition"](old,self.s,self.root)
        self.s["contract"]["allowed"].append("extra.txt")
        with self.assertRaises(ValueError):
            tools["transition"](old,self.s,self.root)

    def test_retry_invalidates_evidence(self):
        old = self.s
        old["step"] = "checks"
        for key in ("review", "decision", "application"):
            del old[key]
        new = json.loads(json.dumps(old))
        new["step"] = "candidate"
        new["candidate"]["revision"] = "second"
        new["attempts"].append(dict(inputs="changed", hypothesis="Иной подход", revision="second"))
        with self.assertRaisesRegex(ValueError, "результаты предыдущей"):
            tools["transition"](old, new, self.root)
        del new["evidence"], new["gates"]
        tools["transition"](old, new, self.root)

    def test_cli(self):
        import subprocess
        import sys
        tool = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
        entry = self.root / "next.json"
        current = self.root / "state.json"
        entry.write_bytes((ROOT / "templates/initial-v2.json").read_bytes())
        cmd = [sys.executable, str(tool), str(entry), "--advance"]
        subprocess.run(cmd, check=True)
        self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
        data = json.loads(current.read_text(encoding="utf8"))
        data.update(step="evidencePlan", evidencePlan=self.s["evidencePlan"])
        entry.write_text(json.dumps(data))
        subprocess.run(cmd + ["--previous", str(current)], check=True)
        self.assertEqual(len(list((self.root / "history").glob("*.json"))), 1)
        self.assertGreater(len(tools["report"](data).splitlines()), 3)

    def test_packages(self):
        for kit in ("codex","claude-code","cursor","opencode","qwen-code","kimi-code"):
            skills = ROOT/"implementations"/kit/"skills"
            self.assertIn("proof_cycle.py",(skills/"sdlc-run/SKILL.md").read_text(encoding="utf8"))
            self.assertEqual((skills/"sdlc-verify/tools/proof_cycle.py").read_text(encoding="utf8"),
                             (ROOT/"implementations/runner-contract/tools/proof_cycle.py").read_text(encoding="utf8"))


if __name__ == "__main__":
    unittest.main()
