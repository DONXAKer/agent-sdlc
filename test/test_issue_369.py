import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
METRICS = ROOT / "implementations/claude-code/skills/sdlc-verify/tools/flow-verdict.py"
tools = __import__("runpy").run_path(str(TOOL))
import test_proof_v2


class Issue369Test(unittest.TestCase):
    def test_release_path_from_template_to_retro_and_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            cycle = project / ".sdlc" / "demo-v2"
            cycle.mkdir(parents=True)
            (project / "guide.md").write_text("ok\n", encoding="utf8")
            (project / "rules.md").write_text("rules\n", encoding="utf8")
            self.assertFalse((cycle / "intent.md").exists())
            self.assertFalse((cycle / "plan.md").exists())
            entry = cycle / "next.json"
            entry.write_bytes((ROOT / "templates/initial-v2.json").read_bytes())
            subprocess.run([sys.executable, str(TOOL), str(entry), "--advance"], check=True)
            fixture = test_proof_v2.ProofTest()
            fixture.setUp()
            self.addCleanup(fixture.doCleanups)
            for path in fixture.root.iterdir():
                if path.is_file():
                    (cycle / path.name).write_bytes(path.read_bytes())
            state = fixture.s
            (cycle / "state.json").write_text(json.dumps(state), encoding="utf8")
            tools["validate"](state, cycle)
            (cycle / "retro-a3.md").write_text(
                "Редакция: new\n## Фон\n## Текущее состояние\n## Цель\n## Анализ\n## Контрмеры\n## Проверка\n",
                encoding="utf8")
            tools["check_retro"](state, cycle)
            history = cycle / "history"
            history.mkdir(exist_ok=True)
            snapshot = history / (tools["digest"](cycle / "state.json") + ".json")
            snapshot.write_bytes((cycle / "state.json").read_bytes())
            tools["check_history"](cycle)
            metrics = subprocess.run([sys.executable, str(METRICS), "--metrics", str(project)],
                                     capture_output=True, text=True, encoding="utf8")
            self.assertEqual(metrics.returncode, 0, metrics.stderr)
            self.assertIn("demo-v2", metrics.stdout)
            for kit in ("claude-code", "codex", "cursor", "kimi-code", "opencode", "qwen-code"):
                skill = ROOT / "implementations" / kit / "skills/sdlc-verify/tools/proof_cycle.py"
                self.assertTrue(skill.is_file(), kit)

    def test_rejects_missing_profile_protected_swap_hidden_path_false_pass_and_foreign_revision(self):
        fixture = test_proof_v2.ProofTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        state = json.loads(json.dumps(fixture.s))
        state["contract"].pop("verificationProfile")
        with self.assertRaisesRegex(ValueError, "профил"):
            tools["validate"](state, fixture.root)

        fixture2 = test_proof_v2.ProofTest()
        fixture2.setUp()
        self.addCleanup(fixture2.doCleanups)
        fixture2.s["candidate"]["paths"] = ["hidden/secret.md"]
        with self.assertRaises(ValueError):
            tools["validate"](fixture2.s, fixture2.root)

        fixture3 = test_proof_v2.ProofTest()
        fixture3.setUp()
        self.addCleanup(fixture3.doCleanups)
        gate = fixture3.s["gates"]["scope"]
        path = fixture3.root / gate["path"]
        path.write_text(json.dumps({"passed": False, "status": "fail", "exitCode": 1}))
        gate["sha256"] = tools["digest"](path)
        gate["passed"] = True
        with self.assertRaises(ValueError):
            tools["validate"](fixture3.s, fixture3.root)

        fixture4 = test_proof_v2.ProofTest()
        fixture4.setUp()
        self.addCleanup(fixture4.doCleanups)
        fixture4.s["evidence"]["format"]["open"]["revision"] = "other"
        with self.assertRaises(ValueError):
            tools["validate"](fixture4.s, fixture4.root)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "base"
            work = Path(tmp) / "work"
            base.mkdir(); work.mkdir()
            (base / "rules.md").write_text("a\n", encoding="utf8")
            (work / "rules.md").write_text("b\n", encoding="utf8")
            (base / "guide.md").write_text("g\n", encoding="utf8")
            (work / "guide.md").write_text("g\n", encoding="utf8")
            state = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))
            state["candidate"] = {"paths": ["guide.md"], "revision": tools["revision_of"](tools["snapshot_files"](work))}
            with self.assertRaisesRegex(ValueError, "защищённый"):
                tools["check_tree"](state, base, work)

    def test_rejects_damaged_history_unconfirmed_decision_limits_and_apply_mismatch(self):
        fixture = test_proof_v2.ProofTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        history = fixture.root / "history"
        history.mkdir()
        bad = history / ("0" * 64 + ".json")
        bad.write_text("{}", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "история"):
            tools["check_history"](fixture.root)

        state = json.loads(json.dumps(fixture.s))
        state["decision"].pop("authorization", None)
        with self.assertRaises(ValueError):
            tools["validate"](state, fixture.root)

        old = json.loads(json.dumps(fixture.s))
        old["step"] = "checks"
        old.pop("review", None)
        old.pop("decision", None)
        old.pop("application", None)
        new = json.loads(json.dumps(fixture.s))
        new["step"] = "review"
        new.pop("decision", None)
        new.pop("application", None)
        rev = new["candidate"]["revision"]
        old["reviewCounts"] = {rev: 2}
        new["reviewCounts"] = {rev: 3}
        with self.assertRaisesRegex(ValueError, "лимит оценок"):
            tools["transition"](old, new, fixture.root)

        applied = json.loads(json.dumps(fixture.s))
        applied["application"]["base"] = "stale"
        with self.assertRaises(ValueError):
            tools["validate"](applied, fixture.root)


if __name__ == "__main__":
    unittest.main()
