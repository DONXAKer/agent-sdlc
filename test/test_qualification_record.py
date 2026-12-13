"""Квалификационная запись qualification-record-v1: форма, пересчёт, блокировка внедрения (#256).

Положительный контроль — заполненный пример model-runs/forms/example-qualification-record.json
и собранный программно допуск к внедрению на 20 измеримых прогонах. Отрицательные контроли —
нарушения протокола: недостаток повторов, отсутствие чередования пар, пересечение скрининга
с отложенной выборкой, ошибки среды в знаменателе приёмки, нераскрытый null категории времени,
рост ложных допусков и снижение приёмки при допуске к внедрению, неверный пересчёт чисел.
Примеры подсчёта из model-runs/README.md сверяются с примером записи.
"""

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "model-runs" / "validate_qualification.py"
EXAMPLE = ROOT / "model-runs" / "forms" / "example-qualification-record.json"
README = ROOT / "model-runs" / "README.md"
SPEC = importlib.util.spec_from_file_location("validate_qualification", TOOL)
vq = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(vq)


def example():
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def run_minutes(outcome, minutes=9):
    """Измеримый прогон — 8 минут по категориям; прогон с ошибкой среды — 9 минут."""
    if outcome == "env_error":
        return {"queue": 1, "load": 2, "generation": 3, "checks": 0, "recovery": 3}
    return {"queue": 1, "load": 1, "generation": minutes - 5, "checks": 2, "recovery": 0}


def build_record(outcomes, tasks=("task-a", "task-b"), holdout=("task-b",),
                 baseline=None, action="defer", false_admission_ids=()):
    """Собери запись с корректным пересчётом: n повторов чередуют pair_order 1/2."""
    runs = []
    per_task = {}
    for index, outcome in enumerate(outcomes):
        task = tasks[index % len(tasks)]
        per_task[task] = per_task.get(task, 0) + 1
        run = {
            "id": f"r{index:02d}",
            "task": task,
            "pair_order": 1 if per_task[task] % 2 == 1 else 2,
            "outcome": outcome,
            "time_minutes": run_minutes(outcome),
        }
        if run["id"] in false_admission_ids:
            run["false_admission"] = True
        runs.append(run)
    total = sum(sum(r["time_minutes"].values()) for r in runs)
    accepted = sum(1 for r in runs if r["outcome"] == "accepted")
    rejected = sum(1 for r in runs if r["outcome"] == "rejected")
    env = sum(1 for r in runs if r["outcome"] == "env_error")
    measurable = accepted + rejected
    states = {vq.expected_stability([r["outcome"] for r in runs if r["task"] == task],
                                    *vq.constants()) for task in tasks}
    stability = next(state for state in ("нестабильна", "не измерено", "не годна", "годна")
                     if state in states)
    record = {
        "schema_version": vq.SCHEMA_VERSION,
        "model": "test-llm-7b",
        "build": {"weights": "test-llm-7b-q4.gguf", "quantization": "Q4_K_M",
                  "checksum": "sha256:0f3a"},
        "role": "исполнитель",
        "operation": "Реализация chunk'а",
        "params": {"temperature": 0.2, "context": 16384},
        "environment": "тестовый стенд",
        "protocol_version": "1.0",
        "screening": [t for t in tasks if t not in holdout],
        "holdout": list(holdout),
        "runs": runs,
        "throughput": {
            "series_minutes": total,
            "accepted_per_hour": round(accepted / (total / 60), 4) if accepted else 0,
            "acceptance_share": round(accepted / measurable, 4) if measurable else None,
            "env_error_share": round(env / len(runs), 4),
            "time_incomplete": False,
        },
        "decision": {
            "action": action,
            "stability": stability,
            "false_admissions": len(false_admission_ids),
            "baseline": baseline or {"accepted_per_hour": 1.0, "acceptance_share": 0.5,
                                     "false_admissions": 0},
        },
    }
    return record


def adopting_record():
    """По 20 принятых прогонов на задачу, базовый маршрут медленнее."""
    return build_record(["accepted"] * 40,
                        baseline={"accepted_per_hour": 6.0, "acceptance_share": 0.9,
                                  "false_admissions": 0},
                        action="adopt")


class ExampleTests(unittest.TestCase):
    def test_example_record_passes(self):
        self.assertEqual([], vq.validate(example()))

    def test_example_numbers_match_readme(self):
        """Проверенный пример подсчёта: 3 принятых за 1,5 часа = 2,0 задачи в час."""
        record = example()
        throughput = record["throughput"]
        self.assertEqual(90, throughput["series_minutes"])
        self.assertAlmostEqual(2.0, throughput["accepted_per_hour"], places=4)
        self.assertAlmostEqual(0.375, throughput["acceptance_share"], places=4)
        self.assertAlmostEqual(0.2, throughput["env_error_share"], places=4)
        self.assertEqual("defer", record["decision"]["action"])
        self.assertEqual("не измерено", record["decision"]["stability"])

    def test_readme_quotes_the_same_numbers(self):
        text = README.read_text(encoding="utf-8")
        for fragment in ("3 / 1,5 = **2,0**", "3 / (3 + 5) = **0.375**",
                         "2 / 10 = **0.2**", "**внедрение заблокировано**"):
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, text)

    def test_time_categories_split_is_recorded(self):
        """Ожидание, загрузка, генерация, проверки и восстановление — пять отдельных категорий."""
        totals = {key: 0 for key in vq.TIME_CATEGORIES}
        for run in example()["runs"]:
            for key, value in run["time_minutes"].items():
                totals[key] += value or 0
        self.assertEqual({"queue": 9, "load": 14, "generation": 40, "checks": 18,
                          "recovery": 9}, totals)
        self.assertEqual(90, sum(totals.values()))


class SeriesRulesTests(unittest.TestCase):
    def test_invalid_time_returns_diagnostic(self):
        record = adopting_record()
        record["runs"][0]["time_minutes"]["queue"] = "x"
        self.assertTrue(any("runs[0]: time_minutes.queue" in error
                            for error in vq.validate(record)))

    def test_declared_task_without_runs_is_rejected(self):
        record = adopting_record()
        record["holdout"].append("untested-task")
        self.assertTrue(any("untested-task: 0 измеримых прогонов" in error
                            for error in vq.validate(record)))

    def test_valid_series_passes(self):
        record = build_record(["accepted", "rejected", "accepted"] * 4)
        self.assertEqual([], vq.validate(record))

    def test_fewer_than_three_repeats_rejected(self):
        record = build_record(["accepted", "rejected"] * 3, tasks=("task-a", "task-b", "task-c"))
        errors = vq.validate(record)
        self.assertTrue(any("повторов" in e for e in errors), errors)

    def test_env_errors_do_not_count_as_repeats(self):
        """Два измеримых прогона на задачу и две ошибки среды — повторов недостаточно."""
        record = build_record(["accepted", "env_error", "rejected", "env_error"] * 2)
        errors = vq.validate(record)
        self.assertTrue(any("повторов" in e for e in errors), errors)

    def test_pair_order_not_alternated_rejected(self):
        record = build_record(["accepted", "rejected", "accepted"] * 4)
        for run in record["runs"]:
            run["pair_order"] = 1
        errors = vq.validate(record)
        self.assertTrue(any("чередования порядка пар" in e for e in errors), errors)

    def test_pair_order_must_alternate_not_just_differ(self):
        """Два одинаковых порядка подряд у одной задачи — чередование нарушено."""
        record = build_record(["accepted", "rejected", "accepted"] * 4)
        task_a = [run for run in record["runs"] if run["task"] == "task-a"]
        task_a[1]["pair_order"] = 1
        errors = vq.validate(record)
        self.assertTrue(any("чередования порядка пар" in e for e in errors), errors)

    def test_screening_holdout_overlap_rejected(self):
        record = build_record(["accepted", "rejected", "accepted"] * 4,
                              tasks=("task-a", "task-b"))
        record["holdout"] = ["task-a", "task-b"]
        errors = vq.validate(record)
        self.assertTrue(any("пересекается со скринингом" in e for e in errors), errors)

    def test_task_outside_sets_rejected(self):
        record = build_record(["accepted", "rejected", "accepted"] * 4)
        record["runs"][0]["task"] = "task-unknown"
        errors = vq.validate(record)
        self.assertTrue(any("вне screening и holdout" in e for e in errors), errors)

    def test_duplicate_run_id_rejected(self):
        record = build_record(["accepted", "rejected", "accepted"] * 4)
        record["runs"][1]["id"] = record["runs"][0]["id"]
        errors = vq.validate(record)
        self.assertTrue(any("повтор id" in e for e in errors), errors)

    def test_unknown_outcome_rejected(self):
        record = build_record(["accepted", "rejected", "accepted"] * 4)
        record["runs"][0]["outcome"] = "failed"
        self.assertTrue(vq.validate(record))


class TimeAndEnvAccountingTests(unittest.TestCase):
    def test_env_errors_excluded_from_acceptance_denominator(self):
        """Ошибки среды — отдельный счётчик; попытка включить их в долю приёмки отклоняется."""
        record = build_record(["accepted", "rejected", "env_error"] * 4)
        self.assertEqual([], vq.validate(record))
        record["throughput"]["acceptance_share"] = round(4 / 12, 4)
        errors = vq.validate(record)
        self.assertTrue(any("acceptance_share" in e for e in errors), errors)

    def test_env_time_still_counts_into_series(self):
        record = build_record(["accepted", "rejected", "env_error"] * 4)
        record["throughput"]["series_minutes"] -= 9
        errors = vq.validate(record)
        self.assertTrue(any("series_minutes" in e for e in errors), errors)

    def test_unknown_time_requires_explicit_marker(self):
        record = build_record(["accepted", "rejected", "accepted"] * 4)
        record["runs"][0]["time_minutes"]["generation"] = None
        errors = vq.validate(record)
        self.assertTrue(any("time_incomplete" in e for e in errors), errors)
        record["throughput"]["time_incomplete"] = True
        record["throughput"]["series_minutes"] -= 4
        record["throughput"]["accepted_per_hour"] = round(8 / (92 / 60), 4)
        errors = vq.validate(record)
        self.assertEqual([], errors)

    def test_wrong_accepted_per_hour_rejected(self):
        record = build_record(["accepted", "rejected", "accepted"] * 4)
        record["throughput"]["accepted_per_hour"] += 0.5
        errors = vq.validate(record)
        self.assertTrue(any("accepted_per_hour" in e for e in errors), errors)

    def test_negative_time_rejected(self):
        record = build_record(["accepted", "rejected", "accepted"] * 4)
        record["runs"][0]["time_minutes"]["queue"] = -1
        self.assertTrue(vq.validate(record))


class StabilityTests(unittest.TestCase):
    def test_different_tasks_do_not_pool_repeats(self):
        record = build_record(["accepted"] * 20, action="adopt")
        self.assertEqual("не измерено", record["decision"]["stability"])
        self.assertTrue(any("внедрение заблокировано" in error for error in vq.validate(record)))
        record["decision"]["stability"] = "годна"
        self.assertTrue(any("по пересчёту p-карты" in error for error in vq.validate(record)))

    def test_below_minimum_n_is_not_measured(self):
        record = build_record(["accepted"] * 12)
        self.assertEqual("не измерено", record["decision"]["stability"])
        self.assertEqual([], vq.validate(record))

    def test_stable_all_accepted_series(self):
        record = build_record(["accepted"] * 40)
        self.assertEqual("годна", record["decision"]["stability"])
        self.assertEqual([], vq.validate(record))

    def test_env_errors_excluded_from_p_chart(self):
        """На каждую задачу приходится 20 принятых прогонов и одна ошибка среды."""
        record = build_record(["accepted"] * 40 + ["env_error"] * 2)
        self.assertEqual("годна", record["decision"]["stability"])
        self.assertEqual([], vq.validate(record))

    def test_adopt_not_bypassed_by_env_padding(self):
        """12 измеримых + 8 ошибок среды: порог 20 не набран, допуск к внедрению заблокирован."""
        record = build_record(["accepted"] * 12 + ["env_error"] * 8, action="adopt",
                              baseline={"accepted_per_hour": 1.0, "acceptance_share": 0.5,
                                        "false_admissions": 0})
        self.assertEqual("не измерено", record["decision"]["stability"])
        errors = vq.validate(record)
        self.assertTrue(any("внедрение заблокировано" in e and "стабильность" in e
                            for e in errors), errors)
        record["decision"]["stability"] = "не годна"
        errors = vq.validate(record)
        self.assertTrue(any("по пересчёту p-карты" in e for e in errors), errors)

    def test_special_cause_signal_is_unstable(self):
        """Восемь отклонённых подряд после 12 принятых — сигнал особой причины p-карты."""
        record = build_record(["accepted"] * 24 + ["rejected"] * 16)
        self.assertEqual("нестабильна", record["decision"]["stability"])
        self.assertEqual([], vq.validate(record))
        record["decision"]["stability"] = "не годна"
        errors = vq.validate(record)
        self.assertTrue(any("по пересчёту p-карты" in e for e in errors), errors)

    def test_stability_mismatch_rejected(self):
        record = build_record(["accepted"] * 20)
        record["decision"]["stability"] = "нестабильна"
        errors = vq.validate(record)
        self.assertTrue(any("по пересчёту p-карты" in e for e in errors), errors)


class AdoptionBlockingTests(unittest.TestCase):
    def test_adopt_positive_control(self):
        self.assertEqual([], vq.validate(adopting_record()))

    def test_adopt_blocked_when_time_incomplete(self):
        """Неполный замер времени завышает задачи в час — допуск к внедрению заблокирован."""
        record = adopting_record()
        record["runs"][0]["time_minutes"]["generation"] = None
        total = record["throughput"]["series_minutes"] - 4
        record["throughput"]["time_incomplete"] = True
        record["throughput"]["series_minutes"] = total
        record["throughput"]["accepted_per_hour"] = round(40 / (total / 60), 4)
        errors = vq.validate(record)
        self.assertTrue(any("внедрение заблокировано" in e and "time_incomplete" in e
                            for e in errors), errors)

    def test_adopt_blocked_without_throughput_growth(self):
        record = adopting_record()
        record["decision"]["baseline"]["accepted_per_hour"] = 100.0
        errors = vq.validate(record)
        self.assertTrue(any("внедрение заблокировано" in e and "задач в час" in e
                            for e in errors), errors)

    def test_adopt_blocked_on_acceptance_drop(self):
        record = build_record(["rejected", "accepted"] * 20, action="adopt")
        record["throughput"]["acceptance_share"] = 0.505
        record["decision"]["baseline"]["acceptance_share"] = 0.505
        errors = vq.validate(record)
        self.assertTrue(any("снижение доли приёмки" in e for e in errors), errors)

    def test_rounding_cannot_create_throughput_growth(self):
        record = adopting_record()
        actual = len(record["runs"]) / (record["throughput"]["series_minutes"] / 60)
        record["decision"]["baseline"]["accepted_per_hour"] = actual
        record["throughput"]["accepted_per_hour"] = actual + 0.009
        self.assertTrue(any("нет роста принятых задач в час" in error
                            for error in vq.validate(record)))

    def test_adopt_blocked_on_false_admissions_growth(self):
        record = build_record(["accepted"] * 40, action="adopt",
                              baseline={"accepted_per_hour": 6.0, "acceptance_share": 0.9,
                                        "false_admissions": 1},
                              false_admission_ids=("r00", "r02"))
        errors = vq.validate(record)
        self.assertTrue(any("рост ложных допусков" in e for e in errors), errors)

    def test_adopt_blocked_without_measured_stability(self):
        record = build_record(["accepted"] * 12, action="adopt",
                              baseline={"accepted_per_hour": 6.0, "acceptance_share": 0.9,
                                        "false_admissions": 0})
        errors = vq.validate(record)
        self.assertTrue(any("внедрение заблокировано" in e and "стабильность" in e
                            for e in errors), errors)

    def test_adopt_blocked_without_holdout_acceptance(self):
        record = adopting_record()
        for run in record["runs"]:
            if run["task"] in record["holdout"]:
                run["outcome"] = "rejected"
        accepted = sum(1 for r in record["runs"] if r["outcome"] == "accepted")
        hours = record["throughput"]["series_minutes"] / 60
        record["throughput"]["acceptance_share"] = accepted / len(record["runs"])
        record["throughput"]["accepted_per_hour"] = round(accepted / hours, 4)
        record["decision"]["stability"] = "не годна"
        errors = vq.validate(record)
        self.assertTrue(any("отложенной выборке" in e for e in errors), errors)

    def test_false_admission_requires_accepted_run(self):
        record = build_record(["accepted", "rejected", "accepted"] * 4,
                              false_admission_ids=("r01",))
        errors = vq.validate(record)
        self.assertTrue(any("ложный допуск возможен только у принятого" in e for e in errors),
                        errors)


class StructureTests(unittest.TestCase):
    def test_missing_and_unknown_fields_rejected(self):
        for change in (
            lambda r: r.pop("holdout"),
            lambda r: r.pop("throughput"),
            lambda r: r.update(unknown="поле"),
            lambda r: r.update(schema_version="agent-sdlc/qualification-record/v2"),
            lambda r: r.update(model=""),
            lambda r: r["build"].pop("checksum"),
            lambda r: r["params"].pop("context"),
            lambda r: r.update(runs=[]),
            lambda r: r["decision"].update(action="approve"),
            lambda r: r["decision"].pop("baseline"),
        ):
            with self.subTest(change=change):
                record = example()
                change(record)
                self.assertTrue(vq.validate(record))

    def test_non_object_record_rejected(self):
        self.assertTrue(vq.validate(["запись"]))
        self.assertTrue(vq.validate(None))


class CliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "record.json"

    def run_cli(self, path):
        return subprocess.run([sys.executable, str(TOOL), str(path)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")

    def test_cli_positive_control(self):
        result = self.run_cli(EXAMPLE)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("прошла проверку", result.stdout)

    def test_cli_negative_control(self):
        record = example()
        record["throughput"]["accepted_per_hour"] = 99.0
        self.path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        result = self.run_cli(self.path)
        self.assertEqual(1, result.returncode)
        self.assertIn("accepted_per_hour", result.stderr)

    def test_cli_missing_file(self):
        self.assertEqual(2, self.run_cli(self.path).returncode)


if __name__ == "__main__":
    unittest.main()
