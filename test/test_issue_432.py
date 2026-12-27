#!/usr/bin/env python3
"""C v2 проверяет, что тестовые данные не заменяют обязательный шаг штатного сценария."""

import copy
import hashlib
import json
import runpy
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/runner-contract/tools/proof_cycle.py"
proof = runpy.run_path(str(TOOL))


def setup_catalog():
    return {
        "initialState": "Каталог пуст, сессия внешнего клиента уже открыта.",
        "sources": [
            {"name": "client-session", "origin": "precondition"},
            {"name": "catalog-entry", "origin": "product"},
        ],
        "productCreates": ["catalog-entry"],
        "checks": ["create-via-entry", "preserve-on-update", "reject-partial"],
    }


def setup_invoice():
    return {
        "initialState": "Справочник ставок заполнен снаружи, счетов ещё нет.",
        "sources": [
            {"name": "tax-rate-table", "origin": "precondition"},
            {"name": "invoice-row", "origin": "product"},
        ],
        "productCreates": ["invoice-row"],
        "checks": ["create-via-entry"],
    }


def contract_state(product_name, entry, setup, task):
    temporary = tempfile.TemporaryDirectory()
    root = Path(temporary.name)
    run = root / ".sdlc" / "cycle"
    run.mkdir(parents=True)
    (root / product_name).write_text("entry\n", encoding="utf8")
    (root / entry).write_text("open\n", encoding="utf8")
    (root / "rules.md").write_text("rules\n", encoding="utf8")
    state = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))
    claim = state["contract"]["claims"][0]
    claim["entryPoint"] = entry
    claim["setup"] = setup
    state["contract"]["task"] = task
    state["contract"]["allowed"] = [product_name]
    state["contract"]["files"] = [entry]
    state["contract"]["entryPoints"] = [entry]
    state["contract"]["coverage"] = {"format": [task]}
    state["contract"]["sourceTextRef"]["text"] = task
    state["contract"]["sourceTextRef"]["sha256"] = hashlib.sha256(task.encode("utf8")).hexdigest()
    state["contract"]["sourceTextRef"]["lines"] = {"1": {"kind": "requirement", "claims": ["format"]}}
    path = run / "state.json"
    path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf8")
    return temporary, path, state, root


class IntegrationSetupTest(unittest.TestCase):
    def test_claim_without_entry_point_keeps_previous_check(self):
        state = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))
        self.assertNotIn("entryPoint", state["contract"]["claims"][0])
        proof["check_integration_setup"](state["contract"]["claims"][0], {})

    def test_legal_precondition_and_product_step_are_separated(self):
        for name, entry, setup, task in (
            ("catalog.md", "open-catalog.md", setup_catalog(), "Показать запись каталога"),
            ("invoice.md", "open-invoice.md", setup_invoice(), "Выставить счёт по ставке"),
        ):
            with self.subTest(name=name):
                temporary, path, state, root = contract_state(name, entry, setup, task)
                self.addCleanup(temporary.cleanup)
                proof["validate"](state, root)
                claim = state["contract"]["claims"][0]
                proof["check_integration_setup"](claim, {"setup": setup, "procedure": "Вызов"})
                actual = {
                    "entryPoint": entry,
                    "effect": {"visible": True},
                    "createdVia": entry,
                    "preserved": {"title": "old"},
                    "partialWrite": False,
                }
                proof["verify_observation"](claim, "open", {"actual": actual})

    def test_fixture_cannot_replace_product_step(self):
        for setup, masked in ((setup_catalog(), "catalog-entry"), (setup_invoice(), "invoice-row")):
            with self.subTest(masked=masked):
                broken = copy.deepcopy(setup)
                for row in broken["sources"]:
                    if row["name"] == masked:
                        row["origin"] = "precondition"
                claim = {"id": "format", "entryPoint": "open.md", "setup": broken}
                with self.assertRaisesRegex(ValueError, "Подготовка подменяет обязательный шаг продукта"):
                    proof["check_integration_setup"](claim, {"setup": broken})

    def test_missing_setup_and_substituted_observation_are_rejected(self):
        temporary, path, state, root = contract_state(
            "catalog.md", "open-catalog.md", setup_catalog(), "Показать запись каталога")
        self.addCleanup(temporary.cleanup)
        state["contract"]["claims"][0].pop("setup")
        with self.assertRaisesRegex(ValueError, "происхождения данных"):
            proof["validate"](state, root)
        claim = {"id": "format", "entryPoint": "open-catalog.md", "setup": setup_catalog()}
        with self.assertRaisesRegex(ValueError, "штатный вход"):
            proof["verify_observation"](claim, "open", {"actual": {
                "entryPoint": "open-catalog.md", "effect": {"visible": True},
                "createdVia": "fixture", "preserved": True, "partialWrite": False}})
        with self.assertRaisesRegex(ValueError, "сохранение прежних данных"):
            proof["verify_observation"](claim, "open", {"actual": {
                "entryPoint": "open-catalog.md", "effect": {"visible": True},
                "createdVia": "open-catalog.md", "preserved": False, "partialWrite": False}})
        with self.assertRaisesRegex(ValueError, "частичной записи"):
            proof["verify_observation"](claim, "open", {"actual": {
                "entryPoint": "open-catalog.md", "effect": {"visible": True},
                "createdVia": "open-catalog.md", "preserved": True, "partialWrite": True}})

    def test_plan_must_repeat_contract_setup(self):
        claim = {"id": "format", "entryPoint": "open-catalog.md", "setup": setup_catalog()}
        plan = {"procedure": "Вызвать вход", "setup": setup_invoice()}
        proof["check_integration_setup"](claim, {"setup": claim["setup"]})
        self.assertNotEqual(plan["setup"], claim["setup"])


if __name__ == "__main__":
    unittest.main()
