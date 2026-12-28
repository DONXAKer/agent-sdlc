#!/usr/bin/env python3
"""C v2 согласует файловый снимок с локальной установкой навыков и кэшами сборки."""

import json
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
sys.path.insert(0, str(ROOT / "test"))
proof = runpy.run_path(str(TOOL))


def write_tree(root, files):
    root.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf8")


def make_cycle(project):
    cycle = project / ".sdlc" / "cycle"
    cycle.mkdir(parents=True)
    state = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))
    path = cycle / "state.json"
    path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf8")
    return cycle, path, state


class SnapshotCompositionTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)

    def trees(self, name, product):
        source = self.tmp / name / "source"
        isolated = self.tmp / name / "isolated"
        target = self.tmp / name / "target"
        write_tree(source, {product: "base\n", "rules.md": "rules\n"})
        write_tree(isolated, {product: "candidate\n", "rules.md": "rules\n",
                              ".agents/skills/sdlc-run/SKILL.md": "tracked skill\n"})
        write_tree(target, {product: "candidate\n", "rules.md": "rules\n",
                            ".agents/skills/sdlc-run/SKILL.md": "tracked skill\n"})
        cycle, state_path, state = make_cycle(target)
        state["candidate"] = {"paths": [product], "revision": proof["revision_of"](proof["snapshot_files"](isolated))}
        state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf8")
        return source, isolated, target, cycle, state_path, state

    def test_snapshot_keeps_named_directories(self):
        project = self.tmp / "clean"
        write_tree(project, {"guide.md": "ok\n", ".agents/skills/x.md": "skill\n",
                             "server/.gradle/cache.bin": "cache\n"})
        files = proof["snapshot_files"](project)
        self.assertIn(".agents/skills/x.md", files)
        self.assertIn("server/.gradle/cache.bin", files)
        self.assertNotIn(".git/config", files)

    def compare(self, state_path, source, isolated):
        result = subprocess.run(
            [sys.executable, str(TOOL), str(state_path), "--compare-trees",
             "--base", str(source), "--work", str(isolated)],
            capture_output=True, text=True, encoding="utf8")
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout), result.stderr

    def apply_record(self, state, cycle, isolated):
        state = json.loads(json.dumps(state))
        state["step"] = "applied"
        proof["record_applied_tree"](state, cycle)
        return state

    def test_environment_cannot_expand_between_compare_and_apply(self):
        source, isolated, target, cycle, state_path, state = self.trees("drift", "lib.txt")
        local = target / "cache.bin"
        local.write_bytes(b"old")
        self.compare(state_path, source, isolated)
        local.write_bytes(b"new")
        with self.assertRaisesRegex(ValueError, "cache.bin"):
            proof["record_applied_tree"](state, cycle)
        local.write_bytes(b"old")
        (target / "unexpected.txt").write_bytes(b"extra")
        with self.assertRaisesRegex(ValueError, "unexpected.txt"):
            proof["record_applied_tree"](state, cycle)
        self.assertFalse((cycle / "applied-tree.json").exists())

    def test_receipt_replaces_link_without_mutating_product(self):
        source, isolated, target, cycle, state_path, state = self.trees("links", "lib.txt")
        product = target / "lib.txt"
        before = product.read_bytes()
        for name in ("tree-compare.json", "applied-tree.json"):
            (cycle / name).hardlink_to(product)
        proof["record_tree_compare"](state, cycle, source, isolated)
        proof["record_applied_tree"](state, cycle)
        self.assertEqual(before, product.read_bytes())
        for name in ("tree-compare.json", "applied-tree.json"):
            self.assertFalse((cycle / name).samefile(product))

    def run_project(self, name, product):
        source, isolated, target, cycle, state_path, state = self.trees(name, product)

        clean_report, _ = self.compare(state_path, source, isolated)
        self.assertEqual(clean_report["targetOnly"], [])
        self.apply_record(state, cycle, isolated)
        proof["require_snapshot_applied_tree"](target, cycle, state["candidate"]["revision"])

        (target / ".agents/skills/project-install.md").write_text("local install\n", encoding="utf8")
        cache = target / "server/.gradle/cache.bin"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text("cache\n", encoding="utf8")
        report, stderr = self.compare(state_path, source, isolated)
        self.assertIn(".agents/skills/project-install.md", report["targetOnly"])
        self.assertIn("server/.gradle/cache.bin", report["targetOnly"])
        self.assertIn(".agents/skills/project-install.md", stderr)
        self.apply_record(state, cycle, isolated)
        proof["require_snapshot_applied_tree"](target, cycle, state["candidate"]["revision"])
        self.assertTrue((target / ".agents/skills/project-install.md").is_file())
        self.assertTrue((target / "server/.gradle/cache.bin").is_file())

        (target / product).write_text("changed product\n", encoding="utf8")
        with self.assertRaisesRegex(ValueError, product):
            proof["require_snapshot_applied_tree"](target, cycle, state["candidate"]["revision"])
        (target / product).write_text("candidate\n", encoding="utf8")

        skill = target / ".agents/skills/sdlc-run/SKILL.md"
        skill.write_text("changed tracked skill\n", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "SKILL.md"):
            proof["require_snapshot_applied_tree"](target, cycle, state["candidate"]["revision"])
        skill.write_text("tracked skill\n", encoding="utf8")

        (target / "stray.txt").write_text("extra\n", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "stray.txt"):
            proof["require_snapshot_applied_tree"](target, cycle, state["candidate"]["revision"])
        (target / "stray.txt").unlink()

        (target / ".agents/skills/project-install.md").write_text("mutated install\n", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "project-install.md"):
            proof["require_snapshot_applied_tree"](target, cycle, state["candidate"]["revision"])
        (target / ".agents/skills/project-install.md").write_text("local install\n", encoding="utf8")
        proof["require_snapshot_applied_tree"](target, cycle, state["candidate"]["revision"])

        import test_proof_v2
        fixture = test_proof_v2.ProofTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        evidence = fixture.root / fixture.s["evidence"]["format"]["open"]["path"]
        evidence.write_text("substituted\n", encoding="utf8")
        with self.assertRaises(ValueError):
            proof["validate"](fixture.s, fixture.root)

    def test_two_unrelated_projects_cover_clean_install_cache_and_negatives(self):
        self.run_project("ledger-notes", "notes.md")
        self.run_project("catalog-api", "catalog.json")


if __name__ == "__main__":
    unittest.main()
