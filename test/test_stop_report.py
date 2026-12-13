"""Отчёт об остановке: текстовая причина, запрет отката на статус, README архива (#249)."""

import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOL = (Path(__file__).resolve().parent.parent / "implementations" / "runner-contract"
        / "tools" / "state_contract.py")
SPEC = importlib.util.spec_from_file_location("state_contract_stop", TOOL)
state_contract = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(state_contract)


def valid_report():
    """Нейтральный вымышленный пример: виток остановлен таймаутом вызова модели."""
    return {
        "schema_version": "agent-sdlc/stop-report/v1",
        "slug": "TASK-101",
        "stage": "verify",
        "operation": "Независимое ревью",
        "kind": "blocked_env",
        "attempts": 3,
        "resource": "модель test-llm-7b через локальный шлюз",
        "symptom": "таймаут вызова модели: ответ не получен за 600 с",
        "reason": ("Этап 6, операция «Независимое ревью»: модель test-llm-7b не ответила за 600 с; "
                   "3 попытки; симптом — таймаут вызова модели"),
        "details": {"interruptions": [{"at": "2026-12-12T01:15:00+03:00", "kind": "timeout"}]},
        "occurred_at": "2026-12-12T01:20:00+03:00",
    }


class StopReportStructureTests(unittest.TestCase):
    def test_valid_timeout_report_passes(self):
        self.assertEqual([], state_contract.validate_stop_report(valid_report()))

    def test_details_do_not_change_reason_type(self):
        report = valid_report()
        report["details"] = {"interruptions": [{"reason": {"code": 408}}], "blockers": ["сеть"]}
        self.assertEqual([], state_contract.validate_stop_report(report))

    def test_non_string_reason_is_rejected(self):
        for reason in ({"interruptions": [{"code": 408}]}, ["таймаут"], 408, None, True):
            with self.subTest(reason=reason):
                report = valid_report()
                report["reason"] = reason
                errors = state_contract.validate_stop_report(report)
                self.assertTrue(errors)

    def test_status_rollback_is_rejected(self):
        for reason in ("failed", "cancelled", "Cancelled.", "timeout", "fetch failed",
                       "Request Timeout", "error", "blocked_env", "н/п"):
            with self.subTest(reason=reason):
                report = valid_report()
                report["reason"] = reason
                errors = state_contract.validate_stop_report(report)
                self.assertTrue(any("откат на строку статуса" in e for e in errors), errors)

    def test_reason_equal_to_operation_or_kind_is_rejected(self):
        for field in ("operation", "kind", "stage"):
            with self.subTest(field=field):
                report = valid_report()
                report["reason"] = report[field]
                errors = state_contract.validate_stop_report(report)
                self.assertTrue(errors)

    def test_reason_without_attempts_needs_explicit_missing_evidence(self):
        report = valid_report()
        report["reason"] = "модель не ответила, симптом — таймаут вызова"
        errors = state_contract.validate_stop_report(report)
        self.assertTrue(any("число попыток" in e for e in errors), errors)
        report["reason"] = "свидетельство не получено"
        self.assertEqual([], state_contract.validate_stop_report(report))

    def test_bare_status_in_resource_and_symptom_is_rejected(self):
        for field, value in (("resource", "failed"), ("symptom", "timeout"), ("symptom", "cancelled"),
                             ("symptom", "таймаут"), ("resource", "ошибка"), ("symptom", "отменено")):
            with self.subTest(field=field, value=value):
                report = valid_report()
                report[field] = value
                errors = state_contract.validate_stop_report(report)
                self.assertTrue(any(field in e for e in errors), errors)
        report = valid_report()
        report["resource"] = "свидетельство не получено"
        report["symptom"] = "свидетельство не получено"
        self.assertEqual([], state_contract.validate_stop_report(report))

    def test_reason_must_name_operation_and_resource(self):
        report = valid_report()
        report["reason"] = "3 попытки, symptom — таймаут вызова модели"
        errors = state_contract.validate_stop_report(report)
        self.assertTrue(any("не называет этап или операцию" in e for e in errors), errors)

        report = valid_report()
        report["reason"] = "Этап 6, операция «Независимое ревью»: 3 попытки, таймаут вызова"
        errors = state_contract.validate_stop_report(report)
        self.assertTrue(any("не называет ресурс" in e for e in errors), errors)

        report = valid_report()
        report["reason"] = "failed 3 раза"
        errors = state_contract.validate_stop_report(report)
        self.assertTrue(any("не называет этап или операцию" in e for e in errors), errors)

    def test_reason_accepts_inflected_operation_and_resource(self):
        report = valid_report()
        report["reason"] = ("Этап verify: независимого ревью не получилось — модель test-llm-7b "
                            "не ответила за 600 с; 3 попытки; таймаут вызова")
        self.assertEqual([], state_contract.validate_stop_report(report))

    def test_short_inflected_resource_word_is_accepted(self):
        report = valid_report()
        report["resource"] = "модель"
        report["reason"] = "Этап verify: независимое ревью — модели не ответили, 3 попытки, таймаут вызова"
        self.assertEqual([], state_contract.validate_stop_report(report))

    def test_missing_and_bad_required_fields(self):
        for change in (
            lambda r: r.pop("attempts"),
            lambda r: r.pop("reason"),
            lambda r: r.update(attempts=-1),
            lambda r: r.update(attempts="3"),
            lambda r: r.update(attempts=True),
            lambda r: r.update(kind="failed"),
            lambda r: r.update(stage="blocked"),
            lambda r: r.update(slug="../escape"),
            lambda r: r.update(unknown="поле"),
            lambda r: r.update(schema_version="agent-sdlc/stop-report/v2"),
            lambda r: r.update(occurred_at="2026-12-12"),
        ):
            with self.subTest(change=change):
                report = valid_report()
                change(report)
                self.assertTrue(state_contract.validate_stop_report(report))


class StopArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.archive = Path(self.temp.name) / "архив-витка"
        self.archive.mkdir()

    def write_readme(self, text):
        (self.archive / "README.md").write_text(text, encoding="utf-8")

    def test_readme_with_reason_text_passes(self):
        report = valid_report()
        self.write_readme(f"# Виток TASK-101\n\nСтатус: blocked\n\nПричина остановки: {report['reason']}\n")
        self.assertEqual([], state_contract.stop_archive_errors(report, self.archive))

    def test_readme_with_status_only_is_rejected(self):
        report = valid_report()
        self.write_readme("# Виток TASK-101\n\nРезультат: blocked\n")
        errors = state_contract.stop_archive_errors(report, self.archive)
        self.assertTrue(any("не содержит текст причины" in e for e in errors), errors)

    def test_missing_readme_is_rejected(self):
        errors = state_contract.stop_archive_errors(valid_report(), self.archive)
        self.assertTrue(any("нет README.md" in e for e in errors), errors)


class StopReportCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.report_path = self.root / "stop-report.json"
        self.archive = self.root / "архив"
        self.archive.mkdir()

    def run_cli(self, *extra):
        return subprocess.run(
            [sys.executable, str(TOOL), "validate-stop-report", str(self.report_path), *extra],
            capture_output=True, text=True, encoding="utf-8", errors="replace")

    def test_cli_positive_and_negative_controls(self):
        report = valid_report()
        self.report_path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        (self.archive / "README.md").write_text(f"Причина остановки: {report['reason']}\n", encoding="utf-8")
        self.assertEqual(0, self.run_cli("--archive", str(self.archive)).returncode)
        (self.archive / "README.md").write_text("Результат: blocked\n", encoding="utf-8")
        result = self.run_cli("--archive", str(self.archive))
        self.assertEqual(1, result.returncode)
        self.assertIn("README.md", result.stderr)
        report["reason"] = copy.deepcopy({"interruptions": []})
        self.report_path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(1, self.run_cli().returncode)


if __name__ == "__main__":
    unittest.main()
