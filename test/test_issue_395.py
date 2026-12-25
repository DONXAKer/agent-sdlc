"""Контракт C: обязательное объявление формы ответа интерфейса наблюдения (#395)."""

import json
import runpy
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = (ROOT / "implementation-contract.md").read_text(encoding="utf-8")
tools = runpy.run_path(str(ROOT / "implementations/runner-contract/tools/proof_cycle.py"))
state_contract = runpy.run_path(str(ROOT / "implementations/runner-contract/tools/state_contract.py"))
TEMPLATE = json.loads((ROOT / "templates/initial-v2.json").read_text(encoding="utf8"))

IFACE = "report-summary-json"
DESC = ("Объект JSON с полями total (число, сумма строк отчёта в рублях, не меньше 0) и "
        "unit (строка, код единицы измерения RUB); текущее значение — поле total верхнего уровня.")


def make_state(declarations=None, interface=IFACE):
    state = json.loads(json.dumps(TEMPLATE))
    state["contract"]["claims"][0]["observationInterface"] = interface
    if declarations is False:
        state["contract"].pop("observationInterfaces", None)
    else:
        state["contract"]["observationInterfaces"] = (
            {interface: DESC} if declarations is None else declarations)
    return state


class Issue395Test(unittest.TestCase):
    def validate(self, state, expected_error=None):
        with tempfile.TemporaryDirectory() as tmp:
            if expected_error is None:
                tools["validate"](state, Path(tmp))
                self.assertEqual([], state_contract["validate_state"](state))
            else:
                with self.assertRaisesRegex(ValueError, expected_error):
                    tools["validate"](state, Path(tmp))

    def test_rule_is_documented(self):
        for needle in (
            "observationInterfaces",
            "observationInterface",
            "`expected`",
            "не менее 80",
            "protectedChecks",
            "schema",
            "Неиспользуем",
            "архив",
        ):
            self.assertIn(needle, CONTRACT)

    def test_template_has_valid_observation_interfaces(self):
        self.validate(json.loads(json.dumps(TEMPLATE)))

    def test_valid_string_declaration_accepted(self):
        self.validate(make_state({IFACE: DESC}))
        exact_80 = "а" * 80
        self.assertEqual(80, len(exact_80))
        self.validate(make_state({IFACE: exact_80}))

    def test_valid_object_declaration_with_schema_from_snapshot_accepted(self):
        for field, value in (("files", ["schemas/report-summary.json"]),
                             ("protectedChecks", None),
                             ("allowed", None)):
            state = make_state({IFACE: {"schema": "schemas/report-summary.json"}})
            contract = state["contract"]
            if field == "protectedChecks":
                contract["protected"] = list(contract["protected"]) + ["schemas/report-summary.json"]
                contract["protectedChecks"] = list(contract["protectedChecks"]) + ["schemas/report-summary.json"]
            elif field == "allowed":
                contract["allowed"] = list(contract["allowed"]) + ["schemas/report-summary.json"]
            else:
                contract[field] = value
            self.validate(state)

    def test_valid_object_declaration_with_description_and_fields_accepted(self):
        self.validate(make_state({IFACE: {
            "description": DESC,
            "fields": ["total", "unit"],
        }}))

    def test_claim_without_declaration_rejected(self):
        self.validate(make_state(False), "observationInterfaces")
        self.validate(make_state({}), IFACE)
        self.validate(make_state({"another-interface": DESC}), IFACE)

    def test_short_or_empty_string_rejected(self):
        for bad in ("", "   ", "Короткая форма ответа", "я" * 79, " " + "а" * 79 + " "):
            self.validate(make_state({IFACE: bad}), "80")
        self.validate(make_state({IFACE: 123}), IFACE)

    def test_empty_object_and_bad_description_rejected(self):
        self.validate(make_state({IFACE: {}}), IFACE)
        self.validate(make_state({IFACE: {"fields": ["total"]}}), IFACE)
        self.validate(make_state({IFACE: {"description": "мало", "schema": "guide.md"}}), IFACE)
        self.validate(make_state({IFACE: {"description": None, "schema": "guide.md"}}), IFACE)

    def test_unused_declaration_key_rejected(self):
        self.validate(make_state({IFACE: DESC, "unused-interface": DESC}), "unused-interface")

    def test_schema_outside_snapshot_rejected_with_name_and_path(self):
        outside = "schemas/outside-snapshot.json"
        self.validate(make_state({IFACE: {"schema": outside}}), re_escape(IFACE) + ".*" + re_escape(outside))

    def test_invalid_schema_paths_rejected_with_name_and_path(self):
        for bad in ("../schemas/x.json", "schemas/../x.json", "/schemas/x.json",
                    "schemas\\x.json", "C:/schemas/x.json"):
            self.validate(make_state({IFACE: {"schema": bad}}),
                          re_escape(IFACE) + ".*" + re_escape(bad))

    def test_fields_validation(self):
        self.validate(make_state({IFACE: {"schema": "guide.md", "fields": []}}))
        self.validate(make_state({IFACE: {"schema": "guide.md", "fields": ["total"]}}))
        for bad in (["total", "total"], ["total", 1], ["total", " "], "total"):
            self.validate(make_state({IFACE: {"schema": "guide.md", "fields": bad}}), "fields")

    def test_declaration_and_observations_saved_together_in_archive(self):
        state = make_state({IFACE: {"description": DESC, "fields": ["total", "unit"]}})
        observation = {"interface": IFACE, "actual": {"total": 12, "unit": "RUB"}}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            obs_bytes = json.dumps(observation, ensure_ascii=False).encode("utf8")
            (root / "observation.json").write_bytes(obs_bytes)
            state["observations"] = [{"path": "observation.json",
                                      "sha256": tools["digest"](root / "observation.json")}]
            archive = root / "evidence.zip"
            tools["export_archive"](state, root, archive)
            with zipfile.ZipFile(archive) as zf:
                packed = json.loads(zf.read("state.json").decode("utf8"))
                canonical_packed = json.loads(zf.read("packed-state.json").decode("utf8"))
                restored_obs = json.loads(zf.read("observation.json").decode("utf8"))
            self.assertEqual(state["contract"]["observationInterfaces"],
                             packed["contract"]["observationInterfaces"])
            self.assertEqual(packed["contract"]["observationInterfaces"],
                             canonical_packed["contract"]["observationInterfaces"])
            self.assertEqual(observation, restored_obs)
            target = root / "restored"
            tools["restore_archive"](archive, target)
            self.assertEqual(packed["contract"]["observationInterfaces"],
                             tools["load"](target / "state.json")["contract"]["observationInterfaces"])


def re_escape(value):
    import re
    return re.escape(value)


if __name__ == "__main__":
    unittest.main()
