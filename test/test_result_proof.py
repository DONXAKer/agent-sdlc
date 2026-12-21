"""Доказанность результата: положительные и отрицательные случаи на разных проектах."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOL = (Path(__file__).resolve().parents[1] /
        "implementations/claude-code/skills/sdlc-verify/tools/result-proof.py")


def run_tool(*args):
    return subprocess.run(
        [sys.executable, str(TOOL), *map(str, args)],
        capture_output=True, text=True, encoding="utf-8", errors="replace")


class ResultProofTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def make_cycle(self, slug, intent, report, handoff="", extra=None):
        cycle = self.root / ".sdlc" / slug
        cycle.mkdir(parents=True)
        (cycle / "intent.md").write_text(intent, encoding="utf-8")
        (cycle / "plan.md").write_text("- **База:** `abc1234deadbeef`\n", encoding="utf-8")
        (cycle / "verification-report-1-attempt-1.md").write_text(report, encoding="utf-8")
        if handoff:
            (cycle / "handoff.md").write_text(handoff, encoding="utf-8")
        for name, body in (extra or {}).items():
            (cycle / name).write_text(body, encoding="utf-8")
        return cycle

    def catalog_intent(self):
        return (
            "# Каталог\n\n## Приёмочный лист\n"
            "| claim-1 | Найти книгу | поиск → список |\n"
            "| claim-2 | Сохранить карточку | запись → файл |\n"
        )

    def warehouse_intent(self):
        return (
            "# Склад\n\n## Приёмочный лист\n"
            "| claim-1 | Отгрузить заказ | сканер → статус |\n"
            "| claim-10 | Сверить остаток | инвентаризация → число |\n"
        )

    def test_full_check_on_catalog_project(self):
        self.make_cycle(
            "catalog",
            self.catalog_intent(),
            "редакция abc1234deadbeef\nrun_id catalog-run\n"
            "agent-sdlc/result-proof/v1\n"
            "| claim-1 | Найти книгу | ✅ | `search.txt` → claim-1 список получен |\n"
            "| claim-2 | Сохранить карточку | ✅ | `save.txt` → claim-2 файл записан |\n",
            "**Приёмка:** принял Оператор · 2026-12-21\n",
            {"search.txt": "claim-1 список получен\n", "save.txt": "claim-2 файл записан\n"},
        )
        proc = run_tool(self.root, "catalog", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["outcome"], "full_check")
        self.assertTrue(payload["proven"])
        self.assertTrue(payload["accepted"])
        self.assertEqual(payload["run_id"], "catalog-run")

    def test_claim_10_does_not_prove_claim_1(self):
        self.make_cycle(
            "warehouse",
            self.warehouse_intent(),
            "редакция abc1234deadbeef\n"
            "| claim-1 | Отгрузить заказ | ✅ | `ship.txt` → claim-10 сверен |\n"
            "| claim-10 | Сверить остаток | ✅ | `stock.txt` → claim-10 число записано |\n",
            extra={"ship.txt": "claim-10 сверен\n", "stock.txt": "claim-10 число записано\n"},
        )
        proc = run_tool(self.root, "warehouse", "--json")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertFalse(payload["proven"])
        self.assertTrue(any("claim-1" in item for item in payload["problems"]))

    def test_stale_report_and_manual_item_stay_unproven(self):
        self.make_cycle(
            "catalog",
            self.catalog_intent() + "| claim-3 [manual] | Осмотр витрины | оператор |\n",
            "редакция ffff00001111\n"
            "| claim-1 | Найти книгу | ✅ | `search.txt` → claim-1 список получен |\n"
            "| claim-2 | Сохранить карточку | ✅ | `save.txt` → claim-2 файл записан |\n"
            "| claim-3 [manual] | Осмотр витрины | manual | ожидает оператора |\n",
            extra={"search.txt": "claim-1\n", "save.txt": "claim-2\n"},
        )
        proc = run_tool(self.root, "catalog", "--json")
        payload = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, 1)
        self.assertTrue(any("устаревший отчёт" in item for item in payload["problems"]))
        self.assertTrue(any("ручной пункт" in item for item in payload["problems"]))

    def test_lost_stop_reason_and_repeat_without_progress(self):
        cycle = self.make_cycle(
            "warehouse",
            self.warehouse_intent(),
            "| claim-1 | Отгрузить заказ | ❌ | отказ |\n"
            "| claim-10 | Сверить остаток | ❌ | отказ |\n",
        )
        (cycle / "stop-report.json").write_text(json.dumps({
            "schema_version": "agent-sdlc/stop-report/v1",
            "slug": "warehouse",
            "reason": "blocked_env",
        }), encoding="utf-8")
        (cycle / "chunk-1-journal.md").write_text(
            "| 1 | retry | ❌ та же ошибка |\n| 2 | retry | ❌ та же ошибка |\n",
            encoding="utf-8")
        proc = run_tool(self.root, "warehouse", "--json")
        payload = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, 1)
        self.assertTrue(any("причина остановки потеряна" in item for item in payload["problems"]))
        self.assertTrue(any("основания продолжения" in item for item in payload["problems"]))
        self.assertEqual(payload["attempts"]["repair_attempts"], 2)
        self.assertEqual(payload["attempts"]["env_retries"], 0)

    def test_env_retries_are_counted_separately(self):
        cycle = self.make_cycle(
            "catalog",
            self.catalog_intent(),
            "| claim-1 | Найти книгу | ⚠ | blocked_env |\n"
            "| claim-2 | Сохранить карточку | ⚠ | blocked_env |\n",
        )
        (cycle / "chunk-1-journal.md").write_text(
            "| 1 | blocked_env | нет интерпретатора |\n"
            "| 1 | blocked_env | нет интерпретатора |\n",
            encoding="utf-8")
        proc = run_tool(self.root, "catalog", "--json")
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["attempts"]["env_retries"], 2)
        self.assertEqual(payload["attempts"]["repair_attempts"], 0)
        self.assertIn(payload["outcome"], {"blocked_env", "partial", "error"})

    def test_metrics_group_by_contract_run_and_revision(self):
        self.make_cycle(
            "catalog",
            self.catalog_intent(),
            "редакция abc1234deadbeef\nrun_id shared\nagent-sdlc/result-proof/v1\n"
            "| claim-1 | Найти книгу | ✅ | `search.txt` → claim-1 список получен |\n"
            "| claim-2 | Сохранить карточку | ✅ | `save.txt` → claim-2 файл записан |\n",
            extra={"search.txt": "claim-1\n", "save.txt": "claim-2\n"},
        )
        proc = run_tool("--metrics", self.root)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(len(payload["groups"]), 1)
        self.assertEqual(payload["groups"][0]["run_id"], "shared")
        self.assertEqual(payload["groups"][0]["contract_version"], "agent-sdlc/result-proof/v1")

    def test_copy_conflict_is_reported(self):
        self.make_cycle(
            "catalog",
            self.catalog_intent(),
            "| claim-1 | Найти книгу | ✅ | `search.txt` → claim-1 |\n"
            "| claim-2 | Сохранить карточку | ✅ | `save.txt` → claim-2 |\n",
            extra={"search.txt": "claim-1\n", "save.txt": "claim-2\n"},
        )
        other = self.root / "copy" / ".sdlc" / "catalog"
        other.mkdir(parents=True)
        (other / "intent.md").write_text(self.catalog_intent() + "\nдругая редакция\n", encoding="utf-8")
        proc = run_tool(self.root, "catalog", "--json")
        payload = json.loads(proc.stdout)
        self.assertTrue(any("конфликт копий" in item for item in payload["problems"]))


if __name__ == "__main__":
    unittest.main()
