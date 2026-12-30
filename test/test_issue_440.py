#!/usr/bin/env python3
"""C 2.4 разделяет проверку прежнего и нового HEAD при прямом повторе candidate."""

import json
import os
import runpy
import shutil
import subprocess
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
TOOLS = ROOT / "implementations/claude-code/skills/sdlc-verify/tools"
tools = runpy.run_path(str(TOOL))
import test_proof_v2


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True, encoding="utf-8")


class Issue440Test(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name) / "ledger-app"
        self.project.mkdir()
        git(self.project, "init", "-q")
        git(self.project, "config", "user.email", "test@example.invalid")
        git(self.project, "config", "user.name", "Тест")
        git(self.project, "config", "core.autocrlf", "false")
        (self.project / "guide.md").write_text("base\n", encoding="utf-8")
        (self.project / "rules.md").write_text("rules\n", encoding="utf-8")
        (self.project / ".gitignore").write_text(".sdlc/\n", encoding="utf-8")
        git(self.project, "add", ".")
        git(self.project, "commit", "-qm", "База")
        self.base = git(self.project, "rev-parse", "HEAD").stdout.strip()
        (self.project / "guide.md").write_text("candidate-a\n", encoding="utf-8")
        git(self.project, "commit", "-qam", "Кандидат A")
        self.rev_a = git(self.project, "rev-parse", "HEAD").stdout.strip()
        self.run = self.project / ".sdlc" / "cycle-retry"
        self.run.mkdir(parents=True)
        for script in ("scope.py", "anti_bypass.py"):
            shutil.copy2(TOOLS / "gates" / script, self.run / script)
        scope = 'python3 .sdlc/cycle-retry/scope.py outside . cycle-retry "$PATCH"'
        anti = 'python3 .sdlc/cycle-retry/anti_bypass.py "$PATCH"'
        (self.project / ".sdlc" / "gates.md").write_text(
            "## Набор\n\n"
            "| Гейт | Вкл | Где отчитывается | Чем реализован |\n"
            "|---|---|---|---|\n"
            "| Тесты | да | этап 6 | `git --version` |\n"
            f"| Scope: файлы вне плана | да | этап 6 | `{scope}` |\n"
            f"| Анти-обход тест-гейта | да | этап 6 | `{anti}` |\n"
            "| Сборка | да | этап 6 | `git --version` |\n"
            "| Ревью независимым агентом | да | этап 6 | Встроенный исполнитель `sdlc-reviewer` |\n",
            encoding="utf-8")
        (self.project / ".sdlc" / "gate-context.json").write_text(json.dumps({
            "version": 1, "commands": [{"command": command, "inputs": {"PATCH": "chunk_patch"}}
                                       for command in (scope, anti)]}), encoding="utf8")

        fixture = test_proof_v2.ProofTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        os.environ["SDLC_AVAILABLE_SKILLS"] = "sdlc-reviewer"
        state = fixture.as_v24(json.loads(json.dumps(fixture.s)))
        for group in ("regression", "compatibility"):
            for row in state["contract"].get(group, []):
                row["command"] = row["command"].replace("python ", "python3 ", 1)
        for row in state["contract"].get("exposure", []):
            row["command"] = row["command"].replace("python ", "python3 ", 1)
        for kind in ("regression", "compatibility"):
            path = fixture.root / (kind + ".json")
            rows = json.loads(path.read_text(encoding="utf8"))
            for row in rows:
                row["command"] = row["command"].replace("python ", "python3 ", 1)
            path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf8")
            state["gates"][kind]["sha256"] = tools["digest"](path)
        for path in fixture.root.iterdir():
            if path.is_file():
                shutil.copy2(path, self.run / path.name)
        self.remap(state, fixture.root, self.base, self.rev_a)
        state["contract"]["projectGates"] = tools["project_gates"](self.run)
        rows = []
        for name, command in state["contract"]["projectGates"].items():
            row = dict(projectGate=name, command=command, revision=self.rev_a, exitCode=0,
                       status="pass", output="PASS", passed=True)
            if "scope.py" in command or "anti_bypass.py" in command:
                row.update(executor="attempt-evidence.py run-gate", attemptVerified=True)
            rows.append(row)
        project_gate = self.run / "project-gates.json"
        project_gate.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf8")
        state["gates"]["project"] = dict(path=project_gate.name, sha256=tools["digest"](project_gate),
                                         passed=True, revision=self.rev_a)
        state["step"] = "review"
        state["contract"]["claims"][0]["status"] = "REFUTED"
        state["review"]["claims"]["format"]["approved"] = False
        state["review"]["claims"]["format"]["reason"] = "Нет описания формата через document"
        state["review"]["revision"] = self.rev_a
        os.environ["SDLC_AVAILABLE_SKILLS"] = "sdlc-reviewer"
        review = tools["prevention_plan"](state, self.run)
        review.update(reviewer="reader", approved=True)
        review["challenges"]["format"] = dict(counterexample="Пустой раздел", detection="Сверить текст")
        state["prevention"] = review
        self.old = state
        tools["validate"](self.old, self.run)

    def remap(self, state, source_root, base, revision):
        def rewrite(value):
            if isinstance(value, dict):
                if value.get("revision") == "old":
                    value["revision"] = base
                elif value.get("revision") == "new":
                    value["revision"] = revision
                for item in value.values():
                    rewrite(item)
            elif isinstance(value, list):
                for item in value:
                    rewrite(item)
        rewrite(state)
        for path in self.run.iterdir():
            if not path.is_file() or path.suffix not in {".json", ""}:
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf8"))
            except ValueError:
                continue
            rewrite(payload)
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf8")
        def refresh(value):
            if isinstance(value, dict):
                if "path" in value and "sha256" in value and (self.run / value["path"]).is_file():
                    value["sha256"] = tools["digest"](self.run / value["path"])
                for item in value.values():
                    refresh(item)
            elif isinstance(value, list):
                for item in value:
                    refresh(item)
        refresh(state)

    def candidate_b(self):
        (self.project / "guide.md").write_text("candidate-b\n", encoding="utf-8")
        git(self.project, "commit", "-qam", "Кандидат B")
        rev_b = git(self.project, "rev-parse", "HEAD").stdout.strip()
        new = deepcopy(self.old)
        new["step"] = "candidate"
        for key in ("evidence", "gates", "review", "decision", "application", "reviewCounts"):
            new.pop(key, None)
        new["candidate"] = dict(revision=rev_b, paths=["guide.md"])
        new["attempts"] = list(self.old["attempts"]) + [
            dict(inputs="повтор", hypothesis="Исправить описание", revision=rev_b)]
        new["contract"]["claims"][0]["status"] = "UNVERIFIED"
        rejected = list(self.old.get("rejectedReviews", []))
        rejected.append(tools["hashlib"].sha256(tools["canonical"](self.old["review"]).encode("utf8")).hexdigest())
        new["rejectedReviews"] = rejected
        return new, rev_b

    @patch.dict(os.environ, SDLC_AVAILABLE_SKILLS="sdlc-reviewer")
    def test_direct_review_retry_keeps_rejection_and_accepts_new_head(self):
        new, rev_b = self.candidate_b()
        tools["transition"](self.old, new, self.run)
        self.assertEqual(new["candidate"]["revision"], rev_b)
        self.assertEqual(len(new["attempts"]), 2)
        self.assertEqual(self.old["review"]["claims"]["format"]["approved"], False)

    @patch.dict(os.environ, SDLC_AVAILABLE_SKILLS="sdlc-reviewer")
    def test_retry_rejects_head_different_from_new_candidate(self):
        new, rev_b = self.candidate_b()
        git(self.project, "checkout", "-q", self.rev_a)
        with self.assertRaisesRegex(ValueError, "HEAD не соответствует"):
            tools["transition"](self.old, new, self.run)

    @patch.dict(os.environ, SDLC_AVAILABLE_SKILLS="sdlc-reviewer")
    def test_retry_rejects_tampered_review_or_missing_attempt(self):
        new, _ = self.candidate_b()
        tampered = deepcopy(self.old)
        tampered["review"]["claims"]["format"]["reason"] = "подмена"
        with self.assertRaises(ValueError):
            tools["transition"](tampered, new, self.run)
        missing = deepcopy(new)
        missing["attempts"] = missing["attempts"][1:]
        with self.assertRaisesRegex(ValueError, "истори|попытк"):
            tools["transition"](self.old, missing, self.run)


if __name__ == "__main__":
    unittest.main()
