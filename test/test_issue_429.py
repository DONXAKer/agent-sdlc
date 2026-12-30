#!/usr/bin/env python3
"""C v2 отличает SHA-256 снимка от Git-редакции до дорогих проверок."""

import hashlib
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
proof_cycle = runpy.run_path(str(ROOT / "implementations/runner-contract/tools/proof_cycle.py"))
TOOLS = ROOT / "implementations/claude-code/skills/sdlc-verify/tools"


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True, encoding="utf-8")


class GitCandidateRevisionTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name) / "ledger-app"
        self.project.mkdir()
        git(self.project, "init", "-q")
        git(self.project, "config", "user.email", "test@example.invalid")
        git(self.project, "config", "user.name", "Тест")
        git(self.project, "config", "core.autocrlf", "false")
        (self.project / "app.py").write_text("value = 1\n", encoding="utf-8")
        (self.project / ".gitignore").write_text(".sdlc/\n", encoding="utf-8")
        git(self.project, "add", ".")
        git(self.project, "commit", "-qm", "База")
        self.base = git(self.project, "rev-parse", "HEAD").stdout.strip()
        (self.project / "app.py").write_text("value = 2\n", encoding="utf-8")
        git(self.project, "add", "app.py")
        git(self.project, "commit", "-qm", "Кандидат")
        self.cand = git(self.project, "rev-parse", "HEAD").stdout.strip()
        self.run = self.project / ".sdlc" / "cycle-git"
        self.run.mkdir(parents=True)
        self.scope = 'python tools/gates/scope.py outside . cycle-git "$PATCH"'
        self.anti = 'python tools/gates/anti_bypass.py "$PATCH"'
        self.write_gates(scope=True)
        (self.run / "state.json").write_text("{}", encoding="utf-8")

    def write_gates(self, scope):
        rows = [
            "| Гейт | Вкл | Где отчитывается | Чем реализован |",
            "|---|---|---|---|",
            "| Тесты | да | этап 6 | `git --version` |",
        ]
        if scope:
            rows.extend([
                f"| Scope: файлы вне плана | да | этап 6 | `{self.scope}` |",
                f"| Анти-обход тест-гейта | да | этап 6 | `{self.anti}` |",
            ])
        (self.project / ".sdlc" / "gates.md").write_text(
            "## Набор\n\n" + "\n".join(rows) + "\n", encoding="utf-8")

    def state(self, revision, baseline=None, gates=None):
        return {
            "step": "candidate",
            "baseline": {"revision": baseline or self.base},
            "candidate": {"revision": revision, "paths": ["app.py"]},
            "contract": {"projectGates": gates if gates is not None else proof_cycle["project_gates"](self.run)},
        }

    def test_project_gates_warn_before_first_edit(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "implementations/runner-contract/tools/proof_cycle.py"),
             str(self.run / "state.json"), "--project-gates"],
            capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Scope: файлы вне плана", proc.stderr)
        self.assertIn("Git-редакцию", proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertIn("Scope: файлы вне плана", payload)

    def test_clean_git_candidate_is_accepted(self):
        proof_cycle["require_git_candidate"](self.state(self.cand), self.run)

    def test_snapshot_sha_is_rejected_before_expensive_checks(self):
        snapshot = "a" * 64
        with self.assertRaisesRegex(ValueError, "Scope: файлы вне плана") as error:
            proof_cycle["require_git_candidate"](self.state(snapshot, baseline=snapshot), self.run)
        self.assertIn("контрольная сумма снимка", str(error.exception))
        self.assertIn("технический коммит", str(error.exception))

    def test_head_mismatch_and_dirty_tree_are_rejected(self):
        git(self.project, "checkout", "-q", self.base)
        with self.assertRaisesRegex(ValueError, "HEAD не соответствует"):
            proof_cycle["require_git_candidate"](self.state(self.cand), self.run)
        git(self.project, "checkout", "-q", self.cand)
        (self.project / "app.py").write_text("value = 3\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "дерево кандидата изменено"):
            proof_cycle["require_git_candidate"](self.state(self.cand), self.run)

    @patch.dict(os.environ, SDLC_AVAILABLE_SKILLS="sdlc-reviewer")
    def test_replay_rejected_candidate_on_new_head(self):
        tool = ROOT / "implementations/codex/skills/sdlc-verify/tools/proof_cycle.py"
        api = runpy.run_path(str(tool))
        # Реальный переход проверяет исполнимость полного набора до первой попытки.
        for script in ("scope.py", "anti_bypass.py"):
            (self.run / script).write_bytes((TOOLS / "gates" / script).read_bytes())
        self.scope = self.scope.replace("tools/gates/", ".sdlc/cycle-git/")
        self.anti = self.anti.replace("tools/gates/", ".sdlc/cycle-git/")
        self.write_gates(scope=True)
        with (self.run.parent / "gates.md").open("a", encoding="utf8") as gates:
            gates.write("| Сборка | да | этап 6 | `git --version` |\n"
                        "| Ревью независимым агентом | да | этап 6 | Встроенный исполнитель `sdlc-reviewer` |\n")
        (self.run.parent / "gate-context.json").write_text(json.dumps({
            "version": 1, "commands": [{"command": command, "inputs": {"PATCH": "chunk_patch"}}
                                        for command in (self.scope, self.anti)]}), encoding="utf8")
        state = json.loads((ROOT / "templates/initial-v2.json").read_bytes())
        state["contract"]["projectGates"] = api["project_gates"](self.run)
        claim = state["contract"]["claims"][0]
        target = self.run / "state.json"
        target.unlink()

        def advance(step, **fields):
            state.update(step=step, **fields)
            path = self.run / "next.json"
            path.write_bytes(api["encoded"](state))
            args = [str(tool), str(path), "--advance"]
            if target.exists():
                args.extend(["--previous", str(target)])
            with patch.object(sys, "argv", args):
                api["main"]()

        advance("contract")
        for index in range(2):
            if index:
                # Сохраняем отказ первой попытки до создания второй редакции.
                previous = hashlib.sha256(api["canonical"](state).encode()).hexdigest()
                state["procedureRevisions"] = [dict(reason="invalid-procedure",
                    detail="Уточнить наблюдение", previousSha256=previous)]
                for key in ("controls", "baseline", "candidate", "prevention"):
                    del state[key]
            advance("evidencePlan", evidencePlan={"format": dict(
                procedure=f"Проверить вариант {index}", postcondition=dict(id="format"))})
            review = api["prevention_plan"](state, self.run)
            review.update(reviewer="reader", approved=True)
            review["challenges"]["format"] = dict(counterexample="Нет заголовка", detection="Сверить первую строку")
            advance("controls", prevention=review, controls={"format": dict(status="deferred-to-candidate",
                reviewerReason="Нужна новая редакция", acceptanceAssertions=["Сверить формат"])})
            saved_controls = api["load"](target)
            observation = dict(interface=claim["observationInterface"], action=claim["action"],
                               expected=claim["expected"], scenario="open", revision=self.base,
                               inputs=dict(line=1), actual="Нет описания", passed=False)
            path = self.run / "base.json"
            path.write_bytes(api["encoded"](dict(open=False, openObservation=observation)))
            ref = dict(path=path.name, sha256=api["digest"](path), revision=self.base, passed=False)
            advance("baseline", baseline=dict(revision=self.base, results={"format": ref}))
            for replacement in (None, dict(review, reviewer="author", approved=False)):
                altered = dict(state, prevention=replacement)
                with self.assertRaisesRegex(ValueError, "Изменён независимый разбор"):
                    api["transition"](saved_controls, altered, self.run, historical=True, replay=True)
            revision = self.cand
            if index:
                (self.project / "app.py").write_text("value = 3\n", encoding="utf-8")
                git(self.project, "commit", "-qam", "Вторая редакция")
                revision = git(self.project, "rev-parse", "HEAD").stdout.strip()
            state["attempts"].append(dict(inputs=f"Вариант {index}", hypothesis="Добавить описание", revision=revision))
            advance("candidate", candidate=dict(revision=revision, paths=["guide.md"]))

        api["validate"](state, self.run)
        api["verified_chain"](state, self.run)
        for key in ("candidate", "baseline"):
            invalid = self.state(self.cand)
            invalid[key]["revision"] = "a" * 64
            with self.assertRaisesRegex(ValueError, "Git-редакцию"):
                api["require_git_candidate"](invalid, self.run, replay=True)
        snapshot = next((self.run / "history").glob("[0-9a-f]*.json"))
        snapshot.write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "Повреждена история"):
            api["verified_chain"](state, self.run)


    def test_file_route_without_git_gates_keeps_snapshot(self):
        self.write_gates(scope=False)
        snapshot = proof_cycle["revision_of"](proof_cycle["snapshot_files"](self.project))
        proof_cycle["require_git_candidate"](
            self.state(snapshot, baseline="b" * 64, gates=proof_cycle["project_gates"](self.run)),
            self.run)

    def test_attempt_evidence_rejects_snapshot_and_keeps_receipts_on_git(self):
        (self.run / "state.json").write_text(json.dumps({
            "schema_version": "agent-sdlc/state/v2",
            "step": "candidate",
            "baseline": {"revision": "c" * 64},
            "candidate": {"revision": "d" * 64, "paths": ["app.py"]},
            "contract": {"allowed": ["app.py"], "claims": [{"id": "c1"}]},
        }, ensure_ascii=False), encoding="utf-8")
        failed = subprocess.run(
            [sys.executable, str(TOOLS / "attempt-evidence.py"), "write",
             str(self.project), "cycle-git", "1", "1", "--tests-cmd", "git --version"],
            cwd=self.project, capture_output=True, text=True, encoding="utf-8")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("SHA-256 снимка", failed.stdout + failed.stderr)

        (self.run / "state.json").write_text(json.dumps({
            "schema_version": "agent-sdlc/state/v2",
            "step": "candidate",
            "baseline": {"revision": self.base},
            "candidate": {"revision": self.cand, "paths": ["app.py"]},
            "contract": {"allowed": ["app.py"], "claims": [{"id": "c1"}]},
        }, ensure_ascii=False), encoding="utf-8")
        written = subprocess.run(
            [sys.executable, str(TOOLS / "attempt-evidence.py"), "write",
             str(self.project), "cycle-git", "1", "1", "--tests-cmd", "git --version"],
            cwd=self.project, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(written.returncode, 0, written.stdout + written.stderr)
        verified = subprocess.run(
            [sys.executable, str(TOOLS / "attempt-evidence.py"), "verify",
             str(self.project), "cycle-git", "1", "1"],
            cwd=self.project, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
        self.assertTrue((self.run / "chunk-1-attempt-1-evidence.json").is_file())

    def test_independent_project_reproduces_the_same_rule(self):
        other = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(other, ignore_errors=True))
        git(other, "init", "-q")
        git(other, "config", "user.email", "other@example.invalid")
        git(other, "config", "user.name", "Другой")
        (other / "notes.md").write_text("one\n", encoding="utf-8")
        git(other, "add", ".")
        git(other, "commit", "-qm", "База")
        base = git(other, "rev-parse", "HEAD").stdout.strip()
        (other / "notes.md").write_text("two\n", encoding="utf-8")
        git(other, "add", "notes.md")
        git(other, "commit", "-qm", "Кандидат")
        cand = git(other, "rev-parse", "HEAD").stdout.strip()
        run = other / ".sdlc" / "other-cycle"
        run.mkdir(parents=True)
        (other / ".sdlc" / "gates.md").write_text(
            "## Набор\n\n"
            "| Гейт | Вкл | Где отчитывается | Чем реализован |\n"
            "|---|---|---|---|\n"
            "| Scope: файлы вне плана | да | этап 6 | `python gates/scope.py` |\n",
            encoding="utf-8")
        state = {
            "step": "candidate",
            "baseline": {"revision": base},
            "candidate": {"revision": "e" * 64, "paths": ["notes.md"]},
            "contract": {"projectGates": proof_cycle["project_gates"](run)},
        }
        with self.assertRaisesRegex(ValueError, "Scope: файлы вне плана"):
            proof_cycle["require_git_candidate"](state, run)
        state["candidate"]["revision"] = cand
        proof_cycle["require_git_candidate"](state, run)


if __name__ == "__main__":
    unittest.main()
