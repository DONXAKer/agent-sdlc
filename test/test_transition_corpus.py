"""Корпус переходов жизненного цикла (#255): положительные и отрицательные записи transition-v1.

Каждый отрицательный кейс заведён по конкретному правилу контракта и ожидает свою диагностику;
положительные кейсы обязаны проходить валидацию без ошибок. Корпус дополняет
test_contract_versioning.py (версии) и test_state_contract.py (состояние и ревью).
"""

import importlib.util
import json
import unittest
from pathlib import Path


HERE = Path(__file__).resolve().parent
CORPUS = HERE / "transition-corpus"
TOOL = (HERE.parent / "implementations" / "runner-contract" / "tools" / "state_contract.py")
SPEC = importlib.util.spec_from_file_location("state_contract", TOOL)
state_contract = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(state_contract)

# Ожидаемая диагностика отрицательных кейсов: кейс бесполезен, если отказывает не по своей причине.
EXPECTED = {
    "revise-without-basis.json": "revise требует",
    "skip-without-independence.json": "требует объект review",
    "skip-independent-review-malformed.json": "transition.review: ожидается object",
    "unknown-version.json": "неизвестная версия",
    "unknown-operation.json": "неизвестная операция",
    "forbidden-edge.json": "не предусмотрена жизненным циклом",
    "skip-without-basis.json": "без записанного основания",
    "skip-non-skippable.json": "не имеет основания пропуска",
    "skip-non-adjacent.json": "только к следующей операции цепочки",
    "reuse-without-inputs.json": "без входов с SHA-256",
    "reuse-without-strategy.json": "при неизменной стратегии",
    "reuse-forbidden-target.json": "непропускаемый шаг",
    "review-same-agent.json": "совпадает с исполнителем",
    "review-narrative-shared.json": "рассказ исполнителя передан",
    "review-missing-independence.json": "требует объект review",
    "stop-without-report.json": "без пути отчёта",
}


def load_case(path):
    return json.loads(path.read_text(encoding="utf-8"))


class TransitionCorpusTests(unittest.TestCase):
    def test_corpus_is_present_on_both_sides(self):
        valid = sorted((CORPUS / "valid").glob("*.json"))
        invalid = sorted((CORPUS / "invalid").glob("*.json"))
        self.assertGreaterEqual(len(valid), 5, "положительный корпус пуст или вырожден")
        self.assertGreaterEqual(len(invalid), 5, "отрицательный корпус пуст или вырожден")
        self.assertEqual(sorted(EXPECTED), sorted(p.name for p in invalid),
                         "каждый отрицательный кейс обязан иметь ожидаемую диагностику")

    def test_valid_transitions_pass(self):
        for case in sorted((CORPUS / "valid").glob("*.json")):
            with self.subTest(case=case.name):
                self.assertEqual([], state_contract.validate_transition(load_case(case)))

    def test_invalid_transitions_are_rejected_for_their_own_reason(self):
        for case in sorted((CORPUS / "invalid").glob("*.json")):
            with self.subTest(case=case.name):
                errors = state_contract.validate_transition(load_case(case))
                self.assertTrue(errors, "отрицательный кейс прошёл валидацию")
                self.assertTrue(any(EXPECTED[case.name] in error for error in errors),
                                f"ожидалась диагностика «{EXPECTED[case.name]}», получено: {errors}")

    def test_revise_requires_another_active_operation_and_target_intent(self):
        record = load_case(CORPUS / "valid/revise-intent.json")
        for bad in [{"from": "stop"}, {"from": "intent-statement"}, {"to": "plan-draft"}, {"basis": "  "}]:
            with self.subTest(bad=bad):
                self.assertTrue(state_contract.validate_transition({**record, **bad}))

    def test_every_lifecycle_operation_is_reachable_and_documented(self):
        """Реестр операций покрывает все 16 операций матрицы и каждый этап 1–7."""
        self.assertEqual(16, len(state_contract.OPERATIONS))
        stages = {meta["stage"] for meta in state_contract.OPERATIONS.values()}
        self.assertEqual({1, 2, 3, 4, 5, 6, 7, None}, stages)
        for name in state_contract.LIFECYCLE_ORDER:
            self.assertIn(name, state_contract.OPERATIONS)

    def test_review_independence_is_required_on_every_entry(self):
        """Независимость ревью проверяется на любом входе в операцию, включая возобновление."""
        record = {
            "schema_version": "agent-sdlc/transition/v1", "slug": "DEMO-1",
            "from": "stop", "to": "independent-review", "kind": "resume",
            "at": "2026-12-01T11:00:00Z", "basis": "решение человека: возобновить ревью",
        }
        errors = state_contract.validate_transition(record)
        self.assertTrue(any("требует объект review" in error for error in errors), errors)
        record["review"] = {"executor": "agent-executor-1", "reviewer": "agent-reviewer-2",
                            "narrative_withheld": True}
        self.assertEqual([], state_contract.validate_transition(record))


if __name__ == "__main__":
    unittest.main()
