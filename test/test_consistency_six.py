"""Согласованность архива, проверок применения и установок C."""
from copy import deepcopy
import json
from pathlib import Path
import os
import shlex
import subprocess
import sys
import tempfile
import unittest

import test_issue_435
import test_issue_439
import test_issue_447
import test_proof_v2

tools = test_proof_v2.tools


class ConsistencyTest(unittest.TestCase):
    def fixture(self, cls):
        case = cls()
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def project(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return Path(temp.name)

    def test_nested_archive(self):
        case = self.fixture(test_issue_435.Issue435Test)
        leaf = case.root / "leaf.json"
        leaf.write_bytes(case.source.read_bytes())
        case.fixture.store(case.src_ref, dict(path=leaf.name, sha256=tools["digest"](leaf)))
        for channel in ("open", "hidden"):
            ref = case.s["evidence"]["format"][channel]
            obs = tools["load"](case.root / ref["path"])
            obs["actual"]["source"] = case.src_ref
            case.fixture.store(ref, obs)
            review = case.s["review"]["claims"]["format"][channel + "Evidence"]
            review.update(actual=obs["actual"], source=case.src_ref)
        tools["validate"](case.s, case.root)
        archive = case.root / "nested.zip"
        tools["export_archive"](case.s, case.root, archive)
        restored = case.root / "restored"
        tools["restore_archive"](archive, restored)
        self.assertEqual(tools["load"](restored / case.source.name)["sha256"], tools["digest"](restored / leaf.name))
        leaf.write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "Изменено свидетельство"):
            tools["export_archive"](case.s, case.root, archive)

    def test_prior_history(self):
        case = self.fixture(test_issue_447.Issue447Test)
        path = case.first / "state.json"
        prior = tools["load"](path)
        history = case.first / "history"
        history.mkdir()
        (history / (tools["digest"](path) + ".json")).write_bytes(path.read_bytes())
        del prior["review"]
        case.state["previousRuns"][0]["sha256"] = test_issue_447.write_json(path, prior)
        for file in case.fixture.root.iterdir():
            if file.is_file():
                (case.root / file.name).write_bytes(file.read_bytes())
        expected = tools["series_findings"](case.state, case.root)
        self.assertEqual(len(expected), 1)
        archive = case.root / "series.zip"
        tools["export_archive"](case.state, case.root, archive)
        restored = case.root / "restored"
        state = tools["restore_archive"](archive, restored)
        self.assertEqual(tools["series_findings"](state, restored), expected)

    def test_local_deletion(self):
        project = self.project()
        root = project / ".sdlc" / "sample"
        root.mkdir(parents=True)
        (project / "product").write_bytes(b"ok")
        files = tools["snapshot_files"](project)
        rev = tools["revision_of"](files)
        local = project / "local.txt"
        local.write_bytes(b"settings")
        record = dict(candidateFiles=files, environmentFiles={local.name: tools["digest"](local)}, revision=rev)
        tools["write_tree_receipt"](root, tools["TREE_COMPARE"], record)
        state = dict(candidate=dict(revision=rev))
        tools["record_applied_tree"](state, root)
        local.unlink()
        for name, args in (
            ("record_applied_tree", (state, root)),
            ("require_snapshot_applied_tree", (project, root, rev)),
            ("require_git_applied_tree", (project, root, lambda *args: "")),
        ):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "local.txt"):
                tools[name](*args)

    def test_stale_kit(self):
        project = self.project()
        local = test_issue_439.write_kit(project / ".agents/skills", "2.4", "run")
        active = test_issue_439.write_kit(project / "active", "2.4", "run")
        tool = active / "sdlc-verify/tools/proof_cycle.py"
        self.assertTrue(tools["check_kit"](project, active=tool, home=project / "home")["compatible"])
        (local / "sdlc-verify/tools/proof_cycle.py").write_bytes(tool.read_bytes() + b"# old")
        self.assertFalse(tools["check_kit"](project, active=tool, home=project / "home")["compatible"])

    def test_external_transition(self):
        case = self.fixture(test_proof_v2.ProofTest)
        old = case.as_v24(deepcopy(case.s))
        old["step"] = "review"
        for key in ("decision", "application"):
            old.pop(key)
        new = deepcopy(old)
        new["step"] = "verified"
        new["contract"]["independence"]["externalValidation"] = "passed"
        with self.assertRaises(ValueError):
            tools["transition"](old, new, case.root)
        ref = new["externalEvidence"] = dict(path="external.json", revision="new", passed=True)
        case.store(ref, dict(revision="new", passed=True, executor="stand"))
        tools["transition"](old, new, case.root)
        tools["transition"](old, new, case.root, replay=True)
        changed = deepcopy(new)
        changed["contract"]["allowed"].append("extra.txt")
        with self.assertRaises(ValueError):
            tools["transition"](old, changed, case.root)
        with self.assertRaises(ValueError):
            tools["transition"](new, old, case.root)
        (case.root / ref["path"]).write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "Недостоверное"):
            tools["transition"](old, new, case.root)
        case.store(ref, dict(revision="other", passed=True, executor="stand"))
        with self.assertRaises(ValueError):
            tools["transition"](old, new, case.root)

    def test_update_arguments(self):
        project = self.project() / "Проект с пробелами"
        test_issue_439.write_kit(project / ".agents/skills", "2.4", "run")
        report = tools["check_kit"](project, home=project / "home")
        installer = test_proof_v2.ROOT / "implementations/codex/install-codex.py"
        result = subprocess.run([sys.executable, str(installer), "--project", str(project), "--check"],
                                capture_output=True, encoding="utf8")
        hint = next(line for line in result.stdout.splitlines() if line.startswith("Обновление: "))
        for command in (report["update"], hint.split(": ", 1)[1]):
            with self.subTest(command=command):
                args = command.split(" ", 2)[2]
                probe = [sys.executable, "-c", "import sys, json; print(json.dumps(sys.argv[1:]))"]
                prefix = subprocess.list2cmdline(probe) if os.name == "nt" else shlex.join(probe)
                output = subprocess.check_output(prefix + " " + args, shell=True, encoding="utf8")
                self.assertEqual(json.loads(output), ["--project", str(project.resolve())])


if __name__ == "__main__":
    unittest.main()
