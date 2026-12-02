"""Регрессионные проверки разбора и запуска Windows batch-команд."""

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parent / "skills" / "sdlc-verify" / "tools"
sys.path.insert(0, str(TOOLS))
import sdlc_common as common


def load_preflight():
    path = TOOLS / "gates-preflight.py"
    spec = importlib.util.spec_from_file_location("gates_preflight_test_target", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CommandShellTests(unittest.TestCase):
    def test_windows_batch_tokens_keep_backslashes_and_spaces(self):
        command = 'call "C:\\Build Tools\\gradlew.bat" test'
        with patch.object(common.sys, "platform", "win32"), \
                patch.object(common, "git_bash", return_value="C:\\Git\\bin\\bash.exe"):
            self.assertEqual(common.command_tokens(command),
                             [r"C:\Build Tools\gradlew.bat", "test"])
            self.assertEqual(common.command_tokens(r"server\gradlew.cmd test"),
                             [r"server\gradlew.cmd", "test"])

    def test_hash_inside_quoted_batch_argument_keeps_cmd_dispatch(self):
        command = 'server\\args.cmd "value#1"'
        completed = subprocess.CompletedProcess(command, 0, stdout=b"arg=value#1", stderr=b"")
        with patch.object(common.sys, "platform", "win32"), \
                patch.object(common, "git_bash", return_value=r"C:\Git\bin\bash.exe"), \
                patch.dict(os.environ, {"COMSPEC": r"C:\Windows\System32\cmd.exe"}), \
                patch.object(common.subprocess, "run", return_value=completed) as run:
            code, output = common.run_shell(command, Path("C:/Example Workspace"))
        self.assertEqual((code, output), (0, "arg=value#1"))
        self.assertEqual(run.call_args.args[0],
                         'C:\\Windows\\System32\\cmd.exe /d /s /c '
                         '"server\\args.cmd "value#1""')

    def test_preflight_finds_existing_batch_path_and_rejects_missing_path(self):
        preflight = load_preflight()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            server = root / "server"
            server.mkdir()
            (server / "gradlew.bat").write_text("@echo off\n", encoding="utf-8")
            self.assertTrue(preflight.path_exists(r"server\gradlew.bat", root))
            self.assertFalse(preflight.path_exists(r"server\missing.cmd", root))

    def test_windows_batch_uses_cmd_even_when_git_bash_exists(self):
        command = '"C:\\Build Tools\\gradlew.bat" test'
        completed = subprocess.CompletedProcess(command, 0, stdout=b"ok", stderr=b"")
        with patch.object(common.sys, "platform", "win32"), \
                patch.object(common, "git_bash", return_value=r"C:\Git\bin\bash.exe"), \
                patch.dict(os.environ, {"COMSPEC": r"C:\Windows\System32\cmd.exe"}), \
                patch.object(common.subprocess, "run", return_value=completed) as run:
            code, output = common.run_shell(command, Path("C:/Example Workspace"))
        self.assertEqual((code, output), (0, "ok"))
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0],
                         'C:\\Windows\\System32\\cmd.exe /d /s /c '
                         '""C:\\Build Tools\\gradlew.bat" test"')
        self.assertEqual(run.call_args.kwargs["cwd"], Path("C:/Example Workspace"))
        self.assertFalse(run.call_args.kwargs.get("shell", False))

    def test_posix_batch_invocations_keep_git_bash_semantics(self):
        commands = (
            "./args.cmd value",
            '"C:/Build Tools/args.cmd" "$REVIEW_INPUT"',
        )
        for command in commands:
            with self.subTest(command=command):
                completed = subprocess.CompletedProcess(command, 0, stdout=b"ok", stderr=b"")
                with patch.object(common.sys, "platform", "win32"), \
                        patch.object(common, "git_bash", return_value=r"C:\Git\bin\bash.exe"), \
                        patch.object(common.subprocess, "run", return_value=completed) as run:
                    code, output = common.run_shell(command, Path("C:/Example Workspace"))
                self.assertEqual((code, output), (0, "ok"))
                self.assertEqual(run.call_args.args[0],
                                 [r"C:\Git\bin\bash.exe", "-c", command])

    def test_at_prefixed_windows_batch_is_normalized_for_preflight(self):
        preflight = load_preflight()
        with patch.object(common.sys, "platform", "win32"), \
                patch.object(common, "git_bash", return_value=r"C:\Git\bin\bash.exe"), \
                tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "args.cmd").write_text("@echo off\n", encoding="utf-8")
            parts = common.command_tokens(r"@.\args.cmd value")
            self.assertEqual(parts, [r".\args.cmd", "value"])
            self.assertTrue(preflight.executable(parts[0], root))

    @unittest.skipUnless(sys.platform.startswith("win"), "требуется cmd.exe Windows")
    def test_windows_batch_runs_from_a_path_with_spaces(self):
        with tempfile.TemporaryDirectory(prefix="example workspace ") as temporary:
            root = Path(temporary)
            batch = root / "echo result.cmd"
            batch.write_text("@echo off\necho batch-ok\n", encoding="utf-8")
            code, output = common.run_shell(f'"{batch}"', root)
        self.assertEqual(code, 0, output)
        self.assertIn("batch-ok", output)

    @unittest.skipUnless(sys.platform.startswith("win"), "требуется Git Bash Windows")
    def test_posix_relative_batch_invocation_runs_through_git_bash(self):
        if not common.git_bash():
            self.skipTest("Git Bash не установлен")
        with tempfile.TemporaryDirectory(prefix="example workspace ") as temporary:
            root = Path(temporary)
            batch = root / "args.cmd"
            batch.write_text("@echo off\necho arg=%~1\n", encoding="utf-8")
            code, output = common.run_shell("./args.cmd value", root)
        self.assertEqual(code, 0, output)
        self.assertIn("arg=value", output)

    @unittest.skipUnless(sys.platform.startswith("win"), "требуется Git Bash Windows")
    def test_posix_batch_invocation_expands_environment_argument(self):
        if not common.git_bash():
            self.skipTest("Git Bash не установлен")
        with tempfile.TemporaryDirectory(prefix="example-") as temporary:
            root = Path(temporary)
            batch = root / "args.cmd"
            batch.write_text("@echo off\necho arg=%~1\n", encoding="utf-8")
            command = f'"{batch.as_posix()}" "$REVIEW_INPUT"'
            env = {**os.environ, "REVIEW_INPUT": "value with spaces"}
            code, output = common.run_shell(command, root, env=env)
        self.assertEqual(code, 0, output)
        self.assertIn("arg=value with spaces", output)

    @unittest.skipUnless(sys.platform.startswith("win"), "требуется Git Bash Windows")
    def test_posix_batch_invocation_keeps_following_commands(self):
        if not common.git_bash():
            self.skipTest("Git Bash не установлен")
        with tempfile.TemporaryDirectory(prefix="example-") as temporary:
            root = Path(temporary)
            batch = root / "args.cmd"
            batch.write_text("@echo off\necho arg=%~1\n", encoding="utf-8")
            command = f'"{batch.as_posix()}" value; printf sentinel'
            code, output = common.run_shell(command, root)
        self.assertEqual(code, 0, output)
        self.assertIn("arg=value", output)
        self.assertIn("sentinel", output)

    @unittest.skipUnless(sys.platform.startswith("win"), "требуется cmd.exe Windows")
    def test_at_prefixed_batch_invocation_runs_through_cmd(self):
        with tempfile.TemporaryDirectory(prefix="example workspace ") as temporary:
            root = Path(temporary)
            batch = root / "args.cmd"
            batch.write_text("@echo off\necho arg=%1\n", encoding="utf-8")
            code, output = common.run_shell(r"@.\args.cmd value", root)
        self.assertEqual(code, 0, output)
        self.assertIn("arg=value", output)

    def test_other_windows_commands_keep_git_bash_dispatch(self):
        command = "node tools/check.mjs"
        completed = subprocess.CompletedProcess(command, 0, stdout=b"ok", stderr=b"")
        with patch.object(common.sys, "platform", "win32"), \
                patch.object(common, "git_bash", return_value=r"C:\Git\bin\bash.exe"), \
                patch.object(common.subprocess, "run", return_value=completed) as run:
            code, output = common.run_shell(command, Path("C:/Example Workspace"))
        self.assertEqual((code, output), (0, "ok"))
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], [r"C:\Git\bin\bash.exe", "-c", command])
        self.assertEqual(run.call_args.kwargs["cwd"], Path("C:/Example Workspace"))
        self.assertFalse(run.call_args.kwargs.get("shell", False))

    def test_posix_comment_quotes_do_not_break_windows_shell_detection(self):
        command = 'python --version # "'
        completed = subprocess.CompletedProcess(command, 0, stdout=b"ok", stderr=b"")
        with patch.object(common.sys, "platform", "win32"), \
                patch.object(common, "git_bash", return_value=r"C:\Git\bin\bash.exe"), \
                patch.object(common.subprocess, "run", return_value=completed) as run:
            self.assertEqual(common.command_tokens(command), ["python", "--version"])
            code, output = common.run_shell(command, Path("C:/Example Workspace"))
        self.assertEqual((code, output), (0, "ok"))
        self.assertEqual(run.call_args.args[0], [r"C:\Git\bin\bash.exe", "-c", command])

    def test_unix_commands_keep_posix_dispatch(self):
        command = "make test"
        completed = subprocess.CompletedProcess(command, 0, stdout=b"ok", stderr=b"")
        with patch.object(common.sys, "platform", "linux"), \
                patch.object(common, "git_bash", return_value=None), \
                patch.object(common.subprocess, "run", return_value=completed) as run:
            code, output = common.run_shell(command, Path("/tmp/example-workspace"))
        self.assertEqual((code, output), (0, "ok"))
        run.assert_called_once_with(command, cwd=Path("/tmp/example-workspace"), shell=True,
                                    capture_output=True, env=None)


if __name__ == "__main__":
    unittest.main()
