"""Контракт инструментов карты проекта во всех комплектах."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = sorted(ROOT.glob("implementations/*/skills/sdlc-verify/tools/project-context.py"))


class ProjectContextTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "тест проекта"
        self.root.mkdir()
        self.base = self.root / ".sdlc/project"

    def invoke(self, *args, status=0, tool=None):
        proc = subprocess.run([sys.executable, "-X", "utf8", tool or TOOLS[0], self.root, *args],
                              capture_output=True, encoding="utf-8")
        self.assertEqual(proc.returncode, status, proc.stdout + proc.stderr)
        return proc.stdout.strip()

    def test_six_packages_empty_project_then_full(self):
        self.assertEqual(len(TOOLS), 6)
        for tool in TOOLS:
            with self.subTest(tool=tool):
                self.root = self.root.parent / tool.parents[3].name
                self.root.mkdir()
                self.base = self.root / ".sdlc/project"
                self.invoke("check", status=1, tool=tool)
                self.assertFalse(self.base.exists())
                self.invoke("init", tool=tool)
                index = self.base / "index.md"
                self.assertEqual(list(self.base.iterdir()), [index])
                index.write_text(index.read_text(encoding="utf-8") + "Ручной раздел", encoding="utf-8")
                prior = index.read_bytes()
                self.invoke("init", "--full", "--domain", "catalog", "--domain", "orders", tool=tool)
                self.assertEqual(len(list(self.base.rglob("*.md"))), 9)
                self.assertEqual(prior, index.read_bytes())
                self.invoke("check", "--full", status=1, tool=tool)

    def test_selective_check_detects_drift_without_writing(self):
        self.invoke("init", "--domain", "catalog", "--domain", "orders")
        for name in ("catalog", "orders"):
            src = self.root / f"{name}.py"
            src.write_text("version = 1", encoding="utf-8")
            evidence = self.invoke("source", src.name)
            card = self.base / f"domains/{name}.md"
            card.write_text(f"<!-- sdlc-template: project-domain v1 -->\n# {name}\n{evidence}\n",
                            encoding="utf-8")
        args = ("check", "--section", "index", "--domain", "orders")
        index = self.base / "index.md"
        index.write_text("<!-- sdlc-template: project-index v1 -->\n# Проект\n" +
                         self.invoke("source", "orders.py") + "\n", encoding="utf-8")
        snapshot = {p: p.read_bytes() for p in self.base.rglob("*.md")}
        self.invoke(*args)
        (self.root / "catalog.py").write_text("version = 2", encoding="utf-8")
        self.invoke(*args)
        self.assertIn("catalog.py", self.invoke("check", "--domain", "catalog", status=1))
        (self.root / "orders.py").unlink()
        self.invoke(*args, status=1)
        self.assertEqual(snapshot, {p: p.read_bytes() for p in self.base.rglob("*.md")})

    def test_collision_and_invalid_sources(self):
        self.base.mkdir(parents=True)
        for marker in ("intent.md", "state.json", "handoff.md"):
            (self.base / marker).touch()
            self.invoke("init", status=2)
            self.assertFalse((self.base / "index.md").exists())
            (self.base / marker).unlink()
        (self.root / ".env").touch()
        for name in ("../foreign", ".env", str(self.root / "x")):
            self.invoke("source", name, status=1)

    def test_unknown_version_and_symlinks(self):
        self.invoke("init")
        (self.base / "index.md").write_text("v2", encoding="utf-8")
        self.invoke("init", "--full", status=1)
        self.assertFalse((self.base / "api.md").exists())
        try:
            (self.root / "alias").symlink_to(self.base / "index.md")
        except OSError:
            self.skipTest("Символьные ссылки недоступны")
        self.invoke("source", "alias", status=1)

    def test_lifecycle_instructions(self):
        for tool in TOOLS:
            skills = tool.parents[2]
            kit = "claude-code" if "claude-code" in str(skills) else "codex"
            archive = Path(__file__).resolve().parents[1] / "archive/v1/skills" / kit
            for stage, rule in (("intent", "init"), ("explore", "check"), ("verify", "До приёмки карту не меняй"),
                                ("handoff", "Только после явной приёмки человеком всего витка")):
                self.assertIn(rule, (archive / f"{stage}.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
