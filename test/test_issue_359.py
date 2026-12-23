import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "implementations/claude-code/skills/sdlc-verify/tools/readiness-check.py"
sys.path.insert(0, str(TOOL.parent))
import importlib.util
spec = importlib.util.spec_from_file_location("readiness_check", TOOL)
readiness = importlib.util.module_from_spec(spec)
spec.loader.exec_module(readiness)


FREE = """# Вопросы

## Вопросы и ответы

| # | Вопрос | Блокирующий | Ответ человека | Что изменилось |
|---|---|---|---|---|
| 1 | Как зонировать участок? | да | Правила «красной зоны»: статусы 200 и 400, размеры 32 и 64, порог 3 клетки | ничего |
"""

CHOICE = """# Вопросы

## Вопросы и ответы

| # | Вопрос | Блокирующий | Ответ человека | Что изменилось |
|---|---|---|---|---|
| 1 | Что выбрать: `lookupPath` или `relativeFlag`? | да | `lookupPath` | ничего |
"""


class Issue359Test(unittest.TestCase):
    def test_free_explanation_numbers_are_not_required_literals(self):
        plan = "### Шаг 1 — зоны\n- действие: применить правила зонирования участка\n- контракт: зоны согласованы\n"
        ok, evidence = readiness.plan_respects_answers(FREE, plan)
        self.assertTrue(ok, evidence)

    def test_choice_option_must_reach_the_plan(self):
        missing = "### Шаг 1 — поиск\n- действие: искать запись\n"
        present = "### Шаг 1 — поиск\n- действие: использовать `lookupPath`\n"
        bad, evidence = readiness.plan_respects_answers(CHOICE, missing)
        self.assertFalse(bad, evidence)
        ok, evidence = readiness.plan_respects_answers(CHOICE, present)
        self.assertTrue(ok, evidence)

    def test_wrong_choice_is_rejected(self):
        plan = "### Шаг 1 — поиск\n- действие: включить `relativeFlag`\n"
        ok, evidence = readiness.plan_respects_answers(CHOICE, plan)
        self.assertFalse(ok, evidence)


if __name__ == "__main__":
    unittest.main()
