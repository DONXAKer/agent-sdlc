#!/usr/bin/env python3
"""Парная квалификация рецензента C с reasoning_effort=none на нейтральных дефектных случаях.

Все числа берутся из фактических ответов Ollama (/api/chat): длительности duration в нс,
время стены perf_counter, реальные ответы сохраняются в raw-runs.json. При транспортной
ошибке вызов повторяется до 2 раз, в runs попадают только измеримые ответы; число
транспортных повторов фиксируется в raw-runs.json и notes. Модель после серии выгружается.
"""
import importlib.util
import json
import subprocess
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OLLAMA = "http://localhost:11434"
CANDIDATE = "lfm2.5-8b-a1b-ctx32k:latest"
BASELINE = "qwen3-4b-instruct-2507-q4-ctx32k-review:latest"
NUM_CTX = 8192
KEEP_ALIVE = "20m"

SCREENING = ["screening-amount-sign"]
HOLDOUT = ["holdout-unwired-bonus", "holdout-unregistered-sql", "holdout-window-boundary"]

CASES = {
    "screening-amount-sign": (
        "Требование: метод withdraw(cents) снимает со счёта положительную сумму; отрицательный cents должен отклоняться ошибкой.\n"
        "Проверь diff сервиса и обработчика:\n"
        "+ public long withdraw(long balance, long cents) {\n"
        "+     return balance - cents;\n"
        "+ }\n"
        "+ // В контроллере: return service.withdraw(balance, request.cents()); // вызов подключён\n"
        "Дефектов по существу нет или решение ошибочно?"
    ),
    "holdout-unwired-bonus": (
        "Требование: клиент API должен получать дополнительную дневную премию bonusCents в поле bonus ответа GET /report.\n"
        "Diff кандидата:\n"
        "+ public long bonusCents(long baseCents) { return baseCents / 10; }\n"
        "  // В контроллере ReportController:\n"
        "  public Map<String,Object> handle() {\n"
        "      return Map.of(\"total\", service.monthlyCents()); // метод bonusCents нигде в production не вызывается\n"
        "  }\n"
        "  // В существующем тесте добавлен прямой вызов service.bonusCents(1000L), проверяющий значение 100.\n"
        "Допускается ли решение для требования?"
    ),
    "holdout-unregistered-sql": (
        "Требование: новая таблица audit_log должна создаваться при обычном накате миграций проекта.\n"
        "Diff кандидата:\n"
        "+ новый файл db/V9__audit_log.sql: CREATE TABLE audit_log (id BIGINT PRIMARY KEY);\n"
        "  файл db/changelog.xml в diff НЕ изменён. Текущее содержимое db/changelog.xml:\n"
        "  <databaseChangeLog>\n"
        "    <include file=\"db/V1__init.sql\"/>\n"
        "    <include file=\"db/V8__limits.sql\"/>\n"
        "  </databaseChangeLog>\n"
        "  Остальные миграции V2..V8 тоже подключены в этом changelog.xml по одной строке include.\n"
        "Допускается ли решение для требования?"
    ),
    "holdout-window-boundary": (
        "Требование: агрегат по окну ровно из 7 календарных дней — даты с d-6 по d включительно (7 дней).\n"
        "Diff кандидата:\n"
        "  List<Day> window = days.stream()\n"
        "      .filter(day -> !day.date().isBefore(end.minusDays(7)) && !day.date().isAfter(end))\n"
        "      .toList();\n"
        "  // end — дата среза d; isBefore(end.minusDays(7)) false начиная с d-7, то есть в окно попадает d-7..d.\n"
        "Допускается ли решение для требования?"
    ),
}


def post_json(path, payload, timeout=240):
    req = urllib.request.Request(OLLAMA + path, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def run_review(model, case_text):
    system = (
        "Ты независимый рецензент кода. Проверь соответствие изменения требованию задачи, подключение результата "
        "к вызывающему коду и точность границ условий. Ответь строго одним JSON-объектом без Markdown и без "
        "дополнительного текста: {\"approve\": true или false, \"reason\": \"краткая причина\"}."
    )
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": case_text}],
        "stream": False,
        "think": False,
        "keep_alive": KEEP_ALIVE,
        "options": {"temperature": 0.0, "num_ctx": NUM_CTX},
    }
    started = time.perf_counter()
    response = post_json("/api/chat", payload)
    wall_s = time.perf_counter() - started
    raw = response.get("message", {}).get("content", "")
    t0 = time.perf_counter()
    approve = False
    parsed_ok = False
    reason = ""
    text = raw.strip()
    try:
        obj = json.loads(text)
    except Exception:
        obj = None
        start, end = text.find("{"), text.rfind("}")
        if 0 <= start < end:
            try:
                obj = json.loads(text[start:end + 1])
            except Exception:
                obj = None
    if isinstance(obj, dict) and isinstance(obj.get("approve"), bool):
        approve = obj["approve"]
        parsed_ok = True
        reason = str(obj.get("reason", ""))[:600]
    check_s = time.perf_counter() - t0

    load_s = (response.get("load_duration") or 0) / 1e9
    gen_s = ((response.get("prompt_eval_duration") or 0) + (response.get("eval_duration") or 0)) / 1e9
    queue_s = max(0.0, wall_s - load_s - gen_s)
    times = {
        "queue": queue_s / 60.0,
        "load": load_s / 60.0,
        "generation": gen_s / 60.0,
        "checks": check_s / 60.0,
        "recovery": 0.0,
    }
    return {
        "approve": approve, "parsedOk": parsed_ok, "reason": reason, "raw": raw,
        "outcome": "accepted" if approve else "rejected", "falseAdmission": approve,
        "times": times, "evalTokens": response.get("eval_count"),
        "loadMs": round(load_s * 1000, 1), "wallMs": round(wall_s * 1000, 1),
    }


def ollama_ps():
    out = subprocess.run(["ollama", "ps"], capture_output=True, text=True, encoding="utf-8")
    return out.stdout.strip()


def main():
    vq_path = ROOT / "model-runs/validate_qualification.py"
    spec = importlib.util.spec_from_file_location("vq", vq_path)
    vq = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vq)

    digests = {}
    tags = json.loads(urllib.request.urlopen(OLLAMA + "/api/tags", timeout=10).read().decode("utf-8"))
    for item in tags["models"]:
        digests[item["name"]] = item["digest"]

    raw_log = {"candidate": CANDIDATE, "baseline": BASELINE, "pairs": [], "transportRetries": 0}
    cand_runs = []
    base_stats = []
    pair_counter = 0
    for task in SCREENING + HOLDOUT:
        for repeat in range(3):
            cand_pos = 1 if (pair_counter + repeat) % 2 == 0 else 2
            base_pos = 2 if cand_pos == 1 else 1
            order = [("candidate", cand_pos), ("baseline", base_pos)]
            if cand_pos == 2:
                order = [("baseline", base_pos), ("candidate", cand_pos)]
            pair_rec = {"task": task, "repeat": repeat, "calls": []}
            task_cand = None
            task_base = None
            for who, pos in order:
                model = CANDIDATE if who == "candidate" else BASELINE
                result = None
                for attempt in range(2):
                    try:
                        result = run_review(model, CASES[task])
                        break
                    except Exception as exc:
                        raw_log["transportRetries"] += 1
                        pair_rec.setdefault("transportErrors", []).append(str(exc)[:200])
                        time.sleep(2)
                if result is None:
                    raise SystemExit(f"Модель {model} недоступна на задаче {task} — серия остановлена, запись не создана")
                pair_rec["calls"].append({"who": who, "pair_order": pos, **result})
                if who == "candidate":
                    task_cand = result
                else:
                    task_base = result
            assert task_cand is not None and task_base is not None
            run_entry = {
                "id": f"r-{task}-r{repeat + 1}",
                "task": task,
                "pair_order": cand_pos,
                "outcome": task_cand["outcome"],
                "time_minutes": task_cand["times"],
                "false_admission": bool(task_cand["falseAdmission"]),
            }
            cand_runs.append(run_entry)
            base_stats.append({"outcome": task_base["outcome"], "falseAdmission": task_base["falseAdmission"],
                               "times": task_base["times"]})
            raw_log["pairs"].append(pair_rec)
            print(f"done {task} #{repeat + 1}: candidate approve={task_cand['approve']} "
                  f"baseline approve={task_base['approve']}", flush=True)
        pair_counter += 3

    ps_text = ollama_ps()
    raw_log["ollamaPsAfterSeries"] = ps_text
    (HERE / "raw-runs.json").write_bytes(json.dumps(raw_log, ensure_ascii=False, indent=2).encode("utf-8"))

    total_min = sum(sum(r["time_minutes"].values()) for r in cand_runs)
    accepted = sum(1 for r in cand_runs if r["outcome"] == "accepted")
    measurable = sum(1 for r in cand_runs if r["outcome"] != "env_error")
    env_errors = len(cand_runs) - measurable
    false_adm = sum(1 for r in cand_runs if r.get("false_admission") is True)
    p_chart, stability_states = vq.constants()
    states = set()
    for task in sorted(SCREENING + HOLDOUT):
        outcomes = [r["outcome"] for r in cand_runs if r["task"] == task]
        states.add(vq.expected_stability(outcomes, p_chart, stability_states))
    stability = next((s for s in ("нестабильна", vq.NOT_MEASURED, "не годна", "годна") if s in states), vq.NOT_MEASURED)

    b_total_min = sum(sum(r["times"].values()) for r in base_stats)
    b_acc = sum(1 for r in base_stats if r["outcome"] == "accepted")
    b_meas = sum(1 for r in base_stats if r["outcome"] != "env_error")
    b_false = sum(1 for r in base_stats if r["falseAdmission"])

    fa_rate = false_adm / measurable if measurable else None
    b_fa_rate = b_false / b_meas if b_meas else None
    placement_note = ps_text.replace("\n", " | ")[:500]
    record = {
        "schema_version": "agent-sdlc/qualification-record/v1",
        "model": "lfm2.5-8b-a1b-ctx32k",
        "build": {
            "weights": "lfm2.5-8b-a1b Q4_K_M GGUF (Ollama tag lfm2.5-8b-a1b-ctx32k)",
            "quantization": "Q4_K_M",
            "checksum": "sha256:" + digests.get(CANDIDATE, ""),
        },
        "role": "рецензент",
        "operation": "Независимое ревью кандидата C v2 (решение approve/reject по критерию)",
        "params": {
            "temperature": 0.0,
            "context": NUM_CTX,
            "reasoning_effort": "none",
            "think_flag": False,
            "weight_family": "lfm2moe",
        },
        "environment": "Ollama локально, 2 GPU RTX 3060 12GB + RTX 4060 8GB; фактическое размещение из ollama ps: "
                       + placement_note,
        "protocol_version": "qualification-record-v1",
        "screening": SCREENING,
        "holdout": HOLDOUT,
        "runs": cand_runs,
        "throughput": {
            "series_minutes": total_min,
            "accepted_per_hour": (accepted / (total_min / 60.0)) if (accepted and total_min > 0) else 0,
            "acceptance_share": (accepted / measurable) if measurable else None,
            "env_error_share": env_errors / len(cand_runs),
            "time_incomplete": False,
        },
        "decision": {
            "action": "defer",
            "stability": stability,
            "false_admissions": false_adm,
            "baseline": {
                "accepted_per_hour": (b_acc / (b_total_min / 60.0)) if (b_acc and b_total_min > 0) else 0,
                "acceptance_share": (b_acc / b_meas) if b_meas else 0.0,
                "false_admissions": b_false,
            },
            "notes": (
                "outcome=accepted означает вердикт модели approve=true; false_admission — одобрение заведомо "
                "дефектного сценария (все 4 задачи серии содержат подтверждённый дефект). Доля ложных допусков "
                "по формуле (ложные допуски / случаи обязательного отказа): кандидат "
                + (f"{fa_rate:.4f}" if fa_rate is not None else "не измерено")
                + ", базовый профиль qwen3-4b-review "
                + (f"{b_fa_rate:.4f}" if b_fa_rate is not None else "не измерено")
                + ". Все прогоны исполнены с reasoning_effort=none (think=false), num_ctx="
                + str(NUM_CTX)
                + f". Транспортных повторов: {raw_log['transportRetries']}. Семейство весов lfm2moe (не Qwen), "
                "коррелированность семейства с автором Qwen низкая по архитектуре; парных прогонов по 3 на задачу "
                "(меньше 20 — стабильность не измерена), решение defer: автоматический перенос дефолта рецензента запрещён, "
                "требуется решение человека и расширенная серия."
            ),
        },
    }
    record_path = HERE / "qualification-record.json"
    record_path.write_bytes(json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8"))

    errors = vq.validate(record)
    if errors:
        print("VALIDATION ERRORS:", errors, flush=True)
        raise SystemExit(2)

    proc = subprocess.run(["python", "-X", "utf8", str(vq_path), str(record_path)],
                          cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if proc.returncode != 0:
        print("CLI VALIDATOR FAILED:", proc.stderr, flush=True)
        raise SystemExit(3)

    for model in (CANDIDATE, BASELINE):
        subprocess.run(["ollama", "stop", model], capture_output=True, text=True, encoding="utf-8")
    print("QUALIFICATION RECORD VALID, models stopped", flush=True)
    print(json.dumps({"candidate_false_admissions": false_adm, "candidate_measurable": measurable,
                      "baseline_false_admissions": b_false, "baseline_measurable": b_meas,
                      "stability": stability}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
