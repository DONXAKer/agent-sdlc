"""Тесты readiness-check.py — машинная готовность на прямом skills route (#295, #296)."""

from __future__ import annotations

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
        self.assertEqual(proc.returncode, 2)  # stub в редакции #295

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


if __name__ == "__main__":
    unittest.main()
