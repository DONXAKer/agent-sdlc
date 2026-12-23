#!/usr/bin/env python3
"""Reference validation and rendering for the Agent-SDLC state-first protocol.

The reference intentionally uses only the standard library so an external runner can
exercise the contract before choosing a JSON Schema runtime or constrained decoder.
"""

import argparse
import json
import re
import sys
import hashlib
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

SCHEMA_DIR = (Path(__file__).resolve().parent.parent / "schemas")
if not SCHEMA_DIR.is_dir():
    SCHEMA_DIR = Path(__file__).resolve().parent / "state_contract" / "schemas"

STATE_VERSION = "agent-sdlc/state/v1"
REVIEW_VERSION = "agent-sdlc/verify-review/v1"
STOP_VERSION = "agent-sdlc/stop-report/v1"
TRANSITION_VERSION = "agent-sdlc/transition/v1"
HISTORY_VERSION = "agent-sdlc/transition-history-compatibility/v1"
VALIDATOR_VERSION = "agent-sdlc/state-contract-validator/v2"
# Явный реестр версий схем: неизвестная версия отклоняется, а не угадывается.
PROOF_SCHEMAS = {
    "agent-sdlc/state/v2": "agent-sdlc-state-v2.schema.json",
    "agent-sdlc/transition/v2": "transition-v2.schema.json",
}
SCHEMA_FILES = {
    STATE_VERSION: "agent-sdlc-state-v1.schema.json",
    REVIEW_VERSION: "verify-review-v1.schema.json",
    STOP_VERSION: "stop-report-v1.schema.json",
    TRANSITION_VERSION: "transition-v1.schema.json",
    HISTORY_VERSION: "transition-history-compatibility-v1.schema.json",
}
# review-evidence-v1 версионируется именем файла; запись пакета не несёт schema_version.
EVIDENCE_SCHEMA_FILE = "review-evidence-v1.schema.json"

# Операции жизненного цикла (SDLC.md → «Жизненный цикл задачи и матрица ответственности»).
# Машинные идентификаторы устойчивы; «skip» — единственное основание пропуска из матрицы,
# «reuse» — разрешено переиспользование результата на неизменных входах и стратегии.
OPERATIONS = {
    "intent-statement": {"name": "Постановка результата", "stage": 1},
    "readiness-check": {"name": "Проверка готовности", "stage": 1, "reuse": True},
    "context-exploration": {"name": "Исследование контекста", "stage": 2, "reuse": True,
                            "skip": "мелкий контур: первичное свидетельство вместо отчёта"},
    "claims-derivation": {"name": "Независимый вывод claims", "stage": 2, "reuse": True,
                          "skip": "гейт выключен либо мелкий контур"},
    "question-resolution": {"name": "Решение вопросов", "stage": 3,
                            "skip": "развилок нет — этап условный"},
    "plan-draft": {"name": "Составление плана", "stage": 4},
    "depth-fix": {"name": "Фиксация глубины", "stage": 4},
    "patch-preparation": {"name": "Подготовка правки", "stage": 5},
    "chunk-implementation": {"name": "Реализация chunk'а", "stage": 5,
                             "skip": "шаг явно помечен «не потребовалось» с причиной в редакции плана"},
    "automatic-gates": {"name": "Автоматические гейты", "stage": 6, "reuse": True,
                        "skip": "⏭ с подписанной неприменимостью; зелёный прогон на неизменных входах переиспользуется"},
    "independent-review": {"name": "Независимое ревью", "stage": 6},
    "verdict-computation": {"name": "Вычисление вердикта", "stage": 6},
    "human-acceptance": {"name": "Приёмка человеком", "stage": 7},
    "publish-close": {"name": "Публикация и закрытие", "stage": 7,
                      "skip": "разрешение не запрашивалось: поля «н/п»"},
    "context-handoff": {"name": "Передача контекста", "stage": 7},
    "stop": {"name": "Остановка", "stage": None},
}
LIFECYCLE_ORDER = [
    "intent-statement", "readiness-check", "context-exploration", "claims-derivation",
    "question-resolution", "plan-draft", "depth-fix", "patch-preparation",
    "chunk-implementation", "automatic-gates", "independent-review", "verdict-computation",
    "human-acceptance", "publish-close", "context-handoff",
]
NEXT_OPERATION = dict(zip(LIFECYCLE_ORDER, LIFECYCLE_ORDER[1:]))
FORWARD_EDGES = set(NEXT_OPERATION.items())
# Возвраты и ветвления сценариев жизненного цикла; каждое — из матрицы операций или сценариев SDLC.md.
EXTRA_EDGES = {
    ("intent-statement", "question-resolution"),   # блокирующий вопрос останавливает работу
    ("question-resolution", "intent-statement"),   # требования обновлены в области ответа
    ("plan-draft", "context-exploration"),         # доразведка при расхождении карты с планом
    ("automatic-gates", "patch-preparation"),      # новая попытка после падения гейта
    ("independent-review", "patch-preparation"),   # новая попытка после находок ревью
    ("verdict-computation", "patch-preparation"),  # retry на новую попытку
    ("human-acceptance", "automatic-gates"),       # повторная проверка устаревших свидетельств
    ("human-acceptance", "patch-preparation"),     # возврат на доработку
}
TRANSITION_EDGES = FORWARD_EDGES | EXTRA_EDGES
CLAIM_RE = re.compile(r"claim-[1-9][0-9]*$")
LEGACY_REPORT_RE = re.compile(r"verification-report-(\d+)-attempt-(\d+)\.md")
SHA_RE = re.compile(r"[a-f0-9]{64}$")
EVIDENCE_MISSING = "свидетельство не получено"
COVERAGE_VALUES = {"full", "partial", "empty", "crashed"}
CONFIRMATION_VALUES = {"confirmed", "suspected", "unconfirmed"}
SEVERITY_VALUES = {"critical", "high", "medium", "low"}
# Голая строка статуса вместо причины: откат на статус запрещён (SDLC.md → «Причина остановки»).
STATUS_ECHOES = {
    "", "-", "н/п", "нет", "none", "null", "n/a",
    "failed", "failure", "fail", "cancelled", "canceled", "cancel",
    "error", "timeout", "timed out", "aborted", "abort", "stopped", "stop",
    "blocked", "blocked_env", "escalated", "escalation", "andon", "budget_exhausted",
    "interrupted", "interrupted()", "request timeout", "fetch failed",
    "ошибка", "сбой", "отказ", "таймаут", "отменено", "отмена", "провал",
    "блокировано", "блокировка", "остановлено", "остановка", "превышен бюджет", "андон",
    "эскалация", "эскалировано", "бюджет исчерпан", "исчерпание бюджета",
}


def load(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{path}: {exc}") from exc


def unknown_version_errors(value, expected, where):
    """Отказ при неизвестной версии: виток останавливается до записи, прежняя форма не подразумевается."""
    if value == expected:
        return []
    if isinstance(value, str) and value.strip():
        return [f"{where}.schema_version: неизвестная версия «{value}»; поддерживается «{expected}»; остановись до записи"]
    return [f"{where}.schema_version: версия отсутствует; ожидается «{expected}»"]


def expect_object(value, where, errors):
    if not isinstance(value, dict):
        errors.append(f"{where}: ожидается object")
        return {}
    return value


def expect_keys(value, where, required, allowed, errors):
    obj = expect_object(value, where, errors)
    for key in required:
        if key not in obj:
            errors.append(f"{where}: нет обязательного поля {key}")
    for key in obj:
        if key not in allowed:
            errors.append(f"{where}: неизвестное поле {key}")
    return obj


def reference_errors(ref, where):
    errors = []
    obj = expect_keys(ref, where, {"path", "anchor"}, {"path", "anchor"}, errors)
    if not isinstance(obj.get("path"), str) or not obj.get("path"):
        errors.append(f"{where}.path: нужен непустой путь")
    if not isinstance(obj.get("anchor"), str) or not obj.get("anchor"):
        errors.append(f"{where}.anchor: нужен адрес файла, символа, hunk или теста")
    return errors


def _validate_review_structure(review, claim_ids=None):
    errors = []
    obj = expect_keys(
        review, "review",
        {"schema_version", "claims", "findings", "scope", "invariants", "regressions", "retry_instruction"},
        {"schema_version", "claims", "findings", "scope", "invariants", "invariants_semantics", "regressions",
         "retry_instruction", "completeness"},
        errors,
    )
    if "invariants_semantics" in obj and obj["invariants_semantics"] != "confirmed-only":
        errors.append("review.invariants_semantics должен быть confirmed-only")
    errors.extend(unknown_version_errors(obj.get("schema_version"), REVIEW_VERSION, "review"))
    seen = set()
    claims = obj.get("claims")
    if not isinstance(claims, list):
        errors.append("review.claims: ожидается массив")
    else:
        for index, claim in enumerate(claims):
            where = f"review.claims[{index}]"
            item = expect_keys(claim, where, {"id", "status", "evidence", "remediation"},
                               {"id", "status", "evidence", "remediation"}, errors)
            claim_id = item.get("id")
            if not isinstance(claim_id, str) or not CLAIM_RE.fullmatch(claim_id):
                errors.append(f"{where}.id: ожидается claim-N")
            elif claim_id in seen:
                errors.append(f"{where}.id: дублируется {claim_id}")
            else:
                seen.add(claim_id)
            if item.get("status") not in {"passed", "failed", "uncertain", "manual"}:
                errors.append(f"{where}.status: недопустимый статус")
            evidence = item.get("evidence")
            if not isinstance(evidence, list):
                errors.append(f"{where}.evidence: ожидается массив")
            else:
                for ref_index, ref in enumerate(evidence):
                    errors.extend(reference_errors(ref, f"{where}.evidence[{ref_index}]"))
            if not isinstance(item.get("remediation"), str):
                errors.append(f"{where}.remediation: ожидается строка")
        if claim_ids is not None and seen != set(claim_ids):
            errors.append("review.claims: набор id не совпадает с каноническими claims")
    allowed_kinds = {
        "findings": {"mismatch", "uncovered_behavior"},
        "scope": {"scope"}, "invariants": {"invariant"}, "regressions": {"regression"},
    }
    for field, kinds in allowed_kinds.items():
        findings = obj.get(field)
        if not isinstance(findings, list):
            errors.append(f"review.{field}: ожидается массив")
            continue
        for index, finding in enumerate(findings):
            where = f"review.{field}[{index}]"
            item = expect_keys(finding, where, {"kind", "summary", "evidence"},
                               {"kind", "summary", "evidence", "severity", "confirmation", "missing_evidence"}, errors)
            if item.get("kind") not in kinds:
                errors.append(f"{where}.kind: не соответствует секции {field}")
            if not isinstance(item.get("summary"), str) or not item.get("summary"):
                errors.append(f"{where}.summary: нужна непустая формулировка")
            if "severity" in item and item.get("severity") not in SEVERITY_VALUES:
                errors.append(f"{where}.severity: вне словаря {sorted(SEVERITY_VALUES)}")
            if "confirmation" in item and item.get("confirmation") not in CONFIRMATION_VALUES:
                errors.append(f"{where}.confirmation: вне словаря {sorted(CONFIRMATION_VALUES)}")
            if (field == "invariants" and obj.get("invariants_semantics") == "confirmed-only"
                    and item.get("confirmation") in ("suspected", "unconfirmed")):
                errors.append(f"{where}.confirmation: свойство должно быть подтверждено")
            if item.get("confirmation") in {"suspected", "unconfirmed"} and not str(item.get("missing_evidence") or "").strip():
                errors.append(f"{where}: неподтверждённый вывод без причины в missing_evidence")
            evidence = item.get("evidence")
            if not isinstance(evidence, list) or not evidence:
                errors.append(f"{where}.evidence: нужна хотя бы одна ссылка")
            elif isinstance(evidence, list):
                for ref_index, ref in enumerate(evidence):
                    errors.extend(reference_errors(ref, f"{where}.evidence[{ref_index}]"))
    if not isinstance(obj.get("retry_instruction"), str):
        errors.append("review.retry_instruction: ожидается строка")
    errors.extend(completeness_errors(obj.get("completeness")))
    return errors


def completeness_errors(completeness):
    """Полнота анализа отделена от серьёзности находок: пропуски и сбои требуют причины."""
    if completeness is None:
        return []
    errors = []
    obj = expect_keys(completeness, "review.completeness", {"coverage"},
                      {"coverage", "skipped", "error", "last_checked"}, errors)
    coverage = obj.get("coverage")
    if coverage not in COVERAGE_VALUES:
        errors.append(f"review.completeness.coverage: вне словаря {sorted(COVERAGE_VALUES)}")
        return errors
    skipped = obj.get("skipped", [])
    if not isinstance(skipped, list):
        errors.append("review.completeness.skipped: ожидается массив")
        skipped = []
    for index, item in enumerate(skipped):
        where = f"review.completeness.skipped[{index}]"
        entry = expect_keys(item, where, {"area", "reason"}, {"area", "reason"}, errors)
        for field in ("area", "reason"):
            if not isinstance(entry.get(field), str) or not entry.get(field).strip():
                errors.append(f"{where}.{field}: нужна непустая строка")
    if coverage == "partial" and not skipped:
        errors.append("review.completeness: частичный охват требует список пропусков с причинами")
    if coverage == "full" and (skipped or str(obj.get("error") or "").strip() or str(obj.get("last_checked") or "").strip()):
        errors.append("review.completeness: полный охват несовместим с пропусками, error или last_checked")
    if coverage in {"empty", "crashed"} and not skipped and not str(obj.get("error") or "").strip():
        errors.append(f"review.completeness: охват «{coverage}» требует error или пропуски с причинами")
    if coverage == "crashed" and not str(obj.get("error") or "").strip():
        errors.append("review.completeness: аварийный отчёт требует error — текст сбоя и последнюю проверенную область")
    return errors


def _validate_state_structure(state):
    errors = []
    obj = expect_keys(
        state, "state",
        {"schema_version", "slug", "stage", "claims", "gates", "attempts", "decisions", "verification"},
        {"schema_version", "slug", "stage", "claims", "gates", "attempts", "decisions", "verification", "migration"},
        errors,
    )
    errors.extend(unknown_version_errors(obj.get("schema_version"), STATE_VERSION, "state"))
    if not isinstance(obj.get("slug"), str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", obj.get("slug", "")):
        errors.append("state.slug: недопустимый slug")
    if obj.get("stage") not in {"intent", "explore", "ask", "plan", "chunk", "verify", "handoff", "blocked"}:
        errors.append("state.stage: недопустимый этап")
    claims = obj.get("claims")
    claim_ids = []
    if not isinstance(claims, list):
        errors.append("state.claims: ожидается массив")
    else:
        for index, claim in enumerate(claims):
            item = expect_keys(claim, f"state.claims[{index}]", {"id", "text", "verification"},
                               {"id", "text", "verification", "tags"}, errors)
            claim_id = item.get("id")
            if not isinstance(claim_id, str) or not CLAIM_RE.fullmatch(claim_id) or claim_id in claim_ids:
                errors.append(f"state.claims[{index}].id: нужен уникальный claim-N")
            else:
                claim_ids.append(claim_id)
            for field in ("text", "verification"):
                if not isinstance(item.get(field), str) or not item.get(field):
                    errors.append(f"state.claims[{index}].{field}: нужна непустая строка")
    for field in ("gates", "attempts", "decisions"):
        if not isinstance(obj.get(field), list):
            errors.append(f"state.{field}: ожидается массив")
    verification = obj.get("verification")
    if isinstance(verification, dict):
        if not isinstance(verification.get("passed"), bool):
            errors.append("state.verification.passed: ожидается boolean")
        if verification.get("action") not in {"continue", "retry", "blocked_env", "escalate"}:
            errors.append("state.verification.action: недопустимый action")
        errors.extend(validate_review(verification.get("review"), claim_ids))
    else:
        errors.append("state.verification: ожидается object")
    if "migration" in obj:
        migration = expect_keys(obj["migration"], "state.migration", {"source", "artifacts", "unresolved"},
                                {"source", "artifacts", "unresolved"}, errors)
        if migration.get("source") != "legacy_markdown":
            errors.append("state.migration.source: ожидается legacy_markdown")
        for field in ("artifacts", "unresolved"):
            if not isinstance(migration.get(field), list) or not all(isinstance(x, str) and x for x in migration[field]):
                errors.append(f"state.migration.{field}: ожидается массив непустых строк")
    return errors


# Validate the exact keyword subset used by the shipped v1 schemas, without dependencies.
def schema_errors(value, schema, document, where):
    if "$ref" in schema:
        ref = schema["$ref"]
        if ref.startswith("#/"):
            target = document
            for part in ref[2:].split("/"):
                target = target[part]
            return schema_errors(value, target, document, where)
        target = load(SCHEMA_DIR / ref)
        return schema_errors(value, target, target, where)
    errors = []
    types = {"object": dict, "array": list, "string": str, "boolean": bool, "integer": int}
    kind = schema.get("type")
    if isinstance(kind, list):
        if value is None and "null" in kind:
            return errors
        kind = next((item for item in kind if item != "null"), None)
    if kind and (kind not in types or not isinstance(value, types[kind]) or kind == "integer" and isinstance(value, bool)):
        return [f"{where}: ожидается {kind}"]
    if "const" in schema and value != schema["const"]:
        errors.append(f"{where}: неверная константа")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{where}: недопустимое значение")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{where}: нет обязательного поля {key}")
        for key, item in value.items():
            if key not in props and schema.get("additionalProperties") is False:
                errors.append(f"{where}: неизвестное поле {key}")
            elif key in props:
                errors.extend(schema_errors(item, props[key], document, f"{where}.{key}"))
    if isinstance(value, list):
        for index, item in enumerate(value):
            errors.extend(schema_errors(item, schema.get("items", {}), document, f"{where}[{index}]"))
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            errors.append(f"{where}: пустая строка")
        if "pattern" in schema and not re.fullmatch(schema["pattern"], value):
            errors.append(f"{where}: неверный формат")
        if schema.get("format") == "date-time":
            from datetime import datetime
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    raise ValueError()
            except ValueError:
                errors.append(f"{where}: нужен date-time с часовым поясом")
    if isinstance(value, int) and not isinstance(value, bool):
        if value < schema.get("minimum", value) or value > schema.get("maximum", value):
            errors.append(f"{where}: вне диапазона")
    return errors


def validate_review(review, claim_ids=None):
    if isinstance(review, dict):
        version_errors = unknown_version_errors(review.get("schema_version"), REVIEW_VERSION, "review")
        if version_errors:
            return version_errors
    schema = load(SCHEMA_DIR / SCHEMA_FILES[REVIEW_VERSION])
    errors = schema_errors(review, schema, schema, "review")
    if errors:
        return errors
    return _validate_review_structure(review, claim_ids)


def validate_state(state):
    if isinstance(state, dict) and state.get("schema_version") == "agent-sdlc/state/v2":
        schema = load(SCHEMA_DIR / PROOF_SCHEMAS["agent-sdlc/state/v2"])
        return schema_errors(state, schema, schema, "state")
    if isinstance(state, dict):
        version_errors = unknown_version_errors(state.get("schema_version"), STATE_VERSION, "state")
        if version_errors:
            return version_errors
    schema = load(SCHEMA_DIR / SCHEMA_FILES[STATE_VERSION])
    errors = schema_errors(state, schema, schema, "state")
    if errors:
        return errors
    errors.extend(_validate_state_structure(state))
    verification = state["verification"]
    review = verification["review"]
    claims = {claim["id"]: claim for claim in state["claims"]}
    for result in review["claims"]:
        if result["status"] == "passed" and not result["evidence"]:
            errors.append(f"{result['id']}: passed требует evidence")
        if result["status"] == "manual" and "manual" not in claims.get(result["id"], {}).get("tags", []):
            errors.append(f"{result['id']}: manual требует канонический тег manual")
    if verification["passed"] != (verification["action"] == "continue"):
        errors.append("state.verification: passed/action противоречат друг другу")
    if verification["passed"]:
        if not claims:
            errors.append("passed требует непустой приёмки")
        if state["stage"] not in {"verify", "handoff"}:
            errors.append("passed допустим только на verify/handoff")
        if any(item["status"] in {"failed", "uncertain"} for item in review["claims"]):
            errors.append("passed противоречит failed/uncertain claims")
        if (any(review[field] for field in ("findings", "scope", "regressions"))
                or (review["invariants"] and review.get("invariants_semantics") != "confirmed-only")):
            errors.append("passed противоречит findings или legacy invariants")
        completeness = review.get("completeness")
        if isinstance(completeness, dict) and completeness.get("coverage") in COVERAGE_VALUES - {"full"}:
            errors.append("passed противоречит неполному покрытию ревью: чистый вердикт допустим только при coverage=full")
        limit = 7 if state["stage"] == "handoff" else 6
        required = {"Сборка", "Тесты", "Scope: файлы вне плана", "Анти-обход тест-гейта", "Ревью независимым агентом"}
        if any(g["name"] in required and g["stage"] != 6 for g in state["gates"]):
            errors.append("минимальные гейты должны относиться к этапу 6")
        covered = {g["name"] for g in state["gates"] if g["enabled"] and g["stage"] <= limit}
        if not required <= covered:
            errors.append("passed требует минимальный набор гейтов текущего этапа")
        if any(g["enabled"] and g["stage"] <= limit and g["status"] == "passed" and not g.get("evidence")
               for g in state["gates"]):
            errors.append("passed гейт требует хотя бы одно хэшированное evidence")
        if any(g["enabled"] and g["stage"] <= limit and g["status"] != "passed" for g in state["gates"]):
            errors.append("passed противоречит непройденному обязательному гейту этапа")
        if state.get("migration", {}).get("unresolved"):
            errors.append("passed противоречит unresolved migration")
    gate_ids = [(g["name"], g["stage"]) for g in state["gates"]]
    attempt_ids = [(a["chunk"], a["number"]) for a in state["attempts"]]
    if len(set(gate_ids)) != len(gate_ids) or len(set(attempt_ids)) != len(attempt_ids):
        errors.append("дублируются гейты или попытки")
    return errors


def bare_status_text(value):
    """Нормализуй текст для сравнения с голыми строками статуса."""
    return re.sub(r"[\s.!?,;:()\"']+", " ", str(value).casefold()).strip()


def content_stems(value):
    """Основы слов (≥4 символов) для поиска упоминания поля в тексте причины.
    Основа сохраняет все символы слова кроме последнего, но не короче 4:
    «модель» → «модел» находит и «модель», и «модели»; «независимое» находит «независимого»."""
    return {word[:max(4, len(word) - 1)] for word in re.findall(r"[A-Za-zА-Яа-яЁё0-9_-]{4,}", str(value).casefold())}


def validate_stop_report(report):
    """Отчёт об остановке: reason всегда текст с этапом, ресурсом, числом попыток и симптомом."""
    if isinstance(report, dict):
        version_errors = unknown_version_errors(report.get("schema_version"), STOP_VERSION, "stop")
        if version_errors:
            return version_errors
    schema = load(SCHEMA_DIR / SCHEMA_FILES[STOP_VERSION])
    errors = schema_errors(report, schema, schema, "stop")
    if errors:
        return errors
    errors.extend(_validate_stop_structure(report))
    return errors


def history_marker(snapshot, at):
    """Фиксирует только отсутствие истории. snapshot — неизменённые байты старого state.json."""
    state = json.loads(snapshot)
    errors = validate_state(state)
    if errors:
        raise ValueError("; ".join(errors))
    marker = {"schema_version": HISTORY_VERSION, "mode": "history-unavailable",
              "slug": state["slug"], "current_stage": state["stage"],
              "state_sha256": hashlib.sha256(snapshot).hexdigest(), "at": at}
    schema = load(SCHEMA_DIR / SCHEMA_FILES[HISTORY_VERSION])
    errors = schema_errors(marker, schema, schema, "history")
    if errors:
        raise ValueError("; ".join(errors))
    return marker


def resume_historical_state(snapshot, marker, current, *, journal=None):
    """Сверяет маркер со снимком и возвращает актуальное состояние без реконструкции переходов."""
    if journal is not None:
        raise ValueError("Маркер и журнал переходов несовместимы")
    if not isinstance(marker, dict) or marker != history_marker(snapshot, marker.get("at")):
        raise ValueError("Маркер не соответствует снимку")
    state = json.loads(current)
    errors = validate_state(state)
    if errors or state["slug"] != marker["slug"]:
        raise ValueError("; ".join(errors) or "Изменился slug")
    return state


def validate_transition(record):
    """Переход жизненного цикла: допустимая дуга, основание пропуска, условия повтора, независимость ревью."""
    if isinstance(record, dict) and record.get("schema_version") == "agent-sdlc/transition/v2":
        schema = load(SCHEMA_DIR / PROOF_SCHEMAS["agent-sdlc/transition/v2"])
        return schema_errors(record, schema, schema, "transition")
    if isinstance(record, dict):
        version_errors = unknown_version_errors(record.get("schema_version"), TRANSITION_VERSION, "transition")
        if version_errors:
            return version_errors
    schema = load(SCHEMA_DIR / SCHEMA_FILES[TRANSITION_VERSION])
    errors = schema_errors(record, schema, schema, "transition")
    if errors:
        return errors
    return transition_errors(record)


def transition_errors(record):
    errors = []
    kind = record["kind"]
    source, target = record["from"], record["to"]
    for where, operation in (("transition.from", source), ("transition.to", target)):
        if operation not in OPERATIONS:
            errors.append(f"{where}: неизвестная операция «{operation}»; реестр операций — list-versions")
    if errors:
        return errors
    basis = str(record.get("basis") or "").strip()
    if kind == "next":
        if source == "stop" or target == "stop":
            errors.append("transition: остановка и возобновление записываются kind=stop и kind=resume")
        elif (source, target) not in TRANSITION_EDGES:
            errors.append(f"transition: дуга «{source}» → «{target}» не предусмотрена жизненным циклом")
    elif kind == "skip":
        if "skip" not in OPERATIONS[source]:
            errors.append(f"transition: операция «{source}» не имеет основания пропуска и не пропускается")
        elif NEXT_OPERATION.get(source) != target:
            errors.append("transition: skip переходит только к следующей операции цепочки")
        if not basis:
            errors.append("transition: пропуск без записанного основания считается непройденной проверкой")
    elif kind == "reuse":
        if source != target:
            errors.append("transition: переиспользование записывается самосвязью from == to")
        elif not OPERATIONS[target].get("reuse"):
            errors.append(f"transition: результат операции «{target}» не переиспользуется — это непропускаемый шаг")
        if not basis:
            errors.append("transition: reuse требует записанное основание — какой результат, где сохранён и что покрывает")
        if not record.get("inputs"):
            errors.append("transition: reuse без входов с SHA-256 недействителен — устаревание определяется по хэшам")
        if not str(record.get("strategy") or "").strip():
            errors.append("transition: переиспользование разрешено только при неизменной стратегии — запиши strategy")
    elif kind == "stop":
        if target != "stop" or source == "stop":
            errors.append("transition: kind=stop требует to == stop из рабочей операции")
        if not str(record.get("stop_report") or "").strip():
            errors.append("transition: остановка без пути отчёта по схеме stop-report-v1")
    elif kind == "revise":
        if source not in LIFECYCLE_ORDER or source == "intent-statement" or target != "intent-statement" or not basis:
            errors.append("transition: revise требует возврат из рабочей операции к intent-statement и basis")
    elif kind == "resume":
        if source != "stop" or target == "stop":
            errors.append("transition: kind=resume требует from == stop и to, отличное от stop")
        if not basis:
            errors.append("transition: возобновление выполняется только по решению человека — запиши его в basis")
    if target == "independent-review":
        review = record.get("review")
        if not isinstance(review, dict):
            errors.append("transition: переход к независимому ревью требует объект review — доказательство независимости")
        else:
            if review.get("executor") == review.get("reviewer"):
                errors.append("transition.review: рецензент совпадает с исполнителем — независимость не соблюдена")
            if review.get("narrative_withheld") is not True:
                errors.append("transition.review: рассказ исполнителя передан рецензенту — независимость не соблюдена")
    return errors


def _validate_stop_structure(report):
    errors = []
    obj = expect_keys(
        report, "stop",
        {"schema_version", "slug", "stage", "operation", "kind", "attempts", "resource", "symptom", "reason"},
        {"schema_version", "slug", "stage", "operation", "kind", "attempts", "resource", "symptom", "reason",
         "details", "occurred_at"},
        errors,
    )
    errors.extend(unknown_version_errors(obj.get("schema_version"), STOP_VERSION, "stop"))
    reason = str(obj.get("reason") or "")
    bare_reason = bare_status_text(reason)
    if bare_reason in STATUS_ECHOES:
        errors.append(f"stop.reason: откат на строку статуса запрещён («{reason}»); запиши причину текстом "
                      f"или «{EVIDENCE_MISSING}»")
    for field in ("stage", "operation", "kind"):
        if bare_reason and bare_reason == bare_status_text(obj.get(field)):
            errors.append(f"stop.reason: значение не отличается от {field} — причина не может быть строкой статуса")
    if bare_reason != EVIDENCE_MISSING and not any(character.isdigit() for character in reason):
        errors.append(f"stop.reason: текст обязан называть число попыток либо явно «{EVIDENCE_MISSING}»")
    if bare_reason != EVIDENCE_MISSING:
        haystack = reason.casefold()
        stage_stems = content_stems(obj.get("operation")) | content_stems(obj.get("stage"))
        if stage_stems and not any(stem in haystack for stem in stage_stems):
            errors.append("stop.reason: текст не называет этап или операцию из структурных полей")
        resource = str(obj.get("resource") or "")
        if bare_status_text(resource) != EVIDENCE_MISSING:
            resource_stems = content_stems(resource)
            if resource_stems and not any(stem in haystack for stem in resource_stems):
                errors.append(f"stop.reason: текст не называет ресурс «{resource}» "
                              f"и не содержит «{EVIDENCE_MISSING}»")
    for field in ("resource", "symptom"):
        value = str(obj.get(field) or "")
        if bare_status_text(value) in STATUS_ECHOES and bare_status_text(value) != EVIDENCE_MISSING:
            errors.append(f"stop.{field}: строка статуса вместо значения; при отсутствии данных запиши «{EVIDENCE_MISSING}»")
    if not isinstance(obj.get("attempts"), int) or isinstance(obj.get("attempts"), bool) or obj.get("attempts") < 0:
        errors.append("stop.attempts: ожидается целое число попыток не меньше 0")
    return errors


def stop_archive_errors(report, archive):
    """README архива обязан содержать причину остановки текстом, а не только статус."""
    errors = []
    readme = Path(archive) / "README.md"
    if not readme.is_file():
        errors.append(f"архив {archive}: нет README.md с причиной остановки")
        return errors
    text = readme.read_text(encoding="utf-8", errors="replace")
    if str(report.get("reason") or "") not in text:
        errors.append(f"архив {archive}: README.md не содержит текст причины остановки из stop.reason")
    return errors


def evidence_errors(state, root, directory):
    """Paths are project-relative; explicit artifact: prefix selects run-relative files."""
    errors = []
    root, directory = root.resolve(), directory.resolve()
    def check(ref):
        path = ref["path"]
        base = directory if path.startswith("artifact:") else root
        raw = path[len("artifact:"):] if path.startswith("artifact:") else path
        candidate = (base / raw).resolve()
        if not raw or Path(raw).is_absolute() or not candidate.is_relative_to(base):
            errors.append(f"evidence: путь вне разрешённого корня: {path}")
        elif not candidate.is_file():
            errors.append(f"evidence: файл отсутствует: {path}")
        elif "sha256" in ref and sha256(candidate) != ref["sha256"]:
            errors.append(f"evidence: sha256 не совпадает: {path}")
    for gate in state["gates"]:
        for ref in gate.get("evidence", []):
            check(ref)
    for attempt in state["attempts"]:
        for field in ("diff", "tests"):
            if field in attempt:
                check(attempt[field])
    for field in ("claims", "findings", "scope", "invariants", "regressions"):
        for item in state["verification"]["review"][field]:
            for ref in item["evidence"]:
                check(ref)
    for artifact in state.get("migration", {}).get("artifacts", []):
        path, separator, digest = artifact.rpartition(":")
        if not separator or not SHA_RE.fullmatch(digest):
            errors.append("migration.artifacts: ожидается artifact-relative-path:sha256")
        else:
            check({"path": "artifact:" + path, "sha256": digest})
    return errors


def status_glyph(status):
    return {"passed": "✅", "failed": "❌", "uncertain": "⚠", "manual": "manual"}[status]


def refs(items):
    return ", ".join(f"{item['path']}:{item['anchor']}" for item in items) or "н/п"


def render_verification(state):
    review = state["verification"]["review"]
    claims = {claim["id"]: claim for claim in state["claims"]}
    lines = [
        f"# Отчёт приёмки: {state['slug']}", "",
        "## 1. Пункты приёмки", "",
        "| id | Пункт | passed | Чем подтверждён | Что чинить |",
        "|---|---|---|---|---|",
    ]
    for result in review["claims"]:
        lines.append("| {id} | {text} | {status} | {evidence} | {fix} |".format(
            id=result["id"], text=claims[result["id"]]["text"], status=status_glyph(result["status"]),
            evidence=refs(result["evidence"]), fix=result["remediation"] or "н/п"))
    sections = [("2. Ревью: что искали опровергнуть", "findings"), ("3. Scope", "scope"),
                ("4. Инварианты", "invariants"), ("5. Регрессии", "regressions")]
    for title, key in sections:
        lines.extend(["", f"## {title}", ""])
        entries = review[key]
        lines.extend([f"- {entry['summary']} — {refs(entry['evidence'])}" for entry in entries] or ["- н/п"])
    verdict = state["verification"]
    lines.extend(["", "## Вердикт", "", f"- **passed:** {str(verdict['passed']).lower()}",
                  f"- **action:** {verdict['action']}",
                  f"- **retry_instruction:** {verdict.get('retry_instruction') or review['retry_instruction'] or 'н/п'}"])
    return "\n".join(lines) + "\n"


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def legacy_claims(intent):
    claims = []
    for line in intent.splitlines():
        if not line.lstrip().startswith("|"):
            continue
        cells = [cell.strip() for cell in line.split("|")]
        if len(cells) < 4:
            continue
        identity = re.match(r"(claim-[1-9][0-9]*)(?![\w-])", cells[1].strip("`"))
        if not identity:
            continue
        claim = {"id": identity.group(1), "text": cells[2], "verification": cells[3]}
        tags = re.findall(r"\[([a-z][a-z0-9-]*)\]", cells[1])
        for cell in cells[2:4]:
            prefix = re.match(r"(?:\[(?:manual|edge)\][ \t]*)+", cell)
            if prefix:
                tags.extend(re.findall(r"\[(manual|edge)\]", prefix[0]))
        if tags:
            claim["tags"] = list(dict.fromkeys(tags))
        claims.append(claim)
    return claims


def import_legacy(root, slug):
    directory = root / ".sdlc" / slug
    intent_path = directory / "intent.md"
    reports = [(tuple(map(int, match.groups())), path)
               for path in directory.glob("verification-report-*-attempt-*.md")
               if path.is_file() and (match := LEGACY_REPORT_RE.fullmatch(path.name))]
    if not intent_path.exists() or not reports:
        raise ValueError("legacy import требует intent.md и хотя бы один verification-report")
    claims = legacy_claims(intent_path.read_text(encoding="utf-8"))
    if not claims:
        raise ValueError("legacy import не нашёл claim-N в intent.md")
    _, report_path = max(reports, key=lambda report: (report[0], report[1].name))
    review_claims = [{
        "id": claim["id"], "status": "uncertain",
        "evidence": [{"path": "artifact:" + report_path.name, "anchor": claim["id"]}],
        "remediation": "Требуется повторная верификация из канонического state."
    } for claim in claims]
    artifacts = [intent_path, report_path]
    return {
        "schema_version": STATE_VERSION, "slug": slug, "stage": "blocked", "claims": claims,
        "gates": [], "attempts": [], "decisions": [],
        "verification": {"passed": False, "action": "escalate", "retry_instruction": "Повторить verify: импорт не доверяет legacy-вердикту.",
                         "review": {"schema_version": REVIEW_VERSION, "claims": review_claims,
                                    "findings": [], "scope": [], "invariants": [], "regressions": [],
                                    "retry_instruction": "Повторить verify: импорт не доверяет legacy-вердикту."}},
        "migration": {"source": "legacy_markdown",
                      "artifacts": [f"{path.name}:{sha256(path)}" for path in artifacts],
                      "unresolved": ["legacy_gate_results", "legacy_attempt_history", "legacy_verdict_not_trusted"]}
    }


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("validate-state", "render-verification"):
        sub.add_parser(name).add_argument("state", type=Path)
    validate_review_parser = sub.add_parser("validate-review")
    validate_review_parser.add_argument("review", type=Path)
    validate_review_parser.add_argument("--claims", type=Path, help="state.json для сверки набора claim-id")
    stop_parser = sub.add_parser("validate-stop-report")
    stop_parser.add_argument("report", type=Path)
    stop_parser.add_argument("--archive", type=Path,
                             help="каталог архива витка: README.md обязан содержать текст причины из reason")
    sub.add_parser("validate-transition").add_argument("record", type=Path)
    sub.add_parser("list-versions")
    import_parser = sub.add_parser("import-legacy")
    import_parser.add_argument("root", type=Path)
    import_parser.add_argument("slug")
    import_parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "import-legacy":
            state = import_legacy(args.root, args.slug)
            errors = validate_state(state)
            if not errors:
                if args.output.exists():
                    errors = [f"{args.output}: уже существует; импорт не перезаписывает состояние"]
                else:
                    args.output.parent.mkdir(parents=True, exist_ok=True)
                    args.output.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        elif args.command == "validate-review":
            claim_ids = None
            if args.claims:
                claim_ids = [claim["id"] for claim in load(args.claims).get("claims", [])]
            errors = validate_review(load(args.review), claim_ids)
        elif args.command == "validate-stop-report":
            report = load(args.report)
            errors = validate_stop_report(report)
            if not errors and args.archive is not None:
                errors = stop_archive_errors(report, args.archive)
        elif args.command == "validate-transition":
            errors = validate_transition(load(args.record))
        elif args.command == "list-versions":
            print(json.dumps({
                "validator": VALIDATOR_VERSION,
                "proof_cycle": {"tool": "proof_cycle.py", "schemas": PROOF_SCHEMAS},
                "schemas": {version: SCHEMA_FILES[version] for version in sorted(SCHEMA_FILES)},
                "evidence_schema": EVIDENCE_SCHEMA_FILE,
                "operations": OPERATIONS,
                "order": LIFECYCLE_ORDER,
                "edges": sorted(f"{source} -> {target}" for source, target in TRANSITION_EDGES),
            }, ensure_ascii=False, indent=2))
            errors = []
        else:
            state = load(args.state)
            errors = validate_state(state)
            if not errors and args.command == "render-verification":
                sys.stdout.write(render_verification(state))
    except ValueError as exc:
        errors = [str(exc)]
    if errors:
        print("\n".join(f"❌ {error}" for error in errors), file=sys.stderr)
        return 1
    if args.command.startswith("validate"):
        print("✅ контракт валиден")
    elif args.command == "import-legacy" and not errors:
        print(f"✅ legacy Markdown импортирован в {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
