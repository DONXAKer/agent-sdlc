"""C v2: attempt-evidence и POSIX-разрешение команд гейтов без плана v1."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "implementations/claude-code/skills/sdlc-verify/tools"
sys.path.insert(0, str(TOOLS))
import gate_evidence  # noqa: E402


class Issue378Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Тест")
        self.git("config", "core.autocrlf", "false")
        (self.root / "app.py").write_text("answer = 1\n", encoding="utf-8")
        (self.root / ".gitignore").write_text(".sdlc/\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "База")
        self.base = self.git("rev-parse", "HEAD").stdout.strip()
        (self.root / "app.py").write_text("answer = 2\n", encoding="utf-8")
        self.git("add", "app.py")
        self.git("commit", "-qm", "Кандидат")
        self.cand = self.git("rev-parse", "HEAD").stdout.strip()
        self.d = self.root / ".sdlc/cycle-1"
        self.d.mkdir(parents=True)
        (self.d / "state.json").write_text(json.dumps({
            "schema_version": "agent-sdlc/state/v2",
            "step": "candidate",
            "baseline": {"revision": self.base},
            "candidate": {"revision": self.cand, "paths": ["app.py"]},
            "contract": {"allowed": ["app.py"], "claims": [{"id": "c1"}]},
        }, ensure_ascii=False), encoding="utf-8")
        scope = f'py -3 "C:/Users/Root/.kimi-code/skills/sdlc-verify/tools/gates/scope.py" outside . cycle-1 "$PATCH"'
        anti = f'py -3 "C:/Users/Root/.kimi-code/skills/sdlc-verify/tools/gates/anti_bypass.py" "$PATCH"'
        rows = [
            "| Гейт | Вкл | Где отчитывается | Чем реализован |",
            "|---|---|---|---|",
            "| Тесты | да | этап 6 | `git --version` |",
            f"| Scope: файлы вне плана | да | этап 6 | `{scope}` |",
            f"| Анти-обход тест-гейта | да | этап 6 | `{anti}` |",
        ]
        (self.root / ".sdlc/gates.md").write_text("\n".join(rows) + "\n", encoding="utf-8")
        (self.root / ".sdlc/gate-context.json").write_text(json.dumps({
            "version": 1,
            "commands": [
                {"command": scope, "inputs": {"PATCH": "chunk_patch"}},
                {"command": anti, "inputs": {"PATCH": "chunk_patch"}},
            ],
        }), encoding="utf-8")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True,
                              text=True, encoding="utf-8")

    def tool(self, *args):
        return subprocess.run([sys.executable, str(TOOLS / "attempt-evidence.py"), *map(str, args)],
                              cwd=self.root, capture_output=True, text=True, encoding="utf-8")

    def test_posix_rewrites_windows_py_launcher(self):
        command = 'py -3 "C:/Users/Root/.kimi-code/skills/sdlc-verify/tools/gates/scope.py" outside . cycle "$PATCH"'
        resolved = gate_evidence.posix_gate_command(command)
        if os.name == "nt":
            self.assertEqual(resolved, command)
            return
        self.assertNotIn("py -3", resolved)
        self.assertIn(str(TOOLS / "gates/scope.py"), resolved.replace("\\", "/"))
        self.assertTrue(resolved.startswith(gate_evidence.shlex.quote(sys.executable))
                        or sys.executable in resolved)

    def test_c_v2_write_verify_and_named_gates(self):
        written = self.tool("write", self.root, "cycle-1", 1, 1, "--tests-cmd", "git --version")
        self.assertEqual(written.returncode, 0, written.stdout + written.stderr)
        self.assertTrue((self.d / "chunk-1-attempt-1-diff.patch").is_file())
        self.assertTrue((self.d / "chunk-1-attempt-1-chunk.patch").is_file())
        verified = self.tool("verify", self.root, "cycle-1", 1, 1)
        self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
        payload = json.loads(verified.stdout)
        self.assertTrue(payload["diff_matches_tree"])
        self.assertTrue(payload["patch_matches_evidence"])
        for gate in ("Scope: файлы вне плана", "Анти-обход тест-гейта"):
            ran = self.tool("run-gate", self.root, "cycle-1", 1, 1, "--gate", gate)
            self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
            receipts = []
            for path in self.d.glob(".chunk-1-gate-runs/attempt-1/*/run-*/receipt.json"):
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("gate") == gate:
                    receipts.append((path, data))
            self.assertTrue(receipts, gate)
            latest = sorted(receipts, key=lambda item: item[0].as_posix())[-1][1]
            self.assertEqual(latest["exit_code"], 0)
            self.assertEqual(latest["gate"], gate)


if __name__ == "__main__":
    unittest.main()
