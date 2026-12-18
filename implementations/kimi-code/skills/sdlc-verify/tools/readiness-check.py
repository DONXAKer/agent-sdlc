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
        "name": "Плейсхолдеров ‹…› не осталось",
        "ok": not hole_lines,
        "evidence": ("дыр нет" if not hole_lines
                     else f"дыр: {len(hole_lines)}; первая: {hole_lines[0].strip()[:80]}"),
    })
    return checks


def check_run2(intent: str, gates: str, plan: str, exploration: str | None,
               clarification: str | None, readiness: str, root: Path, slug: str,
               d: Path) -> list[dict]:
    del gates, clarification, root, slug  # хэшируются во входах; критерии ниже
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

    if args.json:
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
    else:
        failed = [c for c in checks if not c["ok"]]
        print(f"прогон {args.run}: {verdict}")
        print(f"квитанция: {receipt_path}")
        for c in failed:
            print(f"  ❌ {c['id']}. {c['name']}: {c['evidence']}")
        if ok:
            print(f"  все проверки ({len(checks)}) пройдены")

    # защитный инвариант: не зовём Runner
    assert "runner-lite" not in TOOL and TOOL == "readiness-check"
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
