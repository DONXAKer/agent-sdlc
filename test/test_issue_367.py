import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
sys.path.insert(0, str(ROOT / "test"))
import test_proof_v2
tools = __import__("runpy").run_path(str(TOOL))


def a3(revision):
    text = "Редакция: " + revision + "\n"
    for title in ("Фон", "Текущее состояние", "Цель", "Анализ", "Контрмеры и план", "Проверка переноса"):
        text += "## " + title + "\nПроверено\n"
    return text


class Issue367Test(unittest.TestCase):
    def setUp(self):
        fixture = test_proof_v2.ProofTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.root = fixture.root
        self.s = fixture.s
        (self.root / "state.json").write_text(json.dumps(self.s), encoding="utf8")

    def test_completed_cycle_requires_bound_a3(self):
        with self.assertRaisesRegex(ValueError, "retro-a3"):
            tools["check_retro"](self.s, self.root)
        (self.root / "retro-a3.md").write_text(a3("new"), encoding="utf8")
        tools["check_retro"](self.s, self.root)
        subprocess.run([sys.executable, str(TOOL), str(self.root / "state.json"), "--check-retro"], check=True)

    def test_failure_resumes_only_retro(self):
        before = json.dumps(self.s, sort_keys=True)
        (self.root / "retro-a3.md").write_text(a3("old"), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "редакции"):
            tools["check_retro"](self.s, self.root)
        self.assertEqual(json.dumps(self.s, sort_keys=True), before)
        (self.root / "retro-a3.md").write_text(a3("new"), encoding="utf8")
        tools["check_retro"](self.s, self.root)

    def test_all_kits_require_retro_after_applied(self):
        kits = ("claude-code", "codex", "cursor", "kimi-code", "opencode", "qwen-code")
        for kit in kits:
            run = (ROOT / "implementations" / kit / "skills/sdlc-run/SKILL.md").read_text(encoding="utf8")
            retro = (ROOT / "implementations" / kit / "skills/sdlc-retro/SKILL.md").read_text(encoding="utf8")
            self.assertIn("sdlc-retro", run)
            self.assertIn("--check-retro", run)
            self.assertIn("retro-a3.md", retro)
            self.assertIn("candidate.revision", retro)

    def test_repeat_does_not_change_history_or_duplicate(self):
        path = self.root / "retro-a3.md"
        path.write_text(a3("new"), encoding="utf8")
        tools["check_retro"](self.s, self.root)
        history = self.root / "history"
        history.mkdir()
        snapshot = history / "abc.json"
        snapshot.write_text("{}", encoding="utf8")
        before_a3 = path.read_bytes()
        before_history = snapshot.read_bytes()
        tools["check_retro"](self.s, self.root)
        self.assertEqual(path.read_bytes(), before_a3)
        self.assertEqual(snapshot.read_bytes(), before_history)
        self.assertEqual(list(self.root.glob("retro-a3*.md")), [path])


if __name__ == "__main__":
    unittest.main()
