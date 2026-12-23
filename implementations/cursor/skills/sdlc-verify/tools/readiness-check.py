#!/usr/bin/env python3
"""readiness-check: машинная проверка готовности задачи на прямом skills route.

Вычисляет вердикт прогона 1 или 2 по текущим артефактам, сохраняет квитанцию с хэшами
входов и проецирует статусы в readiness.md. Модель статусы не выставляет.

  python3 readiness-check.py <корень> <slug> --run 1|2 [--json]

Код возврата: 0 — готова (+ успешная квитанция); 1 — не готова; 2 — неверный вызов.
Не вызывает Runner и runner-lite.py.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sdlc_common import (  # noqa: E402
    ARTIFACTS_DIR, MANDATORY_GATES, NOT_READY_WORD, PLACEHOLDER, READY_WORD,
    claims_in, enabled, gate_configuration_errors, gate_rows, holes_in,
    plan_approved, preparation_checks, read, readiness_value, sha256,
    numbered_plan_steps, plan_cards, plan_without_fences, verify_plan_external_api,
)
import chunk_preconditions  # noqa: E402

VERSION = 1
TOOL = "readiness-check"
OPEN_BLOCKER = re.compile(r"^- \[ \] \*\*\[блокирующий\]\*\*", re.M)
CLAIM_ROW = re.compile(r"^\s*\|\s*`?(claim-\d+)\b([^|]*)\|(.*)$", re.M)
SECTION_HEADER = re.compile(r"^##[ \t]+(.+?)[ \t]*$", re.M)
PATH_RE = re.compile(r"`([^`]+/[^`]+)`")
TABLE_NAME_RE = re.compile(
    r"""@Table\s*\(\s*name\s*=\s*["']([^"']+)["']"""
    r"""|CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"']?(\w+)"""
    r"""|таблиц[аеуы]?\s+[«"`]?(\w+)""",
    re.I,
)
NEW_STORAGE_RE = re.compile(r"\[new\].{0,80}?`([^`]+)`|`([^`]+)`[^\n]{0,40}\[new\]", re.I | re.S)


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sections(text: str) -> dict:
    """Разбей markdown на секции по заголовкам ##."""
    out, name, buf = {}, "(шапка)", []
    for ln in (text or "").splitlines():
        if ln.startswith("## "):
            out[name] = "\n".join(buf)
            name, buf = ln[3:].strip(), []
        else:
            buf.append(ln)
    out[name] = "\n".join(buf)
    return out


def section_filled(body: str) -> bool:
    """Секция заполнена: есть непробельный текст без дыр ‹…›."""
    text = (body or "").strip()
    if not text:
        return False
    if holes_in(text):
        return False
    # одна строка-заготовка или пустой список
    compact = re.sub(r"[*_`\-\s]", "", text.casefold())
    if not compact or compact in {"н/п", "n/a", "нет"}:
        return compact in {"н/п", "n/a"} and "н/п" in text.casefold().replace("ё", "е")
    return True


def claim_rows(intent: str):
    """[(id, edge, procedure, raw_line)] из канонической таблицы приёмочного листа."""
    bodies = sections(intent)
    sheet = bodies.get("Приёмочный лист", intent or "")
    rows = []
    for match in CLAIM_ROW.finditer(sheet):
        cid = match.group(1).casefold()
        rest_id = match.group(2) or ""
        tail = match.group(3) or ""
        cells = [c.strip() for c in tail.split("|")]
        # cells[0] — пункт; cells[1] — «Как проверить», если колонка есть
        procedure = cells[1].strip() if len(cells) > 1 else ""
        edge = "[edge]" in rest_id.casefold() or "[edge]" in (cells[0].casefold() if cells else "")
        rows.append((cid, edge, procedure, match.group(0)))
    return rows


def invariants_ok(intent: str) -> tuple[bool, str]:
    body = sections(intent).get("Инварианты", "")
    text = (body or "").strip()
    if not text:
        return False, "секция «Инварианты» пуста"
    if holes_in(text):
        return False, "в «Инвариантах» остались плейсхолдеры ‹…›"
    normalized = re.sub(r"[*_`\s]", "", text.casefold().replace("ё", "е"))
    if normalized.startswith("н/п") or re.fullmatch(r"н/п.*", normalized):
        return True, "явное н/п"
    bullets = [ln for ln in text.splitlines() if re.match(r"^\s*[-*+]\s+\S", ln)]
    if bullets:
        return True, f"{len(bullets)} инвариант(ов)"
    if len(text) >= 8:
        return True, "инварианты названы прозой"
    return False, "инварианты не названы и нет явного н/п"


def touch_section_filled(intent: str, exploration: str | None) -> tuple[bool, str]:
    """«Что придётся тронуть» — в задаче или в отчёте разведки."""
    for label, text in (("intent", intent), ("exploration", exploration or "")):
        body = sections(text).get("Что придётся тронуть", "")
        if not body.strip():
            # отчёт разведки может держать карту без отдельной секции — ищем заголовок-синоним
            if label == "exploration" and text:
                if re.search(r"Что придётся тронуть", text):
                    body = text.split("Что придётся тронуть", 1)[1]
                    body = re.split(r"^##\s+", body, maxsplit=1, flags=re.M)[0]
                else:
                    # карта с путями в таблице «Карта» тоже считается заполнением
                    paths = PATH_RE.findall(text)
                    if paths:
                        return True, f"exploration: {len(paths)} путей-адресов в отчёте"
            continue
        if holes_in(body):
            continue
        items = [ln for ln in body.splitlines() if re.match(r"^\s*[-*+]\s+\S", ln)]
        items = [ln for ln in items if PLACEHOLDER not in ln and "‹" not in ln]
        if items:
            return True, f"{label}: {len(items)} пунктиров"
        if PATH_RE.search(body) and PLACEHOLDER not in body:
            return True, f"{label}: есть пути"
    return False, "секция «Что придётся тронуть» пуста или с дырами"


def storage_names_evidenced(intent: str, exploration: str | None) -> tuple[bool, str]:
    """Имена объектов хранилища подтверждены адресом файла в разведке/задаче.

    Файлы на диске не требуются: достаточно записанного адреса-свидетельства.
    """
    corpus = "\n".join(filter(None, [intent or "", exploration or ""]))
    names = set()
    for match in TABLE_NAME_RE.finditer(corpus):
        names.update(g for g in match.groups() if g)
    # имена рядом с «хранилищ» / schema
    for match in re.finditer(
            r"(?:объект\w* хранилищ\w*|таблиц\w*|schema)\s*[—:\-]\s*[«\"`]?(\w+)", corpus, re.I):
        names.add(match.group(1))
    names = {n for n in names if n.casefold() not in {
        "if", "not", "exists", "name", "table", "the", "and", "or"}}
    if not names:
        return True, "именованных объектов хранилища нет"
    missing = []
    for name in sorted(names):
        # имя рядом с путём-адресом в пределах окна
        pattern = re.compile(
            rf"(?:{re.escape(name)}.{{0,160}}`[^`]+/[^`]+`)|(?:`[^`]+/[^`]+`.{{0,160}}{re.escape(name)})",
            re.I | re.S,
        )
        declared_new = any(name in (a or b or "") for a, b in NEW_STORAGE_RE.findall(corpus))
        if not pattern.search(corpus) and not declared_new:
            missing.append(name)
    if missing:
        return False, "без адреса свидетельства: " + ", ".join(missing)
    return True, f"подтверждены: {', '.join(sorted(names))}"


def examples_recalculated(intent: str, readiness: str, d: Path) -> tuple[bool, str]:
    """Эвристика: при изменении строк листа после снимка — нужна пометка о пересчёте."""
    snap_path = d / ".intent-sections.json"
    if not snap_path.is_file():
        note = re.search(r"\*\*Примеры пересчитаны:\*\*[^\n]*", readiness or "")
        if note and PLACEHOLDER not in note.group(0) and "‹" not in note.group(0):
            return True, "есть запись о пересчёте примеров"
        return True, "снимка секций нет — изменений листа не зафиксировано"
    try:
        snap = json.loads(snap_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True, "снимок секций нечитаем — пересчёт не проверяется"
    old_rows = (snap.get("Приёмочный лист") or {}).get("claim_rows") or {}
    current = {cid: sha256(raw) for cid, _, _, raw in claim_rows(intent)}
    changed = [cid for cid, digest in current.items()
               if cid not in old_rows or old_rows[cid] != digest]
    added = [cid for cid in current if cid not in old_rows]
    if not changed and not added:
        return True, "строки листа совпадают со снимком"
    note = re.search(r"\*\*Примеры пересчитаны:\*\*\s*(.+)", readiness or "")
    if note and PLACEHOLDER not in note.group(1) and note.group(1).strip():
        return True, f"изменены {sorted(set(changed) | set(added))}; пересчёт записан"
    # процедуры у изменённых строк непусты — слабое, но допустимое свидетельство
    procs = {cid: proc for cid, _, proc, _ in claim_rows(intent)}
    if all(procs.get(cid) and PLACEHOLDER not in procs[cid] for cid in set(changed) | set(added)):
        return True, "изменённые пункты сохранили процедуры проверки"
    return False, "лист менялся — укажи пересчёт примеров в readiness.md"


def plan_claim_coverage(intent: str, plan: str, small: bool) -> tuple[bool, str]:
    """Покрытие claim-ID шагами плана — тот же контракт, что preparation_checks."""
    checks = preparation_checks(intent, plan, "", small=small)
    relevant = []
    for ok, name, detail in checks:
        if name.startswith("readiness:"):
            continue
        relevant.append((ok, name, detail))
    failed = [(name, detail) for ok, name, detail in relevant if not ok]
    if failed:
        return False, "; ".join(f"{n}: {d}" for n, d in failed)
    return True, "claims intent ↔ plan согласованы"


SCENARIO_ROW = re.compile(r"^\|\s*(sc-\d+)\s*\|", re.I)
UNAGREED_SCENARIO = re.compile(r"не\s+согласовано", re.I)


def mandatory_scenarios_agreed(plan: str) -> tuple[bool, str]:
    """Run 2 отклоняет план, если обязательный сценарий явно не согласован."""
    body = sections(plan).get("Привязка обязательных сценариев", "")
    rows = []
    for line in (body or "").splitlines():
        match = SCENARIO_ROW.match(line.strip())
        if not match:
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        status = cells[-1] if cells else ""
        rows.append((match.group(1).casefold(), status))
    if not rows:
        return True, "таблицы обязательных сценариев нет"
    refused = [sid for sid, status in rows if UNAGREED_SCENARIO.search(status)]
    if refused:
        return False, "не согласованы: " + ", ".join(refused)
    return True, "все обязательные сценарии согласованы"


def plan_currency(plan: str, d: Path) -> tuple[bool, str]:
    """Одобрение относится к текущей редакции: штамп обновляется только при успехе."""
    if not plan_approved(plan):
        return False, "поле «Одобрение» не подтверждает решение владельца"
    stamp_path = d / ".plan-approval-stamp.json"
    plan_digest = sha256(plan)
    approval = next((ln for ln in plan.splitlines() if "**Одобрение:**" in ln), "")
    if not stamp_path.is_file():
        return True, "первое подтверждение текущей редакции"
    try:
        stamp = json.loads(stamp_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True, "штамп одобрения повреждён — принимаем текущую редакцию"
    if stamp.get("approval_line") == approval and stamp.get("plan_sha256") != plan_digest:
        return False, "редакция плана изменена после одобрения — нужно новое одобрение"
    return True, "одобрение соответствует текущей редакции"


# --- ответы владельца как ограничения плана (#297) ---

QUOTED_LIT = re.compile(r"«([^»]+)»|\"([^\"]+)\"|`([^`]+)`")
NUMBER_LIT = re.compile(r"(?:^|[^\w.])(\d+(?:[.,]\d+)?)(\s*%)?(?=[^\w.]|$)")
FALSE_ASSIGN = re.compile(
    r"""["'`«]?([A-Za-z_][\w.-]*)["'`»]?\s*(?:=|:)\s*["']?(?:false|нет|no|off|0)["']?""",
    re.I,
)
STEP_HEADER = re.compile(r"(?m)^(?:###\s+Шаг\s+(\d+)\b[^\n]*|(\d+)\.\s+\S[^\n]*)")
RESOLUTION_SECTION = re.compile(
    r"(?ims)^##[ \t]+(?:Уточнения и разрешение расхождений|resolutions)[ \t]*$.*?(?=^##[ \t]+|\Z)")


def _quoted_values(text: str) -> list[str]:
    out, seen = [], set()
    for match in QUOTED_LIT.finditer(text or ""):
        value = next(g for g in match.groups() if g is not None).strip()
        if not value or len(value) > 120 or value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out


def _number_values(text: str) -> list[str]:
    out, seen = [], set()
    for match in NUMBER_LIT.finditer(text or ""):
        shown = match.group(1) + ("%" if match.group(2) else "")
        if shown in seen:
            continue
        seen.add(shown)
        out.append(shown)
    return out


def clarification_answers(text: str | None) -> list[dict]:
    """Непустые ответы из таблицы «Вопросы и ответы»; ID — ответ-N по порядку строк."""
    if not text:
        return []
    body = sections(text).get("Вопросы и ответы", "")
    if not body.strip():
        return []
    answers = []
    for line in body.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 4:
            continue
        joined = " ".join(cells).casefold().replace("ё", "е")
        if "вопрос" in joined and "ответ" in joined:
            continue  # шапка
        if re.fullmatch(r"[-\—–:\s]+", " ".join(cells)):
            continue  # разделитель
        question, answer = cells[1].strip(), cells[3].strip()
        if not question or not answer:
            continue
        if PLACEHOLDER in question or PLACEHOLDER in answer or "‹" in question or "‹" in answer:
            continue
        if answer.startswith("(пропущено)"):
            continue
        if re.fullmatch(r"[—–-]", question) and re.match(r"н\s*/\s*п", answer, re.I):
            continue
        answers.append({
            "id": f"ответ-{len(answers) + 1}",
            "question": question,
            "answer": answer,
        })
    return answers


LITERAL = r"(?:«([^»]+)»|\"([^\"]+)\"|`([^`]+)`|([A-Za-z_][\w./-]*))"
TYPE_WORDS = {"property", "option", "flag", "parameter", "setting", "properties", "options"}
ACTION_BAN = re.compile(
    r"(?:не|don't|do not)\s+(?:меняй|менять|измени|изменять|трогай|трогать)\s+" + LITERAL,
    re.I)
USE_BAN = re.compile(
    r"(?:без|не|without|no|do\s+not|don't|dont)\s+"
    r"(?:use\s+|include\s+|set\s+|enable\s+|использовать\s+|используй\s+|включать\s+|включай\s+|"
    r"ставить\s+|применяй\s+|применять\s+)?"
    + LITERAL,
    re.I)
POST_USE_BAN = re.compile(
    LITERAL + r"\s+(?:не\s+(?:использовать|используй|задавать|задавай|включать|включай|"
    r"ставить|ставь|применять|применяй)|"
    r"should\s+not\s+(?:be\s+)?(?:used|applied|set|enabled|included))",
    re.I)
KEEP_DISABLED = re.compile(
    r"(?:оставь|оставить|keep|leave)\s+" + LITERAL
    + r"\s+(?:выключенн\w*|disabled|off)",
    re.I)
DESCRIPTIVE_NEGATION = re.compile(
    r"(?:не|нет)\s+(?:имеет|содержит|включает|является)\s+" + LITERAL,
    re.I)
ALTERNATIVE_PAIR = re.compile(
    LITERAL + r"\s+или\s+" + LITERAL,
    re.I)
USE_ACTION = re.compile(
    r"(?:использовать|используй|настроить|настрой|задать|задай|включить|включи|"
    r"применить|применяй|ставить|ставь|выполнить|move)",
    re.I)
DESCRIBE_ACTION = re.compile(
    r"(?:описать|опиши|имеет|содержит|включает|является|описание|описан)",
    re.I)


def _literal_groups(match: re.Match) -> str:
    return next(g for g in match.groups() if g is not None).strip()


def _quoted_literal(match: re.Match) -> bool:
    return any(match.group(index) is not None for index in (1, 2, 3))


def _accepted_literal(match: re.Match, text: str) -> str | None:
    """Некавыченная сущность — вариант только отдельно или перед словом типа."""
    value = _literal_groups(match)
    if not value:
        return None
    if _quoted_literal(match):
        return value
    after = (text or "")[match.end():]
    if re.match(r"\s*$", after) or re.match(r"\s*[.,;:!?)]", after):
        return value
    nxt = re.match(r"\s+([A-Za-z]+)", after)
    if nxt and nxt.group(1).casefold() in TYPE_WORDS:
        return value
    return None


def answer_constraints(question: str, answer: str) -> dict:
    """Выбранные и отвергнутые литералы ответа; без привязки к предметной области."""
    rejected: set[str] = set()
    forbidden: set[str] = set()
    descriptive = {value for match in DESCRIPTIVE_NEGATION.finditer(answer)
                   if (value := _accepted_literal(match, answer))}
    for match in ACTION_BAN.finditer(answer):
        value = _accepted_literal(match, answer)
        if value:
            forbidden.add(value)
    for match in (list(USE_BAN.finditer(answer)) + list(POST_USE_BAN.finditer(answer))
                  + list(KEEP_DISABLED.finditer(answer))):
        value = _accepted_literal(match, answer)
        if not value or value in forbidden or value in descriptive:
            continue
        if value.casefold() in {"использовать", "включать", "ставить", "имеет", "содержит",
                                "включает", "является", "use", "include", "set", "enable"}:
            continue
        # «не меняй X» уже учтено как запрет действия, а не как отказ от имени.
        start = match.start()
        window = answer[max(0, start - 1):match.end()]
        if ACTION_BAN.search(window) or ACTION_BAN.search(answer[start:match.end() + 1]):
            continue
        rejected.add(value)
    for match in FALSE_ASSIGN.finditer(answer):
        rejected.add(match.group(1))

    chosen = set()
    if _choice_question(question) or _explicit_selection(answer):
        chosen = set(_quoted_values(answer)) | set(_number_values(answer))
        chosen -= rejected
        chosen -= forbidden

    # варианты вопроса отвергаются только при явной паре «A или B»
    if ALTERNATIVE_PAIR.search(question or "") and chosen:
        rejected |= set(_quoted_values(question)) - chosen

    return {"chosen": sorted(chosen), "rejected": sorted(rejected), "forbidden": sorted(forbidden)}


def _choice_question(question: str) -> bool:
    text = question or ""
    return bool(ALTERNATIVE_PAIR.search(text) or re.search(r"(?i)\boptions?\b|вариант", text)
                or " или " in text.casefold())


def _explicit_selection(answer: str) -> bool:
    """Короткий ответ, который сам является выбранным значением, а не пояснением."""
    text = (answer or "").strip()
    if not text or len(text) > 80:
        return False
    quoted = _quoted_values(text)
    numbers = _number_values(text)
    compact = re.sub(r"[`«»\"'\s.]+", "", text)
    if len(quoted) == 1 and compact == re.sub(r"\s+", "", quoted[0]):
        return True
    if len(numbers) == 1 and compact == numbers[0].replace("%", ""):
        return True
    return False


def _literal_hit(literal: str, text: str) -> bool:
    if not literal or not text:
        return False
    if re.fullmatch(r"\d+(?:[.,]\d+)?%?", literal):
        form = literal.replace(",", ".")
        return bool(re.search(
            rf"(^|[^\w.]){re.escape(form.rstrip('%'))}(?:\s*%)?(?=[^\w.]|$)", text))
    # цитата / идентификатор: любая оболочка кавычек или голое вхождение как токен
    escaped = re.escape(literal)
    return bool(re.search(
        rf"(?:«{escaped}»|\"{escaped}\"|`{escaped}`|(^|[^\w.-]){escaped}(?=[^\w.-]|$))",
        text, re.I))


def _without_negated_uses(literal: str, text: str) -> str:
    """Замени отрицательные употребления пробелами и сохрани остальные."""
    escaped = re.escape(literal)
    token = rf"(?:«{escaped}»|\"{escaped}\"|`{escaped}`|(?<![\w.-]){escaped}(?![\w.-]))"
    patterns = [
        rf"\b(?:без|не|without|no|do[ \t]+not|don't|dont)[ \t]+"
        rf"(?:использовать[ \t]+|включать[ \t]+|ставить[ \t]+|use[ \t]+|include[ \t]+|set[ \t]+|enable[ \t]+)?{token}",
        rf"(?:оставь|оставить|keep|leave)[ \t]+{token}[ \t]+(?:выключенн\w*|disabled|off)",
        rf"{token}[ \t]*(?:=|:)[ \t]*['\"]?(?:false|нет|no|off|0)\b['\"]?",
        rf"{token}[ \t]+не[ \t]+"
        rf"(?:использовать|используй|задавать|задавай|включать|включай|ставить|ставь|применять|применяй)",
        rf"{token}[ \t]+should[ \t]+not[ \t]+(?:be[ \t]+)?(?:used|applied|set|enabled|included)",
    ]
    for pattern in patterns:
        text = re.sub(pattern, lambda match: " " * len(match.group()), text, flags=re.I)
    return text


def _proposes_forbidden_action(literal: str, text: str) -> bool:
    """Запрет действия срабатывает только если план предлагает это действие."""
    if not _literal_hit(literal, text):
        return False
    escaped = re.escape(literal)
    return bool(re.search(
        rf"(?:измен|правк|удал|переимен|трога|замен)\w*.{{0,48}}(?:«{escaped}»|\"{escaped}\"|`{escaped}`|{escaped})"
        rf"|(?:«{escaped}»|\"{escaped}\"|`{escaped}`|{escaped}).{{0,48}}(?:измен|правк|удал|переимен|трога|замен)",
        text, re.I))


def _literal_windows(literal: str, text: str):
    escaped = re.escape(literal)
    pattern = rf"(?:«{escaped}»|\"{escaped}\"|`{escaped}`|(?<![\w.-]){escaped}(?![\w.-]))"
    # Объедини мягкие переносы внутри абзаца. Сохрани границы пунктов и полей.
    soft_break = r"(?<![\n\\])(?<!  )\n[ \t]*(?![ \t\r\n]|[-*+]\s|\d+[.)]\s|[#|>])"
    paragraphs = re.sub(soft_break, " ", text.replace("\r\n", "\n"))
    for line in paragraphs.splitlines():
        for match in re.finditer(pattern, line, re.I):
            yield line[max(0, match.start() - 48):match.end() + 48]


def _affirmative_use(literal: str, text: str) -> bool:
    active = _without_negated_uses(literal, text)
    return any(not DESCRIBE_ACTION.search(window) or USE_ACTION.search(window)
               for window in _literal_windows(literal, active))


def plan_regions(plan: str) -> list[tuple[str, str]]:
    """Шаги, исключения и проверки плана; секция сверки ответов исключена."""
    text = RESOLUTION_SECTION.sub("\n", plan or "")
    regions: list[tuple[str, str]] = []
    headers = list(STEP_HEADER.finditer(text))
    if headers:
        for i, header in enumerate(headers):
            start = header.end(2) + 1 if header.group(2) else header.end()
            end = headers[i + 1].start() if i + 1 < len(headers) else len(text)
            num = header.group(1) or header.group(2)
            regions.append((f"шаг {num}", text[start:end]))
    else:
        for name in ("Шаги", "Подход", "files_to_touch", "Чем закрывается каждый пункт приёмки",
                     "Привязка обязательных сценариев", "Исключено", "Из задачи исключено"):
            body = sections(text).get(name, "")
            if body.strip():
                regions.append((name, body))
    # подход, исключения и проверки — даже при наличии карточек шагов
    for name in ("Подход", "files_to_touch", "Чем закрывается каждый пункт приёмки",
                 "Привязка обязательных сценариев"):
        body = sections(text).get(name, "")
        if body.strip() and not any(label == name for label, _ in regions):
            regions.append((name, body))
    for line in text.splitlines():
        if re.search(r"исключен[оа]|не трогаем|вне scope", line, re.I) and line.strip():
            regions.append(("исключение", line))
    if not regions and text.strip():
        regions.append(("план", text))
    return regions


def chosen_step_text(plan: str) -> str:
    """Извлеки действие и контракт карточек либо содержимое нумерованных шагов."""
    visible = plan_without_fences(RESOLUTION_SECTION.sub("\n", plan or ""))
    cards = plan_cards(visible)
    if cards:
        return "\n".join(
            field for card in cards for field in re.findall(
                r"(?im)^-[ \t]+(?:действие|контракт|action|contract):[ \t]*(.*(?:\n[ \t]+[^\n]+)*)", card))
    return "\n".join(re.sub(r"^\d+\.\s*", "", text) for _, text in numbered_plan_steps(visible))


def plan_respects_answers(clarification: str | None, plan: str) -> tuple[bool, str]:
    """Шаги/исключения/проверки не противоречат ответам; выбранные литералы отражены."""
    answers = clarification_answers(clarification)
    if not answers:
        return True, "ответов с проверяемыми полями нет"
    conflicts: list[str] = []
    step_text = chosen_step_text(plan)
    for fact in answers:
        constraints = answer_constraints(fact["question"], fact["answer"])
        chosen, rejected = constraints["chosen"], constraints["rejected"]
        forbidden = constraints.get("forbidden", [])
        if not chosen and not rejected and not forbidden:
            continue
        for label, body in plan_regions(plan):
            for lit in rejected:
                if _affirmative_use(lit, body):
                    conflicts.append(
                        f"{fact['id']} ↔ {label}: отвергнутое «{lit}»")
            for lit in forbidden:
                if _proposes_forbidden_action(lit, body):
                    conflicts.append(
                        f"{fact['id']} ↔ {label}: запрещённое действие над «{lit}»")
        for lit in chosen:
            if not _literal_hit(lit, _without_negated_uses(lit, step_text)):
                conflicts.append(
                    f"{fact['id']}: выбранное «{lit}» не отражено в действии или контракте шага")
    if conflicts:
        # стабильный порядок, без дублей
        uniq = list(dict.fromkeys(conflicts))
        return False, "; ".join(uniq[:8]) + ("…" if len(uniq) > 8 else "")
    checkable = sum(
        1 for fact in answers
        if answer_constraints(fact["question"], fact["answer"])["chosen"]
        or answer_constraints(fact["question"], fact["answer"])["rejected"]
        or answer_constraints(fact["question"], fact["answer"]).get("forbidden"))
    if checkable == 0:
        return True, "в ответах нет проверяемых литералов"
    return True, f"совместимы с {checkable} ответ(ами)"


def write_approval_stamp(d: Path, plan: str) -> None:
    approval = next((ln for ln in plan.splitlines() if "**Одобрение:**" in ln), "")
    payload = {
        "approval_line": approval,
        "plan_sha256": sha256(plan),
        "generated_at": utc_now(),
    }
    (d / ".plan-approval-stamp.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def check_run1(intent: str, gates: str, root: Path, slug: str) -> list[dict]:
    checks = []

    # 1. Обязательные гейты
    errors = gate_configuration_errors(gates, root=root, slug=slug)
    mandatory_missing = [f"{n}: {e}" for n, e in errors if n in MANDATORY_GATES]
    enabled_names = {n for n, on, _, _ in gate_rows(gates) if enabled(on)}
    all_on = all(name in enabled_names for name in MANDATORY_GATES) and not mandatory_missing
    checks.append({
        "id": 1,
        "name": "Набор гейтов собран, минимум включён",
        "ok": all_on and not mandatory_missing,
        "evidence": ("обязательные включены: " + ", ".join(MANDATORY_GATES)
                     if all_on and not mandatory_missing
                     else ("; ".join(mandatory_missing) or "обязательный гейт выключен или отсутствует")),
    })

    # 2. Что делаем / Чего не делаем
    bodies = sections(intent)
    do_ok = section_filled(bodies.get("Что делаем", ""))
    dont_ok = section_filled(bodies.get("Чего не делаем", ""))
    checks.append({
        "id": 2,
        "name": "«Что делаем» и «Чего не делаем» заполнены",
        "ok": do_ok and dont_ok,
        "evidence": (f"Что делаем={'да' if do_ok else 'нет'}; "
                     f"Чего не делаем={'да' if dont_ok else 'нет'}"),
    })

    # 3. Квота claims
    rows = claim_rows(intent)
    small = chunk_preconditions.contour(intent) == "мелкий"
    edge_n = sum(1 for _, edge, _, _ in rows if edge)
    if small:
        quota_ok = len(rows) >= 1
        evidence = f"мелкий контур: {len(rows)} пункт(ов)"
    else:
        quota_ok = len(rows) >= 3 and edge_n >= 2
        evidence = f"полный/обычный: {len(rows)} пунктов, {edge_n} с [edge]"
    checks.append({
        "id": 3,
        "name": ("Пунктов ≥ 1 (мелкий контур)" if small
                 else "Пунктов ≥ 3, из них ≥ 2 с [edge] (полный контур)"),
        "ok": quota_ok,
        "evidence": evidence,
    })

    # 4. Процедуры
    empty = [cid for cid, _, proc, _ in rows
             if not proc or PLACEHOLDER in proc or proc in {"-", "—", "–", "…", "..."}]
    checks.append({
        "id": 4,
        "name": "У каждого пункта заполнено «Как проверить»",
        "ok": bool(rows) and not empty,
        "evidence": ("все процедуры заполнены" if rows and not empty
                     else ("лист пуст" if not rows else "без процедуры: " + ", ".join(empty))),
    })

    # 5. Инварианты
    inv_ok, inv_ev = invariants_ok(intent)
    checks.append({
        "id": 5,
        "name": "Инварианты названы",
        "ok": inv_ok,
        "evidence": inv_ev,
    })

    # 6. Открытые блокирующие
    open_blockers = OPEN_BLOCKER.findall(intent or "")
    # findall on pattern without group returns list of matches as strings for whole match... 
    # actually with no capture groups findall returns full matches
    open_count = len(re.findall(r"^- \[ \] \*\*\[блокирующий\]\*\*", intent or "", re.M))
    checks.append({
        "id": 6,
        "name": "Блокирующих вопросов без ответа нет",
        "ok": open_count == 0,
        "evidence": ("открытых блокирующих нет" if open_count == 0
                     else f"открыто блокирующих: {open_count}"),
    })

    # 7. Дыры в intent
    hole_lines = holes_in(intent or "")
    checks.append({
        "id": 7,
        "name": "Плейсхолдеров `‹…›` не осталось",
        "ok": not hole_lines,
        "evidence": ("дыр нет" if not hole_lines
                     else f"дыр: {len(hole_lines)}; первая: {hole_lines[0].strip()[:80]}"),
    })
    return checks


def check_run2(intent: str, gates: str, plan: str, exploration: str | None,
               clarification: str | None, readiness: str, root: Path, slug: str,
               d: Path) -> list[dict]:
    del gates, slug  # хэшируются во входах; критерии ниже
    small = chunk_preconditions.contour(intent) == "мелкий"
    checks = []

    open_count = len(re.findall(r"^- \[ \] \*\*\[блокирующий\]\*\*", intent or "", re.M))
    checks.append({
        "id": 1,
        "name": "Блокирующие вопросы закрыты",
        "ok": open_count == 0,
        "evidence": ("открытых блокирующих нет" if open_count == 0
                     else f"открыто блокирующих: {open_count}"),
    })

    hole_lines = holes_in(intent or "")
    checks.append({
        "id": 2,
        "name": "Плейсхолдеров не появилось",
        "ok": not hole_lines,
        "evidence": ("дыр нет" if not hole_lines
                     else f"дыр: {len(hole_lines)}; первая: {hole_lines[0].strip()[:80]}"),
    })

    touch_ok, touch_ev = touch_section_filled(intent, exploration)
    if not exploration and not small:
        # полный/обычный контур без отчёта — только если секция в intent уже заполнена
        pass
    checks.append({
        "id": 3,
        "name": "«Что придётся тронуть» заполнена разведкой",
        "ok": touch_ok,
        "evidence": touch_ev,
    })

    ex_ok, ex_ev = examples_recalculated(intent, readiness, d)
    checks.append({
        "id": 4,
        "name": "Примеры в изменённых/добавленных пунктах пересчитаны",
        "ok": ex_ok,
        "evidence": ex_ev,
    })

    rows = claim_rows(intent)
    empty = [cid for cid, _, proc, _ in rows
             if not proc or PLACEHOLDER in proc or proc in {"-", "—", "–"}]
    edge_n = sum(1 for _, edge, _, _ in rows if edge)
    if small:
        structure_ok = len(rows) >= 1 and not empty
        structure_ev = f"мелкий: {len(rows)} пунктов; пустых процедур: {len(empty)}"
    else:
        structure_ok = len(rows) >= 3 and edge_n >= 2 and not empty
        structure_ev = f"{len(rows)} пунктов, {edge_n} [edge]; пустых процедур: {len(empty)}"
    checks.append({
        "id": 5,
        "name": "После правок сохранены процедуры и минимум пунктов/[edge]",
        "ok": structure_ok,
        "evidence": structure_ev,
    })

    stor_ok, stor_ev = storage_names_evidenced(intent, exploration)
    checks.append({
        "id": 6,
        "name": "Имена объектов хранилища подтверждены свидетельствами с адресом",
        "ok": stor_ok,
        "evidence": stor_ev,
    })

    cov_ok, cov_ev = plan_claim_coverage(intent, plan, small)
    checks.append({
        "id": 7,
        "name": "Каждый claim-ID покрыт шагами плана",
        "ok": cov_ok,
        "evidence": cov_ev,
    })

    cur_ok, cur_ev = plan_currency(plan, d)
    checks.append({
        "id": 8,
        "name": "План одобрен и редакция актуальна",
        "ok": cur_ok,
        "evidence": cur_ev,
    })

    ans_ok, ans_ev = plan_respects_answers(clarification, plan)
    checks.append({
        "id": 9,
        "name": "План совместим с ответами владельца",
        "ok": ans_ok,
        "evidence": ans_ev,
    })

    sc_ok, sc_ev = mandatory_scenarios_agreed(plan)
    checks.append({
        "id": 10,
        "name": "Обязательные сценарии плана согласованы",
        "ok": sc_ok,
        "evidence": sc_ev,
    })

    api_ok, api_ev = verify_plan_external_api(root, plan)
    checks.append({
        "id": 11,
        "name": "Внешний API плана сверен с версией зависимости",
        "ok": api_ok,
        "evidence": api_ev,
    })
    path_errors = chunk_preconditions.plan_path_errors(root, plan)
    checks.append({
        "id": 12,
        "name": "Создание путей в карточках согласовано с files_to_touch",
        "ok": not path_errors,
        "evidence": "; ".join(path_errors) if path_errors else "операции согласованы",
    })
    return checks


def status_glyph(ok: bool) -> str:
    return "✅" if ok else "❌"


def project_readiness(path: Path, run: int, checks: list[dict], verdict: str) -> None:
    """Обнови таблицу и вердикт прогона; человеческие ответы не трогай."""
    existing = read(path, "") or ""
    marker = f"## Прогон {run}"
    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    rows = "\n".join(
        f"| {c['id']} | {c['name']} | {status_glyph(c['ok'])} | {c['evidence']} |"
        for c in checks
    )
    block = (
        f"{marker} — {'перед разведкой' if run == 1 else 'перед планом'}\n\n"
        f"- **Дата:** {date}\n\n"
        f"| # | Проверка | Статус | Где видно / что чинить |\n"
        f"|---|---|---|---|\n"
        f"{rows}\n"
    )

    if marker in existing:
        head, _, rest = existing.partition(marker)
        # сохранить человеческую часть прогона 1, если есть
        human = ""
        if run == 1:
            m = re.search(
                r"(\n\*\*Человеческая часть\*\*.*?)(?=\n\*\*Вердикт прогона 1:\*\*|\n## |\Z)",
                rest, re.S)
            if m:
                human = m.group(1).rstrip() + "\n"
            examples = re.search(
                r"(\n\*\*Примеры пересчитаны:\*\*.*?)(?=\n\*\*Вердикт прогона 1:\*\*|\n## |\Z)",
                rest, re.S)
            if examples:
                human += examples.group(1).rstrip() + "\n"
        # отрезать до следующего ## или конца
        next_sec = re.search(r"\n## ", rest)
        tail = rest[next_sec.start():] if next_sec else ""
        # убрать старый заголовок из rest — block уже с marker
        body = block + ("\n" + human if human else "\n") + f"**Вердикт прогона {run}:** {verdict}\n"
        text = head.rstrip() + "\n\n" + body + (tail if tail.startswith("\n##") else "")
    else:
        title = existing.strip() or f"# Готовность задачи: {path.parent.name}"
        if not title.startswith("#"):
            title = f"# Готовность задачи: {path.parent.name}\n\n" + title
        # вставить перед прогоном 2 или в конец
        other = f"## Прогон {2 if run == 1 else 1}"
        body = block + f"\n**Вердикт прогона {run}:** {verdict}\n"
        if other in existing:
            if run == 1:
                text = existing.replace(other, body + "\n" + other, 1)
            else:
                text = existing.rstrip() + "\n\n" + body
        else:
            text = title.rstrip() + "\n\n" + body
        # если title уже был в existing — не дублировать
        if existing.strip().startswith("#"):
            text = existing.rstrip() + "\n\n" + body if marker not in existing else text

    # финальная нормализация вердикта прогона
    text = re.sub(
        rf"(?m)^(\*\*Вердикт прогона {run}:\*\*)[^\n]*$",
        rf"\1 {verdict}",
        text,
        count=1,
    )
    path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")


def write_receipt(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def nested_input(digest: str | None) -> dict | None:
    """Совместимая схема: inputs.<имя>.sha256."""
    if digest is None:
        return None
    return {"sha256": digest}


def compatible_inputs(run: int, intent: str, gates: str, plan: str,
                      exploration: str | None, clarification: str | None) -> dict:
    """Совместимая схема входа читателя: только артефакты, реально записанные в витке.

    Отсутствующий необязательный артефакт не получает ключа со значением null:
    проектный читатель проверяет «ключ в inputs → читать файл и сверять хэш»,
    и null-ключ заставляет его открывать несуществующий файл (FileNotFoundError).
    Отсутствие ключа читатель трактует как «цели сверки нет».
    """
    inputs = {
        "intent.md": nested_input(sha256(intent)),
        "gates.md": nested_input(sha256(gates)),
    }
    if run == 2:
        inputs["plan.md"] = nested_input(sha256(plan))
        if exploration is not None:
            inputs["exploration-report.md"] = nested_input(sha256(exploration))
        if clarification is not None:
            inputs["clarification-report.md"] = nested_input(sha256(clarification))
    return inputs


def compatible_receipt_name(run: int, intent: str) -> str:
    """Именованная квитанция переходного периода: readiness-run-N-<intent[:12]>.json."""
    return f"readiness-run-{run}-{sha256(intent)[:12]}.json"


def write_compatible_receipt(directory: Path, slug: str, run: int, verdict: str,
                             intent: str, gates: str, plan: str,
                             exploration: str | None, clarification: str | None,
                             checks: list[dict]) -> Path:
    """Пишет квитанцию прежней схемы рядом с точечной .readiness-run-N.json."""
    payload = {
        "tool": TOOL,
        "version": VERSION,
        "slug": slug,
        "run": run,
        "verdict": verdict,
        "generated_at": utc_now(),
        "inputs": compatible_inputs(run, intent, gates, plan, exploration, clarification),
        "checks": checks,
    }
    path = directory / compatible_receipt_name(run, intent)
    write_receipt(path, payload)
    return path


def load_artifacts(root: Path, slug: str, run: int):
    d = root / ARTIFACTS_DIR / slug
    gates = read(root / ARTIFACTS_DIR / "gates.md", "")
    if gates is None or gates == "":
        # иногда набор лежит рядом с примером
        alt = read(d / "gates.md", "")
        gates = alt or ""
    intent = read(d / "intent.md", "")
    if intent is None:
        intent = ""
    readiness = read(d / "readiness.md", "") or ""
    exploration = read(d / "exploration-report.md")
    clarification = read(d / "clarification-report.md")
    plan = read(d / "plan.md", "") or ""
    return d, gates, intent, readiness, exploration, clarification, plan


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="readiness-check.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("root", type=Path)
    ap.add_argument("slug")
    ap.add_argument("--run", type=int, required=True, choices=(1, 2))
    ap.add_argument("--json", action="store_true", help="печатать квитанцию в stdout")
    try:
        args = ap.parse_args(argv)
    except SystemExit:
        return 2

    root = args.root.resolve()
    if not root.is_dir():
        print(f"корень не найден: {root}", file=sys.stderr)
        return 2
    slug = args.slug
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", slug or ""):
        print("некорректный slug", file=sys.stderr)
        return 2

    d, gates, intent, readiness, exploration, clarification, plan = load_artifacts(
        root, slug, args.run)
    if not (d / "intent.md").is_file():
        print(f"нет intent.md в {d}", file=sys.stderr)
        return 2
    if not gates.strip():
        print(f"нет gates.md в {root / ARTIFACTS_DIR}", file=sys.stderr)
        return 2

    if args.run == 1:
        checks = check_run1(intent, gates, root, slug)
        inputs = {
            "intent_sha256": sha256(intent),
            "gates_sha256": sha256(gates),
        }
    else:
        if not (d / "plan.md").is_file():
            print(f"для прогона 2 нужен plan.md в {d}", file=sys.stderr)
            return 2
        checks = check_run2(
            intent, gates, plan, exploration, clarification, readiness, root, slug, d)
        inputs = {
            "intent_sha256": sha256(intent),
            "gates_sha256": sha256(gates),
            "plan_sha256": sha256(plan),
            "exploration_sha256": sha256(exploration) if exploration is not None else None,
            "clarification_sha256": sha256(clarification) if clarification is not None else None,
        }

    ok = all(c["ok"] for c in checks)
    verdict = READY_WORD if ok else NOT_READY_WORD
    receipt = {
        "tool": TOOL,
        "version": VERSION,
        "run": args.run,
        "verdict": verdict,
        "generated_at": utc_now(),
        "inputs": inputs,
        "checks": checks,
    }
    receipt_path = d / f".readiness-run-{args.run}.json"
    d.mkdir(parents=True, exist_ok=True)

    readiness_path = d / "readiness.md"
    project_readiness(readiness_path, args.run, checks, verdict)

    if ok:
        write_receipt(receipt_path, receipt)
        if args.run == 2:
            write_approval_stamp(d, plan)
    else:
        # квитанция с вердиктом «не готова» — без статуса успеха
        write_receipt(receipt_path, receipt)
    compatible_path = write_compatible_receipt(
        d, slug, args.run, verdict, intent, gates, plan, exploration, clarification, checks)

    if args.json:
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
    else:
        failed = [c for c in checks if not c["ok"]]
        print(f"прогон {args.run}: {verdict}")
        print(f"квитанция: {receipt_path}")
        print(f"совместимая квитанция: {compatible_path}")
        for c in failed:
            print(f"  ❌ {c['id']}. {c['name']}: {c['evidence']}")
        if ok:
            print(f"  все проверки ({len(checks)}) пройдены")

    # защитный инвариант: не зовём Runner
    assert "runner-lite" not in TOOL and TOOL == "readiness-check"
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
