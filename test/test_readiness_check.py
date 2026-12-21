"""Тесты readiness-check.py — машинная готовность на прямом skills route (#295, #296)."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "implementations" / "claude-code" / "skills" / "sdlc-verify" / "tools" / "readiness-check.py"

GATES_OK = """# Набор гейтов: fixture

| Гейт | Вкл | Где отчитывается | Чем реализован |
|---|---|---|---|
| Сборка | да — минимум | этап 6 | `true` |
| Тесты | да — минимум | этап 6 | `true` |
| Scope: файлы вне плана | да — минимум | этап 6 | x |
| Анти-обход тест-гейта | да — минимум | этап 6 | x |
| Ревью независимым агентом | да — минимум | этап 6 | x |
| Секреты в diff | да | этап 6 | x |
| Готовность задачи | да | этап 1 | x |
"""

INTENT_OK = """# Задача: R-1

- **Контур:** полный
- **Ветка витка:** sdlc/R-1

## Коротко

Цель витка — проверить готовность.

## Что делаем

- Добавить проверку ключа в обработчик создания записи
- Сохранить результат первого запроса
- Ответить повтором без новой записи

## Чего не делаем

- Не меняем соседние обработчики
- Не трогаем схему таблицы `records`

## Приёмочный лист

| id | Пункт | Как проверить |
|----|-------|---|
| claim-1 | Повтор с тем же ключом возвращает первый результат | тест `RecordIT.retrySame` — код 200 |
| claim-2 [edge] | Пустой ключ создаёт новую запись | тест `RecordIT.emptyKey` — код 201 |
| claim-3 [edge] | Другое тело с тем же ключом даёт конфликт | тест `RecordIT.conflict` — код 409 |

## Инварианты

- Доступ к БД только через репозиторий — проверяется статическим поиском

## Что придётся тронуть

- `src/app/handler.py` — принять ключ
- `src/app/store.py` — обертка хранения

## Открытые вопросы

- [x] **[блокирующий]** Какой код на повторе? → 200
- [ ] **[неблокирующий]** Срок жизни ключа? → отложено
"""


def run_tool(*args, env=None):
    return subprocess.run(
        [sys.executable, str(TOOL), *map(str, args)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=env,
    )


class ReadinessRun1Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.d = self.root / ".sdlc" / "R-1"
        self.d.mkdir(parents=True)
        (self.root / ".sdlc" / "gates.md").write_text(GATES_OK, encoding="utf-8")
        (self.d / "intent.md").write_text(INTENT_OK, encoding="utf-8")
        (self.d / "readiness.md").write_text(
            "# Готовность задачи: R-1\n\n## Прогон 1 — перед разведкой\n\n"
            "**Человеческая часть** — ответы человека:\n\n"
            "- **Ответ человека (необходимое):** «да»\n\n"
            "**Вердикт прогона 1:** ‹готова / не готова›\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_happy_path_writes_success_receipt(self):
        proc = run_tool(self.root, "R-1", "--run", "1", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        receipt = json.loads((self.d / ".readiness-run-1.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["verdict"], "готова")
        self.assertEqual(receipt["run"], 1)
        self.assertEqual(receipt["tool"], "readiness-check")
        self.assertIn("intent_sha256", receipt["inputs"])
        self.assertIn("gates_sha256", receipt["inputs"])
        self.assertEqual(len(receipt["checks"]), 7)
        self.assertTrue(all(c["ok"] for c in receipt["checks"]))
        readiness = (self.d / "readiness.md").read_text(encoding="utf-8")
        self.assertIn("**Вердикт прогона 1:** готова", readiness)
        self.assertIn("Человеческая часть", readiness)
        self.assertIn("**Ответ человека (необходимое):**", readiness)
        self.assertIn("Плейсхолдеров `‹…›` не осталось", readiness)
        digest = hashlib.sha256(
            (self.d / "intent.md").read_text(encoding="utf-8").encode(
                "utf-8", errors="surrogateescape")).hexdigest()
        compat = json.loads(
            (self.d / f"readiness-run-1-{digest[:12]}.json").read_text(encoding="utf-8"))
        self.assertEqual(compat["slug"], "R-1")
        self.assertEqual(compat["inputs"]["intent.md"]["sha256"], digest)
        self.assertEqual(compat["verdict"], "готова")
        sys.path.insert(0, str(REPO / "implementations" / "claude-code" / "skills" / "sdlc-verify" / "tools"))
        try:
            from sdlc_common import holes_in
            self.assertEqual(holes_in(readiness), [])
        finally:
            sys.path.pop(0)

    def test_empty_claim_procedure_is_not_ready(self):
        intent = INTENT_OK.replace(
            "| claim-2 [edge] | Пустой ключ создаёт новую запись | тест `RecordIT.emptyKey` — код 201 |",
            "| claim-2 [edge] | Пустой ключ создаёт новую запись |  |",
        )
        (self.d / "intent.md").write_text(intent, encoding="utf-8")
        proc = run_tool(self.root, "R-1", "--run", "1")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        receipt = json.loads((self.d / ".readiness-run-1.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["verdict"], "не готова")
        failed = {c["id"]: c for c in receipt["checks"] if not c["ok"]}
        self.assertIn(4, failed)

    def test_mandatory_gate_off_is_not_ready(self):
        gates = GATES_OK.replace(
            "| Сборка | да — минимум | этап 6 | `true` |",
            "| Сборка | нет | этап 6 | н/п — долг |",
        )
        (self.root / ".sdlc" / "gates.md").write_text(gates, encoding="utf-8")
        proc = run_tool(self.root, "R-1", "--run", "1")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        receipt = json.loads((self.d / ".readiness-run-1.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["verdict"], "не готова")
        self.assertFalse(next(c for c in receipt["checks"] if c["id"] == 1)["ok"])

    def test_open_blocker_is_not_ready(self):
        intent = INTENT_OK.replace(
            "- [x] **[блокирующий]** Какой код на повторе? → 200",
            "- [ ] **[блокирующий]** Какой код на повторе?",
        )
        (self.d / "intent.md").write_text(intent, encoding="utf-8")
        proc = run_tool(self.root, "R-1", "--run", "1")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        receipt = json.loads((self.d / ".readiness-run-1.json").read_text(encoding="utf-8"))
        self.assertFalse(next(c for c in receipt["checks"] if c["id"] == 6)["ok"])

    def test_intent_hash_change_rewrites_receipt_without_runner(self):
        first = run_tool(self.root, "R-1", "--run", "1", "--json")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        old = json.loads((self.d / ".readiness-run-1.json").read_text(encoding="utf-8"))
        intent = (self.d / "intent.md").read_text(encoding="utf-8") + "\n<!-- правка -->\n"
        (self.d / "intent.md").write_text(intent, encoding="utf-8")

        import importlib.util
        spec = importlib.util.spec_from_file_location("readiness_check", TOOL)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        calls = []

        def track(fn):
            def wrapper(*a, **kw):
                calls.append((fn.__name__, a, kw))
                raise AssertionError(f"неожиданный subprocess.{fn.__name__}: {a!r}")
            return wrapper

        with mock.patch.object(mod.sys.modules.get("subprocess") or __import__("subprocess"),
                               "run", side_effect=track(subprocess.run)), \
                mock.patch("subprocess.Popen", side_effect=track(subprocess.Popen)), \
                mock.patch("subprocess.call", side_effect=track(subprocess.call)), \
                mock.patch("subprocess.check_call", side_effect=track(subprocess.check_call)), \
                mock.patch("subprocess.check_output", side_effect=track(subprocess.check_output)):
            # патч в пространстве имён модуля инструмента
            import subprocess as sp
            with mock.patch.object(sp, "run", side_effect=track(sp.run)), \
                    mock.patch.object(sp, "Popen", side_effect=track(sp.Popen)):
                code = mod.main([str(self.root), "R-1", "--run", "1", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(calls, [], f"инструмент породил процессы: {calls}")
        new = json.loads((self.d / ".readiness-run-1.json").read_text(encoding="utf-8"))
        self.assertNotEqual(old["inputs"]["intent_sha256"], new["inputs"]["intent_sha256"])
        self.assertEqual(new["verdict"], "готова")
        source = TOOL.read_text(encoding="utf-8")
        self.assertNotRegex(source, r"(?m)^(import|from)\s+.*runner")
        self.assertNotIn("runner-lite.py", source.split('"""', 2)[-1])  # вне docstring

    def test_bad_args_exit_2(self):
        proc = run_tool(self.root, "R-1")  # нет --run
        self.assertEqual(proc.returncode, 2)
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 2)  # нет plan.md

    def test_small_contour_one_claim_ok(self):
        intent = """# Задача: S-1

- **Контур:** мелкий
- **Ветка витка:** sdlc/S-1

## Коротко
x

## Что делаем

- Одна правка обработчика

## Чего не делаем

- Не трогаем соседей

## Приёмочный лист

| id | Пункт | Как проверить |
|----|-------|---|
| claim-1 | Повтор возвращает первый результат | тест A |

## Инварианты

- н/п — инвариантов нет

## Открытые вопросы

- нет
"""
        self.d = self.root / ".sdlc" / "S-1"
        self.d.mkdir(parents=True)
        (self.d / "intent.md").write_text(intent, encoding="utf-8")
        proc = run_tool(self.root, "S-1", "--run", "1")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


EXPLORATION_OK = """# Отчёт разведки: R-1

## Карта кодовой базы

| Файл | Что там | Что меняем |
|---|---|---|
| `src/app/handler.py` | создаёт запись | принять ключ |
| `src/app/store.py` | пишет в БД | обертка |
| `src/app/schema/Record.java` | `@Table(name = "records")` | не трогаем |

## Опоры осей

| Ось | Механизм | Как |
|---|---|---|
| Совместимость и данные | `src/app/schema/Record.java` (`@Table(name = "records")`) | имя `records` прочитано в сущности |

## Что придётся тронуть

- `src/app/handler.py` — принять ключ
- `src/app/store.py` — обертка
"""

PLAN_OK = """# План: R-1

- **Одобрение:** Владелец · 2026-12-18

## Подход

Переиспользуем хранение ключей.

## Шаги

1. Принять ключ в `handler.py` — claim-1, claim-2.
2. Конфликт тел — claim-3.

## files_to_touch

| Путь | Что делаем |
|---|---|
| `src/app/handler.py` | ключ |
| `src/app/store.py` | обертка |

## Чем закрывается каждый пункт приёмки

| Пункт | Чем закрывается |
|---|---|
| claim-1 | тест RecordIT.retrySame |
| claim-2 | тест RecordIT.emptyKey |
| claim-3 | тест RecordIT.conflict |
"""


class ReadinessRun2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.d = self.root / ".sdlc" / "R-1"
        self.d.mkdir(parents=True)
        (self.root / ".sdlc" / "gates.md").write_text(GATES_OK, encoding="utf-8")
        intent = INTENT_OK.replace(
            "Не трогаем схему таблицы `records`",
            "Не трогаем схему таблицы records — см. свидетельство разведки",
        )
        # явная пара имя↔адрес в задаче/разведке
        (self.d / "intent.md").write_text(intent, encoding="utf-8")
        (self.d / "exploration-report.md").write_text(EXPLORATION_OK, encoding="utf-8")
        (self.d / "clarification-report.md").write_text(
            "# Вопросы\n\n1. Код на повторе → 200\n", encoding="utf-8")
        (self.d / "plan.md").write_text(PLAN_OK, encoding="utf-8")
        (self.d / "readiness.md").write_text(
            "# Готовность: R-1\n\n**Вердикт прогона 1:** готова\n\n"
            "**Примеры пересчитаны:** литералов нет — пересчитывать нечего.\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_approved_plan_happy_path(self):
        proc = run_tool(self.root, "R-1", "--run", "2", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        receipt = json.loads((self.d / ".readiness-run-2.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["verdict"], "готова")
        self.assertEqual(receipt["run"], 2)
        for key in ("intent_sha256", "plan_sha256", "gates_sha256",
                    "exploration_sha256", "clarification_sha256"):
            self.assertIn(key, receipt["inputs"])
        self.assertTrue((self.d / ".plan-approval-stamp.json").is_file())

    def test_run2_writes_named_compatible_receipt(self):
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        intent = (self.d / "intent.md").read_text(encoding="utf-8")
        digest = hashlib.sha256(
            intent.encode("utf-8", errors="surrogateescape")).hexdigest()
        dotted = json.loads((self.d / ".readiness-run-2.json").read_text(encoding="utf-8"))
        named_path = self.d / f"readiness-run-2-{digest[:12]}.json"
        self.assertTrue(named_path.is_file(), named_path.name)
        named = json.loads(named_path.read_text(encoding="utf-8"))
        self.assertEqual(dotted["inputs"]["intent_sha256"], digest)
        self.assertNotIn("slug", dotted)
        self.assertEqual(named["slug"], "R-1")
        self.assertEqual(named["verdict"], "готова")
        self.assertEqual(named["inputs"]["intent.md"]["sha256"], digest)
        self.assertEqual(named["inputs"]["plan.md"]["sha256"], dotted["inputs"]["plan_sha256"])
        self.assertEqual(named["inputs"]["gates.md"]["sha256"], dotted["inputs"]["gates_sha256"])

    def test_run2_omits_absent_optional_inputs_not_null(self):
        """#351: отсутствующий необязательный артефакт не даёт null-ключа —
        проектный читатель вида `if key in inputs: read(key).sha256` падает на null."""
        (self.d / "clarification-report.md").unlink()
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        intent = (self.d / "intent.md").read_text(encoding="utf-8")
        digest = hashlib.sha256(
            intent.encode("utf-8", errors="surrogateescape")).hexdigest()
        named = json.loads(
            (self.d / f"readiness-run-2-{digest[:12]}.json").read_text(encoding="utf-8"))
        self.assertEqual(named["verdict"], "готова")
        # обязательные и присутствующие ключи — словари {sha256: …}
        for key in ("intent.md", "plan.md", "gates.md", "exploration-report.md"):
            self.assertIsInstance(named["inputs"][key], dict, key)
            self.assertIn("sha256", named["inputs"][key])
        # отсутствующий необязательный — ключа нет (не null)
        self.assertNotIn("clarification-report.md", named["inputs"])
        # ни одно значение inputs не null — иначе читатель откроет несуществующий файл
        for key, value in named["inputs"].items():
            self.assertIsNotNone(value, key)

    def test_new_card_requires_same_operation_in_table(self):
        for kind, marker, expected in (("новый", "", 1), ("существующий", "[new] ", 1), ("новый", "[new] ", 0)):
            (self.d / ".plan-approval-stamp.json").unlink(missing_ok=True)
            plan = PLAN_OK.replace("1. Принять ключ", "### Шаг 1 — хранение\n- файл: `src/app/store.py` (существующий)\n"
                                   f"### Шаг 2 — ключ\n- файл: `src/app/handler.py` ({kind})\n- действие: Принять ключ")
            plan = plan.replace("2. Конфликт тел", "### Шаг 3 — повтор\n- файл: `src/app/handler.py` (существующий)\n- действие: Конфликт тел")
            plan = plan.replace("| ключ |", f"| {marker}ключ |")
            (self.d / "plan.md").write_text(plan, encoding="utf-8")
            proc = run_tool(self.root, "R-1", "--run", "2")
            self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)
            receipt = json.loads((self.d / ".readiness-run-2.json").read_text(encoding="utf-8"))
            check = next(c for c in receipt["checks"] if c["id"] == 12)
            self.assertEqual(check["ok"], expected == 0)
            if expected:
                self.assertIn("src/app/handler.py", check["evidence"])
                self.assertIn("[new]", check["evidence"])

    def test_strip_approval_not_ready(self):
        plan = PLAN_OK.replace(
            "- **Одобрение:** Владелец · 2026-12-18",
            "- **Одобрение:** не одобрен — вернуться позже",
        )
        (self.d / "plan.md").write_text(plan, encoding="utf-8")
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        receipt = json.loads((self.d / ".readiness-run-2.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["verdict"], "не готова")
        self.assertFalse(next(c for c in receipt["checks"] if c["id"] == 8)["ok"])

    def test_edit_plan_after_approval_not_ready(self):
        first = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        plan = (self.d / "plan.md").read_text(encoding="utf-8") + "\n<!-- правка после одобрения -->\n"
        (self.d / "plan.md").write_text(plan, encoding="utf-8")
        second = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(second.returncode, 1, second.stdout + second.stderr)
        receipt = json.loads((self.d / ".readiness-run-2.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["verdict"], "не готова")
        failed = next(c for c in receipt["checks"] if c["id"] == 8)
        self.assertIn("после одобрения", failed["evidence"])

    def test_incomplete_claim_coverage_fails(self):
        plan = PLAN_OK.replace("| claim-3 | тест RecordIT.conflict |\n", "")
        plan = plan.replace("claim-3.", "см. тесты.")
        (self.d / "plan.md").write_text(plan, encoding="utf-8")
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        receipt = json.loads((self.d / ".readiness-run-2.json").read_text(encoding="utf-8"))
        self.assertFalse(next(c for c in receipt["checks"] if c["id"] == 7)["ok"])

    def test_unagreed_mandatory_scenario_not_ready(self):
        plan = PLAN_OK + (
            "\n## Привязка обязательных сценариев\n\n"
            "| Сценарий | Claim | Проверка | Ожидаемый результат | Согласовано |\n"
            "|---|---|---|---|---|\n"
            "| sc-1 | claim-1 | тест RecordIT.retrySame | код 200 | Владелец, 2026-12-18 |\n"
            "| sc-2 | claim-2 | тест RecordIT.emptyKey | код 201 | **не согласовано — план не одобряется** |\n"
        )
        (self.d / "plan.md").write_text(plan, encoding="utf-8")
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        receipt = json.loads((self.d / ".readiness-run-2.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["verdict"], "не готова")
        check = next(c for c in receipt["checks"] if c["id"] == 10)
        self.assertFalse(check["ok"])
        self.assertIn("sc-2", check["evidence"])
        self.assertNotIn("sc-1", check["evidence"])

    def test_all_mandatory_scenarios_agreed_keeps_ready(self):
        plan = PLAN_OK + (
            "\n## Привязка обязательных сценариев\n\n"
            "| Сценарий | Claim | Проверка | Ожидаемый результат | Согласовано |\n"
            "|---|---|---|---|---|\n"
            "| sc-1 | claim-1 | тест RecordIT.retrySame | код 200 | Владелец, 2026-12-18 |\n"
            "| sc-2 | claim-2 | тест RecordIT.emptyKey | код 201 | Владелец, 2026-12-18 |\n"
        )
        (self.d / "plan.md").write_text(plan, encoding="utf-8")
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        receipt = json.loads((self.d / ".readiness-run-2.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["verdict"], "готова")
        self.assertTrue(next(c for c in receipt["checks"] if c["id"] == 10)["ok"])

    def test_plan_without_scenario_table_keeps_previous_route(self):
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        receipt = json.loads((self.d / ".readiness-run-2.json").read_text(encoding="utf-8"))
        check = next(c for c in receipt["checks"] if c["id"] == 10)
        self.assertTrue(check["ok"])
        self.assertIn("нет", check["evidence"])

    def test_open_blocker_fails(self):
        intent = (self.d / "intent.md").read_text(encoding="utf-8").replace(
            "- [x] **[блокирующий]** Какой код на повторе? → 200",
            "- [ ] **[блокирующий]** Какой код на повторе?",
        )
        (self.d / "intent.md").write_text(intent, encoding="utf-8")
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        receipt = json.loads((self.d / ".readiness-run-2.json").read_text(encoding="utf-8"))
        self.assertFalse(next(c for c in receipt["checks"] if c["id"] == 1)["ok"])


CLARIFICATION_TABLE = """# Вопросы и ответы: R-1

## Вопросы и ответы

| # | Вопрос | Блокирующий | Ответ человека | Что изменилось в задаче |
|---|---|---|---|---|
| 1 | {question} | да | {answer} | ничего |
"""


class PlanRespectsAnswersTests(unittest.TestCase):
    """#297: шаги плана совместимы с ответами владельца — разные типы решений."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.d = self.root / ".sdlc" / "R-1"
        self.d.mkdir(parents=True)
        (self.root / ".sdlc" / "gates.md").write_text(GATES_OK, encoding="utf-8")
        intent = INTENT_OK.replace(
            "Не трогаем схему таблицы `records`",
            "Не трогаем схему таблицы records — см. свидетельство разведки",
        )
        (self.d / "intent.md").write_text(intent, encoding="utf-8")
        (self.d / "exploration-report.md").write_text(EXPLORATION_OK, encoding="utf-8")
        (self.d / "readiness.md").write_text(
            "# Готовность: R-1\n\n**Вердикт прогона 1:** готова\n\n"
            "**Примеры пересчитаны:** литералов нет — пересчитывать нечего.\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, question, answer, plan_extra=""):
        (self.d / "clarification-report.md").write_text(
            CLARIFICATION_TABLE.format(question=question, answer=answer), encoding="utf-8")
        (self.d / "plan.md").write_text(PLAN_OK + plan_extra, encoding="utf-8")

    def test_numeric_threshold_reflected(self):
        self._write("Какой порог повтора?", "`90`", "\n### Шаг 3 — порог\n- действие: использовать порог `90`.\n")
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        receipt = json.loads((self.d / ".readiness-run-2.json").read_text(encoding="utf-8"))
        self.assertTrue(next(c for c in receipt["checks"] if c["id"] == 9)["ok"])

    def test_chosen_method_or_parameter_must_reach_a_step(self):
        for literal in ("Adapter.open(Session)", "retryLimit", "90"):
            for field, expected in (("", 1), ("проверка", 1), ("действие", 0), ("контракт", 0)):
                with self.subTest(literal=literal, field=field):
                    (self.d / ".plan-approval-stamp.json").unlink(missing_ok=True)
                    step = f"### Шаг 3 — настройка\n- {field}: применить `{literal}`\n" if field else ""
                    self._write(f"Что выбрать: `{literal}` или `oldValue`?", f"`{literal}`",
                                f"\n{step}## resolutions\n- ответ-1: `{literal}`\n")
                    proc = run_tool(self.root, "R-1", "--run", "2")
                    self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)
                    receipt = json.loads((self.d / ".readiness-run-2.json").read_text(encoding="utf-8"))
                    check = next(c for c in receipt["checks"] if c["id"] == 9)
                    self.assertEqual(check["ok"], expected == 0, proc.stdout + proc.stderr)
                    if expected:
                        self.assertIn(literal, check["evidence"])

    def test_numeric_threshold_missing_fails(self):
        self._write("Какой порог повтора?", "`90`")
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        receipt = json.loads((self.d / ".readiness-run-2.json").read_text(encoding="utf-8"))
        check = next(c for c in receipt["checks"] if c["id"] == 9)
        self.assertFalse(check["ok"])
        self.assertIn("ответ-1", check["evidence"])
        self.assertIn("90", check["evidence"])

    def test_mode_choice_rejects_alternative_in_step(self):
        question = "Как искать запись: `lookupPath` или `relativeFlag`?"
        answer = "`lookupPath` + без `relativeFlag`"
        conflict = (
            "\n### Шаг 1 Принять ключ\n\n"
            "- действие: включить `relativeFlag`=\"true\"\n"
            "- закрывает: claim-1\n"
        )
        self._write(question, answer, conflict)
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        receipt = json.loads((self.d / ".readiness-run-2.json").read_text(encoding="utf-8"))
        check = next(c for c in receipt["checks"] if c["id"] == 9)
        self.assertFalse(check["ok"])
        self.assertIn("ответ-1 ↔ шаг 1", check["evidence"])
        self.assertIn("relativeFlag", check["evidence"])

    def test_mode_choice_compatible_passes(self):
        question = "Как искать запись: `lookupPath` или `relativeFlag`?"
        answer = "`lookupPath` + без `relativeFlag`"
        ok = (
            "\n### Шаг 1 Принять ключ\n\n"
            "- действие: использовать `lookupPath`, без `relativeFlag`\n"
            "- закрывает: claim-1\n"
        )
        self._write(question, answer, ok)
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_keep_in_place_rejects_move(self):
        question = "Куда деть `draft.xml`?"
        answer = "оставить `draft.xml` на месте; не `moveDraft`"
        conflict = (
            "\n### Шаг 2 Перенос\n\n"
            "- действие: выполнить `moveDraft` для файла\n"
            "- закрывает: claim-2\n"
            "\nОставить `draft.xml`.\n"
        )
        self._write(question, answer, conflict)
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        receipt = json.loads((self.d / ".readiness-run-2.json").read_text(encoding="utf-8"))
        check = next(c for c in receipt["checks"] if c["id"] == 9)
        self.assertFalse(check["ok"])
        self.assertIn("ответ-1 ↔ шаг 2", check["evidence"])
        self.assertIn("moveDraft", check["evidence"])

    def test_do_not_change_allows_naming_the_entity(self):
        question = "Подтверждён ли mapping?"
        answer = "Не меняй `User`; проверь mapping в `PlayerSettings`"
        ok = (
            "\n### Шаг 1 Проверить mapping\n\n"
            "- символ: `User`\n"
            "- действие: проверить mapping в `PlayerSettings`\n"
            "- закрывает: claim-1\n"
        )
        self._write(question, answer, ok)
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_do_not_use_rejects_actual_use(self):
        self._write("Какой путь брать?", "Не используй `legacyPath`",
                    "\n### Шаг 1 Путь\n\n- действие: использовать `legacyPath`\n- закрывает: claim-1\n")
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        receipt = json.loads((self.d / ".readiness-run-2.json").read_text(encoding="utf-8"))
        self.assertIn("legacyPath", next(c for c in receipt["checks"] if c["id"] == 9)["evidence"])

    def test_condition_or_is_not_an_alternative_pair(self):
        question = "Если объект отсутствует или содержит `@Column` с другим именем?"
        answer = "Подтверждены `Account` и `@Column`"
        ok = (
            "\n### Шаг 1 Mapping\n\n"
            "- действие: описать `Account` и `@Column`\n"
            "- закрывает: claim-1\n"
        )
        self._write(question, answer, ok)
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_descriptive_negation_is_not_a_ban(self):
        self._write("Есть ли searchPath?", "`StoreProperties` не имеет `searchPath`",
                    "\n### Шаг 1 API\n\n- действие: описать `StoreProperties` и поддерживаемый `searchPath`\n- закрывает: claim-1\n")
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_exact_parameter_ban_does_not_forbid_separate_words(self):
        self._write("Какой параметр запрещён?", "Не используй `app.store.search-path`",
                    "\n### Шаг 1 API\n\n- действие: описать `searchPath` в `app`\n- закрывает: claim-1\n")
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self._write("Какой параметр запрещён?", "Не используй `app.store.search-path`",
                    "\n### Шаг 1 API\n\n- действие: задать `app.store.search-path`\n- закрывает: claim-1\n")
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)

    def test_postpositive_refusal_does_not_block_plan(self):
        for answer in ("Не используй `legacyPath`", "`legacyPath` не использовать",
                       "`legacyPath` не задавать"):
            with self.subTest(answer=answer):
                self._write("Какой путь брать?", answer,
                            "\n### Шаг 1 Путь\n\n- действие: `legacyPath` не использовать\n- закрывает: claim-1\n")
                proc = run_tool(self.root, "R-1", "--run", "2")
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_negative_mention_of_rejected_literal_does_not_block_plan(self):
        cases = (
            ("Не используй `legacyPath`", "не использовать `legacyPath`"),
            ("Оставь `legacyPath` выключенным", "не использовать `legacyPath`"),
            ("Do not use `legacyPath`", "do not use `legacyPath`"),
            ("Don't use `legacyPath`", "don't use `legacyPath`"),
            ("Keep `legacyPath` disabled", "keep `legacyPath` disabled"),
            ("Leave `legacyPath` off", "leave `legacyPath` off"),
            ("`legacyPath` should not be used", "`legacyPath` should not be used"),
        )
        for answer, action in cases:
            with self.subTest(answer=answer, action=action):
                (self.d / ".plan-approval-stamp.json").unlink(missing_ok=True)
                self._write("Какой путь брать?", answer,
                            f"\n### Шаг 1 Путь\n\n- действие: {action}\n- закрывает: claim-1\n")
                proc = run_tool(self.root, "R-1", "--run", "2")
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                receipt = json.loads((self.d / ".readiness-run-2.json").read_text(encoding="utf-8"))
                self.assertTrue(next(c for c in receipt["checks"] if c["id"] == 9)["ok"])

    def test_positive_use_of_rejected_literal_still_blocks_plan(self):
        for answer in ("Не используй `legacyPath`", "Do not use `legacyPath`",
                       "Оставь `legacyPath` выключенным"):
            with self.subTest(answer=answer):
                (self.d / ".plan-approval-stamp.json").unlink(missing_ok=True)
                self._write("Какой путь брать?", answer,
                            "\n### Шаг 1 Путь\n\n- действие: использовать `legacyPath`\n- закрывает: claim-1\n")
                proc = run_tool(self.root, "R-1", "--run", "2")
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                receipt = json.loads((self.d / ".readiness-run-2.json").read_text(encoding="utf-8"))
                self.assertIn("legacyPath", next(c for c in receipt["checks"] if c["id"] == 9)["evidence"])

    def test_affirmative_use_of_rejected_path_blocks_plan(self):
        for action in ("использовать `legacyPath`", "настроить `legacyPath`"):
            with self.subTest(action=action):
                self._write("Какой путь брать?", "`legacyPath` не использовать",
                            f"\n### Шаг 1 Путь\n\n- действие: {action}\n- закрывает: claim-1\n")
                proc = run_tool(self.root, "R-1", "--run", "2")
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)

    def test_rejected_literal_in_legacy_step_or_mixed_with_negation(self):
        for step in (
            "\n1. Использовать `legacyPath`\n",
            "\n### Шаг 1 Путь\n- Действие: использовать `legacyPath`\n- Проверка: без `legacyPath`\n",
            "\n1. Использовать `legacyPath`, затем проверить без `legacyPath`\n",
        ):
            with self.subTest(step=step):
                self._write("Какой путь брать?", "`legacyPath` не использовать", step)
                proc = run_tool(self.root, "R-1", "--run", "2")
                receipt = json.loads((self.d / ".readiness-run-2.json").read_text(encoding="utf-8"))
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn("legacyPath", next(c for c in receipt["checks"] if c["id"] == 9)["evidence"])

    def test_adjective_is_not_a_rejected_literal(self):
        self._write("Можно ли менять журнал?", "Не меняй production changelog",
                    "\n### Шаг 1 Журнал\n\n- действие: описать production changelog\n- закрывает: claim-1\n")
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_unquoted_variant_requires_standalone_or_type_word(self):
        self._write("Какой параметр запрещён?", "Не используй legacyPath option",
                    "\n### Шаг 1 Путь\n\n- действие: использовать `legacyPath`\n- закрывает: claim-1\n")
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)

    def test_soft_wrap_preserves_neutral_description(self):
        self._write("Какой путь брать?", "`legacyPath` не использовать",
                    "\n### Шаг 1 Путь\n\n- действие: описать\n  `legacyPath`\n"
                    "- контракт: описать \n  `legacyPath`\n- закрывает: claim-1\n")
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_approach_and_neutral_description_are_distinguished(self):
        self._write("Какой путь брать?", "`legacyPath` не использовать",
                    "\n### Шаг 1 Путь\n\n- действие: описать `legacyPath`\n- закрывает: claim-1\n")
        plan = (self.d / "plan.md").read_text(encoding="utf-8").replace(
            "Переиспользуем хранение ключей.", "Использовать `legacyPath`.")
        (self.d / "plan.md").write_text(plan, encoding="utf-8")
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        receipt = json.loads((self.d / ".readiness-run-2.json").read_text(encoding="utf-8"))
        self.assertIn("Подход", next(c for c in receipt["checks"] if c["id"] == 9)["evidence"])
        self._write("Какой путь брать?", "`legacyPath` не использовать",
                    "\n### Шаг 1 Путь\n\n- действие: описать `legacyPath`\n- закрывает: claim-1\n")
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_no_answers_keeps_previous_route(self):
        (self.d / "clarification-report.md").write_text(
            "# Вопросы\n\nответов не было\n", encoding="utf-8")
        (self.d / "plan.md").write_text(PLAN_OK, encoding="utf-8")
        proc = run_tool(self.root, "R-1", "--run", "2")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        receipt = json.loads((self.d / ".readiness-run-2.json").read_text(encoding="utf-8"))
        self.assertTrue(next(c for c in receipt["checks"] if c["id"] == 9)["ok"])


if __name__ == "__main__":
    unittest.main()
