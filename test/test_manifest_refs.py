"""Регрессии транзитивного обхода changelog/manifest."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/claude-code/skills/sdlc-verify/tools/manifest-refs.py"


def run_tool(root, manifest, *extra):
    proc = subprocess.run(
        [sys.executable, str(TOOL), str(root), str(manifest), *extra],
        capture_output=True, text=True, encoding="utf-8")
    return proc.returncode, json.loads(proc.stdout)


class ManifestRefsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_liquibase_xml_follows_include_and_sqlfile(self):
        db = self.root / "db"
        nested = db / "nested"
        nested.mkdir(parents=True)
        (nested / "baseline.xml").write_text(
            '<databaseChangeLog><include file="001.sql"/></databaseChangeLog>', encoding="utf-8")
        (nested / "001.sql").write_text("create table t(id int);\n", encoding="utf-8")
        (db / "changelog.xml").write_text(
            '<databaseChangeLog>'
            '<include file="nested/baseline.xml" relativeToChangelogFile="true"/>'
            '<changeSet id="2" author="a"><sqlFile path="extra.sql" relativeToChangelogFile="true"/></changeSet>'
            '</databaseChangeLog>', encoding="utf-8")
        (db / "extra.sql").write_text("alter table t add name text;\n", encoding="utf-8")
        code, result = run_tool(self.root, "db/changelog.xml")
        self.assertEqual(code, 0, result)
        self.assertEqual(result["files"], [
            "db/changelog.xml", "db/nested/baseline.xml", "db/nested/001.sql", "db/extra.sql"])
        self.assertEqual(result["missing"], [])

    def test_json_and_yaml_manifests_use_same_rule(self):
        (self.root / "a.sql").write_text("select 1;\n", encoding="utf-8")
        (self.root / "changelog.json").write_text(
            json.dumps({"include": "a.sql"}), encoding="utf-8")
        (self.root / "changelog.yaml").write_text("include: a.sql\n", encoding="utf-8")
        for name in ("changelog.json", "changelog.yaml"):
            code, result = run_tool(self.root, name)
            self.assertEqual(code, 0, result)
            self.assertIn(name, result["files"])
            self.assertIn("a.sql", result["files"])

    def test_missing_cycle_and_escape_are_explicit(self):
        (self.root / "changelog.xml").write_text(
            '<databaseChangeLog>'
            '<include file="missing.xml"/>'
            '<include file="cycle.xml"/>'
            '<include file="../outside.sql"/>'
            '</databaseChangeLog>', encoding="utf-8")
        (self.root / "cycle.xml").write_text(
            '<databaseChangeLog><include file="changelog.xml"/></databaseChangeLog>', encoding="utf-8")
        code, result = run_tool(self.root, "changelog.xml")
        self.assertEqual(code, 1)
        self.assertIn("missing.xml", result["missing"])
        self.assertTrue(result["cycles"])
        self.assertTrue(any("вне корня" in item for item in result["unsupported"]))

    def test_json_nested_refs_use_the_enclosed_relative_flag(self):
        db = self.root / "db"
        db.mkdir()
        (db / "nested.xml").write_text("<databaseChangeLog/>", encoding="utf-8")
        (db / "changelog.json").write_text(json.dumps({"databaseChangeLog": [
            {"include": {"file": "nested.xml"}},
            {"changeSet": {"changes": [
                {"sqlFile": {"path": "missing.sql", "relativeToChangelogFile": False}},
            ]}},
        ]}), encoding="utf-8")
        code, result = run_tool(self.root, "db/changelog.json")
        self.assertEqual(code, 1, result)
        self.assertIn("db/nested.xml", result["files"])
        self.assertEqual(result["missing"], ["missing.sql"])

    def test_limit_stops_unbounded_walk(self):
        folder = self.root / "sql"
        folder.mkdir()
        for i in range(5):
            (folder / f"{i}.sql").write_text("select 1;\n", encoding="utf-8")
        (self.root / "changelog.xml").write_text(
            '<databaseChangeLog><includeAll path="sql"/></databaseChangeLog>', encoding="utf-8")
        code, result = run_tool(self.root, "changelog.xml", "--limit", "3")
        self.assertEqual(code, 1)
        self.assertLessEqual(len(result["files"]), 3)
        self.assertTrue(result["unsupported"])


if __name__ == "__main__":
    unittest.main()
