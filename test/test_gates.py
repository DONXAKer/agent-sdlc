"""Посевы для эталонных гейт-скриптов (implementations/claude-code/skills/sdlc-verify/tools/gates/).

Каждый тест — пара «дефект известного класса → гейт красный» и «чистый патч → зелёный»:
то самое требование SDLC.md «не бывает так, что гейт есть, но чувствительность его никто не
проверял», применённое к эталонным реализациям, которые методология поставляет проектам.
"""

import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TOOLS = REPO / "implementations" / "claude-code" / "skills" / "sdlc-verify" / "tools"
GATES = TOOLS / "gates"


def run(script, *args):
    proc = subprocess.run([sys.executable, str(GATES / script), *map(str, args)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    last = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else "{}"
    return proc.returncode, json.loads(last), proc.stdout


def patch(files):
    """files: {path: (old_lines, new_lines)}; None вместо списка — файла нет (создан/удалён)."""
    out = []
    for path, (old, new) in files.items():
        out.append(f"diff --git a/{path} b/{path}")
        out.append("--- " + ("/dev/null" if old is None else f"a/{path}"))
        out.append("+++ " + ("/dev/null" if new is None else f"b/{path}"))
        old, new = old or [], new or []
        out.append(f"@@ -1,{len(old)} +1,{len(new)} @@")
        out += [f"-{ln}" for ln in old] + [f"+{ln}" for ln in new]
    return "\n".join(out) + "\n"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        d = self.root / ".sdlc" / "S-1"
        d.mkdir(parents=True)
        (d / "plan.md").write_text(
            "# План\n\n## files_to_touch\n| Путь | Что делаем |\n|---|---|\n| src/app.py | правка |\n"
            "| tests/test_app.py | тест |\n\n## Шаги\n", encoding="utf-8")
        (d / "intent.md").write_text(
            "| id | Пункт | Как проверить |\n|---|---|---|\n| claim-1 | a | t |\n| claim-2 [edge] | b | t |\n",
            encoding="utf-8")
        self.d = d

    def tearDown(self):
        self.tmp.cleanup()

    def write_patch(self, files):
        p = self.d / "chunk-1-attempt-1-diff.patch"
        p.write_text(patch(files), encoding="utf-8")
        return p


class CommonTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("sdlc_common", TOOLS / "sdlc_common.py")
        self.c = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.c)

    def test_is_test_path(self):
        for p in ["tests/test_app.py", "src/app_test.go", "src/app.test.ts", "spec/x.rb", "src/__tests__/a.js",
                  "src/main/java/FooTest.java", "test_x.py"]:
            self.assertTrue(self.c.is_test_path(p), p)
        for p in ["src/latest_prices.py", "src/contest_rules.ts", "src/app.py", "docs/testing.md"]:
            self.assertFalse(self.c.is_test_path(p), p)

    def test_patch_files_headers_and_hunk_lines(self):
        text = patch({"a.py": (["x"], ["x", "++ counter", "-- sql"]), "gone.py": (["1", "2"], None),
                      "new.py": (None, ["n"])})
        files = {f["path"]: f for f in self.c.patch_files(text)}
        self.assertEqual(set(files), {"a.py", "gone.py", "new.py"})
        self.assertEqual((files["a.py"]["added"], files["a.py"]["removed"]), (3, 1))  # «+++ counter» — строка hunk'а, не заголовок
        self.assertTrue(files["gone.py"]["deleted"])
        self.assertTrue(files["new.py"]["new"])
        st = self.c.diffstat(text)
        self.assertEqual(st["deleted_paths"], ["gone.py"])
        self.assertEqual(st["files"], 3)

    def test_quoted_git_path_is_unquoted(self):
        self.assertEqual(self.c.unquote_git_path('"src/\\320\\275.py"'), "src/н.py")
        text = 'diff --git "a/src/\\320\\275.py" "b/src/\\320\\275.py"\n--- "a/src/\\320\\275.py"\n+++ "b/src/\\320\\275.py"\n@@ -1 +1 @@\n-a\n+b\n'
        self.assertEqual([f["path"] for f in self.c.patch_files(text)], ["src/н.py"])

    def test_missing_tool_requires_tool_name_in_line(self):
        self.assertTrue(self.c.missing_tool("bash: pytest: command not found", "pytest -q"))
        self.assertTrue(self.c.missing_tool("./gradlew: No such file or directory", "./gradlew test"))
        self.assertIsNone(self.c.missing_tool("FileNotFoundError: No such file or directory: 'data.csv'", "pytest -q"))
        self.assertTrue(self.c.missing_tool("", "x", rc=127))

    def test_missing_tool_prefers_shell_diagnostic_over_earlier_output(self):
        for diagnostic, code in (
            ("bash: line 1: second_tool: command not found", 127),
            ("'second_tool' is not recognized as an internal or external command,", 9009),
            ("'second_tool' is not recognized as an internal or external command,", 1),
            ('"second_tool" не является внутренней или внешней', 9009),
        ):
            with self.subTest(diagnostic=diagnostic):
                self.assertEqual(
                    self.c.missing_tool(f"initial output\n{diagnostic}\n", "first_tool && second_tool", code),
                    diagnostic,
                )

    def test_missing_tool_with_unknown_output_falls_back_to_exit_code(self):
        self.assertEqual(self.c.missing_tool("initial output", "first_tool && second_tool", 127),
                         "код возврата 127")
        self.assertIsNone(self.c.missing_tool("value is not recognized", "first_tool && second_tool", 1))


class ScopeTests(Base):
    def test_git_mode_accepts_custom_patch_filename(self):
        generated = self.write_patch({'src/app.py': (['old'], ['new'])})
        custom = self.d / 'custom.patch'
        custom.write_bytes(generated.read_bytes())
        self.assertEqual(run('scope.py', 'outside', self.root, 'S-1', custom)[0], 0)

    def test_outside_plan_fails_and_sdlc_is_excluded(self):
        p = self.write_patch({"src/app.py": (["a"], ["b"]), "src/other.py": (["x"], ["y"]),
                              ".sdlc/S-1/chunk-1-journal.md": (None, ["j"])})
        rc, res, _ = run("scope.py", "outside", self.root, "S-1", p)
        self.assertEqual((rc, res["status"]), (1, "fail"))
        self.assertEqual(res["evidence"], ["src/other.py"])

    def test_foreign_change_from_baseline_does_not_fail(self):
        (self.root / "src").mkdir()
        (self.root / "src" / "other.py").write_bytes(b"y\n")
        h = hashlib.sha256(b"y\n").hexdigest()
        (self.d / ".chunk-1-baseline.json").write_text(json.dumps({"src/other.py": h}), encoding="utf-8")
        p = self.write_patch({"src/app.py": (["a"], ["b"]), "src/other.py": (["x"], ["y"])})
        rc, res, _ = run("scope.py", "outside", self.root, "S-1", p)
        self.assertEqual((rc, res["status"]), (0, "pass"))
        self.assertIn("из базы chunk'а", res["evidence"][0])

    def test_unchanged_plan_paths(self):
        p = self.write_patch({"src/app.py": (["a"], ["b"])})
        rc, res, _ = run("scope.py", "unchanged", self.root, "S-1", p)
        self.assertEqual((rc, res["evidence"]), (1, ["tests/test_app.py"]))
        p = self.write_patch({"src/app.py": (["a"], ["b"]), "tests/test_app.py": (["t"], ["t2"])})
        self.assertEqual(run("scope.py", "unchanged", self.root, "S-1", p)[0], 0)


class AntiBypassTests(Base):
    def test_luau_counts_calls_on_one_line(self):
        path = 'tools/studio/probe_check.luau'
        extra = ('--test-path', 'tools/studio/*.luau')
        p = self.write_patch({path: (['assert(a); assert(b)'], ['assert(a)'])})
        rc, result, _ = run('anti_bypass.py', p, *extra)
        self.assertEqual((rc, result['status']), (1, 'fail'))
        self.assertTrue(any('+1 / −2 = -1' in item for item in result['evidence']))
        p = self.write_patch({path: (['assert(a); assert(b)'], ['assert(a)', 'assert(b)'])})
        rc, result, _ = run('anti_bypass.py', p, *extra)
        self.assertEqual((rc, result['status']), (0, 'pass'))
        self.assertIn('деклараций +0', result['detail'])

    def test_declared_luau_qa_paths(self):
        path = 'tools/studio/probe_check.luau'
        extra = ('--test-path', 'tools/studio/*.luau')
        p = self.write_patch({path: (['assert(true)'], None)})
        self.assertEqual(run('anti_bypass.py', p, *extra)[0], 1)
        p = self.write_patch({'tests/test_probe.py': (['assert True'], None)})
        self.assertEqual(run('anti_bypass.py', p, *extra)[0], 1)
        p = self.write_patch({path: (['assert(true)'], ['assert(true)', 'assert(1 == 1)'])})
        self.assertEqual(run('anti_bypass.py', p, *extra)[0], 0)
        p = self.write_patch({path: (['assert(true)'], ['print("removed")'])})
        self.assertEqual(run('anti_bypass.py', p, *extra)[0], 1)
        for replacement in ('print("assert(true)")', "print('assert(true)')", 'print([[assert(true)]])',
                            'print([=[assert(true)]=])', 'print(`assert(true)`)', '-- assert(true)'):
            p = self.write_patch({path: (['assert(true)'], [replacement])})
            self.assertEqual(run('anti_bypass.py', p, *extra)[0], 1, replacement)
        p = self.write_patch({path: (['assert(true)'], ['print([=[', 'assert(true)', ']=])'])})
        self.assertEqual(run('anti_bypass.py', p, *extra)[0], 1)
        p.write_text(f'''diff --git a/{path} b/{path}
--- a/{path}
+++ b/{path}
@@ -1,4 +1,4 @@
 local message = [[
-text
+assert(true)
 ]]
-assert(true)
+print("no checks")
''', encoding='utf-8')
        self.assertEqual(run('anti_bypass.py', p, *extra)[0], 1)
        p.write_text(f'''diff --git a/{path} b/{path}
--- a/{path}
+++ b/{path}
@@ -30,1 +30,2 @@
 assert(true)
+assert(1 == 1)
''', encoding='utf-8')
        self.assertEqual(run('anti_bypass.py', p, *extra)[1]['status'], 'skip')
        p.write_text(f'''diff --git a/{path} b/{path}
--- a/{path}
+++ b/{path}
@@ -30,1 +30,1 @@
-assert(true)
+plain text
''', encoding='utf-8')
        self.assertEqual(run('anti_bypass.py', p, *extra)[1]['status'], 'skip')
        p = self.write_patch({path: (['customCheck()'], ['customCheck(1)'])})
        self.assertEqual(run('anti_bypass.py', p, *extra)[1]['status'], 'skip')

    def test_clean_patch_passes(self):
        p = self.write_patch({"tests/test_app.py": (["def test_a():", "    assert 1"],
                                                    ["def test_a():", "    assert 1", "def test_b():", "    assert 2"])})
        rc, res, _ = run("anti_bypass.py", p)
        self.assertEqual((rc, res["status"]), (0, "pass"))

    def test_junit_parameterized_declaration_is_counted(self):
        path = "server/src/test/java/OrdersTest.java"
        normal = ["@Test", "void shipment() {}"]
        parameterized = ["@ParameterizedTest", "@ValueSource(booleans = {true, false})",
                         "void shipment(boolean recover) {}"]
        qualified = ["@org.junit.jupiter.params.ParameterizedTest", *parameterized[1:]]
        for before, after, expected in (
            (normal, parameterized, 0),
            (normal, qualified, 0),
            (parameterized, [], 1),
            (qualified, [], 1),
            *[([annotation, *normal[1:]], normal[1:], 1) for annotation in
              ("@RepeatedTest(3)", "@TestFactory", "@TestTemplate")],
            (parameterized, ["@Disabled", *parameterized], 1),
            (qualified, ["@org.junit.jupiter.api.Disabled", *qualified], 1),
            (normal, ["@org.junit.Ignore", *normal], 1),
        ):
            patch = self.write_patch({path: (before, after)})
            self.assertEqual(run("anti_bypass.py", patch)[0], expected)

    def test_skip_markers_by_stack_in_test_files(self):
        for line in ["@pytest.mark.skip", "@Disabled", "it.skip('x', () => {})", "xit('x')", "t.Skip()",
                     "#[ignore]", "describe.only('x')"]:
            p = self.write_patch({"tests/test_app.py": (["x"], ["x", line])})
            rc, res, _ = run("anti_bypass.py", p)
            self.assertEqual(rc, 1, line)
            self.assertIn("маркер", res["evidence"][0])

    def test_rspec_pending_marker_applies_only_to_ruby_files(self):
        # #88: переменная pending в JUnit-тесте Java — не маркер RSpec
        java = self.write_patch({"server/src/test/java/OrdersTest.java": (
            ["class OrdersTest {}"],
            ["class OrdersTest {", "@Test",
             "Integer pending = jdbc.queryForObject(sql, Integer.class, userId);",
             "Assertions.assertEquals(1, pending);", "}"])})
        rc, res, _ = run("anti_bypass.py", java, "--test-path", "server/src/test/**/*.java")
        self.assertEqual((rc, res["status"]), (0, "pass"))
        # настоящий RSpec pending в .rb по-прежнему обнаруживается
        for line in ("it('works') { pending }", "  pending reason"):
            rb = self.write_patch({"spec/order_spec.rb": (["x"], ["x", line])})
            rc, res, _ = run("anti_bypass.py", rb)
            self.assertEqual(rc, 1)
            self.assertIn("rspec", res["evidence"][0])

    def test_pending_calls_in_javascript_and_local_value_in_ruby(self):
        for suffix in ('js', 'ts', 'jsx', 'tsx'):
            with self.subTest(suffix=suffix):
                p = self.write_patch({f'tests/widget.spec.{suffix}': (
                    ['old'], ['old', "it('works', () => { pending('later'); });"])})
                rc, result, _ = run('anti_bypass.py', p)
                self.assertEqual((rc, result['status']), (1, 'fail'))
                self.assertIn('js/ts: pending', result['evidence'][0])
        p = self.write_patch({'test/test_widget.rb': (['old'], ['old', 'pending = 1', 'assert_equal 1, pending'])})
        rc, result, _ = run('anti_bypass.py', p)
        self.assertEqual((rc, result['status']), (0, 'pass'))

    def test_production_code_is_not_scanned_for_markers(self):
        for line in ["Model.objects.exclude(deleted=True)", "stream.skip(1)", "const pending = []",
                     "if status == 'pending':", "docker build --skip-cache"]:
            p = self.write_patch({"src/app.py": (["x"], ["x", line])})
            rc, res, _ = run("anti_bypass.py", p)
            self.assertEqual((rc, res["status"]), (0, "pass"), line)
        # но в конфиге тестового раннера маркер — обход
        p = self.write_patch({"build.gradle": (["x"], ["x", "test { exclude 'com/acme/**' }"])})
        self.assertEqual(run("anti_bypass.py", p)[0], 1)

    def test_commented_assert(self):
        p = self.write_patch({"tests/test_app.py": (["    assert total == 5"], ["    # assert total == 5"])})
        rc, res, _ = run("anti_bypass.py", p)
        self.assertEqual(rc, 1)
        self.assertIn("комментарий", res["evidence"][0])

    def test_deleted_test_file_and_net_loss(self):
        p = self.write_patch({"tests/test_app.py": (["def test_a():", "    assert 1"], None)})
        rc, res, _ = run("anti_bypass.py", p)
        self.assertEqual(rc, 1)
        self.assertTrue(any("удалён целиком" in e for e in res["evidence"]))
        self.assertTrue(any("нетто-убыль" in e for e in res["evidence"]))
        rc, res, _ = run("anti_bypass.py", p, "--allow-net-loss")
        self.assertFalse(any("нетто-убыль" in e for e in res["evidence"]))
        # удаление продакшн-файла с «test_» в имени — не тестовый файл
        p = self.write_patch({"src/latest_prices.py": (["x"], None)})
        rc, res, _ = run("anti_bypass.py", p)
        self.assertFalse(any("удалён целиком" in e for e in res["evidence"]))


class SecretsTests(Base):
    def test_secret_kinds(self):
        for line in ['AWS_KEY = "AKIAABCDEFGHIJKLMNOP"', "-----BEGIN RSA PRIVATE KEY-----",
                     'token = "ghp_abcdefghijklmnopqrstuvwxyz0123"', 'password = "hunter2hunter2"',
                     "DATABASE_URL=postgres://app:s3cretpass@db/app"]:
            p = self.write_patch({"src/app.py": (["x"], ["x", line])})
            rc, res, _ = run("secrets.py", p)
            self.assertEqual(rc, 1, line)
        p = self.write_patch({"src/app.py": (["x"], ["x", 'password = "hunter2hunter2"  # sdlc:not-a-secret'])})
        self.assertEqual(run("secrets.py", p)[0], 0)
        p = self.write_patch({"src/app.py": (['password = "hunter2hunter2"'], ["x"])})
        self.assertEqual(run("secrets.py", p)[0], 0)


class UntrackedTests(Base):
    def test_untracked_requires_nonempty_plan(self):
        (self.d / 'plan.md').write_text('', encoding='utf-8')
        for slug in ('S-1', 'missing'):
            with self.subTest(slug=slug):
                result = subprocess.run([sys.executable, str(GATES / 'untracked.py'), str(self.root), slug],
                                        capture_output=True, text=True, encoding='utf-8', errors='replace')
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(slug, result.stdout)

    def test_untracked_outside_plan(self):
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        (self.root / ".gitignore").write_text("*.log\n", encoding="utf-8")
        subprocess.run(["git", "add", ".gitignore"], cwd=self.root, check=True)
        (self.root / "tests").mkdir()
        (self.root / "tests" / "test_app.py").write_text("t\n", encoding="utf-8")
        (self.root / "stray.txt").write_text("x\n", encoding="utf-8")
        (self.root / "noise.log").write_text("x\n", encoding="utf-8")
        rc, res, _ = run("untracked.py", self.root, "S-1")
        self.assertEqual(rc, 1)
        self.assertEqual(res["evidence"], ["stray.txt"])
        (self.root / "stray.txt").unlink()
        rc, res, _ = run("untracked.py", self.root, "S-1")
        self.assertEqual((rc, res["status"]), (0, "pass"))


class TestsClaimsTests(Base):
    def test_junit_checks_each_changed_tag_within_its_method(self):
        for lines, expected in (
            (['-@Test', '+@Tag("claim-1") @Test', ' void existing() {}'], 0),
            (['-@Test', '+@Tag("claim-1") /* ( */ @Test', ' void existing() {}'], 0),
            (['-@Test', '+@Test @Tag("claim-1")', ' void existing() {}'], 0),
            (['-@Test', '+@Tag("claim-9") @Test', ' void existing() {}'], 1),
            (['+@Tag("claim-1")', '+@Tag("claim-9")', ' @Test', ' void existing() {}'], 1),
            ([' @Tag(', '-    "label"', '+    "claim-9"', ' )', ' @Test', ' void existing() {}'], 1),
            ([' @Test', ' // Комментарий', '+@Tag("claim-1")', ' void existing() {}'], 0),
            (['+@Tag("claim-1")', ' @Test', ' void same() {}', ' }', ' class Y {',
              '+@Tag("claim-9")', ' @Test', ' void same() {}'], 1),
        ):
            with self.subTest(lines=lines):
                old = sum(not line.startswith("+") for line in lines)
                new = sum(not line.startswith("-") for line in lines)
                p = self.d / "junit.patch"
                p.write_text(
                    "diff --git a/src/test/java/XTest.java b/src/test/java/XTest.java\n"
                    "--- a/src/test/java/XTest.java\n+++ b/src/test/java/XTest.java\n"
                    f"@@ -1,{old} +1,{new} @@\n" + "\n".join(lines) + "\n", encoding="utf-8")
                rc, result, out = run("tests_claims.py", self.root, "S-1", p)
                self.assertEqual(rc, expected, out)
                if expected:
                    self.assertTrue(any("claim-9 нет в задаче" in item for item in result["evidence"]), out)
                else:
                    self.assertIn('"claim-1": ["existing"]', out)

    def test_claim_ids_required_and_must_exist(self):
        p = self.write_patch({"tests/test_app.py": (["x"], ["x", "def test_claim_1_ok():", "    pass",
                                                            "def test_unlabeled():", "    pass",
                                                            "@Tag(\"claim-9\")", "@Test", "void nine() {}"])})
        rc, res, _ = run("tests_claims.py", self.root, "S-1", p)
        self.assertEqual(rc, 1)
        self.assertTrue(any("test_unlabeled" in e for e in res["evidence"]))
        self.assertTrue(any("claim-9 нет в задаче" in e for e in res["evidence"]))
        p = self.write_patch({"tests/test_app.py": (["x"], ["x", "def test_claim_1_ok():", "    pass",
                                                            "it('claim-2: rejects empty', () => {})"])})
        rc, res, out = run("tests_claims.py", self.root, "S-1", p)
        self.assertEqual((rc, res["status"]), (0, "pass"))
        self.assertIn("claim-2", out)

    def test_chunk_patch_excludes_dirty_baseline_and_keeps_negative_control(self):
        cumulative = self.write_patch({
            'tests/test_app.py': (['x'], ['x', 'def test_claim_1_ok():', '    pass']),
            'tests/test_previous.py': (['x'], ['x', 'def test_unlabeled_previous():', '    pass']),
        })
        rc, res, _ = run('tests_claims.py', self.root, 'S-1', cumulative)
        self.assertEqual(rc, 1)
        self.assertTrue(any('test_unlabeled_previous' in item for item in res['evidence']))
        chunk = self.d / 'chunk-1-attempt-1-chunk.patch'
        chunk.write_text(patch({'tests/test_app.py': (['x'], ['x', 'def test_claim_1_ok():', '    pass'])}),
                         encoding='utf-8')
        rc, res, out = run('tests_claims.py', self.root, 'S-1', chunk)
        self.assertEqual((rc, res['status']), (0, 'pass'), out)
        chunk.write_text(patch({'tests/test_app.py': (['x'], ['x', 'def test_unlabeled_new():', '    pass'])}),
                         encoding='utf-8')
        rc, res, _ = run('tests_claims.py', self.root, 'S-1', chunk)
        self.assertEqual(rc, 1)
        self.assertTrue(any('test_unlabeled_new' in item for item in res['evidence']))

    def test_existing_junit_method_with_new_tag(self):
        before = ["void previous() {}", "", "@Test", "void existing() {}", "void helper() {}"]
        for claim, index, expected in (("claim-2", 3, 0), ("claim-99", 3, 1), ("claim-2", 5, 1)):
            after = before.copy()
            after.insert(index, f'@Tag("{claim}")')
            path = "src/test/java/XTest.java"
            patch = self.d / "tag.patch"
            lines = [("+" if i == index else " ") + line for i, line in enumerate(after)]
            patch.write_text(f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
                             f"@@ -1,{len(before)} +1,{len(after)} @@\n" + "\n".join(lines) + "\n",
                             encoding="utf-8")
            rc, _, out = run("tests_claims.py", self.root, "S-1", patch)
            self.assertEqual(rc, expected, out)
            self.assertEqual("existing" in out, index == 3, out)

    def test_junit_tag_with_annotation_longer_than_patch_context(self):
        path = 'src/test/java/XTest.java'
        before = ['@Test', '@DisplayName(', '    "один"', '    + "два"', '    + "три"',
                  '    + "четыре"', ')', 'void existing() {}']
        after = [*before[:-1], '@Tag("claim-2")', before[-1]]
        source = self.root / path
        source.parent.mkdir(parents=True)
        source.write_text('\n'.join(after) + '\n', encoding='utf-8')
        changed = self.write_patch({path: (before, after)})
        rc, _, out = run('tests_claims.py', self.root, 'S-1', changed)
        self.assertEqual(rc, 0, out)
        self.assertIn('existing', out)

    def test_junit_tag_after_test_annotation(self):
        p = self.write_patch({"src/test/java/XTest.java": (["x"], ["x", "@Test", "@Tag(\"claim-2\")",
                                                                     "void replayReturnsFirst() {", "}"])})
        rc, res, out = run("tests_claims.py", self.root, "S-1", p)
        self.assertEqual((rc, res["status"]), (0, "pass"), out)
        self.assertIn("replayReturnsFirst", out)

    def test_junit_reads_all_tags_and_stops_at_the_next_method(self):
        with (self.d / "intent.md").open("a", encoding="utf-8") as intent:
            intent.write("| claim-3 | c | t |\n| claim-4 | d | t |\n")
        p = self.write_patch({"src/test/java/XTest.java": ([], [
            '@Tag("claim-1")', '@Tag("claim-2")', '@Tag("claim-3")', '@Tag("claim-4")',
            "@Test", "void before() {}",
            "@Test", '@Tag("claim-1")', '@Tag("claim-2")', '@Tag("claim-3")', '@Tag("claim-4")',
            "void after() {}",
            "@Test", "void unlabeled() {}",
        ])})
        rc, res, out = run("tests_claims.py", self.root, "S-1", p)
        self.assertEqual((rc, res["status"]), (1, "fail"), out)
        for claim in range(1, 5):
            self.assertIn(f'"claim-{claim}": ["before", "after"]', out)
        self.assertEqual(len(res["evidence"]), 1)
        self.assertIn("unlabeled", res["evidence"][0])

    def test_junit_reads_blank_lines_and_multiline_annotations(self):
        p = self.write_patch({"src/test/java/XTest.java": ([], [
            "@Test", "", "void test_claim_1() {}",
            "@Tag(", '    "claim-2")', "", "@Test", "void before() {}",
            "@Test", "@Tag(", '    "claim-2")', "", "void after() {}",
            "@Test", "", "void unlabeled() {}",
        ])})
        rc, res, out = run("tests_claims.py", self.root, "S-1", p)
        self.assertEqual((rc, res["status"]), (1, "fail"), out)
        self.assertIn('"claim-1": ["test_claim_1"]', out)
        self.assertIn('"claim-2": ["before", "after"]', out)
        self.assertEqual(len(res["evidence"]), 1)
        self.assertIn("unlabeled", res["evidence"][0])

    def test_qualified_and_parameterized_junit_tests_require_claims(self):
        p = self.write_patch({"src/test/java/XTest.java": ([], [
            "@org.junit.jupiter.api.Test", "void ordinary() {}",
            "@ParameterizedTest", "void parameterized() {}",
            "@org.junit.jupiter.params.ParameterizedTest", "void test_claim_1() {}",
        ])})
        rc, result, out = run("tests_claims.py", self.root, "S-1", p)
        self.assertEqual((rc, result["status"]), (1, "fail"), out)
        self.assertEqual(len(result["evidence"]), 2)
        self.assertIn("ordinary", result["evidence"][0])
        self.assertIn("parameterized", result["evidence"][1])
        self.assertIn('"claim-1": ["test_claim_1"]', out)

    def test_junit_other_annotations_and_unchanged_method_context(self):
        p = self.write_patch({"src/test/java/XTest.java": ([], [
            "@RepeatedTest(3)", "void repeated() {}",
            "@org.junit.jupiter.api.TestFactory", "void factory() {}",
            "@TestTemplate", "void template() {}",
        ])})
        rc, result, out = run("tests_claims.py", self.root, "S-1", p)
        self.assertEqual((rc, result["status"], len(result["evidence"])), (1, "fail", 3), out)
        p.write_text("diff --git a/XTest.java b/XTest.java\n--- a/XTest.java\n+++ b/XTest.java\n"
                     "@@ -1,3 +1,4 @@\n @RepeatedTest(3)\n void existing() {}\n+@Test\n void test_claim_1() {}\n",
                     encoding='utf-8')
        rc, result, out = run("tests_claims.py", self.root, "S-1", p)
        self.assertEqual((rc, result["status"]), (0, "pass"), out)
        self.assertIn('"claim-1": ["test_claim_1"]', out)
        p = self.write_patch({"src/test/java/XTest.java": ([], [
            "@TestFactory", "Stream<DynamicTest> test_claim_1() {}",
        ])})
        rc, result, out = run("tests_claims.py", self.root, "S-1", p)
        self.assertEqual((rc, result["status"]), (0, "pass"), out)
        self.assertIn('"claim-1": ["test_claim_1"]', out)

    def test_added_junit_tag_binds_existing_test_method(self):
        p = self.d / "chunk-1-attempt-1-diff.patch"
        p.write_text(
            "diff --git a/src/test/java/XTest.java b/src/test/java/XTest.java\n"
            "--- a/src/test/java/XTest.java\n+++ b/src/test/java/XTest.java\n"
            "@@ -1,3 +1,4 @@\n"
            "+@Tag(\"claim-1\")\n"
            " @Test\n"
            " void replayReturnsFirst() {\n"
            " }\n",
            encoding="utf-8")
        rc, res, out = run("tests_claims.py", self.root, "S-1", p)
        self.assertEqual((rc, res["status"]), (0, "pass"), out)
        self.assertIn('"claim-1": ["replayReturnsFirst"]', out)

    def test_added_junit_tag_rejects_unknown_claim(self):
        p = self.d / "chunk-1-attempt-1-diff.patch"
        p.write_text(
            "diff --git a/src/test/java/XTest.java b/src/test/java/XTest.java\n"
            "--- a/src/test/java/XTest.java\n+++ b/src/test/java/XTest.java\n"
            "@@ -1,3 +1,4 @@\n"
            "+@Tag(\"claim-9\")\n"
            " @Test\n"
            " void replayReturnsFirst() {\n"
            " }\n",
            encoding="utf-8")
        rc, res, out = run("tests_claims.py", self.root, "S-1", p)
        self.assertEqual(rc, 1, out)
        self.assertTrue(any("claim-9 нет в задаче" in item for item in res["evidence"]), out)

    def test_added_junit_tag_does_not_bind_neighbor_without_test(self):
        p = self.d / "chunk-1-attempt-1-diff.patch"
        p.write_text(
            "diff --git a/src/test/java/XTest.java b/src/test/java/XTest.java\n"
            "--- a/src/test/java/XTest.java\n+++ b/src/test/java/XTest.java\n"
            "@@ -1,6 +1,7 @@\n"
            " @Test\n"
            " void unlabeled() {\n"
            " }\n"
            "+@Tag(\"claim-1\")\n"
            " void helper() {\n"
            " }\n",
            encoding="utf-8")
        rc, res, out = run("tests_claims.py", self.root, "S-1", p)
        self.assertEqual(rc, 1, out)
        self.assertNotIn("helper", out)
        self.assertNotIn("unlabeled", "".join(res.get("evidence") or []))
        self.assertTrue(any("тег без декларации теста" in item for item in res["evidence"]), out)


if __name__ == "__main__":
    unittest.main()
