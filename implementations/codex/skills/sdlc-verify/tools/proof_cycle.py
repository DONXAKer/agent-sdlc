"""Проверка записей C. Запуск из каталога витка с доверенными свидетельствами."""
import argparse
import datetime
import re
import os
import tempfile
import hashlib
import json
import zipfile
from pathlib import Path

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


def source_contract(contract, root):
    """Проверяем каждую непустую строку первоисточника, включая инварианты и исключения."""
    ref = contract["sourceTextRef"]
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
    point = plan.get("postcondition")
    require(isinstance(point, dict), "Нет точки постусловия " + cid)
    if "id" in point:
        require(isinstance(point["id"], str) and point["id"].strip(), "Нет ID проверки " + cid)
    else:
        require(isinstance(point.get("file"), str) and point["file"].strip()
                and isinstance(point.get("lines"), list) and point["lines"]
                and all(type(i) is int and i > 0 for i in point["lines"]), "Нет точки постусловия " + cid)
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


def series_summary(state, root, *, archive=None):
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
                and old["budget"]["limit"] == state["budget"]["limit"]
                and old["contract"]["sourceTextRef"]["sha256"] == contract["sourceTextRef"]["sha256"],
                "Изменены границы серии или порядок витков")
        runs.append((slug, old))
    runs.append((root.name, state))
    attempts = sum(len(s["attempts"]) for _, s in runs)
    require(attempts <= state["budget"]["limit"], "Исчерпан бюджет серии")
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
    return dict(seriesId=series, runNumber=len(runs), solutionAttempts=attempts, procedureVersions=versions,
                negativeReviews=rejected, environmentRetries=retries)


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


def completion(state, root, register=False):
    """Фиксируем отчёт той же редакции. Проверка сама ничего не публикует."""
    validate(state, root)
    verified_chain(state, root)
    summary = series_summary(state, root)
    verify_series_head(state, root)
    require(root.parent.name == ".sdlc", "Для завершения нужен каталог витка в .sdlc")
    project = root.parent.parent
    revision = state["candidate"]["revision"]
    if re.fullmatch(r"[a-f0-9]{40}", revision):
        import subprocess
        def git(*args):
            result = subprocess.run(["git", *args], cwd=project, capture_output=True, text=True)
            require(result.returncode == 0, "Не удалось подтвердить редакцию Git")
            return result.stdout.strip()
        require(git("rev-parse","HEAD") == revision and
                not git("status","--porcelain","--untracked-files=all","--",".",":(exclude).sdlc"),
                "После применения изменена редакция Git")
    else:
        require(revision_of(snapshot_files(project)) == revision, "После применения изменено дерево проекта")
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
    full = (summary["runNumber"] > 1 or summary["solutionAttempts"] > 1
            or summary["procedureVersions"] > 1 or summary["negativeReviews"]
            or summary["environmentRetries"] or causes)
    mode = receipt["mode"]
    require(mode == "full" or (mode == "brief" and not full), "Требуется полное ретро")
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
    for rejection in summary["negativeReviews"]:
        require(rejection in text, "Пропущено отрицательное ревью " + rejection)
    registry = root.parent / "root-causes.json"
    require(not registry.is_symlink(), "Неверный реестр")
    data = load(registry) if registry.exists() else {}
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
        require(not any(k != key and v["description"] == cause["description"] for k, v in data.items()),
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
        item.update(firstSeen=min(dates), lastSeen=max(dates), count=len(dates))
    if register and causes:
        with tempfile.NamedTemporaryFile(mode="w", dir=root.parent, encoding="utf8", delete=False) as tmp:
            json.dump(data, tmp, ensure_ascii=False, indent=2)
        os.replace(tmp.name, registry)
    return summary


def verified_chain(state, root):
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
        require(re.fullmatch(r"[a-f0-9]{64}", key) and row["inputs"] not in links,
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
        transition(old, current, root)
        current, head = old, previous
    require(not snapshots and not links and current["step"] == "contract", "Не подтверждена история от контракта")


def validate(state, root, *, archive=None):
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

    def evidence(ref, revision=None):
        path = (root / ref["path"]).resolve()
        require(not Path(ref["path"]).is_absolute() and path.is_relative_to(root.resolve()) and path.is_file() and digest(path) == ref["sha256"],
                "Недостоверное свидетельство")
        if revision is not None:
            require(ref["revision"] == revision, "Чужая редакция")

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
            require(samples[(cid,"open")] != canonical(actual_inputs), "Повтор открытого сценария " + cid)

    if step >= 1:
        require(set(state["evidencePlan"]) == ids and all(p["procedure"].strip() for p in state["evidencePlan"].values()),
                "Неполный план доказательств")
    if step >= 2:
        require(set(state["controls"]) == ids, "Неполные контроли")
        for cid, pair in state["controls"].items():
            for kind in ("good", "bad"):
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
    if step >= 5:
        require(set(state["evidence"]) == ids, "Нет результатов")
        for cid, result in state["evidence"].items():
            for key in ("open", "hidden"):
                evidence(result[key], rev)
                observe(cid, key, load(root / result[key]["path"]), rev, result[key]["passed"])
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
    if step >= 6:
        review = state["review"]
        require(review["reviewer"].strip() and review["reviewer"] != contract["author"] and
                review["revision"] == rev and set(review["claims"]) == ids, "Неверное ревью")
        if step >= 7:
            for cid, finding in review["claims"].items():
                require(by_id[cid]["observationInterface"] in finding["reason"], "Ревью не указало интерфейс " + cid)
                for channel in ("open", "hidden"):
                    observed = load(root / state["evidence"][cid][channel]["path"])
                    require(cited(finding.get(channel + "Evidence", "null"), observed),
                            "Ревью не разобрало наблюдение " + cid)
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
        evidence(source, rev)
    if step >= 9:
        result = state["application"]
        require(result["base"] == base["revision"] and result["passed"] is True, "Конфликт применения")
        evidence(result, rev)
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


def transition(old, state, root):
    before = validate(old, root)
    step = validate(state, root)
    def fixed(s):
        contract = dict(s["contract"])
        contract["claims"] = [{k:v for k,v in c.items() if k != "status"} for c in contract["claims"]]
        return contract
    require(state["attempts"] == old["attempts"] or len(state["attempts"]) == len(old["attempts"]) + 1,
            "Разрешена только одна новая попытка за переход")
    require(fixed(old) == fixed(state) and old["budget"]["limit"] == state["budget"]["limit"]
            and old["attempts"] == state["attempts"][:len(old["attempts"])], "Изменены границы или история")
    require(state.get("previousRuns") == old.get("previousRuns"), "Изменён состав серии")
    if "sourceTextRef" in state["contract"]:
        rejected = list(old.get("rejectedReviews", []))
        if before == 6 and step == 4 and any(c.get("approved") is False for c in old["review"]["claims"].values()):
            rejected.append(hashlib.sha256(canonical(old["review"]).encode("utf8")).hexdigest())
        require(state.get("rejectedReviews", []) == rejected, "Изменена история отрицательных ревью")
    if step == 1 and 2 <= before <= 6:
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
        if key in old and (not retry or key in ("evidencePlan", "controls", "baseline")):
            require(old[key] == state.get(key), "Изменена предыдущая запись " + key)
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


def revision_of(files):
    return hashlib.sha256(canonical(files).encode("utf8")).hexdigest()


def check_tree(state, base_root, candidate_root):
    """Сверь фактическое дерево кандидата с контрактом без Markdown v1."""
    base = snapshot_files(base_root)
    candidate = snapshot_files(candidate_root)
    rev = revision_of(candidate)
    require(state.get("candidate", {}).get("revision") == rev,
            "Редакция кандидата не совпадает со снимком дерева")
    for path in state["contract"].get("protectedChecks", []):
        require(base.get(path) == candidate.get(path) and path in base,
                "Изменён защищённый файл " + path)
    changed = sorted(path for path in set(base) | set(candidate) if base.get(path) != candidate.get(path))
    allowed = set(state["contract"]["allowed"])
    extra = [path for path in changed if path not in allowed]
    require(not extra, "Изменения вне allowed: " + ", ".join(extra))
    return rev


RETRO_HEADINGS = ("Фон", "Текущее состояние", "Цель", "Анализ", "Контрмеры", "Проверка")


def check_history(root):
    history = Path(root) / "history"
    require(history.is_dir() and not history.is_symlink(), "Нет каталога истории")
    snapshots = [path for path in history.glob("*.json") if not path.name.startswith("transition-")]
    require(snapshots, "История пуста")
    for path in snapshots:
        require(path.stem == digest(path), "Повреждена история")
    return True


def check_retro(state, root):
    """Завершение витка C v2 требует A3 той же редакции, что и applied."""
    require(state.get("step") == "applied", "Ретро проверяется после applied")
    revision = state.get("candidate", {}).get("revision", "")
    require(isinstance(revision, str) and revision.strip(), "Нет редакции кандидата")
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


def collect_refs(value, found):
    if isinstance(value, dict):
        if isinstance(value.get("path"), str) and isinstance(value.get("sha256"), str):
            found.append(value)
        for item in value.values():
            collect_refs(item, found)
    elif isinstance(value, list):
        for item in value:
            collect_refs(item, found)


def export_archive(state, root, dest):
    refs = []
    collect_refs(state, refs)
    packed = json.loads(json.dumps(state))
    files = {"state.json": json.dumps(state, ensure_ascii=False, indent=2).encode("utf8")}
    packed_refs = []
    collect_refs(packed, packed_refs)
    for original, copy in zip(refs, packed_refs):
        name = original["path"]
        require(name and ".." not in Path(name).parts and not Path(name).is_absolute(), "Недопустимый путь архива")
        require(not TRANSCRIPT.search(name), "Сырой транскрипт исключён из архива")
        raw = (Path(root) / name).read_text(encoding="utf8")
        require(not TRANSCRIPT.search(raw), "Сырой транскрипт исключён из архива")
        clean = redact(raw)
        files[name] = clean.encode("utf8")
        copy["sha256"] = hashlib.sha256(files[name]).hexdigest()
    if state.get("previousRuns"):
        series_summary(state, root)
        packed["previousRuns"] = []
        for prior in state["previousRuns"]:
            slug = prior["slug"]
            old = load(Path(root).parent / slug / "state.json")
            summary = {k: old[k] for k in ("contract", "budget", "attempts", "envRetries", "review",
                                          "procedureRevisions", "rejectedReviews") if k in old}
            summary["previousRuns"] = packed["previousRuns"]
            data = redact(json.dumps(summary, ensure_ascii=False)).encode("utf8")
            files["series/" + slug + "/state.json"] = data
            packed["previousRuns"].append({"slug":slug, "sha256":hashlib.sha256(data).hexdigest()})
    files["packed-state.json"] = json.dumps(packed, ensure_ascii=False, indent=2).encode("utf8")
    retro = Path(root) / "retro-a3.md"
    if retro.is_file():
        files["retro-a3.md"] = redact(retro.read_text(encoding="utf8")).encode("utf8")
    files["report.md"] = redact(report(state)).encode("utf8")
    manifest = {
        "schema_version": "agent-sdlc/evidence-archive/v1",
        "revision": state.get("candidate", {}).get("revision"),
        "step": state["step"],
        "tools": {"proof_cycle.py": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()},
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
        "outcome": [claim["id"] + ":" + claim["status"] for claim in state["contract"]["claims"]],
    }
    files["manifest.json"] = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf8")
    dest = Path(dest)
    with zipfile.ZipFile(dest, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return dest


def verify_archive(dest):
    with zipfile.ZipFile(dest) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        for name, expected in manifest["files"].items():
            actual = hashlib.sha256(archive.read(name)).hexdigest()
            require(actual == expected, "Изменён файл архива " + name)
        return manifest


def restore_archive(dest, target):
    verify_archive(dest)
    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest) as archive:
        archive.extractall(target)
    packed = load(target / "packed-state.json")
    validate(packed, target, archive=target / "series")
    return packed


def summarize_operations(events, usage=None, cycles=1):
    require(isinstance(events, list) and events, "Нет журнала операций")
    stages = {}
    work_stages = {}
    wall_stages = {}
    retries = 0
    pauses = 0
    for event in events:
        require(isinstance(event, dict) and event.get("stage") and event.get("kind"), "Неполная запись журнала")
        require("mtime" not in event, "Время берут из журнала операций, не из mtime")
        stage = event["stage"]
        stages.setdefault(stage, 0)
        if event["kind"] == "retry":
            retries += 1
        elif event["kind"] == "pause":
            pauses += 1
        if type(event.get("durationSec")) in (int, float):
            stages[stage] += event["durationSec"]
        if "workDurationSec" in event:
            require(type(event["workDurationSec"]) in (int, float) and event["workDurationSec"] >= 0,
                    "Неверное время работы этапа")
            work_stages[stage] = (work_stages.get(stage) or 0) + event["workDurationSec"]
        if event.get("started") and event.get("finished"):
            started, finished = (datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
                                 for value in (event["started"], event["finished"]))
            require(started.tzinfo and finished.tzinfo and finished >= started, "Неверный интервал этапа")
            wall_stages[stage] = (wall_stages.get(stage) or 0) + (finished - started).total_seconds()
    usage_text = "не измерено" if usage in (None, "", {}) else json.dumps(usage, ensure_ascii=False, sort_keys=True)
    productivity = "не измерено"
    if cycles >= 2:
        productivity = "считается по серии витков"
    return {
        "retries": retries,
        "pauses": pauses,
        "stages": stages,
        "workStagesSec": {key: round(value, 6) for key, value in work_stages.items()},
        "stageWallSec": {key: round(value, 6) for key, value in wall_stages.items()},
        "usage": usage_text,
        "productivity": productivity,
    }


def report(state):
    lines = ["# " + state["contract"]["task"], "", "Шаг — " + state["step"], ""]
    for claim in state["contract"]["claims"]:
        lines.append("- " + claim["id"] + " · " + claim["status"] + " · " + claim["expected"])
    for key in ("candidate", "evidence", "gates", "review", "decision", "application", "budget"):
        if key in state:
            lines.extend(["", "## " + key, "", "    " + json.dumps(state[key], ensure_ascii=False, sort_keys=True)])
    lines.extend(["", "## usage", "", "    " + json.dumps(state.get("usage"), ensure_ascii=False, sort_keys=True)])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--advance", action="store_true")
    parser.add_argument("--check-tree", action="store_true")
    parser.add_argument("--check-retro", action="store_true")
    parser.add_argument("--check-completed", action="store_true")
    parser.add_argument("--series-summary", action="store_true")
    parser.add_argument("--check-history", action="store_true")
    parser.add_argument("--export-archive", type=Path)
    parser.add_argument("--verify-archive", type=Path)
    parser.add_argument("--restore-archive", type=Path)
    parser.add_argument("--ops-summary", type=Path)
    parser.add_argument("--cycles", type=int, default=1)
    parser.add_argument("--base", type=Path)
    parser.add_argument("--work", type=Path)
    args = parser.parse_args()
    state = load(args.state)
    root = args.state.parent.resolve()
    step = validate(state, root)
    if args.check_tree:
        require(args.base and args.work, "Для проверки дерева нужны --base и --work")
        check_tree(state, args.base, args.work)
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
    if args.restore_archive:
        restore_archive(args.restore_archive or args.verify_archive, args.work or root)
    if args.previous:
        require(args.previous.parent.resolve() == root, "Файлы должны находиться в одном витке")
        old = load(args.previous)
        transition(old, state, root)
    if args.advance:
        target = root / "state.json"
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
                with tempfile.NamedTemporaryFile(mode="w", dir=history, encoding="utf8", delete=False) as stream:
                    json.dump(record, stream, ensure_ascii=False, indent=2)
                os.replace(stream.name, transition_path)
            else:
                require("sourceTextRef" in state["contract"], "Для нового витка нужен первоисточник")
                verify_series_head(state, root)
                require(not state.get("procedureRevisions") and not state.get("reviewCounts")
                        and not state.get("rejectedReviews")
                        and not state.get("envRetries"), "Начальные счётчики должны быть пустыми")
                require(step == 0 and not target.exists() and not (root / "intent.md").exists(),
                        "Уже существует виток или пропущен контракт")
            with tempfile.NamedTemporaryFile(mode="w", dir=root, encoding="utf8", delete=False) as tmp:
                json.dump(state, tmp, ensure_ascii=False, indent=2)
            os.replace(tmp.name, target)
        finally:
            lock.unlink()
    print(report(state) if args.report else STEPS[step])


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
        raise SystemExit(f"Состояние C отклонено: {exc}")
