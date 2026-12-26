#!/usr/bin/env python3
"""C v2 отклоняет обязательные гейты с путями другого проекта или витка."""

import runpy
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
proof_cycle = runpy.run_path(str(ROOT / "implementations/runner-contract/tools/proof_cycle.py"))


def gates_file(run_root, command):
    run_root.mkdir(parents=True)
    (run_root.parent / "gates.md").write_text(
        "## Набор\n\n"
        "| Гейт | Вкл | Где отчитывается | Чем реализован |\n"
        "|---|---|---|---|\n"
        f"| Тесты | да | этап 6 | `{command}` |\n",
        encoding="utf8",
    )


class ProjectGateBindingTest(unittest.TestCase):
    def test_rejects_absolute_path_inside_another_git_worktree(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary)
            current = workspace / "current-project"
            current.mkdir()
            (current / ".git").mkdir()
            run = current / ".sdlc" / "run-current"
            old = workspace / "old-project"
            (old / ".git").mkdir(parents=True)
            tool = old / "tools" / "check.py"
            tool.parent.mkdir()
            tool.write_text("pass", encoding="utf8")
            gates_file(run, f"python {tool}")

            with self.assertRaisesRegex(ValueError, "другой корень проекта") as error:
                proof_cycle["project_gates"](run)

            self.assertIn(str(old.resolve()), str(error.exception))
            self.assertIn(str(current.resolve()), str(error.exception))
            self.assertIn(".sdlc/gates.md", str(error.exception))

    def test_rejects_stale_run_slug_even_when_path_is_relative(self):
        with tempfile.TemporaryDirectory() as temporary:
            run = Path(temporary) / "project" / ".sdlc" / "run-current"
            gates_file(run, "python tools/check.py .sdlc/run-old/chunk.patch")

            with self.assertRaisesRegex(ValueError, "slug run-old, текущий slug run-current"):
                proof_cycle["project_gates"](run)

    def test_accepts_relative_command_for_current_run(self):
        with tempfile.TemporaryDirectory() as temporary:
            run = Path(temporary) / "project" / ".sdlc" / "run-current"
            gates_file(run, "python tools/check.py .sdlc/run-current/chunk.patch")

            self.assertEqual(
                {"Тесты": "python tools/check.py .sdlc/run-current/chunk.patch"},
                proof_cycle["project_gates"](run),
            )

    def test_accepts_absolute_path_inside_current_worktree(self):
        with tempfile.TemporaryDirectory() as temporary:
            current = Path(temporary) / "project"
            current.mkdir()
            (current / ".git").mkdir()
            tool = current / "tools" / "check.py"
            tool.parent.mkdir()
            tool.write_text("pass", encoding="utf8")
            run = current / ".sdlc" / "run-current"
            gates_file(run, f"python {tool}")

            self.assertEqual({"Тесты": f"python {tool}"}, proof_cycle["project_gates"](run))


if __name__ == "__main__":
    unittest.main()
