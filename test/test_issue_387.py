"""Синхронизация не откатывает установленный proof_cycle.py C v2.2."""

import hashlib
import importlib.util
import json
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KIMI = ROOT / "implementations/kimi-code"
MARKER = 'CURRENT_CONTRACT = "2.2"\n'
CURRENT_MARKER = 'CURRENT_CONTRACT = "2.4"\n'

spec = importlib.util.spec_from_file_location("distribution", ROOT / "tools/distribution.py")
distribution = importlib.util.module_from_spec(spec)
spec.loader.exec_module(distribution)


def legacy_installer(temp):
    """Воспроизводим старый входящий комплект независимо от версии рабочей ветки."""
    kit = Path(temp) / "legacy"
    shutil.copytree(KIMI, kit)
    name = "skills/sdlc-verify/tools/proof_cycle.py"
    tool = kit / name
    tool.write_text(tool.read_text(encoding="utf-8").replace(CURRENT_MARKER, 'CURRENT_CONTRACT = "2.0"\n'), encoding="utf-8")
    manifest = kit / "manifest.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["files"][name] = hashlib.sha256(tool.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(data), encoding="utf-8")
    return str(kit / "install-kimi-code.py")


class Issue387Tests(unittest.TestCase):
    def test_kimi_install_refuses_c_v22_downgrade(self):
        with tempfile.TemporaryDirectory(prefix="sdlc-387-kimi-") as temp:
            project = Path(temp) / "project"
            install = subprocess.run(
                [sys.executable, str(KIMI / "install-kimi-code.py"), "--project", str(project)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(install.returncode, 0, install.stderr)
            tool = project / ".kimi-code/skills/sdlc-verify/tools/proof_cycle.py"
            original = tool.read_text(encoding="utf-8")
            tool.write_text(MARKER + original, encoding="utf-8")
            refused = subprocess.run(
                [sys.executable, legacy_installer(temp), "--project", str(project)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn("C v2.2", refused.stderr)
            self.assertTrue(tool.read_text(encoding="utf-8").startswith(MARKER))

    def test_kimi_install_refuses_unfinished_c_v22_cycle(self):
        with tempfile.TemporaryDirectory(prefix="sdlc-387-cycle-") as temp:
            project = Path(temp) / "project"
            cycle = project / ".sdlc/cycle-1"
            cycle.mkdir(parents=True)
            (cycle / "state.json").write_text(json.dumps({
                "schema_version": "agent-sdlc/state/v2",
                "step": "checks",
                "contract": {"contractVersion": "2.2"},
            }), encoding="utf-8")
            refused = subprocess.run(
                [sys.executable, legacy_installer(temp), "--project", str(project)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn("незавершённый виток C v2.2", refused.stderr)
            self.assertFalse((project / ".kimi-code/skills/sdlc-verify/tools/proof_cycle.py").exists())

    def test_installers_recognize_v24(self):
        source = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
        for name in ("codex", "cursor", "kimi-code", "opencode", "qwen-code"):
            installer = ROOT / "implementations" / name
            script = next(installer.glob("install-*.py"))
            module = runpy.run_path(str(script))
            with self.subTest(installer=name):
                self.assertEqual("2.4", module["proof_cycle_contract"](source))

    def test_kimi_installer_allows_forward_contract_upgrade(self):
        with tempfile.TemporaryDirectory(prefix="sdlc-387-install-forward-") as temp:
            project = Path(temp) / "project"
            installed = subprocess.run(
                [sys.executable, str(KIMI / "install-kimi-code.py"), "--project", str(project)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(installed.returncode, 0, installed.stderr)
            target = project / ".kimi-code/skills/sdlc-verify/tools/proof_cycle.py"
            target.write_text('CURRENT_CONTRACT = "2.2"\n' + target.read_text(encoding="utf-8"), encoding="utf-8")
            updated = subprocess.run(
                [sys.executable, str(KIMI / "install-kimi-code.py"), "--project", str(project)],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(updated.returncode, 0, updated.stderr)
            self.assertIn('CURRENT_CONTRACT = "2.4"', target.read_text(encoding="utf-8"))

    def test_distribution_sync_allows_forward_contract_upgrade(self):
        with tempfile.TemporaryDirectory(prefix="sdlc-387-forward-") as temp:
            root = Path(temp) / "repo"
            root.mkdir()
            for name in ("templates", "implementations"):
                shutil.copytree(ROOT / name, root / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.zip"))
            for name in (*distribution.GUIDES, "archive/v1/SDLC.md", "archive/v1/run.md", "stage-roles.json",
                         "sdlc-constants.json", "install.sh", "junk-names.sh", "distribution-files.json"):
                (root / name).parent.mkdir(exist_ok=True, parents=True)
                shutil.copy2(ROOT / name, root / name)
            distribution.sync(root)
            target = root / "implementations/kimi-code/skills/sdlc-verify/tools/proof_cycle.py"
            target.write_text('CURRENT_CONTRACT = "2.2"\n' + target.read_text(encoding="utf-8"), encoding="utf-8")
            distribution.sync(root)
            self.assertIn('CURRENT_CONTRACT = "2.4"', target.read_text(encoding="utf-8"))

    def test_distribution_sync_refuses_kit_downgrade(self):
        with tempfile.TemporaryDirectory(prefix="sdlc-387-sync-") as temp:
            root = Path(temp) / "repo"
            root.mkdir()
            for name in ("templates", "implementations"):
                shutil.copytree(ROOT / name, root / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.zip"))
            for name in (*distribution.GUIDES, "archive/v1/SDLC.md", "archive/v1/run.md", "stage-roles.json",
                         "sdlc-constants.json", "install.sh", "junk-names.sh", "distribution-files.json"):
                (root / name).parent.mkdir(exist_ok=True, parents=True)
                shutil.copy2(ROOT / name, root / name)
            distribution.sync(root)
            target = root / "implementations/kimi-code/skills/sdlc-verify/tools/proof_cycle.py"
            target.write_text(MARKER + target.read_text(encoding="utf-8"), encoding="utf-8")
            source = root / "implementations/runner-contract/tools/proof_cycle.py"
            source.write_text(source.read_text(encoding="utf-8").replace(CURRENT_MARKER, 'CURRENT_CONTRACT = "2.0"\n'), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "C v2.4"):
                distribution.sync(root)
            self.assertTrue(target.read_text(encoding="utf-8").startswith(MARKER))


if __name__ == "__main__":
    unittest.main()
