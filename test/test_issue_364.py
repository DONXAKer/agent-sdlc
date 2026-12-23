import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/claude-code/skills/sdlc-verify/tools/flow-verdict.py"
CONTRACT = ROOT / "implementations/runner-contract/tools/state_contract.py"
TEMPLATE = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))


def metrics(root):
    return subprocess.run([sys.executable, str(TOOL), "--metrics", str(root)],
                          capture_output=True, text=True, encoding="utf8")


class Issue364Test(unittest.TestCase):
    def test_v2_cycle_is_counted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cycle = root / ".sdlc" / "demo-v2"
            cycle.mkdir(parents=True)
            (cycle / "state.json").write_text(json.dumps(TEMPLATE), encoding="utf8")
            proc = metrics(root)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertNotIn("витков в .sdlc/ не найдено", proc.stdout)
            self.assertIn("demo-v2", proc.stdout)
            self.assertIn("Витков C v2", proc.stdout)

    def test_legacy_a3_without_cycle_column_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".sdlc").mkdir()
            retros = root / "retros"
            retros.mkdir()
            (retros / "old.md").write_text(
                "# A3\n\n## Текущее состояние\n\n"
                "| ID | Класс дефекта | Наблюдаемый симптом | Свидетельство |\n"
                "|---|---|---|---|\n"
                "| lesson-1 | неисполнимый гейт | симптом `x|y` | файл |\n",
                encoding="utf8")
            proc = metrics(root)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("невключённых уроков без колонки Виток: 1", proc.stdout)
            self.assertNotIn("Неизвестный класс дефекта «симптом", proc.stdout)

    def test_repeated_class_from_current_a3(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".sdlc").mkdir()
            retros = root / "retros"
            retros.mkdir()
            table = (
                "## Текущее состояние\n\n"
                "| ID | Виток | Класс дефекта | Наблюдаемый симптом | Свидетельство |\n"
                "|---|---|---|---|---|\n"
                "| lesson-1 | {slug} | неисполнимый гейт | симптом `a|b` | файл |\n"
            )
            (retros / "a.md").write_text("# A3\n\n" + table.format(slug="one"), encoding="utf8")
            (retros / "b.md").write_text("# A3\n\n" + table.format(slug="two"), encoding="utf8")
            proc = metrics(root)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("повторившихся на ≥2 витках: 1", proc.stdout)
            self.assertIn("неисполнимый гейт", proc.stdout)

    def test_validate_state_accepts_v2(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            path.write_text(json.dumps(TEMPLATE), encoding="utf8")
            proc = subprocess.run([sys.executable, str(CONTRACT), "validate-state", str(path)],
                                  capture_output=True, text=True, encoding="utf8")
            self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
