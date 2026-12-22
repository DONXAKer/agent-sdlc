"""Версионирование контракта рантайма (#255): реестр версий, отказ при неизвестной версии,
чтение прежнего формата, третье значение машинного поля «Контур».

Проверяет канонический runner-contract и общий инструмент квитанций prepare.
Корпус переходов — в test_transition_corpus.py.
"""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
CONTRACT = ROOT / "implementations" / "runner-contract"
TOOLS = ROOT / "implementations" / "claude-code" / "skills" / "sdlc-verify" / "tools"

SPEC = importlib.util.spec_from_file_location("state_contract", CONTRACT / "tools" / "state_contract.py")
state_contract = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(state_contract)

sys.path.insert(0, str(TOOLS))
import chunk_preconditions  # noqa: E402


def minimal_state(version):
    return {
        "schema_version": version,
        "slug": "DEMO-1",
        "stage": "verify",
        "claims": [], "gates": [], "attempts": [], "decisions": [],
        "verification": {"passed": False, "action": "retry", "review": {
            "schema_version": "agent-sdlc/verify-review/v1",
            "claims": [], "findings": [], "scope": [], "invariants": [], "regressions": [],
            "retry_instruction": ""}},
    }


class VersionRegistryTests(unittest.TestCase):
    def test_registry_covers_every_shipped_schema(self):
        shipped = {p.name for p in (CONTRACT / "schemas").glob("*.schema.json")}
        registered = set(state_contract.PROOF_SCHEMAS.values()) | set(state_contract.SCHEMA_FILES.values()) | {state_contract.EVIDENCE_SCHEMA_FILE}
        self.assertEqual(shipped, registered)
        for name in state_contract.SCHEMA_FILES.values():
            self.assertTrue((CONTRACT / "schemas" / name).is_file(), name)

    def test_validator_version_is_explicit(self):
        self.assertRegex(state_contract.VALIDATOR_VERSION, r"^agent-sdlc/[\w-]+/v\d+$")
        for version in state_contract.SCHEMA_FILES:
            self.assertRegex(version, r"^agent-sdlc/[\w-]+/v\d+$")

    def test_unknown_versions_are_rejected_with_named_version(self):
        cases = [
            (state_contract.validate_state, minimal_state("agent-sdlc/state/v2")),
            (state_contract.validate_review, {"schema_version": "agent-sdlc/verify-review/v9"}),
            (state_contract.validate_stop_report, {"schema_version": "agent-sdlc/stop-report/v0"}),
            (state_contract.validate_transition, {"schema_version": "agent-sdlc/transition/v3"}),
        ]
        for validate, record in cases:
            with self.subTest(version=record.get("schema_version")):
                errors = validate(record)
                self.assertTrue(any("неизвестная версия" in error and record["schema_version"] in error
                                    for error in errors), errors)

    def test_missing_version_is_rejected(self):
        state = minimal_state("agent-sdlc/state/v1")
        del state["schema_version"]
        errors = state_contract.validate_state(state)
        self.assertTrue(any("версия отсутствует" in error for error in errors), errors)

    def test_list_versions_payload_is_machine_readable(self):
        payload = {
            "validator": state_contract.VALIDATOR_VERSION,
            "schemas": {v: state_contract.SCHEMA_FILES[v] for v in sorted(state_contract.SCHEMA_FILES)},
            "evidence_schema": state_contract.EVIDENCE_SCHEMA_FILE,
            "operations": state_contract.OPERATIONS,
        }
        text = json.dumps(payload, ensure_ascii=False)
        self.assertIn("agent-sdlc/transition/v1", text)
        self.assertEqual(16, len(payload["operations"]))


class PrepareReceiptVersionTests(unittest.TestCase):
    """Чтение прежнего формата квитанций prepare и отказ при неизвестной версии."""

    def receipt_errors(self, record, slug="DEMO-1"):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            run = root / ".sdlc" / slug
            run.mkdir(parents=True)
            record = dict(record, slug=slug, chunk=1)
            (run / ".chunk-1-preconditions.json").write_text(
                json.dumps(record, ensure_ascii=False), encoding="utf-8")
            try:
                return chunk_preconditions.errors(root, run, 1)
            except SystemExit:
                # Версия и contour приняты: проверка дошла до загрузки базы, которой у синтетики нет.
                return []

    def base_receipt(self, version, contour):
        return {"version": version, "tool": "attempt-evidence.py prepare", "status": "ready",
                "contour": contour}

    def test_unknown_receipt_version_is_rejected(self):
        errors = self.receipt_errors(self.base_receipt(99, "полный"))
        self.assertIn("Неподдерживаемая версия квитанции prepare", errors[0])

    def test_historical_versions_keep_two_value_contour(self):
        for contour in ("мелкий", "полный"):
            for version in (1, 2):
                with self.subTest(version=version, contour=contour):
                    errors = self.receipt_errors(self.base_receipt(version, contour))
                    self.assertFalse(any("недопустимое поле contour" in e for e in errors), errors)
        # v1 выпускал комплект без третьего значения: «обычный» в исторической квитанции отклоняется.
        errors = self.receipt_errors(self.base_receipt(1, "обычный"))
        self.assertTrue(any("недопустимое поле contour" in e for e in errors), errors)

    def test_contour_dictionary_accepts_third_value(self):
        errors = self.receipt_errors(self.base_receipt(2, "обычный"))
        self.assertFalse(any("недопустимое поле contour" in e for e in errors), errors)
        errors = self.receipt_errors(self.base_receipt(2, "средний"))
        self.assertTrue(any("недопустимое поле contour" in e for e in errors), errors)

    def test_v1_without_contour_still_requires_source_kit(self):
        record = self.base_receipt(1, "полный")
        del record["contour"]
        errors = self.receipt_errors(record)
        self.assertIn("v1 без contour несовместима", errors[0])


class ContourFormTests(unittest.TestCase):
    """Форма intent v8: машинное поле «Контур» сохраняет три значения."""

    def test_contour_parser_recognizes_three_levels(self):
        parse = chunk_preconditions.contour
        self.assertEqual("мелкий", parse("**Контур:** мелкий"))
        self.assertEqual("мелкий", parse("**Контур:** мелкий — один файл, опечатка"))
        self.assertEqual("обычный", parse("**Контур:** обычный"))
        self.assertEqual("обычный", parse("**Контур:** обычный — два модуля, риск обычный"))
        self.assertEqual("полный", parse("**Контур:** полный"))
        # Историческая нормализация: прежняя форма и незаполненное поле остаются «полный».
        self.assertEqual("полный", parse("**Контур:** полный / мелкий"))
        self.assertEqual("полный", parse("**Контур:**"))
        self.assertEqual("полный", parse(""))

    def test_intent_template_is_v8_with_three_values(self):
        lines = (ROOT / "templates" / "intent.template.md").read_text(encoding="utf-8").splitlines()
        self.assertEqual("<!-- sdlc-template: intent v8 -->", lines[0])
        self.assertIn("- **Контур:** полный / обычный / мелкий", lines)

    def test_sdlc_canon_names_three_machine_values(self):
        text = (ROOT / "archive/v1/SDLC.md").read_text(encoding="utf-8")
        self.assertIn("сохраняет три значения: `мелкий`, `обычный` и `полный` (форма intent v8)", text)
        self.assertIn("дочитываются по прежним правилам; автоматической миграции нет", text)


if __name__ == "__main__":
    unittest.main()
