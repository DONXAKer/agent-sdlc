import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


TOOL = (Path(__file__).resolve().parent.parent / "implementations" / "runner-contract"
        / "tools" / "state_contract.py")
SPEC = importlib.util.spec_from_file_location("state_contract", TOOL)
state_contract = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(state_contract)


def valid_state():
    return {
        "schema_version": "agent-sdlc/state/v1",
        "slug": "SCHED-101",
        "stage": "verify",
        "claims": [{"id": "claim-1", "text": "Каскад отменяется", "verification": "test_cancel"}],
        "gates": [{"name": name, "stage": 6, "enabled": True, "status": "passed",
                   "evidence": [{"path": "scheduler/core.py", "sha256": hashlib.sha256(b"def cancel(): pass\n").hexdigest()}]}
                  for name in ("Сборка", "Тесты", "Scope: файлы вне плана", "Анти-обход тест-гейта", "Ревью независимым агентом")],
        "attempts": [], "decisions": [],
        "verification": {
            "passed": True, "action": "continue",
            "review": {
                "schema_version": "agent-sdlc/verify-review/v1",
                "claims": [{"id": "claim-1", "status": "passed", "evidence": [
                    {"path": "scheduler/core.py", "anchor": "cancel:42"}], "remediation": ""}],
                "findings": [], "scope": [], "invariants": [], "regressions": [],
                "retry_instruction": ""
            }
        }
    }


class StateContractTests(unittest.TestCase):
    def test_confirmed_invariants_marker_preserves_legacy_blocking(self):
        state = valid_state()
        review = state["verification"]["review"]
        review["invariants"] = [{"kind": "invariant", "summary": "подтверждённый инвариант", "evidence": [
            {"path": "scheduler/core.py", "anchor": "cancel:42"}]}]
        self.assertTrue(state_contract.validate_state(state))
        review["invariants_semantics"] = "confirmed-only"
        self.assertEqual([], state_contract.validate_state(state))
        for confirmation in ("suspected", "unconfirmed"):
            with self.subTest(confirmation=confirmation):
                review["invariants"][0].update(confirmation=confirmation,
                                               missing_evidence="нет результата проверки")
                errors = state_contract.validate_state(state)
                self.assertTrue(any("invariants[0].confirmation" in error for error in errors))
        review["invariants"][0]["confirmation"] = "confirmed"
        self.assertEqual([], state_contract.validate_state(state))
        review["invariants_semantics"] = "other"
        self.assertTrue(state_contract.validate_state(state))

    def test_valid_state_renders_human_projection(self):
        state = valid_state()
        self.assertEqual([], state_contract.validate_state(state))
        report = state_contract.render_verification(state)
        self.assertIn("| claim-1 | Каскад отменяется | ✅ |", report)
        self.assertIn("**passed:** true", report)

    def test_review_must_cover_exact_canonical_claims(self):
        state = valid_state()
        state["verification"]["review"]["claims"][0]["id"] = "claim-2"
        errors = state_contract.validate_state(state)
        self.assertTrue(any("набор id не совпадает" in error for error in errors))

    def test_finding_requires_addressable_evidence(self):
        state = valid_state()
        state["verification"]["review"]["findings"] = [{
            "kind": "mismatch", "summary": "неверная ветка", "evidence": []
        }]
        errors = state_contract.validate_state(state)
        self.assertTrue(any("нужна хотя бы одна ссылка" in error for error in errors))

    def test_rejects_contradictory_green(self):
        changes = [
            lambda s: s["verification"]["review"]["claims"][0].update(status="failed"),
            lambda s: s["verification"]["review"]["claims"][0].update(evidence=[]),
            lambda s: s["verification"].update(action="retry"),
            lambda s: s["gates"][0].update(status="skipped"),
            lambda s: s.update(gates=[]),
            lambda s: s["gates"][0].update(evidence=[]),
            lambda s: s.update(migration={"source": "legacy_markdown", "artifacts": [], "unresolved": ["unknown"]}),
            lambda s: s["verification"]["review"]["claims"][0].update(status="manual"),
        ]
        for change in changes:
            with self.subTest(change=change):
                state = valid_state()
                change(state)
                self.assertTrue(state_contract.validate_state(state))

    def test_nested_schema_and_stage_specific_gates(self):
        state = valid_state()
        state["gates"].append({"name": "Publish", "stage": 7, "enabled": True, "status": "skipped"})
        self.assertEqual([], state_contract.validate_state(state))
        state["stage"] = "handoff"
        self.assertTrue(state_contract.validate_state(state))
        state = valid_state()
        state["attempts"] = [{"chunk": True, "number": 0, "status": "magic"}]
        self.assertTrue(state_contract.validate_state(state))
        state = valid_state()
        state["verification"]["unknown"] = True
        self.assertTrue(state_contract.validate_state(state))

    def test_manual_requires_explicit_tag(self):
        state = valid_state()
        state["claims"][0]["tags"] = ["manual"]
        state["verification"]["review"]["claims"][0]["status"] = "manual"
        self.assertEqual([], state_contract.validate_state(state))

    def test_legacy_import_is_safe_and_marks_verdict_unknown(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            run = root / ".sdlc" / "SCHED-101"
            run.mkdir(parents=True)
            (run / "intent.md").write_text(
                "| id | Пункт | Как проверить |\n|---|---|---|\n| `claim-1` [manual] [edge] | Каскад | Наблюдение |\n",
                encoding="utf-8")
            for chunk, attempt in ((9, 10), (10, 9), (10, 10)):
                (run / f"verification-report-{chunk}-attempt-{attempt}.md").write_text("# Отчёт\n", encoding="utf-8")
            state = state_contract.import_legacy(root, "SCHED-101")
        self.assertEqual([], state_contract.validate_state(state))

        self.assertFalse(state["verification"]["passed"])
        self.assertEqual("escalate", state["verification"]["action"])
        self.assertIn("legacy_verdict_not_trusted", state["migration"]["unresolved"])
        self.assertEqual(state["claims"][0]["tags"], ["manual", "edge"])
        self.assertTrue(state["migration"]["artifacts"][1].startswith("verification-report-10-attempt-10.md:"))
        result = state["verification"]["review"]["claims"][0]
        self.assertEqual(result["evidence"][0]["path"], "artifact:verification-report-10-attempt-10.md")
        result["status"] = "manual"
        self.assertEqual([], state_contract.validate_state(state))

    def test_legacy_literal_in_procedure_is_not_a_manual_tag(self):
        claims = state_contract.legacy_claims('| claim-1 | Вывести метку | Проверить вывод "[manual]" |')
        self.assertNotIn("tags", claims[0])


class ReviewCompletenessTests(unittest.TestCase):
    """Полнота анализа отделена от серьёзности находок (#251)."""

    def red_state(self):
        state = valid_state()
        state["verification"]["passed"] = False
        state["verification"]["action"] = "retry"
        return state

    def test_legacy_review_without_completeness_stays_valid(self):
        state = valid_state()
        self.assertEqual([], state_contract.validate_state(state))

    def test_passed_requires_full_coverage(self):
        state = valid_state()
        state["verification"]["review"]["completeness"] = {"coverage": "full"}
        self.assertEqual([], state_contract.validate_state(state))
        state["verification"]["review"]["completeness"] = {
            "coverage": "partial", "skipped": [{"area": "SEC-4", "reason": "lock-файл не предоставлен"}]}
        errors = state_contract.validate_state(state)
        self.assertTrue(any("неполному покрытию ревью" in error for error in errors), errors)

    def test_partial_requires_skipped_with_reasons(self):
        state = self.red_state()
        state["verification"]["review"]["completeness"] = {"coverage": "partial"}
        errors = state_contract.validate_state(state)
        self.assertTrue(any("список пропусков с причинами" in error for error in errors), errors)

        state = self.red_state()
        state["verification"]["review"]["completeness"] = {
            "coverage": "partial", "skipped": [{"area": "CODE-6", "reason": ""}]}
        errors = state_contract.validate_state(state)
        self.assertTrue(any("skipped[0].reason" in error for error in errors), errors)

    def test_empty_and_crashed_require_explanation(self):
        state = self.red_state()
        state["verification"]["review"]["completeness"] = {"coverage": "empty"}
        errors = state_contract.validate_state(state)
        self.assertTrue(any("требует error" in error for error in errors), errors)

        state = self.red_state()
        state["verification"]["review"]["completeness"] = {
            "coverage": "crashed", "error": "процесс анализа завершился аварийно",
            "last_checked": "config/service.yml"}
        self.assertEqual([], state_contract.validate_state(state))

    def test_unknown_coverage_value_is_rejected(self):
        state = self.red_state()
        state["verification"]["review"]["completeness"] = {"coverage": "mostly"}
        self.assertTrue(state_contract.validate_state(state))

    def test_full_coverage_is_incompatible_with_skipped(self):
        state = self.red_state()
        state["verification"]["review"]["completeness"] = {
            "coverage": "full", "skipped": [{"area": "SEC-4", "reason": "lock-файл не предоставлен"}]}
        errors = state_contract.validate_state(state)
        self.assertTrue(any("несовместим с пропусками" in error for error in errors), errors)
        state["verification"]["review"]["completeness"] = {"coverage": "full", "error": "сбой разбора"}
        errors = state_contract.validate_state(state)
        self.assertTrue(any("несовместим с пропусками" in error for error in errors), errors)
        state["verification"]["review"]["completeness"] = {"coverage": "full", "last_checked": "src/app.py"}
        errors = state_contract.validate_state(state)
        self.assertTrue(any("несовместим с пропусками" in error for error in errors), errors)

    def test_unconfirmed_finding_requires_reason_and_severity_is_independent(self):
        state = self.red_state()
        review = state["verification"]["review"]
        review["findings"] = [{"kind": "mismatch", "summary": "возможная гонка при повторном вызове",
                               "confirmation": "suspected", "severity": "high",
                               "evidence": [{"path": "scheduler/core.py", "anchor": "cancel:42"}]}]
        errors = state_contract.validate_state(state)
        self.assertTrue(any("missing_evidence" in error for error in errors), errors)
        review["findings"][0]["missing_evidence"] = "нет трассы параллельных вызовов"
        self.assertEqual([], state_contract.validate_state(state))
        review["findings"][0]["severity"] = "fatal"
        self.assertTrue(state_contract.validate_state(state))

    def test_completeness_does_not_clean_unresolved_findings(self):
        state = self.red_state()
        review = state["verification"]["review"]
        review["completeness"] = {"coverage": "full"}
        review["findings"] = [{"kind": "mismatch", "summary": "расхождение",
                               "evidence": [{"path": "scheduler/core.py", "anchor": "cancel:42"}]}]
        state["verification"]["passed"] = True
        state["verification"]["action"] = "continue"
        errors = state_contract.validate_state(state)
        self.assertTrue(any("findings" in error for error in errors), errors)


if __name__ == "__main__":
    unittest.main()
