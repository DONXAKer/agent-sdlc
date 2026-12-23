"""Проверка записей C. Запуск из каталога витка с доверенными свидетельствами."""
import argparse
import re
import os
import tempfile
import hashlib
import json
import zipfile
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
from pathlib import Path

VERSION = "agent-sdlc/state/v2"
HISTORY_VERSION = "agent-sdlc/history/v1"
HEX64 = re.compile(r"[a-f0-9]{64}")
SKILL_STATUSES = {"completed", "stopped", "needs_decision", "refuted"}
STEPS = "contract evidencePlan controls baseline candidate checks review verified approved applied".split()
STATUS = "UNVERIFIED PROVEN REFUTED INCONCLUSIVE BLOCKED_ENV NEEDS_DECISION".split()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate(state, root):
    require(state.get("schema_version") == VERSION, "Неизвестная версия состояния")
    step = STEPS.index(state["step"])
    require(isinstance(state["attempts"], list) and type(state["budget"]["limit"]) is int,
            "Нужны список попыток и целый лимит")
    contract = state["contract"]
    require(contract["author"].strip() and isinstance(contract["allowed"], list)
            and isinstance(contract["protected"], list), "Нет автора или списка путей")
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
    allowed = set(contract["allowed"])
    require(not allowed.intersection(contract["protected"]), "Конфликт области записи")
    for path in allowed:
        require(path and all(x not in ("", ".", "..") for x in path.split("/")) and not Path(path).is_absolute() and ".." not in Path(path).parts and "\\" not in path
                and ":" not in path and path.split("/")[0] not in (".git", ".sdlc"), "Недопустимый путь")
    attempts = state["attempts"]
    require(0 < state["budget"]["limit"] and len(attempts) <= state["budget"]["limit"], "Исчерпан бюджет")
    require(len({(a["inputs"], a["hypothesis"].strip()) for a in attempts}) == len(attempts),
            "Повтор гипотезы без изменения входов")

    def evidence(ref, revision=None):
        path = (root / ref["path"]).resolve()
        require(not Path(ref["path"]).is_absolute() and path.is_relative_to(root.resolve()) and path.is_file() and digest(path) == ref["sha256"],
                "Недостоверное свидетельство")
        if revision is not None:
            require(ref["revision"] == revision, "Чужая редакция")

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
            coverage = contract.get("coverage", {})
            task = contract["task"]
            require(set(coverage) == ids and all(isinstance(lines, list) and lines and all(
                isinstance(s, str) and s.strip() and s in task for s in lines)
                for lines in coverage.values()), "Неполное покрытие задачи")
            fragments = [s.strip() for lines in coverage.values() for s in lines]
            sentences = [part.strip() for part in re.split(r"(?<=[.!?])\s+", task.strip()) if part.strip()]
            require(not (len(sentences) > 1 and any(item == task.strip() for item in fragments)),
                    "Цитирование всей задачи не считается покрытием")
            uncovered = contract.get("uncovered", [])
            require(isinstance(uncovered, list) and all(isinstance(s, str) and s.strip() and s in task for s in uncovered),
                    "Неверный список непокрытых требований")
            mapped = fragments + [s.strip() for s in uncovered]
            require(all(any(sentence in item or item in sentence for item in mapped) for sentence in sentences if len(sentence) >= 12),
                    "Есть требования или инварианты вне покрытия")
            persistence = contract.get("persistence")
            if persistence is not None:
                require(isinstance(persistence, dict) and all(isinstance(persistence.get(k), str) and persistence[k].strip()
                        for k in ("model", "codec", "roundTrip")), "Неполное объявление персистентности")
                paths = set(contract.get("allowed", [])) | set(contract.get("files", [])) | set(contract.get("protectedChecks", []))
                require(persistence["model"] in paths and persistence["codec"] in paths, "Сериализатор вне снимка")
                commands = [g.get("command") for kind in ("regression", "compatibility") for g in contract.get(kind, [])]
                require(persistence["roundTrip"] in commands, "Нет проверки round-trip")
            checks = contract.get("protectedChecks")
            require(isinstance(checks, list) and checks and set(checks) <= set(contract["protected"]),
                    "Нет защищённых проверок")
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
        for gate in state["gates"].values():
            evidence(gate, rev)
            require(step == 5 or gate["passed"] is True, "Гейт не пройден")
    if step >= 6:
        review = state["review"]
        require(review["reviewer"].strip() and review["reviewer"] != contract["author"] and
                review["revision"] == rev and set(review["claims"]) == ids, "Неверное ревью")
        if step >= 7:
            for cid, finding in review["claims"].items():
                require(by_id[cid]["observationInterface"] in finding["reason"], "Ревью не указало интерфейс " + cid)
                for channel in ("open", "hidden"):
                    observed = load(root / state["evidence"][cid][channel]["path"])
                    require(canonical(parse(finding.get(channel + "Evidence", "null"))) ==
                            canonical({k:observed[k] for k in ("inputs","actual")}), "Ревью не разобрало наблюдение " + cid)
            require(all(c["status"] == "PROVEN" for c in claims) and
                    all(v["approved"] is True and v["reason"].strip() for v in review["claims"].values()),
                    "Остались открытые требования")
    if step >= 8:
        decision = state["decision"]
        require(decision["approved"] is True and decision["revision"] == rev and decision["reason"].strip(),
                "Нет одобрения владельца")
        evidence(decision, rev)
    if step >= 9:
        result = state["application"]
        require(result["base"] == base["revision"] and result["passed"] is True, "Конфликт применения")
        evidence(result, rev)
    return step


def load(path):
    return parse(path.read_text(encoding="utf8"))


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
    retry = step == 4 and 5 <= before <= 6 and len(state["attempts"]) > len(old["attempts"])
    require(step == before + 1 or retry, "Недопустимый переход")
    for key in ("evidencePlan", "controls", "baseline", "candidate", "evidence", "gates", "review", "decision"):
        if key in old and (not retry or key in ("evidencePlan", "controls", "baseline")):
            require(old[key] == state.get(key), "Изменена предыдущая запись " + key)
    if step == 4:
        require(not any(k in state for k in ("evidence", "gates", "review", "decision", "application")),
                "Перед проверкой новой редакции удалите результаты предыдущей")
    if step != 4:
        require(state["attempts"] == old["attempts"], "Изменены попытки вне подготовки кандидата")


def safe_rel(path):
    p = Path(path)
    return (isinstance(path, str) and path and not p.is_absolute() and "\\" not in path and ":" not in path
            and ".." not in p.parts and all(part not in ("", ".") for part in path.split("/")))


def text_digest(text):
    return hashlib.sha256(text.encode("utf8")).hexdigest()


def entry_hash(entry):
    body = {k: v for k, v in entry.items() if k != "sha256"}
    return hashlib.sha256(canonical(body).encode("utf8")).hexdigest()


def evidence_refs(value):
    found = []
    if isinstance(value, dict):
        if (isinstance(value.get("path"), str) and isinstance(value.get("sha256"), str)
                and HEX64.fullmatch(value["sha256"])):
            found.append(value)
        for item in value.values():
            found.extend(evidence_refs(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(evidence_refs(item))
    return found


def new_history(slug):
    return {"schema_version": HISTORY_VERSION, "slug": slug, "entries": [], "evidence": {}}


def verify_history(doc, slug=None):
    require(isinstance(doc, dict) and doc.get("schema_version") == HISTORY_VERSION, "Неверная версия файла истории")
    require(isinstance(doc.get("slug"), str) and doc["slug"].strip() and (slug is None or doc["slug"] == slug),
            "Неверный slug в истории")
    evidence_map = doc.get("evidence")
    require(isinstance(evidence_map, dict), "Нет карты свидетельств истории")
    for key, text in evidence_map.items():
        require(isinstance(key, str) and HEX64.fullmatch(key) and isinstance(text, str) and text_digest(text) == key,
                "Повреждено свидетельство в файле истории")
    entries = doc.get("entries")
    require(isinstance(entries, list) and entries, "Пустой файл истории")
    prev = None
    for index, entry in enumerate(entries):
        require(isinstance(entry, dict) and entry.get("seq") == index + 1 and entry.get("previousSha256") == prev,
                "Нарушена цепочка истории")
        require(isinstance(entry.get("recordedAt"), str) and entry["recordedAt"].strip(), "Нет времени записи")
        require(isinstance(entry.get("sha256"), str) and entry["sha256"] == entry_hash(entry),
                "Повреждена запись истории")
        kind = entry.get("kind")
        if kind == "state":
            state = entry.get("state")
            require(isinstance(state, dict) and state.get("schema_version") == VERSION and entry.get("step") in STEPS
                    and state.get("step") == entry["step"], "Неверное состояние в записи истории")
            for ref in evidence_refs(state):
                require(ref["sha256"] in evidence_map, "Нет встроенного свидетельства " + ref["sha256"])
        elif kind == "skill":
            require(isinstance(entry.get("skill"), str) and entry["skill"].strip(), "Нет имени навыка")
            require(entry.get("status") in SKILL_STATUSES, "Неверный статус навыка")
            require(isinstance(entry.get("summary"), str) and (entry["summary"].strip() or entry["status"] == "completed"),
                    "Нет итога навыка")
            files = entry.get("files")
            require(isinstance(files, list), "Нет списка файлов навыка")
            for item in files:
                require(isinstance(item, dict) and safe_rel(item.get("path", "")) and isinstance(item.get("text"), str)
                        and text_digest(item["text"]) == item.get("sha256"), "Недостоверный файл навыка в истории")
        else:
            raise ValueError("Неизвестный вид записи истории")
        prev = entry["sha256"]
    return doc


def load_history(path, slug=None, require_exists=False):
    if not path.exists():
        require(not require_exists, "Файл истории ещё не создан: " + str(path))
        return new_history(slug or path.parent.name)
    doc = parse(path.read_text(encoding="utf8"))
    verify_history(doc, slug=slug)
    if slug is not None:
        require(doc["slug"] == slug, "Slug истории не совпадает с каталогом витка")
    return doc


@contextmanager
def staged_json(target, payload):
    with tempfile.NamedTemporaryFile(mode="wb", dir=target.parent, prefix=".proof-", suffix=".tmp",
                                     delete=False) as tmp:
        path = Path(tmp.name)
    try:
        path.write_bytes(payload)
        yield path
    finally:
        path.unlink(missing_ok=True)


def json_bytes(doc):
    return (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf8")


def update_history(root, mutate, next_state=None):
    root = Path(root)
    lock = root / ".history-lock"
    try:
        lock.open("x").close()
    except FileExistsError:
        raise ValueError("Файл истории занят другой записью")
    try:
        history = root / "history.json"
        doc = load_history(history, slug=root.name)
        result = mutate(doc)
        verify_history(result, slug=root.name)
        with ExitStack() as staged:
            next_history = staged.enter_context(staged_json(history, json_bytes(result)))
            if next_state is not None:
                target = root / "state.json"
                staged_state = staged.enter_context(staged_json(target, json_bytes(next_state)))
                backup = staged.enter_context(staged_json(history, history.read_bytes())) if history.exists() else None
            os.replace(next_history, history)
            if next_state is not None:
                try:
                    os.replace(staged_state, target)
                except OSError:
                    if backup is None:
                        history.unlink()
                    else:
                        os.replace(backup, history)
                    raise
        return result
    finally:
        lock.unlink()


def append_state_history(root, state, *, advance=False):
    root = Path(root)
    evidence_new = {}
    for ref in evidence_refs(state):
        sha = ref["sha256"]
        text = (root / ref["path"]).read_bytes().decode("utf8")
        require(text_digest(text) == sha, "Свидетельство изменилось перед записью истории")
        evidence_new[sha] = text

    def mutate(doc):
        if doc["entries"] and doc["entries"][-1].get("state") == state:
            doc["evidence"].update(evidence_new)
            return doc
        body = {
            "seq": len(doc["entries"]) + 1,
            "kind": "state",
            "step": state["step"],
            "recordedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "previousSha256": doc["entries"][-1]["sha256"] if doc["entries"] else None,
            "state": state,
        }
        doc["entries"].append({**body, "sha256": entry_hash(body)})
        doc["evidence"].update(evidence_new)
        return doc

    return update_history(root, mutate, next_state=state if advance else None)


def append_skill_history(root, skill, status, summary, file_paths):
    root = Path(root)
    files = []
    for rel in file_paths:
        require(safe_rel(rel), "Недопустимый путь файла результата: " + str(rel))
        target = (root / rel).resolve()
        require(target.is_relative_to(root.resolve()) and target.is_file() and not target.is_symlink(),
                "Файл результата отсутствует или недопустим: " + rel)
        data = target.read_bytes()
        require(len(data) <= 5 * 1024 * 1024, "Файл результата слишком велик: " + rel)
        text = data.decode("utf-8")
        require(text_digest(text) == hashlib.sha256(data).hexdigest(), "Файл результата изменился при чтении: " + rel)
        files.append({"path": rel, "sha256": hashlib.sha256(data).hexdigest(), "text": text})

    def mutate(doc):
        body = {
            "seq": len(doc["entries"]) + 1,
            "kind": "skill",
            "skill": skill,
            "status": status,
            "summary": summary,
            "recordedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "previousSha256": doc["entries"][-1]["sha256"] if doc["entries"] else None,
            "files": files,
        }
        doc["entries"].append({**body, "sha256": entry_hash(body)})
        return doc

    return update_history(root, mutate)


def exportable_state(state):
    clone = json.loads(json.dumps(state, ensure_ascii=False))

    def visit(value):
        if isinstance(value, dict):
            if (isinstance(value.get("path"), str) and isinstance(value.get("sha256"), str)
                    and HEX64.fullmatch(value["sha256"])):
                value["path"] = value["sha256"] + ".json"
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(clone)
    return clone


def export_history_zip(root, target):
    root = Path(root)
    target = Path(target)
    require(target.suffix.lower() == ".zip", "Имя пакета должно иметь расширение .zip")
    doc = load_history(root / "history.json", slug=root.name, require_exists=True)
    files = {sha + ".json": text.encode("utf8") for sha, text in doc["evidence"].items()}
    for entry in doc["entries"]:
        if entry["kind"] == "state":
            payload = canonical(exportable_state(entry["state"])).encode("utf8")
            snap = "state-" + hashlib.sha256(canonical(entry["state"]).encode("utf8")).hexdigest() + ".json"
            files[snap] = payload
    state_path = root / "state.json"
    if state_path.is_file() and not state_path.is_symlink():
        state = load(state_path)
        validate(state, root)
        files["state.json"] = (json.dumps(exportable_state(state), ensure_ascii=False, indent=2) + "\n").encode("utf8")
    files["history.json"] = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf8")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".export-", suffix=".zip.tmp", delete=False) as tmp:
        tmp_name = tmp.name
    try:
        with zipfile.ZipFile(tmp_name, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name in sorted(files):
                archive.writestr(name, files[name])
        os.replace(tmp_name, target)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
    return target


def report(state):
    lines = ["# " + state["contract"]["task"], "", "Шаг — " + state["step"], ""]
    for claim in state["contract"]["claims"]:
        lines.append("- " + claim["id"] + " · " + claim["status"] + " · " + claim["expected"])
    for key in ("candidate", "evidence", "gates", "review", "decision", "application", "budget", "usage"):
        if key in state:
            lines.extend(["", "## " + key, "", "    " + json.dumps(state[key], ensure_ascii=False, sort_keys=True)])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--advance", action="store_true")
    parser.add_argument("--check-history", action="store_true")
    parser.add_argument("--export", type=Path, metavar="ZIP")
    args = parser.parse_args()
    state = load(args.state)
    root = args.state.parent.resolve()
    if args.check_history:
        doc = load_history(root / "history.json", slug=root.name, require_exists=True)
        print(f"История подтверждена: {len(doc['entries'])} записей")
        return
    if args.export and not args.advance:
        target = export_history_zip(root, args.export)
        print(str(target))
        return
    step = validate(state, root)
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
            else:
                require(step == 0 and not target.exists() and not (root / "intent.md").exists(),
                        "Уже существует виток или пропущен контракт")
            append_state_history(root, state, advance=True)
        finally:
            lock.unlink()
    if args.export:
        export_history_zip(root, args.export)
    print(report(state) if args.report else STEPS[step])


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
        raise SystemExit(f"Состояние C отклонено: {exc}")
