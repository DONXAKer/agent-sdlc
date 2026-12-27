#!/usr/bin/env python3
"""C v2 до фиксации контракта различает локальный стенд и внешнюю проверку."""

import copy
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
proof_cycle = runpy.run_path(str(TOOL))


def write_project(name, product_name, product_text, status, stand=False):
    temporary = tempfile.TemporaryDirectory()
    root = Path(temporary.name) / name
    run = root / ".sdlc" / "cycle"
    run.mkdir(parents=True)
    (root / product_name).write_text(product_text, encoding="utf8")
    state = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))
    state["contract"]["independence"]["externalValidation"] = status
    state["contract"]["independence"]["externalStand"] = stand
    path = run / "state.json"
    path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf8")
    return temporary, path, state, run


def run_plan(path):
    result = subprocess.run(
        [sys.executable, str(TOOL), str(path), "--external-validation"],
        capture_output=True, text=True, encoding="utf8")
    return result


class ExternalValidationChoiceTest(unittest.TestCase):
    def test_template_uses_local_analog(self):
        state = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))
        self.assertEqual(state["contract"]["independence"]["externalValidation"], "local-analog")
        self.assertIs(state["contract"]["independence"]["externalStand"], False)

    def assert_status_plan(self, name, product_name, product_text):
        temporary, path, state, _ = write_project(
            name, product_name, product_text, "pending")
        self.addCleanup(temporary.cleanup)

        pending = run_plan(path)
        self.assertEqual(pending.returncode, 0, pending.stderr)
        self.assertIn("verified", pending.stderr)
        self.assertIn("passed", pending.stderr)
        payload = json.loads(pending.stdout)
        self.assertEqual(payload["status"], "pending")
        self.assertEqual(payload["expectedCheck"], "external-validation")
        self.assertEqual(payload["evidenceFrom"], "independent-external-stand")
        self.assertTrue(payload["blocksVerified"])
        proof_cycle["validate"](state, path.parent)

        state["contract"]["independence"]["externalValidation"] = "local-analog"
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf8")
        local = run_plan(path)
        self.assertEqual(local.returncode, 0, local.stderr)
        local_plan = json.loads(local.stdout)
        self.assertEqual(local_plan["status"], "local-analog")
        self.assertEqual(local_plan["expectedCheck"], "local-stand")
        self.assertEqual(local_plan["evidenceFrom"], "local-host")
        self.assertFalse(local_plan["blocksVerified"])
        self.assertIn("этот хост", local_plan["summary"])
        proof_cycle["validate"](state, path.parent)

        state["contract"]["independence"]["externalValidation"] = "passed"
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf8")
        passed = run_plan(path)
        self.assertEqual(passed.returncode, 0, passed.stderr)
        passed_plan = json.loads(passed.stdout)
        self.assertEqual(passed_plan["status"], "passed")
        self.assertEqual(passed_plan["evidenceFrom"], "independent-external-stand")
        self.assertFalse(passed_plan["blocksVerified"])
        self.assertIn("свидетельство независимого стенда", passed_plan["summary"])

    def test_two_unrelated_projects_show_choice_before_contract(self):
        self.assert_status_plan("ledger-notes", "notes.md", "# Заметки\n")
        self.assert_status_plan("catalog-api", "catalog.json", '{"items":[]}\n')

    def run_status_matrix(self):
        import test_proof_v2
        fixture = test_proof_v2.ProofTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)

        local = copy.deepcopy(fixture.s)
        local["contract"]["independence"]["externalValidation"] = "local-analog"
        local["contract"]["independence"]["externalStand"] = False
        proof_cycle["validate"](local, fixture.root)

        pending = copy.deepcopy(fixture.s)
        pending["contract"]["independence"]["externalValidation"] = "pending"
        with self.assertRaisesRegex(ValueError, "pending"):
            proof_cycle["validate"](pending, fixture.root)

        passed = copy.deepcopy(fixture.s)
        passed["contract"]["independence"]["externalValidation"] = "passed"
        passed["contract"]["independence"]["externalStand"] = True
        hidden = passed["contract"]["independence"]["levels"]["hidden"]
        hidden.update(hostCheck="external-stand", inputAccess="host",
                      oracleIndependent=True, context="external-host")
        proof_cycle["validate"](passed, fixture.root)

        forged = copy.deepcopy(local)
        forged["contract"]["independence"]["externalStand"] = True
        with self.assertRaisesRegex(ValueError, "Локальный аналог"):
            proof_cycle["validate"](forged, fixture.root)

        visible = copy.deepcopy(local)
        visible["contract"]["independence"]["levels"]["hidden"]["inputAccess"] = "author"
        with self.assertRaisesRegex(ValueError, "скрытым"):
            proof_cycle["validate"](visible, fixture.root)

    def test_two_unrelated_projects_cover_three_statuses(self):
        notes = tempfile.TemporaryDirectory()
        catalog = tempfile.TemporaryDirectory()
        self.addCleanup(notes.cleanup)
        self.addCleanup(catalog.cleanup)
        (Path(notes.name) / "notes.md").write_text("# Заметки\n", encoding="utf8")
        (Path(catalog.name) / "catalog.json").write_text('{"items":[]}\n', encoding="utf8")
        self.run_status_matrix()
        self.run_status_matrix()


if __name__ == "__main__":
    unittest.main()
