#!/usr/bin/env python3
"""validate_qualification: валидатор квалификационной записи qualification-record-v1.

Протокол квалификации локальных моделей и измерения производительности задан каноном в
process-quality.md, раздел «Протокол квалификации и измерения производительности». Форма
записи — forms/qualification-record-v1.schema.json. Валидатор не доверяет записанным
числам: он пересчитывает время серии, принятые задачи за час, долю приёмки, долю ошибок
среды, число ложных допусков и состояние стабильности по прогонам и отклоняет запись при
расхождении. Отдельно проверяются правила серии (повторы, чередование порядка пар,
отложенная выборка вне скрининга) и блокировка внедрения (рост ложных допусков или
снижение доли приёмки и производительности запрещает допуск).

Запуск:
  py -3 model-runs/validate_qualification.py <запись.json>

Код возврата 0 — запись прошла; 1 — найдены ошибки (печатаются в stderr).
Зависимостей кроме стандартной библиотеки нет; константы читаются из sdlc-constants.json.
"""

import json
import math
import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SCHEMA_VERSION = "agent-sdlc/qualification-record/v1"
TIME_CATEGORIES = ("queue", "load", "generation", "checks", "recovery")
OUTCOMES = ("accepted", "rejected", "env_error")
DECISIONS = ("adopt", "reject", "defer")
MIN_REPEATS = 3
NOT_MEASURED = "не измерено"
TIME_TOLERANCE = 1e-6
RATE_TOLERANCE = 0.01

TOP_REQUIRED = ("schema_version", "model", "build", "role", "operation", "params",
                "environment", "protocol_version", "screening", "holdout", "runs",
                "throughput", "decision")
TOP_ALLOWED = TOP_REQUIRED
RUN_KEYS = ("id", "task", "pair_order", "outcome", "time_minutes", "false_admission")
THROUGHPUT_KEYS = ("series_minutes", "accepted_per_hour", "acceptance_share",
                   "env_error_share", "time_incomplete")
DECISION_KEYS = ("action", "stability", "false_admissions", "baseline", "notes")
BASELINE_KEYS = ("accepted_per_hour", "acceptance_share", "false_admissions")


def constants():
    data = json.loads((ROOT / "sdlc-constants.json").read_text(encoding="utf-8"))
    return data["p_chart"], data["stability_states"]


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def non_empty_str(value):
    return isinstance(value, str) and value.strip() != ""


def expected_stability(outcomes, p_chart, stability_states):
    """Состояние стабильности по p-карте: xᵢ=1 для accepted, xᵢ=0 для rejected.

    Прогоны с ошибкой среды не входят в знаменатель качества модели и исключаются из
    точек p-карты. При n < minimum_n состояние не присваивается — возвращается
    пояснение «не измерено».
    """
    points = [1 if outcome == "accepted" else 0
              for outcome in outcomes if outcome != "env_error"]
    n = len(points)
    if n < p_chart["minimum_n"]:
        return NOT_MEASURED
    p_bar = sum(points) / n
    sigma = p_chart["control_limit_sigmas"]
    half = sigma * math.sqrt(max(p_bar * (1 - p_bar), 0.0))
    low, high = max(p_bar - half, 0.0), min(p_bar + half, 1.0)
    outside = any(x < low or x > high for x in points)
    run_length = p_chart["one_side_run_length"]
    streak, side, one_sided = 0, None, False
    for x in points:
        current = None
        if x > p_bar:
            current = "above"
        elif x < p_bar:
            current = "below"
        if current is None:
            streak, side = 0, None
            continue
        streak = streak + 1 if current == side else 1
        side = current
        if streak >= run_length:
            one_sided = True
            break
    if outside or one_sided:
        return "нестабильна"
    if all(x == 1 for x in points):
        return "годна"
    return "не годна"


def validate(record):
    """Полный список ошибок записи; пустой список — запись прошла."""
    errors = []
    if not isinstance(record, dict):
        return ["запись должна быть объектом JSON"]
    p_chart, stability_states = constants()

    for key in TOP_REQUIRED:
        if key not in record:
            errors.append(f"нет обязательного поля {key}")
    for key in record:
        if key not in TOP_ALLOWED:
            errors.append(f"неизвестное поле {key}")
    if errors:
        return errors

    if record["schema_version"] != SCHEMA_VERSION:
        errors.append(f"schema_version должен быть ровно {SCHEMA_VERSION}")
    for key in ("model", "role", "operation", "environment", "protocol_version"):
        if not non_empty_str(record[key]):
            errors.append(f"{key} должен быть непустой строкой")
    build = record["build"]
    if not isinstance(build, dict) or set(build) != {"weights", "quantization", "checksum"}:
        errors.append("build должен содержать ровно weights, quantization, checksum")
    else:
        for key, value in build.items():
            if not non_empty_str(value):
                errors.append(f"build.{key} должен быть непустой строкой")
    params = record["params"]
    if not isinstance(params, dict) or not params:
        errors.append("params должен быть непустым объектом")
    else:
        for key in ("temperature", "context"):
            if key not in params:
                errors.append(f"params должен содержать {key}")
        if "temperature" in params and not is_number(params["temperature"]):
            errors.append("params.temperature должно быть числом")
        if "context" in params and (not is_number(params["context"]) or params["context"] <= 0):
            errors.append("params.context должно быть положительным числом")

    screening, holdout = record["screening"], record["holdout"]
    for name, value in (("screening", screening), ("holdout", holdout)):
        if not isinstance(value, list) or not value or not all(non_empty_str(t) for t in value):
            errors.append(f"{name} должен быть непустым списком строк")
    if isinstance(screening, list) and isinstance(holdout, list):
        overlap = sorted(set(screening) & set(holdout))
        if overlap:
            errors.append(f"отложенная выборка пересекается со скринингом: {', '.join(overlap)}")

    runs = record["runs"]
    if not isinstance(runs, list) or not runs:
        errors.append("runs должен быть непустым списком")
        runs = []

    seen_ids = set()
    known_tasks = set(screening or []) | set(holdout or [])
    per_task = {}
    for index, run in enumerate(runs):
        where = f"runs[{index}]"
        if not isinstance(run, dict):
            errors.append(f"{where} должен быть объектом")
            continue
        for key in ("id", "task", "pair_order", "outcome", "time_minutes"):
            if key not in run:
                errors.append(f"{where}: нет обязательного поля {key}")
        for key in run:
            if key not in RUN_KEYS:
                errors.append(f"{where}: неизвестное поле {key}")
        if not non_empty_str(run.get("id")):
            errors.append(f"{where}: id должен быть непустой строкой")
        elif run["id"] in seen_ids:
            errors.append(f"{where}: повтор id {run['id']}")
        else:
            seen_ids.add(run["id"])
        task = run.get("task")
        if not non_empty_str(task):
            errors.append(f"{where}: task должен быть непустой строкой")
        elif task not in known_tasks:
            errors.append(f"{where}: задача {task} вне screening и holdout")
        if run.get("pair_order") not in (1, 2):
            errors.append(f"{where}: pair_order должен быть 1 или 2 (позиция в паре)")
        outcome = run.get("outcome")
        if outcome not in OUTCOMES:
            errors.append(f"{where}: outcome должен быть одним из {', '.join(OUTCOMES)}")
        if "false_admission" in run and not isinstance(run["false_admission"], bool):
            errors.append(f"{where}: false_admission должен быть булевым")
        if run.get("false_admission") and outcome != "accepted":
            errors.append(f"{where}: ложный допуск возможен только у принятого прогона")
        time_minutes = run.get("time_minutes")
        if not isinstance(time_minutes, dict) or set(time_minutes) != set(TIME_CATEGORIES):
            errors.append(f"{where}: time_minutes должен содержать ровно категории "
                          f"{', '.join(TIME_CATEGORIES)}")
        else:
            for key, value in time_minutes.items():
                if value is None:
                    continue
                if not is_number(value) or value < 0:
                    errors.append(f"{where}: time_minutes.{key} должен быть числом >= 0 или null")
        if non_empty_str(task) and task in known_tasks:
            entry = per_task.setdefault(task, {"measurable": 0, "orders": []})
            if outcome in ("accepted", "rejected"):
                entry["measurable"] += 1
            if run.get("pair_order") in (1, 2):
                entry["orders"].append(run["pair_order"])

    for task in sorted(per_task):
        entry = per_task[task]
        if entry["measurable"] < MIN_REPEATS:
            errors.append(f"задача {task}: {entry['measurable']} измеримых прогонов, нужно не "
                          f"менее {MIN_REPEATS} повторов; ошибки среды не считаются повторами")
        orders = entry["orders"]
        if any(orders[i] == orders[i - 1] for i in range(1, len(orders))):
            errors.append(f"задача {task}: нет чередования порядка пар — две позиции подряд "
                          f"с одинаковым pair_order")

    valid_runs = [run for run in runs
                  if isinstance(run, dict) and run.get("outcome") in OUTCOMES
                  and isinstance(run.get("time_minutes"), dict)
                  and set(run.get("time_minutes", {})) == set(TIME_CATEGORIES)]
    total_minutes = 0.0
    incomplete = False
    for run in valid_runs:
        for key, value in run["time_minutes"].items():
            if value is None:
                incomplete = True
            else:
                total_minutes += value
    accepted = sum(1 for run in valid_runs if run["outcome"] == "accepted")
    rejected = sum(1 for run in valid_runs if run["outcome"] == "rejected")
    env_errors = sum(1 for run in valid_runs if run["outcome"] == "env_error")
    measurable = accepted + rejected
    false_admissions = sum(1 for run in valid_runs if run.get("false_admission") is True)
    outcomes = [run["outcome"] for run in valid_runs]

    throughput = record["throughput"]
    if not isinstance(throughput, dict) or set(throughput) != set(THROUGHPUT_KEYS):
        errors.append(f"throughput должен содержать ровно поля {', '.join(THROUGHPUT_KEYS)}")
        throughput = {}
    if throughput.get("time_incomplete") is not incomplete:
        errors.append("throughput.time_incomplete должно отражать явные null в категориях времени")
    if not is_number(throughput.get("series_minutes")) or \
            abs(throughput["series_minutes"] - total_minutes) > TIME_TOLERANCE:
        errors.append(f"throughput.series_minutes должно быть равно сумме категорий прогонов "
                      f"({total_minutes})")
    series_hours = total_minutes / 60
    if measurable == 0:
        if throughput.get("acceptance_share") is not None:
            errors.append("acceptance_share должна быть null, когда измеримых прогонов нет")
    else:
        expected_share = accepted / measurable
        if not is_number(throughput.get("acceptance_share")) or \
                abs(throughput["acceptance_share"] - expected_share) > RATE_TOLERANCE:
            errors.append(f"acceptance_share должна быть {expected_share:.4f}: принятые к сумме "
                          f"принятых и отклонённых, без ошибок среды")
    if accepted == 0:
        if throughput.get("accepted_per_hour") not in (0, 0.0, None):
            errors.append("accepted_per_hour должна быть 0 или null при отсутствии принятых")
    else:
        if series_hours <= 0:
            errors.append("время серии должно быть положительным для расчёта принятых задач в час")
        else:
            expected_rate = accepted / series_hours
            if not is_number(throughput.get("accepted_per_hour")) or \
                    abs(throughput["accepted_per_hour"] - expected_rate) > RATE_TOLERANCE:
                errors.append(f"accepted_per_hour должно быть {expected_rate:.4f}")
    if valid_runs:
        expected_env = env_errors / len(valid_runs)
        if not is_number(throughput.get("env_error_share")) or \
                abs(throughput["env_error_share"] - expected_env) > RATE_TOLERANCE:
            errors.append(f"env_error_share должна быть {expected_env:.4f} — отдельный счётчик "
                          f"ошибок среды")

    decision = record["decision"]
    if not isinstance(decision, dict):
        errors.append("decision должен быть объектом")
        return errors
    for key in ("action", "stability", "false_admissions", "baseline"):
        if key not in decision:
            errors.append(f"decision: нет обязательного поля {key}")
    for key in decision:
        if key not in DECISION_KEYS:
            errors.append(f"decision: неизвестное поле {key}")
    action = decision.get("action")
    if action not in DECISIONS:
        errors.append(f"decision.action должен быть одним из {', '.join(DECISIONS)}")
    if decision.get("false_admissions") != false_admissions:
        errors.append(f"decision.false_admissions должно быть равно {false_admissions} "
                      f"по отметкам прогонов")
    expected_state = expected_stability(outcomes, p_chart, stability_states)
    stability = decision.get("stability")
    allowed_states = list(stability_states) + [NOT_MEASURED]
    if stability not in allowed_states:
        errors.append(f"decision.stability должен быть одним из {', '.join(allowed_states)}")
    elif stability != expected_state:
        errors.append(f"decision.stability должно быть «{expected_state}» по пересчёту p-карты "
                      f"({measurable} измеримых прогонов)")
    baseline = decision.get("baseline")
    if not isinstance(baseline, dict) or set(baseline or {}) != set(BASELINE_KEYS):
        errors.append(f"decision.baseline должен содержать ровно {', '.join(BASELINE_KEYS)}")
        baseline = {}
    for key in ("accepted_per_hour", "acceptance_share"):
        if key in baseline and not is_number(baseline[key]):
            errors.append(f"decision.baseline.{key} должен быть числом")
    if "false_admissions" in baseline and (not is_number(baseline["false_admissions"])
                                           or baseline["false_admissions"] < 0):
        errors.append("decision.baseline.false_admissions должен быть числом >= 0")
    if "notes" in decision and not non_empty_str(decision["notes"]):
        errors.append("decision.notes должны быть непустой строкой, если заданы")

    if action == "adopt" and not errors:
        if throughput.get("time_incomplete") is True:
            errors.append("внедрение заблокировано: время серии измерено не полностью "
                          "(time_incomplete), производительность не доказана")
        if stability not in stability_states or stability == "нестабильна":
            errors.append("внедрение заблокировано: стабильность не измерена или серия нестабильна")
        if is_number(baseline.get("accepted_per_hour")) and \
                is_number(throughput.get("accepted_per_hour")) and \
                throughput["accepted_per_hour"] <= baseline["accepted_per_hour"]:
            errors.append("внедрение заблокировано: нет роста принятых задач в час относительно "
                          "базового маршрута")
        if is_number(baseline.get("acceptance_share")) and \
                is_number(throughput.get("acceptance_share")) and \
                throughput["acceptance_share"] < baseline["acceptance_share"]:
            errors.append("внедрение заблокировано: снижение доли приёмки")
        if is_number(baseline.get("false_admissions")) and \
                false_admissions > baseline["false_admissions"]:
            errors.append("внедрение заблокировано: рост ложных допусков")
        holdout_accepted = any(run.get("outcome") == "accepted" and run.get("task") in set(holdout)
                               for run in valid_runs)
        if not holdout_accepted:
            errors.append("внедрение заблокировано: нет принятого прогона на отложенной выборке")
    return errors


def main(argv):
    if len(argv) != 2:
        print("использование: validate_qualification.py <запись.json>", file=sys.stderr)
        return 2
    path = Path(argv[1])
    if not path.is_file():
        print(f"нет файла записи: {path}", file=sys.stderr)
        return 2
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"некорректный JSON: {exc}", file=sys.stderr)
        return 1
    errors = validate(record)
    if errors:
        for error in errors:
            print(f"ошибка: {error}", file=sys.stderr)
        return 1
    print("запись qualification-record-v1 прошла проверку")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
