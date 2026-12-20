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
        [sys.executable, str(TOOL), str(root), *([str(manifest)] if manifest else []), *extra],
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

    def test_explicit_migrations_precede_candidates_or_stop_before_delivery(self):
        (self.root / "master.xml").write_text(
            '<root><include file="batch.xml"/><include file="batch.xml"/></root>', encoding="utf-8")
        (self.root / "batch.xml").write_text('<root><sqlFile path="required.sql"/></root>', encoding="utf-8")
        (self.root / "required.sql").write_text("select 1;", encoding="utf-8")
        (self.root / "optional.sql").write_text("select 2;", encoding="utf-8")
        for limit in (2, 3, 4):
            with self.subTest(limit=limit):
                code, result = run_tool(self.root, "master.xml", "--pack", "--limit", str(limit),
                                        "--candidate", "optional.sql")
                if limit == 2:
                    self.assertEqual(code, 1)
                    self.assertNotIn("sources", result)
                    self.assertIn("required.sql: превышен лимит", str(result["unsupported"]))
                else:
                    self.assertEqual(code, 0, result)
                    self.assertEqual(result["sources"]["required.sql"], "select 1;")
                    self.assertEqual("optional.sql" in result["sources"], limit == 4)

    def test_review_requires_explored_sources_at_the_same_revision(self):
        for source, content in (("TestBase.java", "static final Store shared = Store.start();"),
                                ("settings.ini", "retry = true"), (".env.example", "RETRY=true")):
            with self.subTest(source=source):
                (self.root / source).write_text(content, encoding="utf-8")
                (self.root / "api.txt").write_text("storage 1.2.3 Store.open()", encoding="utf-8")
                inputs = ("--source", source, "--source", "api.txt")
                code, result = run_tool(self.root, None, "--pack", *inputs)
                self.assertEqual(code, 0, result)
                self.assertEqual(result["sources"][source], content)
                self.assertIn("Store.open()", result["sources"]["api.txt"])
                package = self.root / "review.json"
                for actual, expected in ((None, 1), ("устаревшая редакция", 1), (content, 0)):
                    delivered = dict(result["sources"])
                    if actual is None:
                        del delivered[source]
                    else:
                        delivered[source] = actual
                    package.write_text(json.dumps({"sources": delivered}), encoding="utf-8")
                    code, review = run_tool(self.root, None, "--review", str(package), *inputs)
                    self.assertEqual(code, expected, review)
                    if expected:
                        self.assertIn(source, str(review["unsupported"]))

    def test_repeat_review_requires_procedure_in_selected_step(self):
        source = "static final Store shared = Store.start();"
        (self.root / "TestBase.java").write_text(source, encoding="utf-8")
        (self.root / "review.json").write_text(json.dumps({"sources": {"TestBase.java": source}}), encoding="utf-8")
        command = "- проверка: run-test --twice из . · ожидаемо: совпадают ID процесса и контейнера"
        for check, expected in (("", 1), ("- проверка: запустить дважды", 1),
                                (command.replace(" и контейнера", ""), 1), (command, 0)):
            with self.subTest(check=check):
                plan = f"### Шаг 1 — подготовка\n{command}\n### Шаг 2 — повтор\n{check}\n"
                (self.root / "plan.md").write_text(plan, encoding="utf-8")
                code, result = run_tool(self.root, None, "--review", "review.json", "--source", "TestBase.java",
                                        "--repeat-step", "plan.md", "2")
                self.assertEqual(code, expected, result)
                if expected:
                    self.assertIn("Шаг 2", str(result["unsupported"]))

    def test_pack_does_not_transfer_private_sources_from_include(self):
        (self.root / ".env").write_text("private-value", encoding="utf-8")
        (self.root / "master.xml").write_text('<root><include file=".env"/></root>', encoding="utf-8")
        code, result = run_tool(self.root, "master.xml", "--pack")
        self.assertEqual(code, 1)
        self.assertNotIn("sources", result)
        self.assertNotIn("private-value", str(result))


if __name__ == "__main__":
    unittest.main()
