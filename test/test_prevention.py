"""Контрпримеры, открытые причины и доступность среды до попытки."""
import json
import os
from unittest.mock import patch
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
proof = runpy.run_path(str(TOOL))


class PreventionTest(unittest.TestCase):
    def setUp(self):
        project = tempfile.TemporaryDirectory()
        self.addCleanup(project.cleanup)
        self.run_dir = Path(project.name) / ".sdlc" / "example"
        self.run_dir.mkdir(parents=True)
        self.registry = self.run_dir.parent / "root-causes.json"
        self.registry.write_text(json.dumps({
            "RC-001": {"description": "Смена порядка", "status": "open"},
            "RC-002": {"description": "Завершённый перенос", "status": "transferred"},
        }), encoding="utf8")
        self.state = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))
        self.state.update(step="evidencePlan", evidencePlan={
            "format": {"procedure": "Сверить разделы", "postcondition": {"id": "format"}}})

    def approved(self):
        doc = proof["prevention_plan"](self.state, self.run_dir)
        self.assertEqual(doc["openLessons"], {"RC-001": "Смена порядка"})
        doc.update(reviewer="reader", approved=True)
        doc["challenges"]["format"] = {"counterexample": "Обратный порядок", "detection": "Сверить позиции"}
        doc["decisions"]["RC-001"] = {"claim": "format", "reason": "Проверить перестановку"}
        self.state["prevention"] = doc
        return doc

    def test_decisions(self):
        doc = self.approved()
        check = proof["check_prevention"]
        check(self.state, self.run_dir)
        doc["decisions"]["RC-001"] = {"claim": "not-applicable", "reason": "Нет списка"}
        check(self.state, self.run_dir)
        for field, value in (("reviewer", " AUTHOR "), ("approved", False), ("challenges", {}),
                             ("decisions", {}), ("decisions", {"RC-001": {"claim": "unknown", "reason": "x"}}),
                             ("challenges", {"format": {"counterexample": "x", "detection": ""}})):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.approved()[field] = value
                check(self.state, self.run_dir)

    def test_stale(self):
        self.approved()
        self.state["evidencePlan"]["format"]["procedure"] = "Иная процедура"
        with self.assertRaisesRegex(ValueError, "Устарел"):
            proof["check_prevention"](self.state, self.run_dir)
        self.approved()
        self.registry.unlink()
        with self.assertRaisesRegex(ValueError, "Устарел"):
            proof["check_prevention"](self.state, self.run_dir)

    def test_retry_rechecks_registry_but_not_mutable_claim_status(self):
        self.approved()
        self.state["step"] = "checks"
        self.state["contract"]["claims"][0]["status"] = "REFUTED"
        (self.run_dir / "state.json").write_text(json.dumps(self.state), encoding="utf8")
        proof["check_pre_candidate"](self.state, self.run_dir)
        self.registry.write_text("{}", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "Устарел"):
            proof["check_pre_candidate"](self.state, self.run_dir)

    def test_environment(self):
        contract = self.state["contract"]
        for cmd in ("absent-executor-12345", 'python "missing file.py"', "python -X utf8 missing.py",
                    "python -W ignore -- missing.py", "python --check-hash-based-pycs always missing.py",
                    "python -X"):
            contract["regression"] = [{"command": cmd}]
            with self.assertRaisesRegex(ValueError, "BLOCKED_ENV"):
                proof["prevention_plan"](self.state, self.run_dir)
        contract["regression"] = [{"command": "python -X utf8 -c exit(1)"},
                                  {"command": "python -W ignore -m unittest"}]
        proof["prevention_plan"](self.state, self.run_dir)
        contract["minimumFreeBytes"] = 10 ** 30
        with self.assertRaisesRegex(ValueError, "недостаточно места"):
            proof["prevention_plan"](self.state, self.run_dir)
        self.assertEqual(self.state["attempts"], [])

    def test_real_gate_preflight(self):
        folder = self.run_dir.parent
        names = json.loads((ROOT / "sdlc-constants.json").read_text(encoding="utf8"))["mandatory_gates"]
        rows = ["| Гейт | Вкл | Где отчитывается | Чем реализован |", "|---|---|---|---|"]
        command = '"%s" -c "exit(1)"' % Path(sys.executable).as_posix()
        for name in names[:-1]:
            rows.append(f"| {name} | да — минимум | этап 6 | `{command}` |")
        rows.append(f"| {names[-1]} | да — минимум | этап 6 | Встроенный исполнитель `sdlc-reviewer` |")
        (folder / "gates.md").write_text("\n".join(rows), encoding="utf8")
        context = folder / "gate-context.json"
        context.write_text(json.dumps({"version": 1, "commands": [
            {"command": command, "inputs": {"PATCH": "chunk_patch"}}]}), encoding="utf8")
        self.state["contract"]["projectGates"] = proof["project_gates"](self.run_dir)
        with patch.dict(os.environ, SDLC_AVAILABLE_SKILLS=""):
            with self.assertRaisesRegex(ValueError, "Ревью"):
                proof["prevention_plan"](self.state, self.run_dir)
        with patch.dict(os.environ, SDLC_AVAILABLE_SKILLS="sdlc-reviewer"):
            self.approved()
            context.unlink()
            with self.assertRaisesRegex(ValueError, "BLOCKED_ENV"):
                proof["check_prevention"](self.state, self.run_dir)

    def test_cli_controls(self):
        def cli(file, *args, success=True):
            result = subprocess.run([sys.executable, str(TOOL), file, *args],
                                    cwd=self.run_dir, capture_output=True, encoding="utf8")
            self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
            return result.stdout + result.stderr

        current = self.run_dir / "state.json"
        current.write_text(json.dumps(self.state), encoding="utf8")
        draft = json.loads(cli("state.json", "--prevention-plan"))
        self.assertFalse(draft["approved"])
        self.state.update(step="controls", controls={"format": {
            "status": "deferred-to-candidate", "reviewerReason": "Нужен новый формат",
            "acceptanceAssertions": ["Сверить заголовки"]}})
        entry = self.run_dir / "next.json"
        entry.write_text(json.dumps(self.state), encoding="utf8")
        args = ("next.json", "--previous", "state.json", "--advance")
        self.assertIn("Нет независимого разбора", cli(*args, success=False))
        self.assertEqual(json.loads(current.read_text(encoding="utf8"))["step"], "evidencePlan")
        self.assertEqual(self.approved()["fingerprint"], draft["fingerprint"])
        entry.write_text(json.dumps(self.state), encoding="utf8")
        cli(*args)
        self.assertEqual(json.loads(current.read_text(encoding="utf8"))["prevention"], self.state["prevention"])


if __name__ == "__main__":
    unittest.main()
