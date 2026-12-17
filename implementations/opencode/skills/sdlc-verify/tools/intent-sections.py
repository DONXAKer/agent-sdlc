#!/usr/bin/env python3
"""intent-sections: три законные правки задачи внутри витка — проверяемо, а не по памяти.

SDLC.md → этап 1: внутри витка intent.md не переписывается; законных правок ровно три —
  1. секция «Что придётся тронуть» (разведка);
  2. закрытие вопросов в «Открытых вопросах» (этап 3);
  3. уточнение формулировки с одобрения человека — включая **дополнение приёмочного листа**
     по находке гейта этапа 4 (новый пункт дописывает человек).

Служебный блок `sdlc-acceptance-procedures/v1` (контракт независимой приёмки) вырезается до
разбора секций и правкой задачи не считается — симметрично отпечатку плана (#214).

  python intent-sections.py --check-coverage <корень> <slug>  # перед одобрением Intent
  python intent-sections.py --check-db-contracts <корень> <slug>  # план с SQL или миграцией
  python intent-sections.py --snapshot <корень> <slug>   # этап 1 (прогон 1) и этап 4 после одобрения плана
  python intent-sections.py --check    <корень> <slug>   # этап 4 (прогон 2) и этап 6

Снимок — `.sdlc/<slug>/.intent-sections.json`: по секциям хэш, множество claim-id листа и число
записей об одобрении. Проверка печатает JSON: changed, allowed (правки 1–2), additive_claims
(лист только дополнен новыми claim-N, старые строки не тронуты — правка 3 без записи), approved
(секции с НОВОЙ записью «уточнено с одобрения ‹имя›» относительно снимка — одна старая запись не
легализует последующие переписывания), illegal, legal. Код возврата 1, если illegal не пуст.
Этап 4 после одобрения плана снимает снимок заново: с этого момента лист снова неизменяем.
"""

import hashlib
import json
import re
import sys
from collections import Counter
from itertools import islice, product
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sdlc_common import ARTIFACTS_DIR, CLAIM_RE, PLACEHOLDER, strip_acceptance_procedure_blocks  # noqa: E402

ALWAYS_ALLOWED = {"Что придётся тронуть"}
QUESTIONS_SECTION = "Открытые вопросы"
QUESTION_ITEM = re.compile(r"(?m)^[ \t]*[-*+][ \t]+\[([ xX])\][ \t]+")
ANSWER_SEPARATOR = re.compile(r"→|\s+[—–]\s+")
CLAIMS_SECTION = "Приёмочный лист"
APPROVAL_RE = re.compile(r"уточнен[оа]\s+с\s+одобрения\s+\S+", re.I)
# строка листа и в обратных кавычках (`claim-3 [edge]`) — так её пишут шаблон и раннер
CLAIM_ROW = re.compile(r"^\s*\|\s*`?(claim-\d+)\b[^|]*\|(.*)$", re.M)


def sections(text: str):
    out, name, buf = {}, "(шапка)", []
    for ln in text.splitlines():
        if ln.startswith("## "):
            out[name] = "\n".join(buf)
            name, buf = ln[3:].strip(), []
        else:
            buf.append(ln)
    out[name] = "\n".join(buf)
    return out


def snapshot_of(bodies: dict):
    snap = {}
    for k, v in bodies.items():
        entry = {"hash": hashlib.sha256(v.encode("utf-8")).hexdigest(),
                 "approvals": len(APPROVAL_RE.findall(v))}
        if k == QUESTIONS_SECTION:
            items = list(QUESTION_ITEM.finditer(v))
            entry.update(open_questions=[], closed_questions=[], answered_questions=[])
            ends = [following.start() for following in items[1:]] + [len(v)]
            for item, end in zip(items, ends):
                body = v[item.end():end].rstrip()
                digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
                if item.group(1) == " ":
                    entry["open_questions"].append(digest)
                else:
                    entry["closed_questions"].append(digest)
                    prefixes = [body[:separator.start()].rstrip()
                                for separator in ANSWER_SEPARATOR.finditer(body)
                                if (answer := body[separator.end():].strip()) and PLACEHOLDER not in answer]
                    entry["answered_questions"].append({
                        "questions": [hashlib.sha256(prefix.encode("utf-8")).hexdigest()
                                      for prefix in reversed(prefixes)],
                        "closed": digest,
                    })
        if k == CLAIMS_SECTION:
            entry["claim_rows"] = {m.group(1): hashlib.sha256(m.group(0).encode("utf-8")).hexdigest()
                                   for m in CLAIM_ROW.finditer(v)}
            rest = "\n".join(ln for ln in v.splitlines() if not CLAIM_ROW.match(ln))
            entry["other"] = hashlib.sha256(rest.encode("utf-8")).hexdigest()
        snap[k] = entry
    return snap


def questions_preserved(old, new):
    closed = Counter(old["closed_questions"])
    new_closed = Counter(new.get("closed_questions", []))
    if closed - new_closed:
        return False
    missing = Counter(old["open_questions"]) - Counter(new.get("open_questions", []))
    newly_closed = new_closed - closed
    for answer in new.get("answered_questions", []):
        digest = answer["closed"]
        if newly_closed[digest]:
            newly_closed[digest] -= 1
            for question in answer["questions"]:
                if missing[question] > 0:
                    missing[question] -= 1
                    break
    return not any(missing.values())


def legacy_questions_preserved(old_hash, current):
    """Прими закрытие, только если восстановленная секция совпадает со старым хэшем."""
    items = list(QUESTION_ITEM.finditer(current))
    if not items:
        return False
    fragments = []
    ends = [following.start() for following in items[1:]] + [len(current)]
    for item, end in zip(items, ends):
        body = current[item.end():end]
        options = [current[item.start():end]]
        if item.group(1).lower() == "x":
            prefix = current[item.start():item.start(1)] + " " + current[item.end(1):item.end()]
            trailing_space = body[len(body.rstrip()):]
            options.extend(prefix + body[:split.start()].rstrip() + trailing_space
                           for split in ANSWER_SEPARATOR.finditer(body)
                           if (answer := body[split.end():].strip()) and PLACEHOLDER not in answer)
        fragments.append(options)
    header = current[:items[0].start()]
    def matches(parts):
        return hashlib.sha256((header + "".join(parts)).encode("utf-8")).hexdigest() == old_hash

    original = [options[0] for options in fragments]
    for index, options in enumerate(fragments):
        if any(matches(original[:index] + [option] + original[index + 1:]) for option in options[1:]):
            return True
    # Старый снимок содержит только хэш. Ограничь перебор для больших секций.
    return any(matches(parts) for parts in islice(product(*fragments), 4096))


def check_coverage(intent):
    """Проверка ссылок. Смысл и полноту перечня сверяет человек с запросом."""
    bodies = sections(strip_acceptance_procedure_blocks(intent))
    claims = {m[1] for m in CLAIM_ROW.finditer(bodies.get(CLAIMS_SECTION, ""))}
    scope = bodies.get("Что делаем", "")
    rows = bodies.get("Источники и утверждение критериев", "")
    results = re.findall(r"^- (?:Результат|Веха): (.+)$", scope, re.M)
    if not results:
        return ["Нет перечня результатов и вех"]
    errors = []
    for result in results:
        refs = re.findall(r"^- Покрытие: " + re.escape(result) + r" → (.+)$", rows, re.M)
        if len(refs) != 1:
            errors.append(f"Нет однозначного покрытия: {result}")
            continue
        target = refs[0]
        if target in claims:
            continue
        if re.fullmatch(r"исключено — \S.*", target) and PLACEHOLDER not in target:
            continue
        errors.append(f"Не сопоставлено: {result} → {target}")
    return errors


def check_db_contracts(root, evidence, plan):
    """Проверь ссылки на миграции и порядок создания по явному перечню зависимостей."""
    facts = set()
    errors = []
    sources = {}
    for line in evidence.splitlines():
        if not line.startswith("- БД подтверждено:"):
            continue
        match = re.fullmatch(r"- БД подтверждено: (.+?) ← (.+?):([1-9]\d*) → (.+)", line)
        if not match:
            errors.append(f"Некорректное свидетельство: {line}")
            continue
        fact, path, number, quote = match.groups()
        source = (root / path).resolve()
        if Path(path).is_absolute() or not source.is_relative_to(root) or not source.is_file():
            errors.append(f"Недоступный источник: {path}")
            continue
        if source not in sources:
            sources[source] = source.read_text(encoding="utf-8").splitlines()
        lines = sources[source]
        identifier = fact.rsplit(".", 1)[-1]
        if (int(number) > len(lines) or quote not in lines[int(number)-1]
                or not re.search(r"(?<!\w)" + re.escape(identifier) + r"(?!\w)", quote)):
            errors.append(f"Не подтверждено: {fact} ← {path}:{number}")
            continue
        facts.add(fact)

    uses = 0
    created = set()
    for line in sections(plan).get("Шаги", "").splitlines():
        if line.startswith(("- БД создаю:", "- БД использую:")) and not re.fullmatch(
                r"- БД (?:создаю|использую): [^\s.]+(?:\.[^\s.]+)*", line):
            errors.append(f"Некорректная ссылка на контракт: {line}")
            continue
        if line.startswith("- БД создаю: "):
            created.add(line.removeprefix("- БД создаю: "))
        if line.startswith("- БД использую: "):
            uses += 1
            fact = line.removeprefix("- БД использую: ")
            if fact not in facts and fact not in created:
                errors.append(f"Нет подтверждения или предшествующего создания: {fact}")
    if not uses:
        errors.append("Не перечислены зависимости SQL-плана")
    return errors


def main() -> int:
    args = sys.argv[1:]
    if len(args) != 3 or args[0] not in ("--snapshot", "--check", "--check-coverage", "--check-db-contracts"):
        print(__doc__)
        return 2
    mode, root, slug = args[0], Path(args[1]).resolve(), args[2]
    d = root / ARTIFACTS_DIR / slug
    if mode in ("--check-coverage", "--check-db-contracts"):
        try:
            if d.resolve().parent != root / ARTIFACTS_DIR:
                raise ValueError("Недопустимый адрес витка")
            if mode == "--check-coverage":
                errors = check_coverage((d / "intent.md").read_text(encoding="utf-8"))
            else:
                plan = (d / "plan.md").read_text(encoding="utf-8")
                report = d / "exploration-report.md"
                evidence = report.read_text(encoding="utf-8") if report.exists() else sections(plan).get("Подход", "")
                errors = check_db_contracts(root, evidence, plan)
        except (ValueError, OSError) as exc:
            errors = [str(exc)]
        print(json.dumps({"errors": errors}, ensure_ascii=False))
        return int(bool(errors))
    # Служебный блок процедур приёмки вырезается до разбора секций: он не содержание задачи
    # для сверки снимка (agent-sdlc #214), симметрично отпечатку плана в раннере.
    intent = strip_acceptance_procedure_blocks((d / "intent.md").read_text(encoding="utf-8"))
    snap_path = d / ".intent-sections.json"
    bodies = sections(intent)
    now = snapshot_of(bodies)
    if mode == "--snapshot":
        snap_path.write_text(json.dumps(now, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"снимок {len(now)} секций: {snap_path}")
        return 0
    if not snap_path.exists():
        print(json.dumps({"legal": None, "error": "снимка нет — прогон 1 этапа 1 его не снял"}, ensure_ascii=False))
        return 1
    old = json.loads(snap_path.read_text(encoding="utf-8"))
    changed = sorted(k for k in set(old) | set(now)
                     if (old.get(k) or {}).get("hash") != (now.get(k) or {}).get("hash"))
    allowed, additive, approved, illegal = [], [], [], []
    for k in changed:
        if k in ALWAYS_ALLOWED:
            allowed.append(k)
            continue
        o, n = old.get(k) or {}, now.get(k) or {}
        if k == QUESTIONS_SECTION and "open_questions" in o and questions_preserved(o, n):
            allowed.append(k)
            continue
        if (k == QUESTIONS_SECTION and "open_questions" not in o and o.get("hash")
                and legacy_questions_preserved(o["hash"], bodies.get(k, ""))):
            allowed.append(k)
            continue
        if k == CLAIMS_SECTION and o.get("claim_rows") is not None:
            old_rows, new_rows = o["claim_rows"], n.get("claim_rows", {})
            only_added = (all(new_rows.get(cid) == h for cid, h in old_rows.items())
                          and set(new_rows) >= set(old_rows) and n.get("other") == o.get("other"))
            if only_added:
                additive.append(k)
                continue
        if n.get("approvals", 0) > o.get("approvals", 0):
            approved.append(k)
            continue
        illegal.append(k)
    result = {"legal": not illegal, "changed": changed, "allowed": allowed, "additive_claims": additive,
              "approved_rewording": approved, "illegal": illegal}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if not illegal else 1


if __name__ == "__main__":
    sys.exit(main())
