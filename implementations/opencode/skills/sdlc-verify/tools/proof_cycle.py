"""Проверка записей C. Запуск из каталога витка с доверенными свидетельствами.

Без флагов выполняется только проверка validate текущего снимка; для проверки
завершения, истории и ретроспективы используйте --check-completed или --check-retro.
"""
import argparse
import shutil
import shlex
import datetime
import re
import os
import sys
import subprocess
import tempfile
import hashlib
import json
import zipfile
from pathlib import Path, PureWindowsPath
from decimal import Decimal, InvalidOperation

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

VERSION = "agent-sdlc/state/v2"
STEPS = "contract evidencePlan controls baseline candidate checks review verified approved applied".split()
STATUS = "UNVERIFIED PROVEN REFUTED INCONCLUSIVE BLOCKED_ENV NEEDS_DECISION".split()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def executed_checks(value):
    for key in ("executedChecks", "assertionsRun", "testsCompleted"):
        if key in value:
            require(type(value[key]) is int, "Неверный счётчик выполненных проверок")
            return value[key]
    return None


def is_deferred_control(pair):
    return isinstance(pair, dict) and pair.get("status") == "deferred-to-candidate"


def validate_deferred_control(pair, cid, contract, step, *, historical=False):
    version = contract.get("contractVersion")
    require(version == "2.4" or (historical and version in ("2.2", "2.3")),
            "deferred-to-candidate разрешён только для контракта C 2.4")
    require(step < STEPS.index("checks"),
            "Deferred control не засчитывается как PASS и не разрешает checks")
    require(isinstance(pair.get("reviewerReason"), str) and pair["reviewerReason"].strip(),
            "Нет причины рецензента для deferred " + cid)
    assertions = pair.get("acceptanceAssertions")
    require(isinstance(assertions, list) and assertions
            and all(isinstance(item, str) and item.strip() for item in assertions)
            and (version != "2.4" or len(assertions) == len(set(assertions))),
            "Нет будущих assertions для deferred " + cid)
    extra = set(pair) - {"status", "reviewerReason", "acceptanceAssertions"}
    require(not extra, "Лишние поля deferred " + cid)


def reject_deferred_reclassification(cid, ref, record):
    require(ref.get("passed") is not True, "Deferred нельзя выдавать при подтверждённой базе " + cid)
    observations = [record.get("openObservation")]
    if "hiddenObservation" in record:
        observations.append(record["hiddenObservation"])
    for obs in observations:
        if not isinstance(obs, dict):
            continue
        actual = obs.get("actual") if isinstance(obs.get("actual"), dict) else {}
        require(obs.get("outcome") != "BLOCKED_ENV" and actual.get("outcome") != "BLOCKED_ENV",
                "BLOCKED_ENV нельзя переклассифицировать в deferred " + cid)
        require(obs.get("suiteFailedAtStartup") is not True and actual.get("suiteFailedAtStartup") is not True,
                "Сбой старта нельзя переклассифицировать в deferred " + cid)
        count = executed_checks(obs)
        nested = executed_checks(actual) if actual else None
        require(count != 0 and nested != 0 and actual.get("assertionsRun") != 0,
                "Нулевой прогон нельзя переклассифицировать в deferred " + cid)


def check_control_run(value, cid, good):
    """Контроль доказывает чувствительность только после реального прогона проверки."""
    count = executed_checks(value)
    actual = value.get("actual")
    startup = isinstance(actual, dict) and (
        actual.get("suiteFailedAtStartup") is True or actual.get("assertionsRun") == 0)
    require(value.get("outcome") != "BLOCKED_ENV" and not startup and type(count) is int and count > 0,
            "Сбой стенда или пустой прогон не доказывает контроль " + cid)
    if good:
        require(value.get("outcome") == "PASSED", "Положительный контроль без исполненной проверки " + cid)
        return
    require(value.get("outcome") == "REFUTED" and value.get("failureKind", "criterion") == "criterion",
            "Отрицательный контроль не отличил дефект требования " + cid)


def check_original(contract, root, original):
    """Сверь сохранённый источник с независимой копией до перехода."""
    ref = contract.get("sourceTextRef", {})
    data = original.read_bytes()
    data.decode("utf8", errors="strict")
    require(data and hashlib.sha256(data).hexdigest() == ref.get("sha256"),
            "Текст задачи отличается от оригинала. Проверьте UTF-8 и переводы строк")
    source_contract(contract, root)


def source_contract(contract, root):
    """Проверяем каждую непустую строку первоисточника, включая инварианты и исключения."""
    ref = contract["sourceTextRef"]
    require(isinstance(ref.get("lines"), dict), "Нет построчной разметки источника")
    if "path" in ref:
        file = root / ref["path"]
        require(not Path(ref["path"]).is_absolute() and not file.is_symlink()
                and file.resolve().is_relative_to(root.resolve()) and file.is_file(), "Нет первоисточника")
        data = file.read_bytes()
    else:
        data = ref["text"].encode("utf8")
    require(hashlib.sha256(data).hexdigest() == ref["sha256"], "Изменён первоисточник")
    lines = {i: s.strip() for i, s in enumerate(data.decode("utf8").splitlines(), 1) if s.strip()}
    require(not ("text" in ref and "path" in ref), "Неоднозначный источник")
    require(lines and contract.get("verificationProfile") == "independent-v1", "Нет источника или профиля")
    ids = {c["id"] for c in contract["claims"]}
    matched = set()
    for i, text in lines.items():
        row = ref["lines"].get(str(i))
        require(isinstance(row, dict), "Не размечена строка " + str(i))
        kind = row["kind"]
        require(kind in ("requirement", "invariant", "exclusion", "context"), "Неизвестный вид требования")
        if kind in ("context", "exclusion"):
            require(row.get("reason", "").strip(), "Нет обоснования исключения")
            continue
        claims = row["claims"]
        require(isinstance(claims, list) and claims and set(claims) <= ids and text in contract["task"]
                and all(text in contract["coverage"][cid] for cid in claims),
                "Пропущено требование первоисточника в строке " + str(i))
        matched.update(claims)
    require(set(ref["lines"]) == {str(i) for i in lines} and matched == ids and not contract.get("uncovered"),
            "Пропущены строки источника или критерии")
    return ref["sha256"]


def check_point(plan, cid):
    point = plan.get("postcondition")
    require(isinstance(point, dict), "Нет точки постусловия " + cid)
    if "id" in point:
        require(isinstance(point["id"], str) and point["id"].strip(), "Нет ID проверки " + cid)
    else:
        require(isinstance(point.get("file"), str) and point["file"].strip()
                and isinstance(point.get("lines"), list) and point["lines"]
                and all(type(i) is int and i > 0 for i in point["lines"]), "Нет точки постусловия " + cid)
    return point


def check_control(value, cid, good, plan):
    expected = value.get("testsExpected")
    failures = value.get("testsFailed")
    require(type(expected) is int and expected > 0 and
            all(type(value.get(k)) is int and value[k] == expected
                for k in ("testsFound", "testsStarted", "testsCompleted"))
            and all(type(value.get(k)) is int and value[k] == 0 for k in ("testsSkipped", "unexpectedFailures"))
            and value.get("outcome") == ("PASSED" if good else "REFUTED")
            and type(failures) is int and (failures == 0 if good else 0 < failures <= expected),
            "Неполный прогон или неожиданный исход контроля " + cid)
    if good:
        require(not value.get("failures"), "Ошибки в положительном контроле")
        return
    records = value.get("failures", [value])
    point = check_point(plan, cid)
    require(isinstance(records, list) and len(records) == failures, "Не все отказы разобраны")
    for record in records:
        require(record.get("failedCriterion") == cid and record.get("failedPhase") == "postcondition",
                "Не подтверждено падение постусловия " + cid)
        trace = record.get("trace")
        require(isinstance(trace, list) and trace and isinstance(trace[0], dict), "Нет трассы " + cid)
        if "id" in point:
            require(trace[0].get("id") == point["id"] == record.get("failedCheck"),
                    "Не совпала точка проверки " + cid)
        else:
            require(trace[0].get("file") == point["file"] and type(record.get("failedLine")) is int
                    and trace[0].get("line") == record["failedLine"]
                    and record["failedLine"] in point["lines"], "Ошибка вне постусловия " + cid)


def history_digest(folder):
    history = folder / "history"
    require(not history.is_symlink(), "Ссылка вместо истории серии")
    files = {path.name: digest(path) for path in history.glob("*.json") if not path.is_symlink()}
    return sha(canonical(files).encode())


def budget_subject(state, slug, previous_limit, histories):
    contract = state["contract"]
    return dict(seriesId=contract["seriesId"], sourceSha256=contract["sourceTextRef"]["sha256"],
                targetSlug=slug, previousRuns=state["previousRuns"],
                historySha256=histories, fromLimit=previous_limit, toLimit=state["budget"]["limit"])


def check_budgets(runs, root, *, archived=False, proposal=False):
    previous_limit = None
    used = 0
    subject = None
    histories = []
    for index, (slug, run) in enumerate(runs):
        budget = run["budget"]
        limit = budget["limit"]
        require(type(limit) is int and limit > 0 and isinstance(run["attempts"], list), "Неверный бюджет серии")
        if not index or limit == previous_limit:
            require("increase" not in budget, "Лишнее решение о бюджете")
        else:
            require(run["contract"].get("contractVersion") == "2.4" and limit > previous_limit,
                    "Недопустимое изменение бюджета серии")
            for name, prior in runs[len(histories):index]:
                if archived:
                    histories.append(prior.get("historySha256"))
                    continue
                folder = root.parent / name
                source_contract(prior["contract"], folder)
                if prior.get("step") != "contract" or (folder / "history").exists():
                    check_history_links(prior, folder)
                histories.append(history_digest(folder))
            subject = budget_subject(run, slug, previous_limit, list(histories))
            if not (proposal and index == len(runs) - 1):
                receipt = budget.get("increase")
                require(isinstance(receipt, dict), "Нет подтверждения увеличения бюджета")
                decision = receipt["decision"]
                # Ранее зарегистрированные решения не содержали хешей истории.
                if "historySha256" not in decision["subject"]:
                    subject.pop("historySha256")
                require(set(decision) == {"subject", "approved", "operator", "reason"}
                        and decision["approved"] is True
                        and all(isinstance(decision[k], str) and decision[k].strip() for k in ("operator", "reason"))
                        and canonical(decision["subject"]) == canonical(subject)
                        and receipt["sha256"] == sha(canonical(decision).encode()),
                        "Решение не подтверждает увеличение бюджета этой серии")
        used += len(run["attempts"])
        require(used <= limit, "Исчерпан бюджет серии")
        previous_limit = limit
    if proposal:
        require(subject and subject["targetSlug"] == runs[-1][0], "Нет повышения бюджета")
    return subject


def series_summary(state, root, *, archive=None, proposal=False):
    """Для продолжения в ином slug берём расход из самих прежних состояний."""
    contract = state["contract"]
    series = contract["seriesId"]
    require(isinstance(series, str) and series.strip(), "Пустая серия")
    previous = state["previousRuns"]
    require(isinstance(previous, list), "Нет списка предыдущих витков")
    runs = []
    for index, item in enumerate(previous):
        slug = item["slug"]
        require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", slug) and slug != root.name,
                "Недопустимый предыдущий виток")
        folder = (archive if archive is not None else root.parent) / slug
        file = folder / "state.json"
        require(not folder.is_symlink() and not file.is_symlink() and file.is_file()
                and digest(file) == item["sha256"], "Изменена предыдущая запись серии")
        old = load(file)
        require(old["contract"]["seriesId"] == series and old["previousRuns"] == previous[:index]
                and old["contract"]["sourceTextRef"]["sha256"] == contract["sourceTextRef"]["sha256"],
                "Изменены границы серии или порядок витков")
        runs.append((slug, old))
    target = root.name
    if archive is not None and "increase" in state["budget"]:
        target = load(archive.parent / "manifest.json")["slug"]
    runs.append((target, state))
    # Живое дерево считает хеш истории по каталогам. Сокращённые записи архива хранят digest.
    subject = check_budgets(runs, root, archived=archive is not None, proposal=proposal)
    if proposal:
        return subject
    attempts = sum(len(s["attempts"]) for _, s in runs)
    require(all(type(s.get("envRetries", 0)) is int and 0 <= s.get("envRetries", 0) <= 3
                for _, s in runs), "Неверное число повторов среды")
    retries = sum(s.get("envRetries", 0) for _, s in runs)
    require(retries <= 3, "Исчерпан бюджет восстановления серии")
    rejected = []
    versions = 0
    for slug, run in runs:
        rejected.extend(f"{slug}/attempt-{i + 1}" for i, _ in enumerate(run.get("rejectedReviews", [])))
        changes = run.get("procedureRevisions", [])
        versions += 1 + len(changes)
        for i, change in enumerate(changes):
            if change["reason"] == "review-rejected":
                rejected.append(f"{slug}/{i + 1}")
        if any(c.get("approved") is False for c in run.get("review", {}).get("claims", {}).values()):
            rejected.append(f"{slug}/{len(changes) + 1}")
    summary = dict(seriesId=series, runNumber=len(runs), solutionAttempts=attempts, procedureVersions=versions,
                   negativeReviews=rejected, environmentRetries=retries)
    if subject:
        summary.update(limit=state["budget"]["limit"], remaining=state["budget"]["limit"] - attempts)
    builds = {(s.get("runnerBuild") or {}).get("sha", "") + ":" + (s.get("runnerBuild") or {}).get("jarSha256", "")
              for _, s in runs if isinstance(s.get("runnerBuild"), dict) and (s.get("runnerBuild") or {}).get("sha")}
    if len(builds) > 1:
        if contract.get("contractVersion") in ("2.3", "2.4"):
            raise ValueError("Серия содержит витки на разных сборках Runner")
        summary["mixedRunnerBuild"] = True
    return summary


def verify_series_head(state, root):
    # Не даём обнулить попытки созданием нового каталога.
    source = state["contract"]["sourceTextRef"]["sha256"]
    known = {r["slug"] for r in state["previousRuns"]}
    for file in root.parent.glob("*/state.json"):
        if file.parent == root or file.parent.is_symlink() or file.is_symlink():
            continue
        other = load(file).get("contract", {})
        if other.get("seriesId") == state["contract"]["seriesId"] or (
                other.get("sourceTextRef", {}).get("sha256") == source and "seriesId" in other):
            require(file.parent.name in known, "Пропущен виток серии " + file.parent.name)


def revise_procedure(old, state):
    require(state["attempts"] == old["attempts"], "Изменены попытки при пересмотре процедуры")
    require(not any(k in state for k in ("controls", "baseline", "candidate", "evidence", "gates",
                                          "review", "decision", "application")),
            "Остались результаты старой процедуры")
    history = old.get("procedureRevisions", [])
    changes = state["procedureRevisions"]
    require(changes[:-1] == history and changes and state["evidencePlan"] != old["evidencePlan"],
            "Нет новой процедуры или изменена история")
    change = changes[-1]
    rejected = any(c.get("approved") is False for c in old.get("review", {}).get("claims", {}).values())
    require(change["reason"] == ("review-rejected" if rejected else "invalid-procedure")
            and change["detail"].strip() and change["previousSha256"] == hashlib.sha256(
                canonical(old).encode("utf8")).hexdigest(), "Нет подтверждённой причины возврата")
    require(all(c["status"] == "UNVERIFIED" for c in state["contract"]["claims"]),
            "Сбросьте статусы требований")


CURRENT_CONTRACT = "2.4"
CURRENT_CONTRACTS = ("2.2", "2.3", "2.4")
SCHEMA_TYPES = {"object", "array", "string", "integer", "number", "boolean", "null"}
SCHEMA_META = {"title", "description", "$comment"}
SCHEMA_ASSERTIONS = {
    "type", "properties", "required", "additionalProperties", "items", "minimum", "maximum",
    "exclusiveMinimum", "exclusiveMaximum", "minItems", "maxItems", "minLength", "maxLength",
    "enum", "pattern", "$ref",
}
EXPOSURE_KINDS = {"http-endpoint", "cli-command", "ui-route", "job", "db-query", "library-api"}
JSON_EXPOSURE_KINDS = {"http-endpoint", "cli-command"}
SECRET_ASSIGNMENT = re.compile(r"(?i)(password|token|secret|api[_-]?key)\s*[:=]\s*\S+")


def _pointer_tokens(pointer):
    require(pointer.startswith("/"), "JSON Pointer обязан начинаться с /")
    return [part.replace("~1", "/").replace("~0", "~") for part in pointer[1:].split("/")]


def _resolve_schema_ref(ref, root_schema):
    node = root_schema
    for token in _pointer_tokens(ref[1:]):
        require(isinstance(node, dict) and token in node, "Неразрешимый локальный $ref: " + ref)
        node = node[token]
    return node


def validate_schema_definition(schema, root_schema=None, seen_refs=None):
    require(isinstance(schema, dict), "Определение JSON Schema должно быть объектом")
    if root_schema is None:
        root_schema = schema
    if seen_refs is None:
        seen_refs = set()
    for key in schema:
        require(key in SCHEMA_META or key in SCHEMA_ASSERTIONS or key in ("$defs", "definitions"),
                "Неподдерживаемое ключевое слово JSON Schema: " + str(key))
    if "$ref" in schema:
        ref = schema["$ref"]
        require(isinstance(ref, str) and ref.startswith("#/"), "Допустимы только локальные $ref (#/...)")
        if ref not in seen_refs:
            target = _resolve_schema_ref(ref, root_schema)
            require(target is not schema, "Циклический $ref без сужения: " + ref)
            validate_schema_definition(target, root_schema, seen_refs | {ref})
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        require(types and all(isinstance(t, str) and t in SCHEMA_TYPES for t in types)
                and len(set(types)) == len(types), "Недопустимый type в JSON Schema")
    for key in ("properties", "$defs", "definitions"):
        if key in schema:
            require(isinstance(schema[key], dict), key + " должно быть объектом схем")
            for child in schema[key].values():
                validate_schema_definition(child, root_schema, seen_refs)
    for key in ("additionalProperties", "items"):
        if key in schema:
            value = schema[key]
            if key == "additionalProperties" and type(value) is bool:
                continue
            validate_schema_definition(value, root_schema, seen_refs)
    if "required" in schema:
        req = schema["required"]
        require(isinstance(req, list) and all(isinstance(x, str) and x for x in req)
                and len(set(req)) == len(req), "Неверный required в JSON Schema")
    for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
        if key in schema:
            require(isinstance(schema[key], (int, float)) and not isinstance(schema[key], bool),
                    key + " должен быть числом")
    for key in ("minItems", "maxItems", "minLength", "maxLength"):
        if key in schema:
            require(type(schema[key]) is int and schema[key] >= 0, key + " должен быть целым >= 0")
    if "enum" in schema:
        require(isinstance(schema["enum"], list) and schema["enum"], "enum должен быть непустым массивом")
    if "pattern" in schema:
        require(isinstance(schema["pattern"], str), "pattern должен быть строкой")
        re.compile(schema["pattern"])


def _matches_schema_type(value, kind):
    if kind == "object":
        return isinstance(value, dict)
    if kind == "array":
        return isinstance(value, list)
    if kind == "string":
        return isinstance(value, str)
    if kind == "integer":
        return type(value) is int
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "boolean":
        return type(value) is bool
    if kind == "null":
        return value is None
    return False


def _decimal(value):
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def check_schema_value(schema, value, root_schema=None, path="$"):
    errors = []
    if root_schema is None:
        root_schema = schema
    if "$ref" in schema:
        target = _resolve_schema_ref(schema["$ref"], root_schema)
        errors.extend(check_schema_value(target, value, root_schema, path))
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_matches_schema_type(value, t) for t in types):
            return errors + [f"{path}: ожидался тип {schema['type']}"]
    if isinstance(value, dict):
        for name in schema.get("required", []):
            if name not in value:
                errors.append(f"{path}.{name}: отсутствует обязательное поле")
        props = schema.get("properties", {})
        for key, sub in props.items():
            if key in value:
                errors.extend(check_schema_value(sub, value[key], root_schema, f"{path}.{key}"))
        if "additionalProperties" in schema:
            extra_schema = schema["additionalProperties"]
            for key in value:
                if key in props:
                    continue
                if extra_schema is False:
                    errors.append(f"{path}.{key}: лишнее поле")
                elif isinstance(extra_schema, dict):
                    errors.extend(check_schema_value(extra_schema, value[key], root_schema, f"{path}.{key}"))
    elif isinstance(value, list):
        if "items" in schema:
            for index, item in enumerate(value):
                errors.extend(check_schema_value(schema["items"], item, root_schema, f"{path}[{index}]"))
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: элементов меньше {schema['minItems']}")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: элементов больше {schema['maxItems']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        num = _decimal(value)
        for key, positive in (("minimum", True), ("exclusiveMinimum", False),
                              ("maximum", True), ("exclusiveMaximum", False)):
            if key in schema:
                bound = _decimal(schema[key])
                if (key.startswith("minimum") and (num < bound if positive else num <= bound)) or \
                   (key.startswith("maximum") and (num > bound if positive else num >= bound)):
                    errors.append(f"{path}: нарушена граница {key}={schema[key]}")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: строка короче {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path}: строка длиннее {schema['maxLength']}")
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
            errors.append(f"{path}: не совпадает pattern")
    if "enum" in schema and not any(canonical(value) == canonical(item) for item in schema["enum"]):
        errors.append(f"{path}: значение вне enum")
    return errors


def observation_payload(entry, observation):
    actual = observation.get("actual")
    if isinstance(entry, dict) and isinstance(entry.get("payloadPath"), str):
        node = actual
        for token in _pointer_tokens(entry["payloadPath"]):
            if isinstance(node, dict) and token in node:
                node = node[token]
            elif isinstance(node, list) and token.isdigit() and int(token) < len(node):
                node = node[int(token)]
            else:
                return None
        return node
    if isinstance(actual, dict):
        for key in ("response", "responseAfter", "responseFirst", "raw"):
            if isinstance(actual.get(key), dict) and actual[key]:
                return actual[key]
    return actual


def _nonblank(value):
    return isinstance(value, str) and bool(value.strip())


def _valid_inspect_url_or_command(value):
    return value is None or (_nonblank(value) and not SECRET_ASSIGNMENT.search(value))


def validate_optional_common(contract):
    if "targetBranch" in contract:
        target = contract["targetBranch"]
        require(isinstance(target, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", target)
                and ".." not in target and not target.endswith("/"), "Недопустимый targetBranch")
    if "authorCallLimit" in contract:
        require(type(contract["authorCallLimit"]) is int and 1 <= contract["authorCallLimit"] <= 200,
                "authorCallLimit должен быть целым от 1 до 200")
    if "authorReadLimits" in contract:
        limits = contract["authorReadLimits"]
        require(isinstance(limits, dict) and type(limits.get("maxTurns")) is int
                and 1 <= limits["maxTurns"] <= 60 and type(limits.get("maxToolCalls")) is int
                and 1 <= limits["maxToolCalls"] <= 120, "Недопустимые authorReadLimits")


def validate_v23_contract(contract, ids):
    used = {c["observationInterface"] for c in contract["claims"]}
    declared = contract.get("observationInterfaces")
    require(isinstance(declared, dict), "Для 2.3 и 2.4 нужен объект observationInterfaces")
    require(set(declared) == used, "observationInterfaces должен точно покрывать интерфейсы критериев")
    for name, entry in declared.items():
        require(isinstance(entry, dict), "Запись observationInterfaces обязана быть объектом: " + name)
        env = entry.get("environment")
        require(isinstance(env, list) and env and all(_nonblank(x) for x in env),
                "Укажите environment (доступные зависимости обвязки) для интерфейса " + name)
        has_form = ("description" in entry and _nonblank(entry["description"]) and len(entry["description"].strip()) >= 80
                    or isinstance(entry.get("fields"), list) and bool(entry["fields"])
                    or isinstance(entry.get("schema"), str) and bool(entry["schema"].strip())
                    or "jsonSchema" in entry)
        require(has_form, "Интерфейс наблюдения не объявляет форму: " + name)
        if "jsonSchema" in entry:
            validate_schema_definition(entry["jsonSchema"])
        if "payloadPath" in entry:
            require(isinstance(entry["payloadPath"], str) and entry["payloadPath"].startswith("/"),
                    "payloadPath должен быть JSON Pointer: " + name)

    exposures = contract.get("exposure")
    require(isinstance(exposures, list) and exposures, "Для 2.3 и 2.4 нужен непустой массив exposure")
    seen_exp = set()
    covered_claims = set()
    for item in exposures:
        require(isinstance(item, dict) and _nonblank(item.get("id")) and item["id"] not in seen_exp,
                "id элементов exposure должны быть непустыми и уникальными")
        seen_exp.add(item["id"])
        kind = item.get("kind")
        require(kind in EXPOSURE_KINDS, "Неизвестный kind exposure: " + str(kind))
        require(_nonblank(item.get("locator")) and _nonblank(item.get("command")),
                "Укажите locator и command для exposure " + item["id"])
        require("/opt/proof/check" not in item["command"], "exposure.command не должен вызывать процедуру проверки")
        for key in ("badCommand", "startCommand", "readyCommand", "cleanupCommand"):
            if key in item:
                require(_nonblank(item[key]), key + " не должен быть пустым: " + item["id"])
            if key in ("badCommand",) and "/opt/proof/check" in item.get(key, ""):
                raise ValueError("exposure.badCommand не должен вызывать процедуру проверки")
        if kind == "http-endpoint" and "startCommand" in item:
            require(_nonblank(item.get("readyCommand")),
                    "http-endpoint со startCommand требует readyCommand: " + item["id"])
        if "bootTimeoutSec" in item:
            require(type(item["bootTimeoutSec"]) is int and 10 <= item["bootTimeoutSec"] <= 600,
                    "bootTimeoutSec должен быть от 10 до 600")
        linked = item.get("claims")
        require(isinstance(linked, list) and linked and len(set(linked)) == len(linked) and set(linked) <= ids,
                "exposure.claims содержит неизвестные или повторные критерии: " + item["id"])
        covered_claims.update(linked)
        if kind in JSON_EXPOSURE_KINDS or "responseSchema" in item:
            require(isinstance(item.get("responseSchema"), dict),
                    "Для " + kind + " обязателен responseSchema: " + item["id"])
        if "responseSchema" in item:
            validate_schema_definition(item["responseSchema"])
        if "symbols" in item:
            require(isinstance(item["symbols"], list) and item["symbols"] and all(_nonblank(s) for s in item["symbols"]),
                    "symbols должен быть непустым массивом строк: " + item["id"])
        if kind == "library-api":
            justification = item.get("libraryScopeJustification")
            require(_nonblank(justification) and len(justification.strip()) >= 40,
                    "library-api требует libraryScopeJustification (не менее 40 символов): " + item["id"])
        inspect = item.get("inspect")
        require(isinstance(inspect, dict) and _nonblank(inspect.get("summary"))
                and isinstance(inspect.get("steps"), list) and inspect["steps"]
                and all(_nonblank(s) for s in inspect["steps"]),
                "Заполните inspect.summary и inspect.steps для exposure " + item["id"])
        require(_valid_inspect_url_or_command(inspect.get("url"))
                and _valid_inspect_url_or_command(inspect.get("replayCommand")),
                "inspect.url/replayCommand не должны содержать секреты: " + item["id"])
    require(covered_claims == ids, "Есть критерии без покрывающего exposure: "
            + ", ".join(sorted(ids - covered_claims)))

    validate_optional_common(contract)
    boot = contract.get("bootSmoke")
    if boot is not None:
        require(isinstance(boot, dict) and _nonblank(boot.get("command")), "bootSmoke требует command")
        for key in ("startCommand", "readyCommand", "cleanupCommand"):
            if key in boot:
                require(_nonblank(boot[key]), "bootSmoke." + key + " не должен быть пустым")
        if "bootTimeoutSec" in boot:
            require(type(boot["bootTimeoutSec"]) is int and 10 <= boot["bootTimeoutSec"] <= 600,
                    "bootTimeoutSec должен быть от 10 до 600")

    registry = contract.get("migrationRegistry")
    if registry is not None:
        require(isinstance(registry, dict) and _nonblank(registry.get("registry")),
                "migrationRegistry требует registry")
        require(registry["registry"] in contract.get("allowed", [])
                and registry["registry"] in (contract.get("requiredWritable") or []),
                "migrationRegistry.registry должен входить в allowed и requiredWritable")
    has_sql_create = any(isinstance(p, str) and p.endswith(".sql") for p in (contract.get("create") or []))
    mig = contract.get("migrationChecks")
    if registry is not None or has_sql_create:
        require(isinstance(mig, dict) and all(isinstance(mig.get(k), dict)
                and _nonblank(mig[k].get("name")) and _nonblank(mig[k].get("command")) for k in ("clean", "upgrade")),
                "При добавлении миграций обязателен migrationChecks с командами clean и upgrade")
    if mig is not None:
        require(isinstance(mig, dict) and set(mig) == {"clean", "upgrade"}
                and all(isinstance(mig.get(k), dict) and _nonblank(mig[k].get("name"))
                        and _nonblank(mig[k].get("command")) and "/opt/proof/check" not in mig[k]["command"]
                        for k in ("clean", "upgrade")), "Неверный migrationChecks")
        require(mig["clean"]["command"].strip() != mig["upgrade"]["command"].strip(),
                "Команды migrationChecks clean и upgrade должны различаться")


def validate_v23_receipts(state, root, evidence, contract, *, historical=False):
    rev = state["candidate"]["revision"]
    ref = state.get("exposureChecks")
    require(isinstance(ref, dict) and ref.get("revision") == rev and ref.get("passed") is True,
            "Нет подтверждённой квитанции exposureChecks текущей редакции")
    evidence(ref, rev)
    payload = load(root / ref["path"])
    require(isinstance(payload, dict) and payload.get("revision") == rev
            and isinstance(payload.get("results"), list) and isinstance(payload.get("badControl"), list),
            "Неполный файл квитанции exposureChecks")
    for item in contract["exposure"]:
        rows = [r for r in payload["results"] if isinstance(r, dict) and r.get("id") == item["id"]]
        require(rows and all(r.get("passed") is True for r in rows),
                "exposure не подтверждён кандидатом: " + item["id"])
        if "responseSchema" in item:
            require(all(r.get("schemaValid") is True for r in rows),
                    "Ответ exposure не прошёл схему: " + item["id"])
        bad = [b for b in payload["badControl"] if isinstance(b, dict) and b.get("id") == item["id"]]
        # Версия 1 не фиксировала достижение действия. Разрешай её только для чтения архива.
        legacy = historical and all("resultObserved" not in b for b in bad)
        require(bad and all(b.get("sensitive") is True
                            and (legacy or b.get("resultObserved") is True)
                            and b.get("passedOnBad", False if legacy else None) is False for b in bad),
                "Нет чувствительного отрицательного контроля exposure: " + item["id"])

    if "migrationChecks" in contract:
        mref = state.get("migrationChecks")
        require(isinstance(mref, dict) and mref.get("revision") == rev and mref.get("passed") is True,
                "Нет подтверждённой квитанции migrationChecks")
        evidence(mref, rev)
        rows = load(root / mref["path"])
        require(isinstance(rows, list) and all(isinstance(r, dict) for r in rows), "Неверная квитанция migrationChecks")
        for kind in ("clean", "upgrade"):
            cmd = contract["migrationChecks"][kind]["command"]
            matching = [r for r in rows if r.get("command") == cmd]
            require(matching and all(r.get("passed") is True for r in matching),
                    "Проверка миграций не пройдена: " + kind)


def archive_version(state):
    return state["contract"].get("contractVersion", "legacy" if legacy_record(state) else "unversioned")


def hidden_receipt(project, path, author_uid):
    """Проверка прав хостом до запуска автора. В виток попадает только отпечаток."""
    import stat
    require(os.name == "posix" and type(author_uid) is int and author_uid > 0, "Нужен отдельный пользователь автора")
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.geteuid()
            and info.st_uid != author_uid and not info.st_mode & 0o077
            and not path.resolve().is_relative_to(project.resolve()), "Вход доступен автору или находится в проекте")
    return dict(hostUid=info.st_uid, authorUid=author_uid, inputSha256=digest(path), isolation="private-host-file")


def check_hidden(contract, root, *, external_confirmed=False):
    level = contract["independence"]["levels"]["hidden"]
    receipt = level.get("receipt")
    require(not (root / "tools/host-hidden-scenario.json").exists(), "Скрытый вход находится в каталоге витка")
    if level.get("classification") == "additional":
        require(not contract["independence"].get("externalStand") and not receipt
                and (external_confirmed or contract["independence"].get("externalValidation") in ("pending", "local-analog")),
                "Дополнительная проверка не подтверждает независимый стенд")
        return
    require(level.get("classification") == "hidden" and level["inputAccess"] == "host"
            and isinstance(receipt, dict) and receipt.get("isolation") == "private-host-file"
            and type(receipt.get("authorUid")) is int and receipt["authorUid"] > 0
            and type(receipt.get("hostUid")) is int and receipt["hostUid"] >= 0
            and receipt["hostUid"] != receipt["authorUid"]
            and re.fullmatch(r"[a-f0-9]{64}", receipt.get("inputSha256", "")),
            "Не подтверждена недоступность входов автору")


def project_gates(root):
    """Фиксируем обязательные исполняемые строки таблицы до первой попытки."""
    file = root.parent / "gates.md"
    if root.parent.name != ".sdlc" or not file.exists():
        return {}
    require(not file.is_symlink(), "Ссылка вместо набора гейтов")
    text = file.read_text(encoding="utf8")
    commands = {}
    for line in text.splitlines():
        cells = [x.strip() for x in line.strip().strip("|").split("|", 3)]
        if len(cells) != 4 or not cells[1].casefold().startswith("да") or not re.search(r"\b6\b", cells[2]):
            continue
        name, _, _, executor = cells
        if "sdlc-reviewer" in executor and "Встроенный" in executor:
            continue  # Обязательное независимое ревью проверяется на следующем шаге.
        command = re.search(r"\x60([^\x60]+)\x60", executor)
        require(command and name not in commands, "Неоднозначный исполнитель обязательного гейта " + name)
        value = command[1]
        current_root = root.parent.parent.resolve()
        current_slug = root.name
        for referenced_slug in re.findall(r"(?i)(?:^|[/\\\s])\.sdlc[/\\]([^/\\\s\"']+)", value):
            require(referenced_slug == current_slug,
                    f"Гейт {name} ссылается на slug {referenced_slug}, текущий slug {current_slug}. "
                    "Обновите .sdlc/gates.md для текущего витка и начните новый виток.")
        for referenced in absolute_command_paths(value):
            worktree = containing_git_root(referenced)
            if worktree is not None and worktree != current_root:
                require(False,
                        f"Гейт {name} ссылается на другой корень проекта: {worktree}; "
                        f"текущий корень: {current_root}. Обновите команду в .sdlc/gates.md "
                        "на путь текущего проекта и начните новый виток.")
        commands[name] = value
    require(commands, "В gates.md не найден обязательный набор этапа 6")
    return commands


def absolute_command_paths(command):
    """Возвращает абсолютные пути из аргументов команды, сохраняя пути с пробелами."""
    quoted = re.findall(r'''["']([^"']+)["']''', command)
    unquoted = re.findall(r'''(?<![\w"'])((?:[A-Za-z]:[\\/]|/)[^\s"'|]+)''', command)
    values = []
    for raw in quoted + unquoted:
        value = raw.rstrip(",;)")
        if Path(value).is_absolute() or PureWindowsPath(value).is_absolute():
            if value not in values:
                values.append(value)
    return values


def containing_git_root(raw_path):
    """Находит Git-корень существующего абсолютного пути, если путь лежит в репозитории."""
    try:
        path = Path(raw_path).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if not path.exists():
        return None
    current = path if path.is_dir() else path.parent
    for directory in (current, *current.parents):
        if (directory / ".git").exists():
            return directory.resolve()
    return None


def gate_command(command):
    # Разрешаем платформенную форму запуска того же Gradle wrapper без изменения аргументов.
    return re.sub(r"^(?:bash )?((?:[\w.-]+/)*gradlew)(?:\.bat)? ", r"\1 ", command.replace("\\", "/").strip())


def git_candidate_gates(commands):
    """Гейты, которые attempt-evidence.py выполняет только на Git-кандидате."""
    names = []
    for name, command in (commands or {}).items():
        if re.search(r"(?:scope|anti_bypass)\.py\b", command or ""):
            names.append(name)
    return names


def git_candidate_warning(commands):
    names = git_candidate_gates(commands)
    if not names:
        return ""
    return ("Гейты " + ", ".join(names) + " требуют Git-редакцию: полный 40-значный SHA в "
            "baseline.revision и candidate.revision, чистый HEAD и локальный технический коммит "
            "на ветке витка. SHA-256 файлового снимка эту редакцию не заменяет.")


def external_validation_plan(independence):
    """Описывает ожидаемую внешнюю или локальную проверку до фиксации контракта."""
    independence = independence or {}
    status = independence.get("externalValidation")
    stand = independence.get("externalStand") is True
    if status == "local-analog":
        return dict(status=status, expectedCheck="local-stand",
                    evidenceFrom="local-host",
                    blocksVerified=False,
                    summary="Локальный стенд: свидетельство даёт этот хост. Реальный сервер на этой машине не является внешним стендом.")
    if status == "pending":
        return dict(status=status, expectedCheck="external-stand" if stand else "external-validation",
                    evidenceFrom="independent-external-stand",
                    blocksVerified=True,
                    summary="Ожидается внешняя проверка. Свидетельство даёт независимый внешний стенд. "
                            "Шаг verified блокируется, пока статус не станет passed. "
                            "Штатное завершение: при переходе review → verified приложить externalEvidence внешнего стенда и записать externalValidation: passed.")
    if status == "passed":
        return dict(status=status, expectedCheck="external-stand",
                    evidenceFrom="independent-external-stand",
                    blocksVerified=False,
                    summary="Внешняя проверка подтверждена. Сохрани свидетельство независимого стенда.")
    return dict(status=status, expectedCheck="unknown", evidenceFrom="unknown",
                blocksVerified=False, summary="Укажи externalValidation: local-analog, pending или passed.")


def live_git_project(root):
    root = Path(root)
    if root.parent.name != ".sdlc":
        return None
    project = root.parent.parent
    return project if (project / ".git").exists() else None


KIT_LAYOUTS = (
    (".agents/skills", "python install-codex.py --project {project}"),
    (".cursor/skills", "python install-cursor.py {project}"),
    (".kimi-code/skills", "python install-kimi-code.py --project {project}"),
    (".opencode/skills", "python install-opencode.py {project}"),
    (".qwen/skills", "python install-qwen-code.py --project {project}"),
)


def proof_cycle_contract_of(path):
    path = Path(path)
    if not path.is_file():
        return None
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("CURRENT_CONTRACT = "):
            return line.split("=", 1)[1].strip().strip("\"'")
    return None


def kit_root_from_tool(tool):
    tool = Path(tool).resolve()
    if tool.parent.name == "tools" and tool.parent.parent.name == "sdlc-verify":
        return tool.parent.parent.parent
    return tool.parent


def kit_snapshot(skills_dir):
    skills_dir = Path(skills_dir)
    tool = skills_dir / "sdlc-verify/tools/proof_cycle.py"
    skill = skills_dir / "sdlc-run/SKILL.md"
    if not tool.is_file():
        return None
    return dict(path=str(skills_dir.resolve()), tool=str(tool.resolve()),
                contract=proof_cycle_contract_of(tool), sha256=digest(tool),
                skillSha256=digest(skill) if skill.is_file() else None)


def project_argument(project):
    return f'"{project}"' if os.name == "nt" else shlex.quote(str(project))


def installed_kits(project, home=None):
    project = Path(project)
    home = Path(home or Path.home())
    found = []
    for relative, update in KIT_LAYOUTS:
        local = kit_snapshot(project / relative)
        if local:
            found.append(dict(local, scope="project", layout=relative,
                              update=update.format(project=project_argument(project))))
        user_update = update.replace("--project {project}", "--user").replace(" {project}", " --user")
        user = kit_snapshot(home / relative)
        if user:
            found.append(dict(user, scope="user", layout=relative, update=user_update.format(project=home)))
    return found


def check_kit(project=None, *, active=None, home=None):
    """Сверяет установленный комплект с активным валидатором до записи состояния витка."""
    active_tool = Path(active or __file__).resolve()
    project = Path(project or Path.cwd()).resolve()
    active_root = kit_root_from_tool(active_tool)
    active_info = dict(path=str(active_root), tool=str(active_tool),
                       contract=proof_cycle_contract_of(active_tool) or CURRENT_CONTRACT,
                       sha256=digest(active_tool) if active_tool.is_file() else None)
    kits = installed_kits(project, home=home)
    mismatches = []
    project_kits = [kit for kit in kits if kit["scope"] == "project"]
    active_contract = proof_cycle_contract_of(active_tool)
    for kit in kits:
        reasons = []
        peer = next((other for other in kits
                     if other["layout"] == kit["layout"] and other["scope"] != kit["scope"]), None)
        relevant = kit["scope"] == "project" or Path(kit["tool"]).resolve() == active_tool
        if relevant and kit["contract"] != CURRENT_CONTRACT:
            reasons.append("контракт " + str(kit["contract"]) + " вместо " + CURRENT_CONTRACT)
        if kit["scope"] == "project" and kit["sha256"] != active_info["sha256"]:
            reasons.append("локальный комплект расходится с активным валидатором")
        if peer and kit["scope"] == "project" and (
                kit["sha256"] != peer["sha256"] or kit.get("skillSha256") != peer.get("skillSha256")):
            reasons.append("локальный комплект расходится с пользовательским")
        if reasons:
            mismatches.append(dict(kit, reasons=reasons))
    compatible = not mismatches and active_contract in (None, CURRENT_CONTRACT)
    update = next((item["update"] for item in mismatches), None)
    if not update:
        update = (project_kits[0]["update"] if project_kits
                  else "python install-codex.py --project " + project_argument(project))
    report = dict(active=active_info, kits=kits, mismatches=mismatches, compatible=compatible,
                  contract=CURRENT_CONTRACT, update=update)
    if not compatible:
        detail = "; ".join(
            item["path"] + ": " + ", ".join(item["reasons"]) for item in mismatches
        ) or ("активный валидатор имеет контракт " + str(active_info["contract"]))
        report["reason"] = ("Устаревший комплект навыков до запуска C " + CURRENT_CONTRACT + ". "
                            + detail + ". Обновите: " + update)
    else:
        report["reason"] = ("Комплект " + active_info["path"] + " совместим с контрактом "
                            + CURRENT_CONTRACT)
    return report


def require_current_kit(project):
    report = check_kit(project)
    require(report["compatible"], report["reason"])
    return report


def require_git_candidate(state, root, *, historical=False, replay=False):
    """До дорогих проверок отклоняет снимок SHA-256, если гейты требуют Git-кандидата."""
    if historical or STEPS.index(state["step"]) < STEPS.index("candidate"):
        return
    commands = state.get("contract", {}).get("projectGates") or {}
    names = git_candidate_gates(commands)
    project = live_git_project(root)
    if not names or project is None:
        return
    revision = state.get("candidate", {}).get("revision", "")
    baseline = state.get("baseline", {}).get("revision", "")
    hint = git_candidate_warning(commands)
    require(isinstance(revision, str) and re.fullmatch(r"[a-f0-9]{40}", revision)
            and isinstance(baseline, str) and re.fullmatch(r"[a-f0-9]{40}", baseline),
            "Гейт " + names[0] + " требует Git-редакцию, получена контрольная сумма снимка. " + hint)
    # Перед обходом цепочки вызывающий код уже сверил актуальную редакцию с рабочим деревом.
    if replay:
        return

    def git(*args):
        result = subprocess.run(["git", *args], cwd=project, capture_output=True, text=True,
                                encoding="utf-8", errors="replace")
        require(result.returncode == 0, "Не удалось подтвердить Git-кандидата для гейта " + names[0])
        return result.stdout.strip()
    head = git("rev-parse", "HEAD")
    require(head == revision,
            "Гейт " + names[0] + ": HEAD не соответствует candidate.revision. " + hint)
    dirty = git("status", "--porcelain", "--untracked-files=all", "--", ".", ":(exclude).sdlc")
    require(not dirty, "Гейт " + names[0] + ": дерево кандидата изменено. " + hint)


def verify_required_gates(state, root):
    required = state["contract"]["projectGates"]
    rows = {}
    for gate in state["gates"].values():
        record = load(root / gate["path"])
        for row in record if isinstance(record, list) else [record]:
            if isinstance(row, dict) and row.get("projectGate") in required:
                name = row["projectGate"]
                require(name not in rows and row.get("revision") == state["candidate"]["revision"]
                        and gate.get("passed") is True and row.get("exitCode") == 0
                        and row.get("status") == "pass" and row.get("output", "").strip()
                        and gate_command(row["command"]) == gate_command(required[name]),
                        "Не подтверждён обязательный гейт " + name)
                if re.search(r"(?:^|\s)(?::?[\w:-]*test)(?:\s|$)", required[name], re.I) and "gradlew" in required[name]:
                    junit = row.get("junitXml", {})
                    require(not re.search(r"(?im)^\s*(?:>\s*Task\s+)?:[\w:-]*test\s+(?:NO-SOURCE|SKIPPED|UP-TO-DATE|FROM-CACHE)\s*$",
                                          row["output"]) and isinstance(junit, dict) and junit
                            and all(type(r.get("tests")) is int and r["tests"] > 0
                                    and all(r.get(key) == 0 for key in ("errors", "failures", "skipped"))
                                    for r in junit.values()), "Нет свежего прогона тестов " + name)
                    import fnmatch
                    for pattern in re.findall(r"--tests(?:=|\s+)(\S+)", required[name]):
                        require(any(fnmatch.fnmatchcase(suite, pattern.strip(chr(34) + chr(39))) for suite in junit),
                                "Нет обязательного набора тестов " + pattern)
                if re.search(r"(?:scope|anti_bypass)\.py\b", required[name]):
                    require(row.get("executor") == "attempt-evidence.py run-gate"
                            and row.get("attemptVerified") is True, "Не проверена попытка " + name)
                rows[name] = row
    require(set(rows) == set(required), "Пропущены обязательные гейты: " + ", ".join(sorted(set(required) - set(rows))))


def decision_subject(state):
    contract = state["contract"]
    results = {k: state[k] for k in ("controls", "baseline", "candidate", "evidence", "gates", "review")}
    if "externalEvidence" in state:
        results["externalEvidence"] = state["externalEvidence"]
    return dict(seriesId=contract["seriesId"], revision=state["candidate"]["revision"],
                resultsSha256=sha(canonical(results).encode("utf8")),
                sourceSha256=contract["sourceTextRef"]["sha256"], task=contract["task"],
                claims=[dict(id=c["id"], expected=c["expected"], status=c["status"]) for c in contract["claims"]])


def decision_reason(subject):
    return " · ".join([subject["seriesId"], subject["revision"], subject["task"]] +
                      [c["id"] + " " + c["status"] + " — " + c["expected"] for c in subject["claims"]])


def verify_decision(state, root):
    decision = state["decision"]
    subject = decision_subject(state)
    record = load(root / decision["path"])
    require(decision.get("subject") == subject and decision["reason"] == decision_reason(subject)
            and all(record.get(key) == decision[key] for key in ("revision", "reason", "subject"))
            and record.get("approved") is True, "Решение не соответствует задаче и результатам проверки")


def review_incidents(state):
    events = []
    for cid, review in state.get("review", {}).get("claims", {}).items():
        defect = review.get("confirmedFinding", "")
        require(isinstance(defect, str), "Находка должна содержать описание и ссылку на факт")
        if defect.strip():
            events.append(dict(kind="other", detail=cid + " — " + defect.strip()))
    return events


def check_finding_facts(state, facts):
    for event in review_incidents(state):
        detail = event["detail"].split(" — ", 1)[1]
        require(any(ref["path"] in detail.split() for ref in facts),
                "Находка без ссылки на проверенный факт " + event["detail"])


def review_findings(review, slug):
    items = []
    claims = review.get("claims", {}) if isinstance(review, dict) else {}
    if not isinstance(claims, dict):
        return items
    for cid, claim in claims.items():
        if not isinstance(claim, dict):
            continue
        defect = claim.get("confirmedFinding", "")
        require(isinstance(defect, str), "Находка должна содержать описание и ссылку на факт")
        if defect.strip():
            items.append(dict(slug=slug, claim=cid, detail=defect.strip()))
    return items


def history_reviews(folder):
    history = Path(folder) / "history"
    if not history.is_dir() or history.is_symlink():
        return []
    reviews = []
    for path in sorted(history.glob("*.json")):
        if path.name.startswith("transition-") or path.is_symlink():
            continue
        snapshot = load(path)
        if isinstance(snapshot, dict) and "review" in snapshot:
            reviews.append(snapshot["review"])
    return reviews


def series_base(root, archive=None):
    if archive is not None:
        return Path(archive)
    packed = Path(root) / "series"
    if packed.is_dir() and not packed.is_symlink():
        return packed
    return Path(root).parent


def series_findings(state, root, archive=None):
    """Собери подтверждённые находки серии из прошлых витков и сохранённой истории."""
    found, seen = [], set()

    def add(items):
        for item in items:
            if item["detail"] not in seen:
                seen.add(item["detail"])
                found.append(item)

    base = series_base(root, archive)
    for item in state.get("previousRuns") or []:
        slug = item["slug"]
        folder = base / slug
        record = folder / "state.json"
        if record.is_file() and not record.is_symlink():
            prior = load(record)
            add(review_findings(prior.get("review"), slug))
            if base != Path(root).parent:
                for finding in prior.get("historyFindings", []):
                    add([dict(slug=slug, claim=finding["claim"], detail=finding["detail"])])
            for review in history_reviews(folder):
                add(review_findings(review, slug))
    current = Path(root).name
    add(review_findings(state.get("review"), current))
    for review in history_reviews(root):
        add(review_findings(review, current))
    return found


def series_prior_incidents(state, root, archive=None):
    current = {event["detail"].split(" — ", 1)[-1] for event in review_incidents(state)}
    events = []
    for item in series_findings(state, root, archive):
        if item["detail"] in current and item["slug"] == Path(root).name:
            continue
        if item["detail"] in current:
            continue
        events.append(dict(kind="other",
                           detail=item["slug"] + "/" + item["claim"] + " — " + item["detail"]))
    return events


def check_series_findings(state, root, facts, text, archive=None):
    check_finding_facts(state, facts)
    current = {event["detail"].split(" — ", 1)[-1] for event in review_incidents(state)}
    for item in series_findings(state, root, archive):
        if item["detail"] in current:
            continue
        require(item["detail"] in text, "Пропущена находка серии " + item["detail"])
        words = item["detail"].split()
        bound = any(ref["path"] in words for ref in facts)
        if not bound:
            source = None
            for folder in (series_base(root, archive) / item["slug"], Path(root)):
                for word in words:
                    candidate = folder / word
                    if candidate.is_file() and not candidate.is_symlink():
                        source = digest(candidate)
                        break
                if source:
                    break
            bound = source is not None and any(ref["sha256"] == source for ref in facts)
        require(bound, "Находка без ссылки на проверенный факт " + item["detail"])


SETUP_ORIGINS = {"precondition", "product"}
SETUP_CHECKS = {"create-via-entry", "preserve-on-update", "reject-partial"}


def check_integration_setup(claim, plan):
    """План интеграции отделяет допустимые предусловия от данных, которые создаёт продукт."""
    if "entryPoint" not in claim:
        return
    setup = plan.get("setup") if isinstance(plan, dict) else None
    cid = claim["id"]
    require(isinstance(setup, dict), "Нет происхождения данных интеграции " + cid)
    require(isinstance(setup.get("initialState"), str) and setup["initialState"].strip(),
            "Нет состояния системы до пользовательского действия " + cid)
    sources = setup.get("sources")
    require(isinstance(sources, list) and sources, "Нет источников обязательных данных " + cid)
    origins = {}
    for row in sources:
        require(isinstance(row, dict) and isinstance(row.get("name"), str) and row["name"].strip()
                and row.get("origin") in SETUP_ORIGINS,
                "Неверный источник данных " + cid)
        name = row["name"].strip()
        require(name not in origins, "Повтор источника данных " + cid)
        origins[name] = row["origin"]
    product = [name for name, origin in origins.items() if origin == "product"]
    required = setup.get("productCreates", product)
    require(isinstance(required, list) and all(isinstance(name, str) and name.strip() for name in required)
            and len(required) == len(set(required)), "Неверный список данных продукта " + cid)
    for name in required:
        require(name in origins, "Обязательные данные продукта не названы в источниках " + cid)
        require(origins[name] == "product",
                "Подготовка подменяет обязательный шаг продукта: " + name)
    checks = setup.get("checks", ["create-via-entry"] if product else [])
    require(isinstance(checks, list) and checks == list(dict.fromkeys(checks))
            and set(checks) <= SETUP_CHECKS, "Неверные проверки интеграции " + cid)
    if product:
        require("create-via-entry" in checks,
                "Нет проверки создания данных через штатный вход " + cid)
    return setup


def check_setup_observation(claim, setup, actual):
    cid = claim["id"]
    require(isinstance(actual, dict), "Нет наблюдения интеграции " + cid)
    checks = setup.get("checks", ["create-via-entry"]
                       if any(row.get("origin") == "product" for row in setup.get("sources", [])
                              if isinstance(row, dict)) else [])
    if "create-via-entry" in checks:
        require(actual.get("createdVia") == claim.get("entryPoint"),
                "Данные не созданы через штатный вход " + cid)
    if "preserve-on-update" in checks:
        preserved = actual.get("preserved")
        require(preserved is True or (isinstance(preserved, dict) and preserved),
                "Не подтверждено сохранение прежних данных " + cid)
    if "reject-partial" in checks:
        require(actual.get("partialWrite") is False,
                "Не подтверждён отказ без частичной записи " + cid)


def verify_observation(claim, channel, value):
    actual = value.get("actual")
    if "expectedMeasured" in claim:
        examples = claim["expectedMeasured"]
        require(isinstance(examples, dict) and set(examples) == {"open", "hidden"}, "Нет обоих эталонов")
        expected = examples[channel]
        measured = actual.get("measured") if isinstance(actual, dict) else None
        require(isinstance(expected, dict) and expected and isinstance(measured, dict)
                and all(k in measured and canonical(measured[k]) == canonical(v) for k, v in expected.items()),
                "Измерения расходятся с числовым примером " + claim["id"])
    if "entryPoint" in claim:
        require(isinstance(claim["entryPoint"], str) and claim["entryPoint"].strip()
                and isinstance(actual, dict) and actual.get("entryPoint") == claim["entryPoint"]
                and isinstance(actual.get("effect"), dict) and actual["effect"],
                "Нет наблюдаемого эффекта штатного вызова " + claim["id"])
        setup = claim.get("setup")
        if isinstance(setup, dict):
            check_setup_observation(claim, setup, actual)


def check_application_receipt(state, root):
    """Сверяет revision и appliedRevision квитанции применения с кандидатом."""
    if archive_version(state) not in CURRENT_CONTRACTS:
        return
    result = state.get("application")
    require(isinstance(result, dict) and result.get("path"), "Нет квитанции применения")
    receipt = load(root / result["path"])
    require(isinstance(receipt, dict), "Квитанция применения должна быть объектом JSON")
    rev = state["candidate"]["revision"]
    if "revision" not in receipt:
        require(False, "В квитанции применения нет поля revision")
    require(receipt.get("revision") == rev,
            "Конфликт SHA: revision квитанции не совпадает с candidate.revision")
    if "appliedRevision" not in receipt:
        require(False, "В квитанции применения нет поля appliedRevision")
    require(receipt.get("appliedRevision") == rev,
            "Конфликт SHA: appliedRevision квитанции не совпадает с candidate.revision")


def process_incidents(state, root, archive=None):
    if archive_version(state) not in CURRENT_CONTRACTS:
        return []
    check_application_receipt(state, root)
    application = load(root / state["application"]["path"])
    events = review_incidents(state)
    events.extend(series_prior_incidents(state, root, archive))
    if application.get("recovered"):
        events.append(dict(kind="recovery", detail="Восстановление при применении"))
    if application.get("foreignBranch"):
        events.append(dict(kind="foreign-branch", detail="Изменение чужой ветки"))
    if "mergedToLocalMain" in application:
        merged = application["mergedToLocalMain"]
        require(type(merged) is bool, "Неизвестен статус продвижения")
        expected = state["candidate"]["revision"] if merged else application.get("mainBefore")
        if not expected or application.get("mainAfter") != expected:
            events.append(dict(kind="git-mismatch", detail="Расхождение состояния целевой ветки"))
    journal = root / "incidents.jsonl"
    if journal.exists():
        require(not journal.is_symlink(), "Ссылка вместо журнала")
        events.extend(parse(line) for line in journal.read_text(encoding="utf8").splitlines())
    return events


def incident_ids(receipt, state, root, archive=None):
    events = receipt.get("incidents", [])
    require(isinstance(events, list), "Нет списка инцидентов")
    ids = set()
    for event in events:
        require(event["kind"] in ("foreign-branch", "recovery", "wrong-decision", "missing-gate",
                                  "git-mismatch", "other") and event["detail"].strip(),
                "Не описан инцидент")
        ids.add(event["causeId"])
    for entry in process_incidents(state, root, archive):
        require(any(e["kind"] == entry["kind"] and e["detail"] == entry["detail"] for e in events),
                "Пропущен инцидент " + entry["kind"])
    require(ids <= {cause["id"] for cause in receipt["causes"]}, "Инцидент без зарегистрированной причины")
    return ids


def retro_mode(summary, incidents, causes):
    full = (incidents or summary["runNumber"] > 1 or summary["solutionAttempts"] > 1
            or summary["procedureVersions"] > 1 or summary["negativeReviews"]
            or summary["environmentRetries"] or causes)
    return "full" if full else "brief"


def record_incident(root, kind, detail):
    with open(root / "incidents.jsonl", "a", encoding="utf8", opener=lambda path, flags:
            os.open(path, flags | getattr(os, "O_NOFOLLOW", 0), 0o600)) as stream:
        stream.write(json.dumps(dict(kind=kind, detail=detail), ensure_ascii=False) + "\n")


def promote(project, root, branch, expected, revision):
    """Продвигаем только свободную ветку с заранее известной базы без переключения дерева."""
    import subprocess
    def git(*args):
        p = subprocess.run(["git", *args], cwd=project, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        require(p.returncode == 0, "Git отклонил операцию " + args[0])
        return p.stdout.strip()
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/-]*", branch) and
            all(re.fullmatch("[0-9a-f]{40,64}", h) for h in (expected, revision)), "Неверная ветка или редакция")
    ref = "refs/heads/" + branch
    git("check-ref-format", ref)
    require(git("rev-parse", "HEAD") == revision and git("symbolic-ref", "HEAD") == "refs/heads/sdlc/" + root.name
            and not git("status", "--porcelain", "--untracked-files=all", "--", ".", ":(exclude).sdlc"),
            "Чужая или занятая ветка витка")
    git("merge-base", "--is-ancestor", expected, revision)
    require(git("rev-parse", ref) == expected, "Целевая ветка изменилась")
    require("branch " + ref not in git("worktree", "list", "--porcelain").splitlines(),
            "Целевая ветка занята в рабочем дереве")
    receipt = root / "promotion.json"
    with receipt.open("xb") as handle:
        record = dict(branch=branch, before=expected, after=revision, status="pending")
        handle.write(encoded(record))
        handle.flush()
        os.fsync(handle.fileno())
    # Проверяем занятость, пока Git удерживает блокировку целевой ссылки.
    try:
        with subprocess.Popen(["git", "update-ref", "--no-deref", "--stdin"], cwd=project,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            try:
                proc.stdin.write(f"start\nupdate {ref} {revision} {expected}\nprepare\n".encode("utf8"))
                proc.stdin.flush()
                require(proc.stdout.readline().decode("utf8").strip() == "start: ok"
                        and proc.stdout.readline().decode("utf8").strip() == "prepare: ok",
                        "Целевая ветка изменилась")
                require("branch " + ref not in git("worktree", "list", "--porcelain").splitlines(),
                        "Целевая ветка занята в рабочем дереве")
                proc.stdin.write(b"commit\n")
                proc.stdin.flush()
                require(proc.stdout.readline().decode("utf8").strip() == "commit: ok",
                        "Git не подтвердил продвижение")
            finally:
                proc.stdin.close()
        require(proc.returncode == 0 and git("rev-parse", ref) == revision, "Не подтверждена редакция после продвижения")
        record["status"] = "promoted"
    except (ValueError, OSError):
        record["status"] = "unconfirmed"
        raise
    finally:
        record["recordedAt"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as tmp:
            tmp.write(encoded(record))
        os.replace(tmp.name, receipt)
    return record


def completion(state, root, register=False, *, historical=False, legacy_archive=False, archive=None):
    """Фиксируем отчёт той же редакции. Проверка сама ничего не публикует."""
    validate(state, root, historical=historical, archive=archive)
    verified_chain(state, root, historical=historical, archive=archive)
    if not historical and archive_version(state) in CURRENT_CONTRACTS:
        require(state["contract"]["projectGates"] == project_gates(root), "Изменён проектный минимум")
    summary = series_summary(state, root, archive=archive)
    if historical:
        require(not register, "Историческая проверка не регистрирует завершение")
    else:
        verify_series_head(state, root)
    require(root.parent.name == ".sdlc", "Для завершения нужен каталог витка в .sdlc")
    project = root.parent.parent
    revision = state["candidate"]["revision"]
    if historical:
        require(revision and state["step"] == "applied", "Нет применённой редакции")
    elif re.fullmatch(r"[a-f0-9]{40}", revision):
        import subprocess
        def git(*args):
            result = subprocess.run(["git", *args], cwd=project, capture_output=True, text=True,
                                    encoding="utf-8", errors="replace")
            require(result.returncode == 0, "Не удалось подтвердить редакцию Git")
            return result.stdout.strip()
        require(git("rev-parse","HEAD") == revision, "После применения изменена редакция Git")
        require_git_applied_tree(project, root, git)
    else:
        require_snapshot_applied_tree(project, root, revision)
    require(not (root / "retro.json").is_symlink(), "Ссылка вместо квитанции")
    receipt = load(root / "retro.json")
    report = root / "retro-a3.md"
    require(state["step"] == "applied" and receipt["revision"] == state["candidate"]["revision"]
            and receipt["stateSha256"] == digest(root / "state.json")
            and report.is_file() and not report.is_symlink() and receipt["reportSha256"] == digest(report),
            "Нет ретро применённой редакции")
    require(receipt["methodologist"].strip() and receipt["methodologist"].strip() != state["contract"]["author"].strip()
            and receipt["contextId"].strip() and receipt["acceptanceDisputed"] is False,
            "Приёмка оспорена или отсутствует методолог")
    require(receipt["series"] == summary, "В ретро не учтены события серии")
    text = report.read_text(encoding="utf8")
    require("Редакция: " + receipt["revision"] in text.splitlines(), "Чужая редакция ретро")
    causes = receipt["causes"]
    require(isinstance(causes, list), "Нет списка причин")
    incidents = incident_ids(receipt, state, root, archive)
    mode = receipt["mode"]
    require(mode in ("brief", "full") and (mode == "full" or retro_mode(summary, incidents, causes) == "brief"),
            "Требуется полное ретро")
    if mode == "brief" and archive_version(state) in ("2.1",) + CURRENT_CONTRACTS:
        require(len(text.split()) <= 400, "Краткое ретро превышает 400 слов")
    if mode == "full":
        check_retro(state, root)
    for title in (RETRO_HEADINGS if mode == "full" else ("Сводка", "Проверка")):
        section = re.search(r"^## " + title + r"[^\n]*\n((?:(?!^## ).)*)", text, re.M | re.S)
        require(section and section[1].strip() and "‹" not in section[1], "Пустой раздел ретро " + title)
    def fact(ref):
        path = root / ref["path"]
        require(not Path(ref["path"]).is_absolute() and path.resolve().is_relative_to(root.resolve())
                and path.is_file() and not path.is_symlink() and digest(path) == ref["sha256"]
                and ref["path"] in text, "Не подтверждён факт ретро")
    primary = []
    collect_refs(state, primary)
    require(any(ref["path"] == origin["path"] and ref["sha256"] == origin["sha256"]
                for ref in receipt["facts"] for origin in primary), "Нет первичных свидетельств ретро")
    for ref in receipt["facts"]:
        fact(ref)
    check_portable_text(state, root)
    if archive_version(state) in CURRENT_CONTRACTS:
        check_series_findings(state, root, receipt["facts"], text, archive)
    for rejection in summary["negativeReviews"]:
        require(rejection in text, "Пропущено отрицательное ревью " + rejection)
    if not legacy_archive:
        mentioned = set(re.findall(r"(?<![\w-])RC-[0-9]{3,}(?!\w)", text))
        require(mentioned == {cause["id"] for cause in causes},
                "Ссылки RC в A3 расходятся с retro.json.causes")
    registry = root.parent / "root-causes.json"
    require(not registry.is_symlink(), "Неверный реестр")
    data = load(registry) if registry.exists() else {}
    def normalized(description):
        return " ".join(description.casefold().split()).rstrip(".")
    seen = set()
    for cause in causes:
        key = cause["id"]
        require(re.fullmatch(r"RC-[0-9]{3,}", key) and key not in seen and key in text
                and cause["description"].strip(), "Недостоверный ID причины")
        seen.add(key)
        require(cause.get("status", "open") == "open" or
                (cause["status"] == "transferred" and "transfer" in cause), "Нет подтверждения переноса")
        item = data.setdefault(key, dict(description=cause["description"], runs={}, status="open"))
        require(item["description"] == cause["description"], "Изменено значение ID причины")
        require(not any(k != key and normalized(v["description"]) == normalized(cause["description"]) for k, v in data.items()),
                "Повтор причины под новым ID")
        if item.get("status") == "transferred" and root.name not in item["runs"] and "transfer" not in cause:
            item.setdefault("pastTransfers", []).append(
                dict(run=item.pop("transferRun", None), evidence=item.pop("transfer", None)))
            item["status"] = "open"
        if "transfer" in cause:
            for field in ("diff", "verification", "decision"):
                fact(cause["transfer"][field])
            require(len({cause["transfer"][f]["sha256"] for f in ("diff", "verification", "decision")}) == 3,
                    "Повтор одного свидетельства переноса")
            decision = load(root / cause["transfer"]["decision"]["path"])
            verification = load(root / cause["transfer"]["verification"]["path"])
            require(decision.get("approved") is True and decision.get("causeId") == key
                    and verification.get("passed") is True and verification.get("causeId") == key
                    and verification.get("seriesId") and verification["seriesId"] != summary["seriesId"],
                    "Не подтверждено решение или проверка на другой серии")
            item.update(status="transferred", transfer=cause["transfer"], transferRun=root.name)
        item["runs"].setdefault(root.name, datetime.date.today().isoformat())
        dates = item["runs"].values()
        item.update(firstSeen=min(dates), lastSeen=max(dates), count=len(dates), recurring=len(dates) > 1)
    if register:
        # Не регистрируем уроки, пока автономная копия не восстановлена и не проверена.
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "evidence.zip"
            export_archive(state, root, archive)
            restored = restore_archive(archive, Path(tmp) / ".sdlc" / root.name)
            require(restored["candidate"]["revision"] == revision, "Чужая редакция архива")
            with tempfile.NamedTemporaryFile(dir=root, delete=False) as copy:
                copy.write(archive.read_bytes())
            os.replace(copy.name, root / "history-export.zip")
    if register and causes:
        with tempfile.NamedTemporaryFile(dir=root.parent, delete=False) as tmp:
            tmp.write(encoded(data))
        os.replace(tmp.name, registry)
    return summary


def check_history_links(state, root, *, replay=False, historical=False, archive=None):
    """От последней записи до контракта, включая возвраты и все отклонённые ревью."""
    check_history(root)
    history = root / "history"
    links = {}
    snapshots = set()
    for path in history.glob("*.json"):
        require(not path.is_symlink(), "Ссылка в истории")
        if not path.name.startswith("transition-"):
            snapshots.add(path.stem)
            continue
        row = load(path)
        key = path.stem.removeprefix("transition-")
        require(re.fullmatch(r"[a-f0-9]{64}", key) and row.get("inputs") and row["inputs"] not in links,
                "Повтор или подмена перехода")
        links[row["inputs"]] = (key, row)
    current = state
    head = digest(root / "state.json")
    while head in links:
        previous, row = links.pop(head)
        require(previous in snapshots, "Отсутствует состояние перехода")
        snapshots.remove(previous)
        old = load(history / (previous + ".json"))
        require((row["from"],row["to"]) == (old["step"],current["step"]), "Нарушена история шагов")
        if replay:
            transition(old, current, root, historical=historical, replay=True, archive=archive)
        else:
            reason = (current["procedureRevisions"][-1]["reason"] if current["step"] == "evidencePlan"
                      and old["step"] != "contract" and current.get("procedureRevisions") else "advance")
            require(row.get("reason") == reason, "Изменена причина перехода в истории серии")
            require(old["budget"]["limit"] == current["budget"]["limit"]
                    and old["budget"].get("increase") == current["budget"].get("increase")
                    and old["previousRuns"] == current["previousRuns"]
                    and old["contract"]["seriesId"] == current["contract"]["seriesId"]
                    and old["contract"]["sourceTextRef"] == current["contract"]["sourceTextRef"]
                    and old["attempts"] == current["attempts"][:len(old["attempts"])],
                    "Изменены границы или расход в истории серии")
        current, head = old, previous
    require(not snapshots and not links and current["step"] == "contract", "Не подтверждена история от контракта")


def verified_chain(state, root, *, historical=False, archive=None):
    check_history_links(state, root, replay=True, historical=historical, archive=archive)


def check_baseline_regression(contract):
    created = contract.get("create") or []
    require(isinstance(created, list), "Неверный список create")
    for kind in ("regression", "compatibility"):
        for row in contract.get(kind, []):
            name = str(row.get("name") or "").strip()
            command = str(row.get("command") or "").strip()
            for path in created:
                require(isinstance(path, str) and path.strip() and path not in command,
                        "Проверка «" + name + "» ссылается на путь из create: " + str(path)
                        + "; класс «не применимо к базе»")
    results = contract.get("baselineChecks")
    if results is None:
        return
    require(isinstance(results, list) and results, "Нет результатов базы для regression и compatibility")
    for row in results:
        require(isinstance(row, dict), "Неверная запись результата базы")
        kind = row.get("kind")
        name = str(row.get("name") or "").strip()
        command = str(row.get("command") or "").strip()
        require(kind in ("regression", "compatibility") and name and command, "Неполная запись результата базы")
        status = row.get("status")
        if status in ("not-applicable", "не применимо к базе") or row.get("applicable") is False:
            require(False, "Проверка «" + name + "» не применима к базе")
        exit_code = row.get("exitCode")
        require(type(exit_code) is int, "Нет кода возврата базы для «" + name + "»")
        require(exit_code == 0 and row.get("passed") is not False,
                "Проверка «" + name + "» не прошла на базе")


def validate(state, root, *, archive=None, historical=False, stored_plan=False, replay=False):
    require(state.get("schema_version") == VERSION, "Неизвестная версия состояния")
    step = STEPS.index(state["step"])
    require(isinstance(state["attempts"], list) and type(state["budget"]["limit"]) is int,
            "Нужны список попыток и целый лимит")
    contract = state["contract"]
    require(contract["author"].strip() and isinstance(contract["allowed"], list)
            and isinstance(contract["protected"], list), "Нет автора или списка путей")
    if STEPS.index(state["step"]) >= 5 and any(
            key in contract for key in ("coverage", "protectedChecks", "regression", "compatibility", "independence")):
        require(contract.get("verificationProfile") == "independent-v1", "Нет профиля independent-v1")
    require(contract.get("contractVersion", "unversioned") in ("unversioned", "2.1") + CURRENT_CONTRACTS, "Неизвестная версия контракта")
    strict = contract.get("contractVersion") in CURRENT_CONTRACTS
    v23 = contract.get("contractVersion") in ("2.3", "2.4")
    v24 = contract.get("contractVersion") == "2.4"
    if strict:
        require("sourceTextRef" in contract and "seriesId" in contract and isinstance(contract.get("projectGates"), dict),
                "Нет источника, серии или проектных гейтов")
    claims = contract["claims"]
    ids = {c["id"] for c in claims}
    require(ids and len(ids) == len(claims) and all(isinstance(i, str) and i.strip() for i in ids),
            "Нужны уникальные идентификаторы")
    require(contract["task"].strip() and all(c["expected"].strip() and c["status"] in STATUS for c in claims),
            "Проверь задачу и требования")
    by_id = {c["id"]: c for c in claims}
    for c in claims:
        require(all(isinstance(c.get(k), str) and c[k].strip() for k in ("observationInterface", "action")),
                "Укажите интерфейс и действие для " + c["id"])
        if v24 and not historical and "entryPoint" in c:
            check_integration_setup(c, {"setup": c.get("setup")})
    deps = contract.get("dependencies", [])
    require(isinstance(deps, list) and len(deps) <= 16, "Неверный список зависимостей")
    dep_ids = set()
    for dep in deps:
        require(isinstance(dep, dict) and isinstance(dep.get("id"), str) and isinstance(dep.get("type"), str)
                and isinstance(dep.get("version"), str), "Неполное объявление зависимости")
        version = dep["version"]
        require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", dep["id"]) is not None
                and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", dep["type"]) is not None
                and dep["id"] not in dep_ids, "Неверный или повторный идентификатор зависимости")
        dep_ids.add(dep["id"])
        require(0 < len(version) <= 128 and version.strip() == version and " " not in version
                and not any(ch.isspace() or ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in version)
                and version.lower() != "latest" and not version.lower().endswith(":latest") and version != "*",
                "Версия зависимости не закреплена")
        if "port" in dep:
            require(type(dep["port"]) is int and 1 <= dep["port"] <= 65535, "Неверный порт зависимости")
        for field in ("readiness", "cleanup"):
            if field in dep:
                require(isinstance(dep[field], str) and dep[field].strip() and len(dep[field]) <= 500, "Пустое описание зависимости")
    if contract.get("verificationProfile") == "independent-v1":
        independence = contract.get("independence")
        require(isinstance(independence, dict), "Нет уровней независимости")
        require(independence.get("profile") in ("interactive", "isolated"), "Неизвестный профиль независимости")
        require(independence.get("externalValidation") in ("pending", "passed", "local-analog"),
                "Неверный статус внешней валидации")
        levels = independence.get("levels")
        require(isinstance(levels, dict) and set(levels) >= {"open", "additional", "hidden"},
                "Нет уровней open, additional и hidden")
        for name in ("open", "additional", "hidden"):
            level = levels[name]
            require(isinstance(level, dict) and all(isinstance(level.get(k), str) and str(level.get(k)).strip()
                    for k in ("context", "model", "isolation"))
                    and level.get("inputAccess") in ("author", "reviewer", "host")
                    and type(level.get("oracleIndependent")) is bool
                    and level.get("hostCheck") in ("none", "local-analog", "external-stand"),
                    "Неполное описание уровня " + name)
        require(levels["hidden"]["inputAccess"] != "author", "Сценарий доступен автору и не является скрытым")
        if levels["hidden"]["hostCheck"] == "local-analog" or independence.get("externalValidation") == "local-analog":
            require(independence.get("externalStand") is not True,
                    "Локальный аналог нельзя выдавать за внешний стенд")
        if contract.get("contractVersion") in ("2.1",) + CURRENT_CONTRACTS and independence.get("externalStand") is True:
            hidden = levels["hidden"]
            require(hidden["hostCheck"] == "external-stand" and hidden["inputAccess"] == "host"
                    and hidden["oracleIndependent"] and hidden["context"] != levels["open"]["context"],
                    "Скрытый набор внешнего стенда должен оставаться у независимого исполнителя")
        if independence.get("externalValidation") == "pending" and STEPS.index(state["step"]) >= STEPS.index("verified"):
            require(False, "Внешняя валидация ещё pending")
    allowed = set(contract["allowed"])
    require(not allowed.intersection(contract["protected"]), "Конфликт области записи")
    for path in allowed:
        require(path and all(x not in ("", ".", "..") for x in path.split("/")) and not Path(path).is_absolute() and ".." not in Path(path).parts and "\\" not in path
                and ":" not in path and path.split("/")[0] not in (".git", ".sdlc"), "Недопустимый путь")
    attempts = state["attempts"]
    require(0 < state["budget"]["limit"] and len(attempts) <= state["budget"]["limit"], "Исчерпан бюджет")
    for attempt in attempts:
        require(isinstance(attempt, dict), "Попытка должна быть объектом")
        require(isinstance(attempt.get("inputs"), str) and attempt["inputs"].strip(),
                "Поле попытки inputs должно быть непустой строкой")
        require(isinstance(attempt.get("hypothesis"), str) and attempt["hypothesis"].strip(),
                "Поле попытки hypothesis должно быть непустой строкой")
        require(isinstance(attempt.get("revision"), str) and attempt["revision"].strip(),
                "Поле попытки revision должно быть непустой строкой")
    require(len({(a["inputs"], a["hypothesis"].strip()) for a in attempts}) == len(attempts),
            "Повтор гипотезы без изменения входов")
    require(len({(a["inputs"], a["revision"]) for a in attempts}) == len(attempts),
            "Повтор редакции кандидата без изменения входов")

    def evidence(ref, revision=None):
        path = (root / ref["path"]).resolve()
        require(not Path(ref["path"]).is_absolute() and path.is_relative_to(root.resolve()) and path.is_file() and digest(path) == ref["sha256"],
                "Недостоверное свидетельство")
        if revision is not None:
            require(ref["revision"] == revision, "Чужая редакция")

    if "externalEvidence" in state:
        ref = state["externalEvidence"]
        require(step >= STEPS.index("verified")
                and contract.get("independence", {}).get("externalValidation") == "passed"
                and isinstance(ref, dict) and ref.get("passed") is True
                and all(_nonblank(ref.get(key)) for key in ("path", "sha256", "revision")),
                "Некорректное внешнее свидетельство")
        revision = state["candidate"]["revision"]
        evidence(ref, revision)
        receipt = load(root / ref["path"])
        require(isinstance(receipt, dict) and receipt.get("revision") == revision
                and receipt.get("passed") is True and _nonblank(receipt.get("executor"))
                and receipt["executor"].strip().casefold() != contract["author"].strip().casefold(),
                "Внешнее свидетельство не подтверждает кандидата")
    if strict:
        check_hidden(contract, root, external_confirmed="externalEvidence" in state)
    if "sourceTextRef" in contract:
        source_contract(contract, root)
        series_summary(state, root, archive=archive)
    if contract.get("verificationProfile") == "independent-v1":
        coverage = contract.get("coverage", {})
        task = contract["task"]
        require(set(coverage) == ids and all(isinstance(lines, list) and lines and all(
            isinstance(s, str) and s.strip() and s in task for s in lines)
            for lines in coverage.values()), "Неполное покрытие задачи")
        fragments = [s.strip() for lines in coverage.values() for s in lines]
        sentences = [part.strip() for part in re.split(r"(?<=[.!?])\s+", task.strip()) if part.strip()]
        require(not (len(sentences) > 1 and "sourceTextRef" not in contract and any(item == task.strip() for item in fragments)),
                "Цитирование всей задачи не считается покрытием")
        uncovered = contract.get("uncovered", [])
        require(isinstance(uncovered, list) and all(isinstance(s, str) and s.strip() and s in task for s in uncovered),
                "Неверный список непокрытых требований")
        mapped = fragments + [s.strip() for s in uncovered]
        if "sourceTextRef" not in contract:
            # Отмечаем диапазоны на исходном тексте, чтобы пересекающиеся цитаты не портили друг друга.
            covered = bytearray(len(task))
            for fragment in set(mapped):
                for match in re.finditer(re.escape(fragment), task):
                    covered[match.start():match.end()] = bytes([1]) * len(fragment)
            require(all(mark or not char.isalnum() for char, mark in zip(task, covered)),
                    "Есть требования или инварианты вне покрытия")
        persistence = contract.get("persistence")
        if persistence is not None:
            require(isinstance(persistence, dict) and all(isinstance(persistence.get(k), str) and persistence[k].strip()
                    for k in ("model", "codec", "roundTrip")), "Неполное объявление персистентности")
            allowed_paths = set(contract.get("allowed", []))
            snapshot = allowed_paths | set(contract.get("files", [])) | set(contract.get("protectedChecks", []))
            require(persistence["model"] in snapshot and persistence["codec"] in snapshot, "Сериализатор вне снимка")
            if persistence["model"] in allowed_paths:
                require(persistence["codec"] in allowed_paths, "Сериализатор вне разрешённой правки")
            commands = [g.get("command") for kind in ("regression", "compatibility") for g in contract.get(kind, [])]
            require(persistence["roundTrip"] in commands, "Нет проверки round-trip")
        checks = contract.get("protectedChecks")
        require(isinstance(checks, list) and checks and set(checks) <= set(contract["protected"]),
                "Нет защищённых проверок")
        commands = [row["command"].strip() for kind in ("regression", "compatibility") for row in contract[kind]]
        require(all(contract[k] for k in ("regression", "compatibility")) and len(commands) == len(set(commands))
                and all(cmd and "/opt/proof/check" not in cmd for cmd in commands), "Повтор или отсутствие проверки")
        check_baseline_regression(contract)
        entries = contract.get("entryPoints")
        if entries is not None:
            snapshot = set(contract.get("allowed", [])) | set(contract.get("files", [])) | set(contract.get("protectedChecks", []))
            require(isinstance(entries, list) and entries and all(isinstance(path, str) and path.strip() for path in entries)
                    and len(entries) == len(set(entries)) and set(entries) <= snapshot,
                    "Точки входа вне снимка")
        created = contract.get("create")
        if created is not None:
            require(isinstance(created, list) and all(isinstance(path, str) and path.strip() for path in created)
                    and len(created) == len(set(created)) and set(created) <= set(contract.get("allowed", [])),
                    "create вне области записи")
        required = contract.get("requiredWritable")
        if required is not None:
            protected_checks = set(contract.get("protectedChecks", []))
            require(isinstance(required, list) and required
                    and all(isinstance(path, str) and path.strip() for path in required)
                    and len(required) == len(set(required))
                    and set(required) <= set(contract.get("allowed", []))
                    and not set(required).intersection(protected_checks),
                    "requiredWritable вне области записи")
            if STEPS.index(state["step"]) >= STEPS.index("candidate"):
                require(set(required) <= set(state.get("candidate", {}).get("paths") or []),
                        "Обязательные файлы контракта не изменены: "
                        + ", ".join(sorted(set(required) - set(state.get("candidate", {}).get("paths") or []))))
    validate_optional_common(contract)
    if v23:
        validate_v23_contract(contract, ids)
    samples = {}
    def observe(cid, channel, value, revision, passed):
        claim = by_id[cid]
        require(value.get("interface") == claim["observationInterface"] and value.get("action") == claim["action"]
                and value.get("expected") == claim["expected"], "Не подтверждён интерфейс, действие или результат " + cid)
        require(value.get("scenario") == channel and value.get("revision") == revision and revision
                and value.get("actual") is not None and type(passed) is bool and value.get("passed") is passed,
                "Нет наблюдения сценария или версии " + cid)
        inputs = value.get("inputs")
        require(isinstance(inputs, dict) and inputs, "Нет входов " + cid)
        actual_inputs = {k:v for k,v in inputs.items() if k not in ("id","scenario","scenarioId","channel")}
        require(actual_inputs and samples.setdefault((cid, channel), canonical(actual_inputs)) == canonical(actual_inputs),
                "Входы отличаются от контрольных " + cid)
        if channel == "hidden":
            if strict and levels["hidden"]["classification"] == "hidden":
                require(set(inputs) == {"inputSha256"} and inputs["inputSha256"] ==
                        levels["hidden"]["receipt"]["inputSha256"], "Скрытые данные вне хоста или чужой набор")
            require(samples[(cid,"open")] != canonical(actual_inputs), "Повтор открытого сценария " + cid)

    if step >= 1:
        require(set(state["evidencePlan"]) == ids and all(p["procedure"].strip() for p in state["evidencePlan"].values()),
                "Неполный план доказательств")
        if step == 1 and not historical and strict and not stored_plan:
            errors = []
            for cid, plan in state["evidencePlan"].items():
                try:
                    check_point(plan, cid)
                    if v24 and "entryPoint" in by_id[cid]:
                        check_integration_setup(by_id[cid], plan)
                        require(plan.get("setup") == by_id[cid].get("setup"),
                                "План интеграции расходится с контрактом " + cid)
                except ValueError as error:
                    errors.append(str(error))
            require(not errors, "\n".join(errors))
    if step >= 2:
        require(set(state["controls"]) == ids, "Неполные контроли")
        for cid, pair in state["controls"].items():
            if is_deferred_control(pair):
                validate_deferred_control(pair, cid, contract, step, historical=historical or stored_plan)
                if contract.get("contractVersion") == "2.4" and step >= STEPS.index("candidate"):
                    require(by_id[cid]["status"] in ("UNVERIFIED", "REFUTED", "INCONCLUSIVE"),
                            "Нельзя отложить контроль для " + by_id[cid]["status"] + " " + cid)
                continue
            require(isinstance(pair, dict) and "good" in pair and "bad" in pair, "Нужны good и bad контроли")
            if "deferred" in pair:
                require(step >= STEPS.index("checks") and is_deferred_control(pair["deferred"]),
                        "Нет исходного отложенного контроля " + cid)
                validate_deferred_control(pair["deferred"], cid, contract, STEPS.index("candidate"))
            for kind in ("good", "bad"):
                if step >= STEPS.index("checks") and contract.get("contractVersion") == "2.4":
                    require(isinstance(pair[kind], dict)
                            and pair[kind].get("revision") == state.get("candidate", {}).get("revision"),
                            "После candidate контроль " + kind + " должен проверять редакцию кандидата " + cid)
                evidence(pair[kind])
                control = load(root / pair[kind]["path"])
                for channel in ("open", "hidden"):
                    observe(cid, channel, control[channel], pair[kind]["revision"], kind == "good")
                    if "sourceTextRef" in contract or "testsExpected" in control[channel]:
                        check_control(control[channel], cid, kind == "good", state["evidencePlan"][cid])
                    if contract.get("verificationProfile") == "independent-v1":
                        check_control_run(control[channel], cid, kind == "good")
                require(pair[kind]["passed"] is (kind == "good"), "Контроль не различает дефект")
            require(pair["good"]["sha256"] != pair["bad"]["sha256"], "Контроли совпали")
        if step >= 5:
            require(not any(is_deferred_control(pair) for pair in state["controls"].values()),
                    "Deferred control не разрешает acceptance")
    if step >= 3:
        base = state["baseline"]
        require(set(base["results"]) == ids and base["revision"].strip(), "Неполная база")
        for cid, ref in base["results"].items():
            evidence(ref, base["revision"])
            record = load(root / ref["path"])
            observe(cid, "open", record["openObservation"], base["revision"], record["open"])
            if "hidden" in record:
                observe(cid, "hidden", record["hiddenObservation"], base["revision"], record["hidden"])
            require(ref["passed"] is (record["open"] and record.get("hidden", False)), "Нет подтверждения базы " + cid)
            if is_deferred_control(state["controls"][cid]):
                reject_deferred_reclassification(cid, ref, record)
    if step >= 4:
        rev = state["candidate"]["revision"]
        paths = set(state["candidate"]["paths"])
        require(rev.strip() and paths <= allowed, "Кандидат вне границ")
        if paths:
            require(attempts and attempts[-1]["hypothesis"].strip() and attempts[-1]["revision"] == rev
                    and rev != base["revision"], "Нет гипотезы или новой редакции")
        else:
            require(rev == base["revision"] and all(r["passed"] is True for r in base["results"].values()),
                    "База не подтверждена")
        require_git_candidate(state, root, historical=historical, replay=replay)
    if step >= 5:
        require(set(state["evidence"]) == ids, "Нет результатов")
        for cid, result in state["evidence"].items():
            for key in ("open", "hidden"):
                evidence(result[key], rev)
                value = load(root / result[key]["path"])
                observe(cid, key, value, rev, result[key]["passed"])
                if result[key]["passed"]:
                    verify_observation(by_id[cid], key, value)
                    if v23:
                        obs_entry = contract.get("observationInterfaces", {}).get(claim_iface := by_id[cid]["observationInterface"])
                        if isinstance(obs_entry, dict) and "jsonSchema" in obs_entry:
                            schema_errors = check_schema_value(obs_entry["jsonSchema"],
                                    observation_payload(obs_entry, value), obs_entry["jsonSchema"])
                            require(not schema_errors, "Форма ответа интерфейса не соответствует схеме "
                                    + cid + ": " + (schema_errors[0] if schema_errors else claim_iface))
                if step >= 6:
                    require(result[key]["passed"] is True, "Проверка не пройдена")
        require(set(state["gates"]) >= {"scope", "secrets", "regression", "antiBypass", "project"}, "Нет гейтов")
        profile = contract.get("verificationProfile")
        require(profile in (None, "independent-v1"), "Неизвестный профиль")
        if profile:
            seen = set()
            for kind in ("regression", "compatibility"):
                ref = state["gates"].get(kind)
                require(ref, "Нет отдельного гейта " + kind)
                evidence(ref, rev)
                rows = json.loads((root / ref["path"]).read_text(encoding="utf-8"))
                require(isinstance(rows, list) and rows and all(
                    row["kind"] == kind and row["passed"] is True for row in rows), "Проверка не пройдена")
                require([row["command"] for row in rows] == [g["command"] for g in contract[kind]],
                        "Команды не совпали")
                if kind == "compatibility":
                    for gate, row in zip(contract[kind], rows):
                        if "consumer" in gate:
                            require(isinstance(gate["consumer"], str) and gate["consumer"].strip()
                                    and row.get("consumer") == gate["consumer"] and row.get("revision") == rev
                                    and str(row.get("observed", "")).strip() and row.get("observed") is not None,
                                    "Нет наблюдения на стороне потребителя")
                for row in rows:
                    cmd = row["command"].strip()
                    require(cmd and cmd not in seen and "/opt/proof/check" not in cmd, "Повтор проверки")
                    seen.add(cmd)
        for name, gate in state["gates"].items():
            evidence(gate, rev)
            require(step == 5 or gate["passed"] is True, "Гейт не пройден")
            try:
                record = load(root / gate["path"])
            except (ValueError, OSError, json.JSONDecodeError):
                record = None
            if "sourceTextRef" in contract and gate["passed"] is True:
                rows = record if isinstance(record, list) else [record]
                require(rows and all(isinstance(row, dict) and type(row.get("exitCode")) is int
                        and row["exitCode"] == 0 and row.get("status", "pass") == "pass"
                        and row.get("passed", True) is True for row in rows),
                        "Гейт " + name + " не подтверждён результатом команды")
            if isinstance(record, dict) and gate["passed"] is True:
                failed = record.get("passed") is False or record.get("status") == "fail" or (
                    type(record.get("exitCode")) is int and record["exitCode"] != 0)
                require(not failed, "Гейт " + name + " объявлен пройденным вопреки файлу результата")
        if strict and contract["projectGates"]:
            verify_required_gates(state, root)
        if v23 and (not historical or contract.get("contractVersion") == "2.4" or "exposureChecks" in state):
            validate_v23_receipts(state, root, evidence, contract, historical=historical)
    if step >= 6:
        review = state["review"]
        require(review["reviewer"].strip() and review["reviewer"] != contract["author"] and
                review["revision"] == rev and set(review["claims"]) == ids, "Неверное ревью")
        for cid, finding in review["claims"].items():
            if finding.get("approved") is True or step >= 7:
                interface = by_id[cid]["observationInterface"]
                require(interface in finding.get("reason", ""),
                        "Ревью не указало интерфейс " + cid + ": ожидается " + interface)
                for channel in ("open", "hidden"):
                    observed = load(root / state["evidence"][cid][channel]["path"])
                    require(cited(finding.get(channel + "Evidence", "null"), observed),
                            "Ревью не разобрало наблюдение " + cid + " (" + channel + "Evidence)")
        if step >= 7:
            require(all(c["status"] == "PROVEN" for c in claims) and
                    all(v["approved"] is True and v["reason"].strip() for v in review["claims"].values()),
                    "Остались открытые требования")
    if step >= 8:
        decision = state["decision"]
        require(decision["approved"] is True and decision["revision"] == rev and decision["reason"].strip(),
                "Нет одобрения владельца")
        evidence(decision, rev)
        authorization = decision.get("authorization")
        require(isinstance(authorization, dict), "Нет проверяемого источника решения владельца")
        source = authorization.get("source") or authorization.get("evidence")
        require(isinstance(source, dict) and source.get("path") and source.get("sha256"),
                "Нет проверяемого источника решения владельца")
        require(source.get("path") != decision.get("path"),
                "Источник решения не должен ссылаться на сам файл решения")
        evidence(source, rev)
        if strict:
            verify_decision(state, root)
    if step >= 9:
        result = state["application"]
        require(result["base"] == base["revision"] and result["passed"] is True, "Конфликт применения")
        evidence(result, rev)
        check_application_receipt(state, root)
    return step


def load(path):
    return parse(path.read_text(encoding="utf8"))


def cited(value, observed):
    parsed = parse(value) if isinstance(value, str) else value
    if parsed == observed.get("actual") or parsed == observed:
        return True
    if isinstance(parsed, dict) and parsed.get("actual") == observed.get("actual"):
        return "inputs" not in parsed or parsed.get("inputs") == observed.get("inputs")
    return canonical(parsed) == canonical({k: observed[k] for k in ("inputs", "actual")})


def canonical(value):
    return json.dumps(value, sort_keys=True, allow_nan=False)


def parse(text):
    def unique(pairs):
        data = dict(pairs)
        require(len(data) == len(pairs), "Повтор ключа в JSON")
        return data
    return json.loads(text, object_pairs_hook=unique)


def transition(old, state, root, *, historical=False, replay=False, archive=None):
    if replay:
        before = validate(old, root, historical=historical, stored_plan=True, replay=True, archive=archive)
        step = validate(state, root, historical=historical, stored_plan=True, replay=True, archive=archive)
    else:
        retrying_candidate = (old.get("step") in ("checks", "review")
                              and state.get("step") == "candidate")
        if retrying_candidate:
            # Сохранённый отказ относится к прежней редакции. Живой HEAD сверяется только у нового кандидата.
            before = validate(old, root, historical=historical, replay=True)
        elif old.get("step") == state.get("step") == "evidencePlan":
            before = validate(old, root, historical=historical, stored_plan=True)
        else:
            before = validate(old, root, historical=historical)
        step = validate(state, root, historical=historical)
    confirming = (old["step"] == "review" and state["step"] == "verified"
                  and old["contract"].get("independence", {}).get("externalValidation") == "pending"
                  and state["contract"].get("independence", {}).get("externalValidation") == "passed")
    if confirming:
        require("externalEvidence" in state, "Нет свидетельства внешней проверки кандидата")
    else:
        require(old.get("externalEvidence") == state.get("externalEvidence"), "Изменено внешнее свидетельство")

    def fixed(s):
        contract = dict(s["contract"])
        if confirming:
            contract["independence"] = dict(contract["independence"], externalValidation="passed")
        contract["claims"] = [{k:v for k,v in c.items() if k != "status"} for c in contract["claims"]]
        return contract
    require(state["attempts"] == old["attempts"] or len(state["attempts"]) == len(old["attempts"]) + 1,
            "Разрешена только одна новая попытка за переход")
    require(fixed(old) == fixed(state) and old["budget"]["limit"] == state["budget"]["limit"]
            and old["budget"].get("increase") == state["budget"].get("increase")
            and old["attempts"] == state["attempts"][:len(old["attempts"])], "Изменены границы или история")
    require(state.get("previousRuns") == old.get("previousRuns"), "Изменён состав серии")
    if before >= STEPS.index("controls") and step != STEPS.index("evidencePlan"):
        require(old.get("prevention") == state.get("prevention"), "Изменён независимый разбор")
    if "sourceTextRef" in state["contract"]:
        rejected = list(old.get("rejectedReviews", []))
        if before == 6 and step == 4 and any(c.get("approved") is False for c in old["review"]["claims"].values()):
            rejected.append(hashlib.sha256(canonical(old["review"]).encode("utf8")).hexdigest())
        require(state.get("rejectedReviews", []) == rejected, "Изменена история отрицательных ревью")
    if step == 1 and (before == 1 or 2 <= before <= 6):
        require(state.get("envRetries", 0) == old.get("envRetries", 0)
                and state.get("reviewCounts", {}) == old.get("reviewCounts", {}), "Сброшены счётчики")
        revise_procedure(old, state)
        return
    require(state.get("procedureRevisions", []) == old.get("procedureRevisions", []),
            "Изменена история пересмотра")
    retry = step == 4 and 5 <= before <= 6 and len(state["attempts"]) > len(old["attempts"])
    env_retry = (step == before and state["attempts"] == old["attempts"]
                 and state.get("candidate", {}).get("revision") == old.get("candidate", {}).get("revision")
                 and any(c.get("status") == "BLOCKED_ENV" for c in old["contract"]["claims"]))
    require(step == before + 1 or retry or env_retry, "Недопустимый переход")
    if "sourceTextRef" in state["contract"]:
        if not env_retry:
            require(state.get("envRetries", 0) == old.get("envRetries", 0), "Изменён счётчик среды")
        if step != 6 or env_retry:
            require(state.get("reviewCounts", {}) == old.get("reviewCounts", {}), "Изменён счётчик ревью")
    if env_retry:
        previous = old.get("envRetries", 0)
        require(type(previous) is int and previous >= 0, "Неверный счётчик повторов среды")
        require(state.get("envRetries") == previous + 1 and state["envRetries"] <= 3,
                "Превышен лимит повторов после сбоя среды")
        require(state.get("candidate") == old.get("candidate"), "Повтор среды меняет редакцию")
    for key in ("evidencePlan", "controls", "baseline", "candidate", "evidence", "gates", "review", "decision"):
        if env_retry and key in ("evidence", "gates"):
            continue
        if key == "controls" and (historical or replay) and state["contract"].get("contractVersion") in ("2.2", "2.3"):
            # В прежних архивах причина отсрочки записана на верхнем уровне.
            if retry:
                require((state.get("deferred") or {}) == (old.get("deferred") or {}),
                        "Повтор candidate сохраняет исходные deferred")
                continue
            if before == 4 and step == 5:
                saved = {}
                for cid, pair in old["controls"].items():
                    if is_deferred_control(pair):
                        saved[cid] = pair
                        require(cid in state["controls"] and not is_deferred_control(state["controls"][cid]),
                                "После candidate нужны good/bad для " + cid)
                    else:
                        require(state["controls"].get(cid) == pair, "Изменена предыдущая запись controls")
                require((state.get("deferred") or {}) == saved, "Изменена причина отложенного контроля")
                continue
        resolving_controls = (key == "controls" and before == STEPS.index("candidate")
                              and step == STEPS.index("checks")
                              and state["contract"].get("contractVersion") == "2.4")
        retrying_deferred = (key == "controls" and retry and step == STEPS.index("candidate")
                             and before >= STEPS.index("checks")
                             and any(isinstance(item, dict) and isinstance(item.get("deferred"), dict)
                                     for item in old.get("controls", {}).values()))
        if retrying_deferred:
            require(set(old[key]) == set(state[key]), "Изменён состав control claims")
            for cid, previous_control in old[key].items():
                original_deferred = previous_control.get("deferred")
                if original_deferred is not None:
                    require(state[key][cid] == original_deferred,
                            "Повтор candidate должен вернуть исходный deferred-контроль " + cid)
                else:
                    require(state[key][cid] == previous_control,
                            "Изменён ранее проверенный контроль " + cid)
        if key in old and not resolving_controls and (not retry or key in ("evidencePlan", "controls", "baseline")):
            if not retrying_deferred:
                require(old[key] == state.get(key), "Изменена предыдущая запись " + key)
        if resolving_controls:
            require(set(old[key]) == set(state[key]), "Изменён состав control claims")
            for cid, previous_control in old[key].items():
                if previous_control.get("status") == "deferred-to-candidate":
                    require(state[key][cid].get("deferred") == previous_control,
                            "Изменена причина или assertions отложенного контроля " + cid)
                else:
                    # Разрешаем обновить лишь свидетельства, полученные на другой редакции.
                    fixed_pair = dict(previous_control)
                    for kind in ("good", "bad"):
                        if previous_control[kind]["revision"] != state["candidate"]["revision"]:
                            fixed_pair[kind] = state[key][cid][kind]
                    require(state[key][cid] == fixed_pair, "Изменён ранее проверенный контроль " + cid)
    if step == 4:
        require(not any(k in state for k in ("evidence", "gates", "review", "decision", "application")),
                "Перед проверкой новой редакции удалите результаты предыдущей")
    if step != 4:
        require(state["attempts"] == old["attempts"], "Изменены попытки вне подготовки кандидата")
    if step == 6 and not env_retry:
        rev = state["candidate"]["revision"]
        counts = dict(old.get("reviewCounts") or {})
        if state.get("procedureRevisions"):
            rev += "/" + str(len(state["procedureRevisions"]) + 1)
        counts[rev] = counts.get(rev, 0) + 1
        require(counts[rev] <= 2, "Превышен лимит оценок ревью редакции")
        require(state.get("reviewCounts") == counts, "Не записан счётчик оценок ревью")


def snapshot_files(root):
    files = {}
    root = Path(root).resolve()
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(root).as_posix()
        if rel.split("/")[0] in (".git", ".sdlc"):
            continue
        files[rel] = digest(path)
    return files


TREE_COMPARE = "tree-compare.json"
APPLIED_TREE = "applied-tree.json"


def differing_paths(*maps):
    keys = set()
    for mapping in maps:
        keys.update(mapping)
    return sorted(path for path in keys if len({mapping.get(path) for mapping in maps}) > 1)


def compare_trees(source, isolated, target):
    """Сверяет исходное, изолированное и целевое деревья по полному снимку файлов."""
    source_files = snapshot_files(source)
    isolated_files = snapshot_files(isolated)
    target_files = snapshot_files(target)
    return dict(
        sourceVsIsolated=differing_paths(source_files, isolated_files),
        isolatedVsTarget=differing_paths(isolated_files, target_files),
        sourceVsTarget=differing_paths(source_files, target_files),
        targetOnly=sorted(set(target_files) - set(isolated_files)),
        missingOnTarget=sorted(set(isolated_files) - set(target_files)),
        candidateRevision=revision_of(isolated_files),
        candidateFiles=isolated_files,
        environmentFiles={path: target_files[path] for path in sorted(set(target_files) - set(isolated_files))},
    )


def live_project(root):
    root = Path(root)
    require(root.parent.name == ".sdlc", "Для сверки деревьев нужен каталог витка в .sdlc")
    return root.parent.parent


def write_tree_receipt(root, name, payload):
    """Замени запись целиком, не изменяя цель существующей ссылки."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(encoded(payload))
        os.replace(temporary, Path(root) / name)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def record_tree_compare(state, root, source, isolated):
    project = live_project(root)
    report = compare_trees(source, isolated, project)
    revision = state.get("candidate", {}).get("revision", "")
    if re.fullmatch(r"[a-f0-9]{64}", revision or ""):
        require(report["candidateRevision"] == revision,
                "Изолированное дерево не совпадает с candidate.revision")
    payload = dict(report)
    write_tree_receipt(root, TREE_COMPARE, payload)
    visible = {key: payload[key] for key in (
        "sourceVsIsolated", "isolatedVsTarget", "sourceVsTarget",
        "targetOnly", "missingOnTarget", "candidateRevision")}
    return visible


def record_applied_tree(state, root):
    """Фиксирует состав применённого дерева: файлы кандидата и ранее сверенные локальные пути."""
    if Path(root).parent.name != ".sdlc":
        return None
    project = live_project(root)
    current = snapshot_files(project)
    revision = state["candidate"]["revision"]
    compare_path = Path(root) / TREE_COMPARE
    if compare_path.is_file() and not compare_path.is_symlink():
        compare = load(compare_path)
        candidate_files = compare.get("candidateFiles") or {}
        require(isinstance(candidate_files, dict) and candidate_files,
                "Нет снимка изолированного кандидата")
        if re.fullmatch(r"[a-f0-9]{64}", revision):
            require(revision_of(candidate_files) == revision,
                    "Сверка деревьев не совпадает с candidate.revision")
        missing = [path for path, sha in candidate_files.items() if current.get(path) != sha]
        require(not missing, "До применения целевое дерево расходится с кандидатом: " + ", ".join(missing))
        previous = compare.get("environmentFiles", {})
        require(isinstance(previous, dict), "Нет перечня локальных файлов сверки")
        environment = {path: current[path] for path in sorted(set(current) - set(candidate_files))}
        drift = differing_paths(previous, environment)
        require(not drift, "После сверки изменены локальные файлы: " + ", ".join(drift[:20]))
    elif re.fullmatch(r"[a-f0-9]{64}", revision) and revision_of(current) != revision:
        extras = sorted(current)
        require(False, "До применения сравни состав деревьев: " + ", ".join(extras[:20]))
    else:
        candidate_files = current if re.fullmatch(r"[a-f0-9]{64}", revision) else {}
        environment = {}
        if re.fullmatch(r"[a-f0-9]{40}", revision):
            candidate_files = {}
            environment = current
    payload = dict(revision=revision, candidateFiles=candidate_files, environmentFiles=environment)
    write_tree_receipt(root, APPLIED_TREE, payload)
    return payload


def load_applied_tree(root):
    path = Path(root) / APPLIED_TREE
    if not path.is_file() or path.is_symlink():
        return None
    return load(path)


def require_snapshot_applied_tree(project, root, revision):
    current = snapshot_files(project)
    record = load_applied_tree(root)
    if record is None:
        extras = []
        if revision_of(current) != revision:
            extras = sorted(current)
        require(revision_of(current) == revision,
                "После применения изменено дерево проекта"
                + (": " + ", ".join(extras[:20]) if extras else ""))
        return
    candidate_files = record.get("candidateFiles") or {}
    require(revision_of(candidate_files) == revision, "Запись применённого дерева не совпадает с редакцией")
    changed = [path for path, sha in candidate_files.items() if current.get(path) != sha]
    require(not changed, "После применения изменено дерево проекта: " + ", ".join(changed))
    environment = record.get("environmentFiles") or {}
    extras = {path: current[path] for path in current if path not in candidate_files}
    unexpected = sorted(set(extras) - set(environment))
    require(not unexpected, "После применения изменено дерево проекта: " + ", ".join(unexpected))
    mutated = sorted(path for path, sha in environment.items()
                     if extras.get(path) != sha)
    require(not mutated, "После применения изменено дерево проекта: " + ", ".join(mutated))


def require_git_applied_tree(project, root, git):
    porcelain = git("status", "--porcelain", "--untracked-files=all", "--", ".", ":(exclude).sdlc")
    record = load_applied_tree(root)
    environment = (record or {}).get("environmentFiles") or {}
    if not porcelain and not environment:
        return
    current = snapshot_files(project)
    dirty = [path for path, sha in environment.items() if current.get(path) != sha]
    for line in porcelain.splitlines():
        path = line[3:].strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        path = path.strip('"')
        status = line[:2]
        if path in environment and status == "??" and current.get(path) == environment[path]:
            continue
        dirty.append(path or line)
    require(not dirty, "После применения изменена редакция Git"
            + (": " + ", ".join(dirty[:20]) if dirty else ""))


def revision_of(files):
    return hashlib.sha256(canonical(files).encode("utf8")).hexdigest()


def check_git_worktree(root, revision, *, top):
    """Проверь именно --work, даже если state.json находится в другом репозитории."""
    root = Path(root).resolve()
    env = os.environ.copy()
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        env.pop(name, None)

    def git(*args):
        result = subprocess.run(["git", *args], cwd=root, env=env, capture_output=True)
        require(result.returncode == 0, "Не удалось проверить дерево Git: " + args[0])
        return result.stdout

    require((root / ".git").exists() and not git("rev-parse", "--show-prefix").strip(),
            "Укажите корень рабочего дерева Git")
    head = git("rev-parse", "HEAD").strip().decode("ascii")
    if revision is None:
        revision = head
    require(isinstance(revision, str) and re.fullmatch(r"[a-f0-9]{40}", revision),
            "Нужна полная редакция Git")
    require(head == revision,
            "HEAD дерева не соответствует candidate.revision")
    paths = ("--", ".", ":(exclude).sdlc") if top else ("--", ".")
    require(not git("diff", "--cached", "--no-ext-diff", "--ignore-submodules=none", "--name-only", revision, *paths),
            "Индекс отличается от редакции Git")
    # Новый индекс исключает доверие к сохранённым размерам, времени и флагу assume-unchanged.
    with tempfile.TemporaryDirectory() as tmp:
        env["GIT_INDEX_FILE"] = str(Path(tmp) / "index")
        git("read-tree", revision)
        require(not git("diff", "--no-ext-diff", "--ignore-submodules=none", "--name-only", revision, *paths),
                "Файлы дерева отличаются от редакции Git")
        require(not git("ls-files", "--others", *paths), "Лишние файлы в дереве Git")

    # Запись дерева хранит режим, тип и идентификатор объекта, включая ссылки и подмодули.
    entries = {}
    for item in git("ls-tree", "-r", "-z", revision).split(b"\0"):
        if item:
            metadata, name = item.split(b"\t", 1)
            path = os.fsdecode(name)
            if not top or path.split("/")[0] != ".sdlc":
                entries[path] = metadata
    return entries


def check_git_tree(root, revision):
    """Сверь каждый инициализированный подмодуль с записью его родителя."""
    root = Path(root).resolve()
    entries = {}
    pending = [(root, revision)]
    seen = set()
    while pending:
        repo, expected = pending.pop()
        require(repo not in seen, "Повтор рабочего дерева подмодуля")
        seen.add(repo)
        # Настройки промежуточного репозитория могут скрыть изменения от верхнего git diff.
        for path, metadata in check_git_worktree(repo, expected, top=repo == root).items():
            target = repo / path
            entries[target.relative_to(root).as_posix()] = metadata
            if metadata.startswith(b"160000 "):
                require(not target.is_symlink() and target.resolve() == target,
                        "Ссылка вместо каталога подмодуля " + path)
                if (target / ".git").exists():
                    pending.append((target, metadata.split()[-1].decode("ascii")))
                else:
                    require(not target.exists() or (target.is_dir() and not any(target.iterdir())),
                            "Неизвестное содержимое подмодуля " + path)
    return entries


def check_tree(state, base_root, candidate_root):
    """Сверь фактическое дерево кандидата с контрактом без Markdown v1."""
    base = snapshot_files(base_root)
    candidate = snapshot_files(candidate_root)
    rev = state.get("candidate", {}).get("revision")
    if isinstance(rev, str) and re.fullmatch(r"[a-f0-9]{40}", rev):
        candidate_entries = check_git_tree(candidate_root, rev)
        baseline = state.get("baseline", {}).get("revision")
        if baseline is not None or (Path(base_root) / ".git").exists():
            base_entries = check_git_tree(base_root, baseline)
            # Сверяем также рабочие байты. Фильтры Git могут нормализовать содержимое.
            def with_entries(files, entries):
                return {path: (files.get(path), entries.get(path)) for path in files.keys() | entries.keys()}

            base = with_entries(base, base_entries)
            candidate = with_entries(candidate, candidate_entries)
    else:
        require(rev == revision_of(candidate),
                "Редакция кандидата не совпадает со снимком дерева")
    for path in state["contract"].get("protectedChecks", []):
        require(base.get(path) == candidate.get(path) and path in base,
                "Изменён защищённый файл " + path)
    changed = sorted(path for path in set(base) | set(candidate) if base.get(path) != candidate.get(path))
    allowed = set(state["contract"]["allowed"])
    extra = [path for path in changed if path not in allowed]
    require(not extra, "Изменения вне allowed: " + ", ".join(extra))
    return rev


def preflight_project(root):
    """Используем тот же проверяющий, что и при отдельной диагностике гейтов."""
    tools = Path(__file__).resolve().parent
    if tools.parent.name == "runner-contract":
        tools = tools.parent.parent / "claude-code/skills/sdlc-verify/tools"
    verifier = tools / "gates-preflight.py"
    require(verifier.is_file(), "BLOCKED_ENV: в комплекте нет gates-preflight.py")
    roles = set(os.environ.get("SDLC_AVAILABLE_SKILLS", "").split())
    capabilities = ["--builtin-review"] if "sdlc-reviewer" in roles else []
    for role in sorted(roles - {"sdlc-reviewer"}):
        require(re.fullmatch(r"[a-z0-9-]+", role), "Некорректное имя навыка")
        capabilities.extend(["--available-skill", role])
    try:
        result = subprocess.run([sys.executable, "-B", "-E", "-s", "-X", "utf8", str(verifier),
                                 str(root.parent.parent), "--stage", "6", "--slug", root.name,
                                 *capabilities, "--json"], cwd=tools,
                                capture_output=True, encoding="utf8", timeout=60)
    except subprocess.TimeoutExpired:
        raise ValueError("BLOCKED_ENV: истекло время проверки среды") from None
    require(result.stdout.strip().startswith("{"), "BLOCKED_ENV: нет отчёта gates-preflight.py")
    report = parse(result.stdout)
    failed = [r["gate"] for r in report["rows"] if r["status"] in
              ("missing", "no-command", "invalid-command", "drift")]
    require(result.returncode == 0 and not failed and not report["blocked_env"]
            and not report["configuration_error"],
            "BLOCKED_ENV: выполните gates-preflight.py для диагностики: " + ", ".join(failed))
    return digest(verifier)


def interpreter_script(parts):
    """Вернуть путь сценария, пропустив параметры интерпретатора и их значения."""
    if not parts:
        return None
    name = parts[0].strip("\"'").replace("\\", "/").split("/")[-1].casefold().removesuffix(".exe")
    python = name == "py" or re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", name)
    if not python and name not in ("node", "bash", "sh"):
        return None
    args = iter(arg.strip("\"'") for arg in parts[1:])
    for arg in args:
        if arg == "--":
            return next(args, None)
        if python and arg in ("-X", "-W", "--check-hash-based-pycs"):
            require(next(args, None) is not None, "BLOCKED_ENV: отсутствует значение " + arg)
            continue
        if arg in ("-m", "-c", "-e", "--eval", "-") or (python and arg.startswith(("-c", "-m"))):
            return None
        if not arg.startswith("-"):
            return arg
    return None


def prevention_environment(contract, root):
    """Проверяем доступность, никогда не выполняя команды из контракта."""
    project = root.parent.parent
    require(root.parent.name == ".sdlc" and not root.is_symlink() and not root.parent.is_symlink(),
            "Нужен каталог .sdlc/<slug> без ссылок")
    require(contract.get("contractVersion") == CURRENT_CONTRACT, "Несовместимая версия контракта")
    require(sys.version_info >= (3, 10), "Нужен Python 3.10+")
    gates = project_gates(root)
    require(contract.get("projectGates") == gates, "Изменён проектный минимум")
    environment = {"contractVersion": CURRENT_CONTRACT}
    if (root.parent / "gates.md").exists():
        environment["preflightSha256"] = preflight_project(root)
        context = root.parent / "gate-context.json"
        require(not context.is_symlink(), "Ссылка вместо конфигурации гейтов")
        if context.exists():
            environment["gateContextSha256"] = digest(context)
    commands = []
    for group in ("regression", "compatibility"):
        commands.extend(row["command"] for row in contract.get(group, []))
    tools = {}
    for command in commands:
        parts = shlex.split(command, posix=False)
        require(parts, "Пустая команда проверки")
        name = parts[0].strip("\"'")
        if "/" in name or "\\" in name:
            target = project / Path(name).expanduser()
            found = target.is_file() and os.access(target, os.X_OK)
        else:
            found = shutil.which(name)
        require(found, "BLOCKED_ENV: отсутствует исполнитель " + name)
        tools[name] = True
        script = interpreter_script(parts)
        if script and script.endswith((".py", ".js", ".mjs", ".cjs", ".sh")):
            require((project / Path(script).expanduser()).is_file(), "BLOCKED_ENV: отсутствует сценарий " + script)
    minimum = contract.get("minimumFreeBytes", 0)
    require(type(minimum) is int and minimum >= 0, "Некорректный minimumFreeBytes")
    require(shutil.disk_usage(project).free >= minimum, "BLOCKED_ENV: недостаточно места")
    return dict(environment, executors=sorted(tools), minimumFreeBytes=minimum)


def prevention_plan(state, root):
    contract = state["contract"]
    environment = prevention_environment(contract, root)
    registry = root.parent / "root-causes.json"
    require(not registry.is_symlink(), "Ссылка вместо реестра причин")
    causes = load(registry) if registry.exists() else {}
    require(isinstance(causes, dict), "Повреждён реестр причин")
    lessons = {}
    for key, item in sorted(causes.items()):
        require(re.fullmatch(r"RC-[0-9]{3,}", key) and isinstance(item, dict)
                and _nonblank(item.get("description")) and item.get("status") in ("open", "transferred"),
                "Некорректная запись реестра " + key)
        if item["status"] == "open":
            lessons[key] = item["description"]
    require(state.get("evidencePlan"), "Сначала подготовьте evidencePlan")
    snapshot = dict(contract, claims=[{k: v for k, v in c.items() if k != "status"} for c in contract["claims"]])
    subject = [root.name, snapshot, state["evidencePlan"], lessons, environment]
    return {"fingerprint": hashlib.sha256(canonical(subject).encode("utf8")).hexdigest(),
            "environment": environment, "openLessons": lessons,
            "reviewer": "", "approved": False,
            "challenges": {c["id"]: {"counterexample": "", "detection": ""}
                           for c in contract["claims"]},
            "decisions": {key: {"claim": "", "reason": ""} for key in lessons}}


def check_prevention(state, root):
    expected = prevention_plan(state, root)
    receipt = state.get("prevention")
    require(isinstance(receipt, dict), "Нет независимого разбора: выполните --prevention-plan")
    for key in ("fingerprint", "openLessons", "environment"):
        require(receipt.get(key) == expected[key], "Устарел разбор плана: " + key)
    reviewer = receipt.get("reviewer")
    require(_nonblank(reviewer) and reviewer.strip().casefold() != state["contract"]["author"].strip().casefold()
            and receipt.get("approved") is True, "План не принят независимым рецензентом")
    for key in ("challenges", "decisions"):
        require(isinstance(receipt.get(key), dict) and set(receipt[key]) == set(expected[key]),
                "Неполный разбор: " + key)
    for cid, row in receipt["challenges"].items():
        require(isinstance(row, dict) and _nonblank(row.get("counterexample"))
                and _nonblank(row.get("detection")) and row["counterexample"].strip() != row["detection"].strip(),
                "Нужны контрпример и способ обнаружения для " + cid)
    for key, row in receipt["decisions"].items():
        require(isinstance(row, dict) and _nonblank(row.get("reason"))
                and (row.get("claim") == "not-applicable" or row.get("claim") in expected["challenges"]),
                "Нет решения по уроку " + key)


def check_pre_candidate(state, root, paths=None, required_slug=None):
    """До candidate запрещает правки кода задачи и пути вне текущего контракта."""
    require(root.name and (root / "state.json").is_file(), "Новый виток не создан")
    if required_slug:
        require(root.name == required_slug,
                f"Новый виток не создан: текущий slug {root.name}, нужен {required_slug}")
    allowed = list(state["contract"].get("allowed") or [])
    for path in paths or []:
        require(path in allowed, f"Путь вне contract.allowed: {path}")
    if STEPS.index(state["step"]) < STEPS.index("candidate"):
        project = root.parent.parent
        status = subprocess.run(
            ["git", "-C", str(project), "status", "--porcelain", "--untracked-files=all"],
            capture_output=True, text=True, encoding="utf8", errors="replace")
        require(status.returncode == 0, "Не удалось проверить рабочее дерево до candidate")
        dirty = []
        for line in status.stdout.splitlines():
            path = line[3:].strip()
            if " -> " in path:
                path = path.split(" -> ", 1)[1]
            path = path.strip('"')
            if path and not path.startswith(".sdlc/") and path != ".sdlc":
                dirty.append(path)
        require(not dirty, "До candidate запрещены правки кода задачи: " + ", ".join(dirty))
    if root.parent.name == ".sdlc" and archive_version(state) == CURRENT_CONTRACT:
        require(state["step"] not in ("contract", "evidencePlan", "controls"),
                "Перед реализацией завершите контроли и baseline")
        check_prevention(state, root)
    return True


RETRO_HEADINGS = ("Фон", "Текущее состояние", "Цель", "Анализ", "Контрмеры", "Проверка")


def check_history(root):
    history = Path(root) / "history"
    require(history.is_dir() and not history.is_symlink(), "Нет каталога истории")
    snapshots = [path for path in history.glob("*.json") if not path.name.startswith("transition-")]
    require(snapshots, "История пуста")
    for path in snapshots:
        require(not path.is_symlink() and path.stem == digest(path), "Повреждена история")
    return True


def check_retro(state, root):
    """Завершение витка C v2 требует A3 той же редакции, что и applied."""
    require(state.get("step") == "applied", "Ретро проверяется после applied")
    revision = state.get("candidate", {}).get("revision", "")
    require(isinstance(revision, str) and revision.strip(), "Нет редакции кандидата")
    check_portable_text(state, root)
    path = Path(root) / "retro-a3.md"
    require(path.is_file() and not path.is_symlink(), "Нет отчёта retro-a3.md")
    text = path.read_text(encoding="utf8")
    require("Редакция: " + revision in text.splitlines(), "A3 не привязан к редакции кандидата")
    if "sourceTextRef" in state.get("contract", {}) and (root / "retro.json").exists():
        if load(root / "retro.json").get("mode") == "brief":
            require("## Сводка" in text and "## Проверка" in text, "Не заполнено краткое ретро")
            return path
    for heading in RETRO_HEADINGS:
        require(heading in text, "В A3 нет раздела " + heading)
    return path


SECRET = re.compile(r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*\S+|AKIA[0-9A-Z]{16}")
LOCAL_PATH = re.compile(r"(?:/Users/|/home/|[A-Za-z]:\\)[^\s\"']+")
EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
TRANSCRIPT = re.compile(r"(?i)(transcript|сырой.?транскрипт)")


def redact(text):
    text = SECRET.sub("[secret]", text)
    text = LOCAL_PATH.sub("[local-path]", text)
    return EMAIL.sub("[email]", text)


UTF8_COPY_HINT = "Сохраните копию в UTF-8 и укажите её в фактах, исходные байты не меняйте."


def decode_evidence_text(raw, name):
    """Читает текстовое свидетельство. UTF-16 с BOM допускается, двоичное содержимое нет."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            text = raw.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise ValueError("Свидетельство " + name + " в UTF-16 повреждено. " + UTF8_COPY_HINT) from exc
    else:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("Свидетельство " + name + " нельзя прочитать как текст UTF-8. "
                             + UTF8_COPY_HINT) from exc
    require("\x00" not in text, "Свидетельство " + name + " содержит двоичные данные. " + UTF8_COPY_HINT)
    return text


def check_portable_text(state, root):
    """До регистрации ретро проверяет, что свидетельства можно упаковать как текст."""
    refs = []
    collect_refs(state, refs)
    receipt = Path(root) / "retro.json"
    if receipt.is_file() and not receipt.is_symlink():
        collect_refs(load(receipt), refs)
    seen = set()
    for ref in refs:
        name = ref.get("path")
        if not isinstance(name, str) or name in seen:
            continue
        seen.add(name)
        file = Path(root) / name
        if not file.is_file() or file.is_symlink():
            continue
        decode_evidence_text(file.read_bytes(), name)


def archive_member_name(name):
    """Приводит путь свидетельства к POSIX-имени члена ZIP и отклоняет выход из каталога."""
    require(isinstance(name, str) and name.strip(), "Недопустимый путь архива")
    posix = name.replace("\\", "/")
    parts = posix.split("/")
    require(posix and not posix.startswith("/") and ":" not in posix
            and all(part not in ("", ".", "..") for part in parts),
            "Недопустимый путь архива")
    return posix


def collect_refs(value, found):
    if isinstance(value, dict):
        if isinstance(value.get("path"), str) and isinstance(value.get("sha256"), str):
            found.append(value)
        for item in value.values():
            collect_refs(item, found)
    elif isinstance(value, list):
        for item in value:
            collect_refs(item, found)


def legacy_record(state):
    contract = state["contract"]
    return ("contractVersion" not in contract and "seriesId" not in contract
            and "lines" not in contract.get("sourceTextRef", {}))


def inspect_legacy(state, root):
    """Только чтение старых свидетельств. Не выдаёт разрешение на применение."""
    require(state.get("schema_version") == VERSION and state.get("step") in STEPS, "Чужая схема")
    if state["step"] == "applied":
        rev = state["candidate"]["revision"]
        require(state["application"]["passed"] is True and state["application"]["revision"] == rev
                and state["decision"]["revision"] == rev and state["decision"]["approved"] is True
                and all(c["status"] == "PROVEN" for c in state["contract"]["claims"]), "Неполная приёмка")
    refs = []
    collect_refs(state, refs)
    for ref in refs:
        file = root / ref["path"]
        require(not Path(ref["path"]).is_absolute() and not file.is_symlink()
                and file.resolve().is_relative_to(root.resolve()) and digest(file) == ref["sha256"],
                "Изменено историческое свидетельство")


def encoded(value):
    return json.dumps(value, ensure_ascii=False, indent=2).encode("utf8")


def clean_values(value):
    if isinstance(value, dict):
        return {k: clean_values(v) for k, v in value.items()}
    if isinstance(value, list):
        return [clean_values(v) for v in value]
    return redact(value) if isinstance(value, str) else value


def sha(data):
    return hashlib.sha256(data).hexdigest()


def export_archive(state, root, dest):
    files = {}
    packed_sources = {}
    reserved = {"state.json", "packed-state.json", "manifest.json", "retro.json", "retro-a3.md", "report.md"}

    def portable(value):
        copy = clean_values(value)
        source = value.get("contract", {}).get("sourceTextRef", {})
        if "text" in source:
            require("path" not in source and sha(source["text"].encode("utf8")) == source["sha256"],
                    "Изменён первоисточник")
            cleaned = copy["contract"]["sourceTextRef"]
            cleaned["sha256"] = sha(cleaned["text"].encode("utf8"))

        def ensure_packed(ref):
            original = ref["path"]
            name = archive_member_name(original)
            relative = Path(*name.split("/"))
            file = root / relative
            legacy = root / original if original != name else None
            if legacy is not None and legacy.is_file() and file.is_file() and legacy.read_bytes() != file.read_bytes():
                require(False, "Конфликт путей архива: " + name)
            if not file.is_file() and legacy is not None and legacy.is_file():
                file = legacy
            require(name and (name not in reserved or name == "report.md") and Path(name).parts[0] not in ("history", "series")
                    and not Path(name).is_absolute() and ".." not in Path(name).parts
                    and file.resolve().is_relative_to(root.resolve()) and not file.is_symlink(),
                    "Недопустимый путь архива")
            require(not TRANSCRIPT.search(name), "Сырой транскрипт исключён из архива")
            raw = file.read_bytes()
            packed_sha = sha(files[name]) if name in files else None
            require(sha(raw) == ref["sha256"] or packed_sha == ref["sha256"],
                    "Изменено свидетельство архива")
            ref["path"] = name
            previous = packed_sources.get(name)
            if previous is not None:
                require(ref["sha256"] in (previous, packed_sha), "Конфликт путей архива: " + name)
                return
            packed_sources[name] = sha(raw)
            text = decode_evidence_text(raw, name)
            require(not TRANSCRIPT.search(text), "Сырой транскрипт исключён из архива")
            try:
                parsed = json.loads(text)
            except ValueError:
                files[name] = redact(text).encode("utf8")
            else:
                clean = clean_values(parsed)
                files[name] = raw if clean == parsed and raw == text.encode("utf8") else (
                    encoded(clean) if clean != parsed else text.encode("utf8"))
                nested = []
                collect_refs(clean, nested)
                for item in nested:
                    ensure_packed(item)

        refs = []
        collect_refs(copy, refs)
        for ref in refs:
            ensure_packed(ref)
            ref["sha256"] = sha(files[ref["path"]])
        # Сначала пересчитай вложенные файлы, затем ссылки на них.
        visiting, done = set(), set()

        def remap_packed_json(name):
            if name in done:
                return
            require(name not in visiting, "Циклическая ссылка свидетельств: " + name)
            visiting.add(name)
            try:
                parsed = json.loads(files[name].decode("utf8"))
            except ValueError:
                pass
            else:
                nested = []
                collect_refs(parsed, nested)
                changed = False
                for item in nested:
                    posix = archive_member_name(item["path"])
                    if posix in files:
                        remap_packed_json(posix)
                        checksum = sha(files[posix])
                        if item["sha256"] != checksum:
                            item["sha256"] = checksum
                            changed = True
                    if item["path"] != posix:
                        item["path"] = posix
                        changed = True
                if changed:
                    files[name] = encoded(parsed)
            visiting.remove(name)
            done.add(name)

        for name in packed_sources:
            remap_packed_json(name)

        def remap_tree(node):
            if isinstance(node, dict):
                path, digest_value = node.get("path"), node.get("sha256")
                if isinstance(path, str) and isinstance(digest_value, str):
                    posix = archive_member_name(path) if path else path
                    if posix != path:
                        node["path"] = posix
                        path = posix
                    if path in files:
                        node["sha256"] = sha(files[path])
                for key, item in list(node.items()):
                    node[key] = remap_tree(item)
                return node
            if isinstance(node, list):
                return [remap_tree(item) for item in node]
            if isinstance(node, str) and node[:1] in "{[":
                try:
                    parsed = json.loads(node)
                except ValueError:
                    return node
                if isinstance(parsed, (dict, list)):
                    original = json.loads(node)
                    remapped = remap_tree(parsed)
                    if remapped != original:
                        return json.dumps(remapped, ensure_ascii=False)
            return node

        remap_tree(copy)
        if "decision" in copy and copy.get("contract", {}).get("contractVersion") in CURRENT_CONTRACTS:
            verify_decision(value, root)
            decision = copy["decision"]
            subject = decision_subject(copy)
            decision.update(subject=subject, reason=decision_reason(subject))
            record = json.loads(files[decision["path"]])
            record.update(subject=subject, reason=decision["reason"])
            raw = files[decision["path"]]
            if record != json.loads(raw):
                files[decision["path"]] = encoded(record)
            decision["sha256"] = sha(files[decision["path"]])

        return copy

    def rebind_budget(record):
        # Архив содержит очищенные сводки. Их хеши отличаются от исходных.
        receipt = record.get("budget", {}).get("increase")
        if receipt:
            decision = receipt["decision"]
            receipt.setdefault("originalSha256", receipt["sha256"])
            decision["subject"].update(previousRuns=list(record["previousRuns"]),
                                       sourceSha256=record["contract"]["sourceTextRef"]["sha256"])
            receipt["sha256"] = sha(canonical(decision).encode())

    packed = portable(state)
    if state.get("previousRuns"):
        series_summary(state, root)
        packed["previousRuns"] = []
        for prior in state["previousRuns"]:
            slug = prior["slug"]
            old = load(root.parent / slug / "state.json")
            summary = {k: old[k] for k in ("contract", "budget", "attempts", "envRetries", "review",
                                          "procedureRevisions", "rejectedReviews") if k in old}
            summary["historyFindings"] = [
                finding for review in history_reviews(root.parent / slug)
                for finding in review_findings(review, slug)
            ]
            summary["previousRuns"] = packed["previousRuns"]
            summary["historySha256"] = history_digest(root.parent / slug)
            summary["contract"]["sourceTextRef"]["sha256"] = packed["contract"]["sourceTextRef"]["sha256"]
            summary = clean_values(summary)
            rebind_budget(summary)
            data = encoded(summary)
            files["series/" + slug + "/state.json"] = data
            packed["previousRuns"].append({"slug":slug, "sha256":sha(data)})
        rebind_budget(packed)
    retro = root / "retro-a3.md"
    if retro.is_file():
        files["retro-a3.md"] = redact(retro.read_text(encoding="utf8")).encode("utf8")
    sealed = (root / "retro.json").exists()
    if sealed:
        completion(state, root, historical=True)
    history = root / "history"
    if history.exists():
        check_history(root)
        remap = {}
        # Сначала пересчитываем ссылки на отказ, затем на предшествующую версию процедуры.
        snapshots = [(path, load(path)) for path in history.glob("*.json")
                     if not path.name.startswith("transition-")]
        reviews = {}
        revisions = {}

        def fingerprint(value):
            return sha(canonical(value).encode("utf8"))

        def relink(snapshot):
            if "rejectedReviews" in snapshot:
                snapshot["rejectedReviews"] = [reviews.get(key, key) for key in snapshot["rejectedReviews"]]
            for change in snapshot.get("procedureRevisions", []):
                if "previousSha256" in change:
                    key = change["previousSha256"]
                    change["previousSha256"] = revisions.get(key, key)

        for _, original in snapshots:
            if "review" in original:
                reviews[fingerprint(original["review"])] = fingerprint(clean_values(original["review"]))
        for path, original in sorted(snapshots, key=lambda pair: len(pair[1].get("procedureRevisions", []))):
            snapshot = portable(original)
            if "previousRuns" in packed:
                snapshot["previousRuns"] = packed["previousRuns"]
                rebind_budget(snapshot)
            relink(snapshot)
            revisions[fingerprint(original)] = fingerprint(snapshot)
            data = encoded(snapshot)
            remap[path.stem] = sha(data)
            files["history/" + sha(data) + ".json"] = data
        relink(packed)
        remap[digest(root / "state.json")] = sha(encoded(packed))
        for path in history.glob("transition-*.json"):
            require(not path.is_symlink(), "Ссылка вместо журнала")
            row = clean_values(load(path))
            # В ранних журналах inputs обозначает вход операции, а не файл снимка.
            if not legacy_record(state):
                row["inputs"] = remap[row["inputs"]]
            prev = remap[path.stem.removeprefix("transition-")]
            files["history/transition-" + prev + ".json"] = encoded(row)
    if sealed and (root / "incidents.jsonl").exists():
        files["incidents.jsonl"] = redact((root / "incidents.jsonl").read_text(encoding="utf8")).encode("utf8")
    if sealed:
        receipt = portable(load(root / "retro.json"))
        receipt.update(stateSha256=sha(encoded(packed)), reportSha256=sha(files["retro-a3.md"]))
        files["retro.json"] = encoded(receipt)
    files["packed-state.json"] = files["state.json"] = encoded(packed)
    files.setdefault("report.md", redact(report(packed)).encode("utf8"))
    manifest = {
        "schema_version": "agent-sdlc/evidence-archive/v2",
        "contractVersion": archive_version(state),
        "sealed": sealed, "slug": root.name, "causeReferences": 1,
        "revision": state.get("candidate", {}).get("revision"),
        "step": state["step"],
        "tools": {"proof_cycle.py": digest(Path(__file__))},
        "files": {name: sha(data) for name, data in files.items()},
        "outcome": [claim["id"] + ":" + claim["status"] for claim in state["contract"]["claims"]],
    }
    files["manifest.json"] = encoded(manifest)
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return Path(dest)


def verify_archive(dest):
    with zipfile.ZipFile(dest) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        require(manifest["schema_version"] in ("agent-sdlc/evidence-archive/v1", "agent-sdlc/evidence-archive/v2"),
                "Неизвестный формат архива")
        names = archive.namelist()
        require(len(names) == len(set(names)) and set(names) == set(manifest["files"]) | {"manifest.json"},
                "Изменён состав архива")
        for name, expected in manifest["files"].items():
            require(name and name == Path(name).as_posix() and not Path(name).is_absolute()
                    and ".." not in Path(name).parts and "\\" not in name and ":" not in name,
                    "Недопустимый путь архива")
            require(sha(archive.read(name)) == expected, "Изменён файл архива " + name)
        return manifest


def restore_archive(dest, target):
    manifest = verify_archive(dest)
    target = Path(target)
    require(not target.is_symlink() and (not target.exists() or not any(target.iterdir())),
            "Восстанавливайте в пустой каталог")
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest) as archive:
        archive.extractall(target)
    packed = load(target / "packed-state.json")
    require(manifest["step"] == packed["step"] and manifest["revision"] == packed.get("candidate", {}).get("revision"),
            "Неверная редакция архива")
    if manifest["schema_version"].endswith("/v1"):
        # Старый экспорт очищал только файлы свидетельств, сохраняя исходные команды.
        packed = clean_values(packed)
        # Оставляем пригодную для повторного чтения копию, не меняя исходный ZIP.
        for name in ("state.json", "packed-state.json"):
            (target / name).write_bytes(encoded(packed))
    else:
        require(load(target / "state.json") == packed and manifest["sealed"] == (target / "retro.json").exists()
                and (manifest["contractVersion"] == archive_version(packed)
                     or (archive_version(packed) == "unversioned" and manifest["contractVersion"] == "2.1"
                         and "contractVersion" not in packed["contract"])),
                "Несогласованные записи архива")
    if legacy_record(packed):
        inspect_legacy(packed, target)
        if (target / "history").exists():
            check_history(target)
        if (target / "retro-a3.md").exists():
            check_retro(packed, target)
    else:
        validate(packed, target, archive=target / "series", historical=True)
    if manifest.get("sealed"):
        slug = manifest["slug"]
        require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", slug), "Недопустимое имя витка")
        with tempfile.TemporaryDirectory() as tmp:
            import shutil
            copy = Path(tmp) / ".sdlc" / slug
            shutil.copytree(target, copy)
            if (target / "series").exists():
                shutil.copytree(target / "series", copy.parent, dirs_exist_ok=True)
            completion(packed, copy, historical=True, archive=copy / "series",
                       legacy_archive="causeReferences" not in manifest)
    return packed


def measured_totals(events):
    calls = [e for e in events if e["kind"] == "model"]
    result = {}
    for key in ("inputTokens", "outputTokens", "cost"):
        values = [e.get(key) for e in calls]
        known = [x for x in values if type(x) in (int, float) and x >= 0]
        result[key] = sum(known) if known and len(known) == len(calls) else None
        result[key + "MeasuredCalls"] = len(known)
    units = {e.get("currency") for e in calls}
    if len(units) == 1 and None not in units:
        result["currency"] = units.pop()
    else:
        result["cost"] = None
    return result


def summarize_operations(events, usage=None, cycles=1):
    require(isinstance(events, list) and events, "Нет журнала операций")
    stages = {}
    work_stages = {}
    wall_stages = {}
    intervals = {}
    work_counts = {}
    counts = {key: 0 for key in ("preparation", "procedure", "solution", "environment")}
    retries = 0
    pauses = 0
    for event in events:
        require(isinstance(event, dict) and event.get("stage") and event.get("kind"), "Неполная запись журнала")
        require("mtime" not in event, "Время берут из журнала операций, не из mtime")
        stage = event["stage"]
        if event["kind"] in ("attempt", "retry"):
            category = event.get("category", stage)
            if category in counts:
                counts[category] += 1
        stages.setdefault(stage, None)
        if event["kind"] == "retry":
            retries += 1
        elif event["kind"] == "pause":
            pauses += 1
        if type(event.get("durationSec")) in (int, float):
            require(event["durationSec"] >= 0, "Отрицательное время")
            stages[stage] = (stages[stage] or 0) + event["durationSec"]
        if "workDurationSec" in event:
            require(type(event["workDurationSec"]) in (int, float) and event["workDurationSec"] >= 0,
                    "Неверное время работы этапа")
            work_counts[stage] = work_counts.get(stage, 0) + 1
            work_stages[stage] = (work_stages.get(stage) or 0) + event["workDurationSec"]
        if event.get("started") and event.get("finished"):
            started, finished = (datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
                                 for value in (event["started"], event["finished"]))
            require(started.tzinfo and finished.tzinfo and finished >= started, "Неверный интервал этапа")
            intervals.setdefault(stage, []).append((started, finished))
    overlaps = []
    for stage, spans in intervals.items():
        end = None
        total = 0.0
        for start, finish in sorted(spans):
            if end is not None and start < end:
                overlaps.append(stage)
                start = end
            if finish > start:
                total += (finish - start).total_seconds()
            end = max(end, finish) if end is not None else finish
        wall_stages[stage] = total
    elapsed = None
    start, end = events[0].get("started"), events[-1].get("finished")
    if start and end:
        first, last = (datetime.datetime.fromisoformat(x.replace("Z", "+00:00")) for x in (start, end))
        require(first.tzinfo and last.tzinfo and last >= first, "Неверные границы витка")
        elapsed = (last - first).total_seconds()
    usage_text = "не измерено" if usage in (None, "", {}, []) else json.dumps(usage, ensure_ascii=False, sort_keys=True)
    productivity = "не измерено"
    if cycles >= 2:
        productivity = "считается по серии витков"
    return {
        "retries": retries,
        "pauses": pauses,
        "stages": stages,
        "workStagesSec": {key: round(value, 6) for key, value in work_stages.items()},
        "stageWallSec": {key: round(value, 6) for key, value in wall_stages.items()},
        "elapsedSec": elapsed,
        "overlappingStages": sorted(set(overlaps)),
        "workDurationWarnings": sorted(stage for stage, n in work_counts.items()
                                       if n > 1 and (stage in overlaps or len(intervals.get(stage, [])) != n)),
        "preSeriesAttempts": sum(e["kind"] in ("attempt", "retry") and e["stage"] == "pre-series-smoke"
                                 for e in events),
        "attemptsByKind": counts,
        "modelCalls": sum(e["kind"] == "model" for e in events) if any(e["kind"] == "model" for e in events) else None,
        "measuredTotals": measured_totals(events),
        "usage": usage_text,
        "productivity": productivity,
    }


def report(state):
    lines = ["# " + state["contract"]["task"], "", "Шаг — " + state["step"], ""]
    for claim in state["contract"]["claims"]:
        lines.append("- " + claim["id"] + " · " + claim["status"] + " · " + claim["expected"])
        control = state.get("controls", {}).get(claim["id"])
        if is_deferred_control(control):
            lines.append("  deferred-to-candidate · " + control["reviewerReason"])
            for assertion in control["acceptanceAssertions"]:
                lines.append("  assertion · " + assertion)
        elif claim["id"] in (state.get("deferred") or {}):
            lines.append("  deferred сохранён · " + state["deferred"][claim["id"]].get("reviewerReason", ""))
        elif isinstance(control, dict) and "deferred" in control:
            saved = control["deferred"]
            lines.append("  deferred сохранён · " + saved.get("reviewerReason", ""))
    for key in ("prevention", "controls", "candidate", "evidence", "gates", "review", "decision", "application", "budget"):
        if key in state:
            lines.extend(["", "## " + key, "", "    " + json.dumps(state[key], ensure_ascii=False, sort_keys=True)])
    lines.extend(["", "## usage", "", "    " + json.dumps(state.get("usage"), ensure_ascii=False, sort_keys=True)])
    if archive_version(state) in CURRENT_CONTRACTS:
        lines.append("Покрытие второго набора — " + state["contract"]["independence"]["levels"]["hidden"]["classification"])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path, nargs="?")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--budget-subject", action="store_true")
    actions.add_argument("--budget-approval", type=Path)
    actions.add_argument("--project-gates", action="store_true")
    actions.add_argument("--external-validation", action="store_true")
    actions.add_argument("--compare-trees", action="store_true")
    actions.add_argument("--decision-subject", action="store_true")
    actions.add_argument("--retro-requirements", action="store_true")
    actions.add_argument("--promote", metavar="BRANCH")
    actions.add_argument("--hidden-receipt", type=Path)
    parser.add_argument("--author-uid", type=int)
    parser.add_argument("--expected-base")
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--advance", action="store_true")
    parser.add_argument("--check-tree", action="store_true")
    parser.add_argument("--check-pre-candidate", action="store_true")
    parser.add_argument("--prevention-plan", action="store_true",
                        help="Подготовить разбор плана с открытыми уроками и диагностикой среды")
    parser.add_argument("--path", action="append", default=[])
    parser.add_argument("--require-slug")
    parser.add_argument("--check-retro", action="store_true")
    parser.add_argument("--check-completed", action="store_true")
    parser.add_argument("--check-recorded", action="store_true", help="Сверить прошлое завершение без сравнения с текущим HEAD и без регистрации")
    parser.add_argument("--series-summary", action="store_true")
    parser.add_argument("--original-source", type=Path, help="Сверить байты исходной задачи до перехода")
    parser.add_argument("--check-history", action="store_true")
    parser.add_argument("--export-archive", type=Path)
    parser.add_argument("--verify-archive", type=Path)
    parser.add_argument("--restore-archive", type=Path)
    parser.add_argument("--check-kit", action="store_true",
                        help="Показать активный комплект навыков, версию и способ обновления")
    parser.add_argument("--ops-summary", type=Path, help="workDurationSec — работа одной записи, без накопления. Проверяйте workDurationWarnings")
    parser.add_argument("--cycles", type=int, default=1)
    parser.add_argument("--base", type=Path)
    parser.add_argument("--work", type=Path)
    args = parser.parse_args()
    read_only = not any((args.advance, args.previous, args.check_tree, args.check_pre_candidate,
                         args.compare_trees, args.check_completed, args.export_archive, args.ops_summary,
                         args.series_summary, args.report))
    if args.restore_archive:
        require(not any((args.promote, args.decision_subject, args.project_gates, args.external_validation,
                         args.compare_trees, args.retro_requirements, args.hidden_receipt)), "Восстанавливайте отдельно")
        require(read_only and args.work and not args.verify_archive and not args.check_recorded
                and not args.check_retro and not args.check_history, "Нужен отдельный пустой каталог --work")
        print(restore_archive(args.restore_archive, args.work)["step"])
        return
    if args.check_kit:
        project = args.work or (args.state.parent.parent.parent if args.state else Path.cwd())
        kit_report = check_kit(project)
        print(kit_report["reason"], file=sys.stderr)
        print(json.dumps(kit_report, ensure_ascii=False, indent=2))
        if not kit_report["compatible"]:
            raise ValueError(kit_report["reason"])
        return
    require(args.state, "Укажите state.json")
    root = args.state.parent.resolve()
    if args.hidden_receipt:
        require(read_only and root.parent.name == ".sdlc", "Укажите виток хоста")
        print(json.dumps(hidden_receipt(root.parent.parent, args.hidden_receipt, args.author_uid)))
        return
    if args.project_gates:
        require(read_only, "Запрашивайте гейты отдельно")
        gates = project_gates(root)
        warning = git_candidate_warning(gates)
        if warning:
            print(warning, file=sys.stderr)
        print(json.dumps(gates, ensure_ascii=False, indent=2))
        return
    if args.external_validation:
        require(read_only, "Запрашивайте внешнюю проверку отдельно")
        state = load(args.state)
        plan = external_validation_plan(state.get("contract", {}).get("independence"))
        if plan.get("blocksVerified"):
            print(plan["summary"], file=sys.stderr)
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return
    if args.compare_trees:
        require(args.base and args.work, "Для сверки деревьев нужны --base и --work")
        state = load(args.state)
        tree_report = record_tree_compare(state, root, args.base, args.work)
        if tree_report["isolatedVsTarget"] or tree_report["targetOnly"] or tree_report["missingOnTarget"]:
            print("Различающиеся пути: " + ", ".join(
                tree_report["isolatedVsTarget"] or tree_report["targetOnly"] or tree_report["missingOnTarget"]),
                  file=sys.stderr)
        print(json.dumps(tree_report, ensure_ascii=False, indent=2))
        return
    state = load(args.state)
    if args.original_source:
        check_original(state["contract"], root, args.original_source)
    if args.budget_subject or args.budget_approval:
        require(state["step"] == "contract" and not args.previous and not state["attempts"]
                and not (root / "state.json").exists() and "increase" not in state["budget"]
                and args.original_source, "Решение о бюджете допустимо только при создании витка с исходной задачей")
        verify_series_head(state, root)
        if args.budget_subject:
            require(read_only, "Запрашивайте предмет решения отдельно")
            print(json.dumps(series_summary(state, root, proposal=True), ensure_ascii=False))
            return
        require(args.series_summary or args.advance, "Укажите --series-summary или --advance")
        require(not args.budget_approval.is_symlink() and args.budget_approval.resolve() != args.state.resolve(),
                "Нужен отдельный файл решения оператора")
        decision = load(args.budget_approval)
        require("historySha256" in decision["subject"], "Запросите актуальный предмет решения с историей")
        state["budget"]["increase"] = dict(decision=decision, sha256=sha(canonical(decision).encode()))
    elif not args.previous and (args.advance or (args.series_summary and not (root / "state.json").exists())):
        require("increase" not in state["budget"], "Передайте отдельное решение через --budget-approval")
    if args.retro_requirements:
        require(read_only and state["step"] == "applied", "Расчёт режима ретро требует applied")
        validate(state, root)
        verified_chain(state, root)
        summary = series_summary(state, root)
        incidents = process_incidents(state, root)
        print(json.dumps(dict(mode=retro_mode(summary, incidents, []), series=summary,
                              incidents=incidents, findings=series_findings(state, root)),
                         ensure_ascii=False, indent=2))
        return
    if args.decision_subject or args.promote:
        require(not any((args.check_recorded,args.check_retro,args.check_history,args.verify_archive)),
                "Не совмещайте решение или продвижение с проверкой записи")
        require(read_only and args.state.name == "state.json" and not args.state.is_symlink()
                and archive_version(state) in CURRENT_CONTRACTS, "Нужна сохранённая редакция текущего контракта")
        if args.decision_subject:
            require(state["step"] == "verified", "Нет подтверждённой редакции")
            validate(state, root)
            subject = decision_subject(state)
            print(json.dumps(dict(subject=subject, reason=decision_reason(subject)), ensure_ascii=False))
        else:
            require(args.expected_base and args.expected_base == state["application"]["base"], "Чужая база")
            completion(state, root)
            print(json.dumps(promote(root.parent.parent, root, args.promote, args.expected_base,
                                     state["candidate"]["revision"]), ensure_ascii=False))
        return
    if args.check_recorded:
        require(read_only and not args.verify_archive, "Проверка записи не меняет состояние")
        if legacy_record(state):
            inspect_legacy(state, root)
            check_history(root)
            check_retro(state, root)
            print("historical", state["step"])
            return
        completion(state, root, historical=True)
        print("recorded")
        return
    if read_only and (args.check_history or args.check_retro) and legacy_record(state):
        inspect_legacy(state, root)
        if args.check_history:
            check_history(root)
        if args.check_retro:
            check_retro(state, root)
        if args.verify_archive:
            verify_archive(args.verify_archive)
        print("historical", state["step"])
        return
    if args.advance and not args.previous:
        require(archive_version(state) in CURRENT_CONTRACTS, "Новый виток требует contractVersion " + CURRENT_CONTRACT)
        if root.parent.name == ".sdlc":
            require_current_kit(root.parent.parent)
    if args.advance and archive_version(state) in CURRENT_CONTRACTS:
        if state["contract"].get("projectGates") != project_gates(root):
            if args.previous:
                record_incident(root, "missing-gate", "Изменён проектный минимум")
            raise ValueError("Изменён проектный минимум")
    try:
        reading = any((args.ops_summary, args.series_summary, args.report, args.verify_archive, args.export_archive,
                       args.check_history, args.check_retro)) and not any((
            args.advance, args.previous, args.check_completed, args.check_tree, args.check_pre_candidate))
        step = validate(state, root, historical=bool(reading))
    except ValueError as exc:
        if args.advance and archive_version(state) in CURRENT_CONTRACTS:
            message = str(exc)
            if state.get("step") == "approved" and ("решени" in message.lower() or "одобрения" in message.lower()):
                record_incident(root, "wrong-decision", message)
            elif any(key in message.casefold() for key in ("гейт", "прогона тестов", "набора тестов")):
                record_incident(root, "missing-gate", message)
        raise
    if args.prevention_plan:
        require(read_only and state["step"] == "evidencePlan", "Запросите разбор отдельно на шаге evidencePlan")
        print(json.dumps(prevention_plan(state, root), ensure_ascii=False, indent=2))
        return
    if args.check_tree:
        require(args.base and args.work, "Для проверки дерева нужны --base и --work")
        check_tree(state, args.base, args.work)
    if args.check_pre_candidate:
        require(not args.advance and not args.check_tree, "Проверяйте подготовку candidate отдельно")
        check_pre_candidate(state, root, args.path, args.require_slug)
        warning = git_candidate_warning(state.get("contract", {}).get("projectGates") or {})
        if warning:
            print(warning, file=sys.stderr)
        print("pre-candidate")
        return
    if args.series_summary:
        require(not args.check_completed and not args.advance and not args.check_retro and not args.check_history,
                "Запрашивайте сводку отдельно")
        print(json.dumps(series_summary(state, root), ensure_ascii=False))
        return
    if args.check_completed:
        require(args.state.name == "state.json" and not args.advance and not args.state.is_symlink(),
                "Нужно сохранённое состояние витка")
        lock = root.parent / ".root-causes.lock"
        lock.open("x").close()
        try:
            completion(state, root, register=True)
        finally:
            lock.unlink()
        print("completed")
        return
    if args.check_retro:
        check_retro(state, root)
    if args.check_history:
        check_history(root)
    if args.ops_summary:
        events = [json.loads(line) for line in args.ops_summary.read_text(encoding="utf8").splitlines() if line.strip()]
        print(json.dumps(summarize_operations(events, state.get("usage"), args.cycles), ensure_ascii=False, indent=2))
    if args.export_archive:
        export_archive(state, root, args.export_archive)
    if args.verify_archive:
        verify_archive(args.verify_archive)
    if args.previous:
        require(args.previous.parent.resolve() == root, "Файлы должны находиться в одном витке")
        old = load(args.previous)
        transition(old, state, root)
    if args.advance:
        target = root / "state.json"
        if archive_version(state) == CURRENT_CONTRACT and root.parent.name == ".sdlc":
            if not args.previous:
                prevention_environment(state["contract"], root)
            elif state["step"] in ("controls", "candidate"):
                check_prevention(state, root)
        require(not target.is_symlink() and args.state.resolve() != target, "Нужен отдельный входной файл")
        lock = root / ".proof-lock"
        lock.open("x").close()
        try:
            if args.previous:
                require(args.previous.resolve() == target and load(target) == old, "Изменено текущее состояние")
                history = root / "history"
                require(not history.is_symlink(), "Недопустимая история")
                history.mkdir(exist_ok=True)
                snapshot = history / (digest(target) + ".json")
                if not snapshot.exists():
                    with snapshot.open("xb") as stream:
                        stream.write(target.read_bytes())
                require(digest(snapshot) == digest(target), "Повреждена история")
                record = {
                    "schema_version": "agent-sdlc/transition/v2",
                    "from": old["step"],
                    "to": state["step"],
                    "reason": (state["procedureRevisions"][-1]["reason"] if state["step"] == "evidencePlan"
                               and old["step"] != "contract" and state.get("procedureRevisions") else "advance"),
                    "inputs": hashlib.sha256(json.dumps(state, ensure_ascii=False, indent=2).encode("utf8")).hexdigest(),
                    "recordedAt": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
                transition_path = history / ("transition-" + digest(target) + ".json")
                require(not transition_path.is_symlink(), "Ссылка вместо записи перехода")
                # При обрыве между записью ссылки и сменой state.json повторяем только незавершённый переход.
                with tempfile.NamedTemporaryFile(dir=history, delete=False) as stream:
                    stream.write(encoded(record))
                os.replace(stream.name, transition_path)
            else:
                require("sourceTextRef" in state["contract"], "Для нового витка нужен первоисточник")
                verify_series_head(state, root)
                require(not state.get("procedureRevisions") and not state.get("reviewCounts")
                        and not state.get("rejectedReviews")
                        and not state.get("envRetries"), "Начальные счётчики должны быть пустыми")
                require(step == 0 and not target.exists() and not (root / "intent.md").exists(),
                        "Уже существует виток или пропущен контракт")
            if state.get("step") == "applied":
                record_applied_tree(state, root)
            with tempfile.NamedTemporaryFile(dir=root, delete=False) as tmp:
                tmp.write(encoded(state))
            os.replace(tmp.name, target)
        finally:
            lock.unlink()
    if not args.ops_summary:
        print(report(state) if args.report else STEPS[step])


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, AttributeError, OSError, zipfile.BadZipFile) as exc:
        raise SystemExit(f"Состояние C отклонено: {exc}")
