"""Проверки бюджета серии через поставляемый CLI и архив C."""
import hashlib
import json
import os
import runpy
from unittest.mock import patch
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "implementations/runner-contract/tools/proof_cycle.py"


def write_series_json(file, data):
    file.write_bytes(json.dumps(data, ensure_ascii=False, indent=2).encode())
    return hashlib.sha256(file.read_bytes()).hexdigest()


def attempts(count):
    return [dict(inputs="данные", hypothesis=str(i), revision=str(i)) for i in range(count)]


class SeriesBudgetTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / ".sdlc" / "second"
        self.folder.mkdir(parents=True)
        self.first = self.folder.parent / "first" / "state.json"
        self.first.parent.mkdir()
        self.state = json.loads((ROOT / "templates/initial-v2.json").read_bytes())
        c = self.state["contract"]
        c.update(contractVersion="2.4", observationInterfaces={
            "document": dict(environment=["Python"], fields=["result"])},
            exposure=[dict(id="read", kind="job", locator="read", command="python read.py",
                           claims=["format"], inspect=dict(summary="Чтение", steps=["Проверить формат"]))])
        self.original = self.folder.parent / "original.txt"
        self.original.write_bytes(c["sourceTextRef"]["text"].encode())
        first = dict(self.state, attempts=attempts(3), envRetries=1, rejectedReviews=["a" * 64])
        self.state["previousRuns"] = [dict(slug="first", sha256=write_series_json(self.first, first))]
        self.state["budget"]["limit"] = 12

    def cli(self, *args, error=None):
        write_series_json(self.folder / "next.json", self.state)
        r = subprocess.run([sys.executable, "-B", CLI, "next.json", "--original-source",
                            self.original, *args], cwd=self.folder, capture_output=True, encoding="utf8")
        self.assertEqual(r.returncode, int(error is not None), r.stderr or r.stdout)
        if error:
            self.assertIn(error, r.stderr)
        return r.stdout

    def approve(self):
        subject = json.loads(self.cli("--budget-subject"))
        self.decision = dict(subject=subject, approved=True, operator="test", reason="Проверка границы")
        write_series_json(self.folder / "approval.json", self.decision)
        return ["--budget-approval", "approval.json"]

    def test_limit_history_and_archive(self):
        args = self.approve()
        self.cli(*args, "--advance")
        self.state = json.loads((self.folder / "state.json").read_bytes())
        self.state.update(step="evidencePlan", evidencePlan={
            "format": dict(procedure="Прочитать файл", postcondition=dict(id="read"))})
        self.cli("--previous", "state.json", "--advance")
        self.cli("--check-history", "--export-archive", "series.zip")
        self.cli("--verify-archive", "series.zip")
        subprocess.run([sys.executable, "-B", CLI, "--restore-archive", "series.zip", "--work", "unpacked"],
                       cwd=self.folder, check=True)
        packed = json.loads((self.folder / "unpacked/state.json").read_bytes())
        self.assertEqual(packed["budget"]["increase"]["originalSha256"], self.state["budget"]["increase"]["sha256"])
        self.assertEqual(packed["previousRuns"], packed["budget"]["increase"]["decision"]["subject"]["previousRuns"])
        summary = json.loads(self.cli("--series-summary"))
        self.assertEqual((summary["solutionAttempts"], summary["limit"], summary["remaining"]), (3, 12, 9))
        self.assertEqual(summary["negativeReviews"], ["first/attempt-1"])
        self.assertEqual(summary["environmentRetries"], 1)
        self.state["attempts"] = attempts(9)
        self.assertEqual(json.loads(self.cli("--series-summary"))["remaining"], 0)
        self.state["attempts"] = attempts(10)
        self.cli("--series-summary", error="Исчерпан бюджет серии")

    def test_decision_is_bound_to_boundary(self):
        self.cli("--series-summary", error="Нет подтверждения")
        self.cli("--advance", error="Нет подтверждения")
        args = self.approve()
        for key, value in (("targetSlug", "third"), ("sourceSha256", "0" * 64), ("fromLimit", 2),
                           ("toLimit", 13), ("previousRuns", []), ("seriesId", "other")):
            with self.subTest(key=key):
                record = dict(self.decision, subject={**self.decision["subject"], key: value})
                write_series_json(self.folder / "approval.json", record)
                self.cli(*args, "--advance", error="Решение не подтверждает")
        write_series_json(self.folder / "approval.json", dict(self.decision, approved=False))
        self.cli(*args, "--advance", error="Решение не подтверждает")
        self.assertFalse((self.folder / "state.json").exists())

    def test_order_and_reuse(self):
        args = self.approve()
        self.cli(*args, "--advance")
        second = self.folder / "state.json"
        self.state = json.loads(second.read_bytes())
        self.state.update(step="evidencePlan", evidencePlan={
            "format": dict(procedure="Чтение", postcondition=dict(id="read"))})
        self.cli("--previous", "state.json", "--advance")
        self.state.pop("evidencePlan")
        self.state["step"] = "contract"
        self.state["budget"].pop("increase")
        self.folder = self.folder.parent / "third"
        self.folder.mkdir()
        self.state["previousRuns"].append(dict(slug="second", sha256=hashlib.sha256(second.read_bytes()).hexdigest()))
        write_series_json(self.folder / "approval.json", self.decision)
        self.cli(*args, "--advance", error="Лишнее решение")
        self.state["budget"]["limit"] = 15
        self.cli(*args, "--advance", error="Решение не подтверждает")
        args = self.approve()
        link = next((second.parent / "history").glob("transition-*.json"))
        original = link.read_bytes()
        write_series_json(link, dict(json.loads(original), reason="замена"))
        self.cli(*args, "--advance", error="Изменена причина перехода")
        write_series_json(link, dict(json.loads(original), recordedAt="2026-01-01T00:00:00Z"))
        self.cli(*args, "--advance", error="Решение не подтверждает")
        link.write_bytes(original)
        self.cli(*args, "--advance")
        self.state = json.loads((self.folder / "state.json").read_bytes())
        self.cli("--export-archive", "series.zip")
        subprocess.run([sys.executable, "-B", CLI, "--restore-archive", "series.zip", "--work", "copy"],
                       cwd=self.folder, check=True)
        self.state["previousRuns"].reverse()
        self.cli("--series-summary", error="порядок витков")

    def test_unchanged_limit_and_tampering(self):
        self.state["budget"]["limit"] = 3
        self.assertEqual(json.loads(self.cli("--series-summary"))["solutionAttempts"], 3)
        self.state["budget"]["limit"] = 12
        args = self.approve()
        self.original.write_bytes(b"other")
        self.cli(*args, "--advance", error="отличается от оригинала")
        self.original.write_bytes(self.state["contract"]["sourceTextRef"]["text"].encode())
        self.first.write_bytes(self.first.read_bytes() + b" ")
        self.cli(*args, "--advance", error="Изменена предыдущая запись")


if __name__ == "__main__":
    unittest.main()
