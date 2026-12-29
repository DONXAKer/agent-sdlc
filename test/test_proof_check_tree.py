"""Проверки поставляемого CLI на двух независимых деревьях."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "implementations/codex/skills/sdlc-verify/tools/proof_cycle.py"
CANON = ROOT / "implementations/runner-contract/tools/proof_cycle.py"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def snapshot(root):
    files = {f.name: sha(f.read_bytes()) for f in root.iterdir() if f.is_file()}
    return sha(json.dumps(files, sort_keys=True).encode())


def git(root, *args):
    return subprocess.check_output(
        ["git", "-c", "core.autocrlf=false", "-c", "user.name=test",
         "-c", "user.email=test@example.invalid", *args], cwd=root).decode().strip()


def commit(root, message):
    git(root, "add", ".")
    git(root, "commit", "-qm", message, "--allow-empty")
    return git(root, "rev-parse", "HEAD")


def fixture(directory, baseline, revision, gates):
    """Минимальный кандидат C 2.4 с отдельными входами и отложенным контролем."""
    task = "Обновить текст"
    action = "Прочитать файл"
    claim = dict(id="text", observationInterface="file", action=action,
                 expected="new", status="UNVERIFIED")
    base = directory / "base.json"
    record = {}
    for channel, line in (("open", 1), ("hidden", 2)):
        record[channel] = False
        record[channel + "Observation"] = dict(
            interface="file", scenario=channel, action=action, expected="new", actual="old",
            inputs={"line": line}, passed=False, revision=baseline, executedChecks=1)
    base.write_text(json.dumps(record), encoding="utf8")
    levels = {name: dict(context=actor, model=actor, isolation="separate", inputAccess=actor,
                         oracleIndependent=name != "open", hostCheck="none")
              for name, actor in (("open", "author"), ("additional", "reviewer"), ("hidden", "host"))}
    levels["hidden"].update(classification="additional", hostCheck="local-analog")
    contract = dict(
        contractVersion="2.4", task=task, author="author", seriesId="sample", claims=[claim],
        projectGates=gates, allowed=["data.txt"], protected=["rules"], protectedChecks=["rules"],
        observationInterfaces={"file": dict(environment=["Python"], fields=["line"])},
        exposure=[dict(id="read", kind="job", command="python read.py", locator="read.py",
                       claims=["text"], inspect=dict(summary=action, steps=[action]))],
        verificationProfile="independent-v1", coverage={"text": [task]}, uncovered=[],
        sourceTextRef=dict(text=task, sha256=sha(task.encode()),
                           lines={"1": dict(kind="requirement", claims=["text"])}),
        independence=dict(profile="isolated", externalValidation="local-analog",
                          externalStand=False, levels=levels),
        regression=[dict(name="read", command="python read.py")],
        compatibility=[dict(name="write", command="python write.py")])
    return dict(
        schema_version="agent-sdlc/state/v2", step="candidate", contract=contract,
        budget=dict(limit=3), previousRuns=[], usage=None,
        attempts=[dict(inputs=task, hypothesis=action, revision=revision)],
        evidencePlan={"text": dict(procedure=action, postcondition=dict(id="text"))},
        controls={"text": dict(status="deferred-to-candidate", reviewerReason="Новый текст отсутствует",
                               acceptanceAssertions=["Строка содержит new"])},
        baseline=dict(revision=baseline, results={"text": dict(
            path=base.name, sha256=sha(base.read_bytes()), revision=baseline, passed=False)}),
        candidate=dict(revision=revision, paths=["data.txt"]))


class CheckTreeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.base, self.work = root / "base", root / "work"
        self.base.mkdir()
        (self.base / "rules").write_bytes(b"fixed")
        (self.base / "data.txt").write_bytes(b"old")
        self.directory = root / "state"
        self.directory.mkdir()

    def prepare(self, use_git):
        gates = {}
        if use_git:
            git(self.base, "init", "-q")
            git(self.base, "config", "core.filemode", "false")
            baseline = commit(self.base, "База")
            git(self.base, "clone", "-q", "--no-local", ".", str(self.work))
            git(self.work, "config", "core.filemode", "false")
            gates = {"scope": "python scope.py", "anti": "python anti_bypass.py"}
            # Валидатор сверяет Git-гейты у state.json. Проверка --work обязана быть отдельной.
            self.directory = self.work / ".sdlc" / "sample"
            self.directory.mkdir(parents=True)
        else:
            baseline = snapshot(self.base)
            shutil.copytree(self.base, self.work)
        self.data = self.work / "data.txt"
        self.data.write_bytes(b"new")
        revision = commit(self.work, "Кандидат") if use_git else snapshot(self.work)
        self.state = fixture(self.directory, baseline, revision, gates)

    def check(self, error=None, work=None):
        state = self.directory / "state.json"
        state.write_text(json.dumps(self.state), encoding="utf8")
        result = subprocess.run([sys.executable, "-B", CLI, state, "--check-tree",
                                 "--base", self.base, "--work", work or self.work],
                                capture_output=True, text=True, encoding="utf8")
        if error is None:
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual("candidate", result.stdout.strip())
        else:
            self.assertNotEqual(0, result.returncode)
            self.assertIn(error, result.stderr)

    def test_delivery(self):
        self.assertEqual(CANON.read_bytes(), CLI.read_bytes())
        self.assertEqual(CANON.read_bytes(), (ROOT / "implementations/claude-code/skills/sdlc-verify/tools/proof_cycle.py").read_bytes())

    def test_git(self):
        self.prepare(True)
        self.check()
        other = self.work.parent / "other"
        git(self.work, "clone", "-q", "--no-local", ".", str(other))
        commit(other, "Та же копия с другим HEAD")
        self.check("HEAD", other)
        self.check("корень", self.work / ".sdlc")
        git(other, "checkout", "-q", self.state["candidate"]["revision"])
        data = other / "data.txt"
        stat = data.stat()
        git(other, "update-index", "--assume-unchanged", "data.txt")
        data.write_bytes(b"bad")
        os.utime(data, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.check("Файлы дерева", other)
        data.write_bytes(b"new")
        self.check(work=other)
        (other / "extra").write_bytes(b"x")
        self.check("Лишние файлы", other)
        git(other, "add", "extra")
        self.check("Индекс", other)

    def commit_index(self):
        git(self.work, "commit", "-qm", "Изменить запись дерева")
        revision = git(self.work, "rev-parse", "HEAD")
        self.state["candidate"]["revision"] = revision
        self.state["attempts"][0]["revision"] = revision

    def test_protected_mode(self):
        self.prepare(True)
        git(self.work, "update-index", "--chmod=+x", "rules")
        self.commit_index()
        self.check("защищённый файл")

    def test_unplanned_gitlink(self):
        self.prepare(True)
        revision = self.state["candidate"]["revision"]
        git(self.work, "update-index", "--add", "--cacheinfo", "160000," + revision + ",module")
        self.commit_index()
        (self.work / "module").mkdir()
        self.check("вне allowed")

    def test_dirty_submodule(self):
        self.prepare(True)
        module = self.work.parent / "source"
        module.mkdir()
        git(module, "init", "-q")
        (module / "part.txt").write_bytes(b"first")
        commit(module, "Файл подмодуля")
        git(self.work, "-c", "protocol.file.allow=always", "submodule", "add",
            "-q", str(module), "module")
        self.commit_index()
        self.state["contract"]["allowed"].extend(
            [".gitmodules", "module", "module/.git", "module/part.txt"])
        git(self.work, "config", "diff.ignoreSubmodules", "all")
        self.check()
        (self.work / "module/part.txt").write_bytes(b"other")
        self.check("Файлы дерева")

    def test_nested_submodules(self):
        self.prepare(True)
        source = self.work.parent / "leaf"
        source.mkdir()
        git(source, "init", "-q")
        (source / "piece.txt").write_bytes(b"first")
        commit(source, "Файл нижнего уровня")
        # Число уровней задаёт только фикстура. Каждый родитель скрывает дочерние изменения.
        depth = 4
        for level in range(depth - 1):
            parent = self.work.parent / str(level)
            parent.mkdir()
            git(parent, "init", "-q")
            git(parent, "-c", "protocol.file.allow=always", "submodule", "add",
                "-q", str(source), "child")
            commit(parent, "Подмодуль")
            source = parent
        git(self.work, "-c", "protocol.file.allow=always", "submodule", "add",
            "-q", str(source), "module")
        self.commit_index()
        git(self.work, "-c", "protocol.file.allow=always", "submodule", "update",
            "--init", "--recursive", "-q")
        allowed = self.state["contract"]["allowed"]
        allowed.append(".gitmodules")
        path = "module"
        for level in range(depth):
            git(self.work / path, "config", "diff.ignoreSubmodules", "all")
            allowed.extend([path, path + "/.git"])
            if level < depth - 1:
                allowed.append(path + "/.gitmodules")
                path += "/child"
        allowed.append(path + "/piece.txt")
        self.check()
        leaf = self.work / path
        (leaf / "piece.txt").write_bytes(b"other")
        self.check("Файлы дерева")
        (leaf / "piece.txt").write_bytes(b"first")
        self.check()

    def test_snapshot(self):
        self.prepare(False)
        self.check()
        self.data.write_bytes(b"bad")
        self.check("снимком дерева")
        self.data.write_bytes(b"new")
        (self.work / "extra").touch()
        self.check("снимком дерева")

    def check_limits(self, use_git):
        self.prepare(use_git)
        self.state["contract"]["allowed"] = ["other"]
        self.state["candidate"]["paths"] = ["other"]
        self.check("вне allowed")
        (self.work / "rules").write_bytes(b"changed")
        if use_git:
            git(self.work, "add", "rules")
            self.commit_index()
        else:
            revision = snapshot(self.work)
            self.state["candidate"]["revision"] = revision
            self.state["attempts"][0]["revision"] = revision
        self.check("защищённый файл")

    def test_git_limits(self):
        self.check_limits(True)

    def test_snapshot_limits(self):
        self.check_limits(False)


if __name__ == "__main__":
    unittest.main()
