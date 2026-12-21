"""sdlc_common: общие хелперы инструментов Agent-SDLC — один источник вместо копий.

Здесь живёт всё, что раньше было продублировано по инструментам: вывод в UTF-8, чтение
sdlc-constants.json, разбор плана и набора, обёртка над git (с `core.quotepath=false` — иначе
не-ASCII пути приходят октальными эскейпами и молча выпадают из патчей), разбор unified diff,
запуск команды тестов через оболочку с декодированием консоли и распознаванием отсутствующего
инструмента, признак тестового пути. Импортируется из tools/, tools/gates/ и hooks/ (последний —
через sys.path на соседний скилл).
"""

import hashlib
import json
import locale
import os
import re
import shlex
import shutil
import signal
import subprocess
import threading
import xml.etree.ElementTree as ET
from collections import Counter
from contextlib import contextmanager
import sys
from pathlib import Path

# ---------------------------------------------------------------- консоль
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent


# ---------------------------------------------------------------- константы
def load_constants() -> dict:
    """sdlc-constants.json рядом с инструментом (установка) или выше по дереву (репозиторий).
    Нет нигде — жёсткие фолбэки в коде и предупреждение в stderr: молчать нельзя."""
    for base in [HERE] + list(HERE.parents)[:6]:
        cand = base / "sdlc-constants.json"
        if cand.exists():
            return json.loads(cand.read_text(encoding="utf-8"))
    print("sdlc_common: sdlc-constants.json не найден — действуют встроенные умолчания", file=sys.stderr)
    return {}


CONSTANTS = load_constants()
PLACEHOLDER = (CONSTANTS.get("placeholder") or "‹…›")[0]
HOLE_RE = re.compile(r"‹[^›\n]*›")
# Штатный readiness-check раньше писал имя проверки без бэктиков: маркер формы
# в этой фразе — упоминание, не незаполненное поле.
READINESS_MARKER_MENTION = re.compile(r"Плейсхолдеров\s+‹…›\s+не осталось")
ARTIFACTS_DIR = CONSTANTS.get("artifacts_dir", ".sdlc")
NA = CONSTANTS.get("not_applicable", "н/п")
CLAIM_RE = re.compile(r"\b" + (CONSTANTS.get("claim_id_pattern") or r"claim-[0-9]+") + r"\b")
ACTIONS = list(CONSTANTS.get("actions") or ["continue", "retry", "blocked_env", "escalate"])
AXES = list(CONSTANTS.get("axes") or ["Безопасность", "Ресурсы и скорость", "Отказы зависимостей",
                                       "Настройки", "Совместимость и данные", "Наблюдаемость"])
MANDATORY_GATES = list(CONSTANTS.get("mandatory_gates") or [
    "Сборка", "Тесты", "Scope: файлы вне плана", "Анти-обход тест-гейта", "Ревью независимым агентом"])
DEFAULT_BUDGET = int(CONSTANTS.get("attempt_default_budget", 3))
CHUNK_LINES = int((CONSTANTS.get("chunk_size_guideline") or {}).get("changed_lines", 400))
CHUNK_FILES = int((CONSTANTS.get("chunk_size_guideline") or {}).get("files", 8))
OVERWRITE_PERCENT = int(CONSTANTS.get("overwrite_threshold_percent", 50))
READINESS_VERDICTS = CONSTANTS.get("readiness_verdicts") or {}
READY_WORD = READINESS_VERDICTS.get("ready", "готова")
NOT_READY_WORD = READINESS_VERDICTS.get("not_ready", "не готова")
READY_SEPARATORS = "".join(re.escape(s) for s in
                           READINESS_VERDICTS.get("note_separators", ["—", "–", "-"]))


ACCEPTANCE_PROCEDURES_START = "<!-- sdlc-acceptance-procedures/v1:start -->"
ACCEPTANCE_PROCEDURES_END = "<!-- sdlc-acceptance-procedures/v1:end -->"
_ACCEPTANCE_BLOCK_RE = re.compile(
    r"^ {0,3}<!-- sdlc-acceptance-procedures/v1:start -->[ \t]*\n"
    r".*?^ {0,3}<!-- sdlc-acceptance-procedures/v1:end -->[ \t]*\n?",
    re.DOTALL | re.MULTILINE)


def strip_acceptance_procedure_blocks(text: str) -> str:
    """Блок процедур приёмки — служебный контракт, не содержимое секций задачи.

    Оператор дописывает `sdlc-acceptance-procedures/v1` в intent после ревью плана для
    регистрации независимой приёмки. Для сверки снимка секций этот блок вырезается — иначе
    дозапись в тело последней секции («Решения человека для handoff») меняет её хэш и ломает
    переход к chunk при уже одобренном плане. Симметрично отпечатку плана в раннере, который
    уже вырезает тот же блок (agent-sdlc #214, Runner #487 `stripAcceptanceProcedureBlocks`).
    """
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    stripped = _ACCEPTANCE_BLOCK_RE.sub("", normalized)
    stripped = re.sub(r"\n{3,}$", "\n\n", stripped)
    return stripped.rstrip()


def strip_literal_spans(line: str) -> str:
    """Убрать код в бэктиках и цитаты в «ёлочках», где ‹…› — упоминание символа.

    Осознанное ограничение: настоящая дыра ВНУТРИ «ёлочек» («…‹причина›…») механически
    неотличима от легитимной цитаты формы («Использовать ‹символ›» в подсказках шаблонов) —
    проверено на живых артефактах. Скрипт выбирает отсутствие ложных провалов; дыры внутри
    цитат остаются ручной части гейта «Заполненность артефактов» (верификатор + рецензент).
    """
    line = re.sub(r"`[^`]*`", "", line)
    line = re.sub(r"«[^»]*»", "", line)
    return line


def holes_in(text: str):
    """Строки с настоящими ‹…›: вне кода, вне цитат-упоминаний, вне fenced-блоков.

    Осознанные слепые зоны механики: ‹…› внутри «ёлочек» и внутри fenced-блоков ```…```.
    Дыры там остаются ручной части гейта (норма в SDLC.md): верификатор этапа 6 пробегает
    все артефакты витка, рецензент — свои четыре входных.

    Дыра засчитывается только парой ‹…›: голый ‹ без закрывающего › — упоминание самого
    символа в прозе («„grep -c '‹'" находит незаполненные места»), а не незаполненное
    место. Ячейка с одиночным символом без обратных кавычек не должна давать ложный провал."""
    holes, fenced = [], False
    for ln in text.splitlines():
        if ln.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if fenced:
            continue
        cleaned = READINESS_MARKER_MENTION.sub("", strip_literal_spans(ln))
        if HOLE_RE.search(cleaned):
            holes.append(ln)
    return holes


def claims_in(text) -> set:
    return set(CLAIM_RE.findall(text or ""))


def deferred_claim_chunks(plan):
    assignments = {}
    lines = (ln for ln in (plan or '').splitlines() if "Уходит следующим chunk'ам" in ln)
    clauses = (
        clause for line in lines
        for clause in re.sub(r'(chunk\s*-?\s*\d+),\s*(?=claim-\d+)', r'\1;', line, flags=re.I).split(';')
    )
    for clause in clauses:
        claims = claims_in(clause)
        targets = {int(target) for target in re.findall(r'chunk\s*-?\s*(\d+)', clause, re.I)}
        if targets:
            for claim in claims:
                assignments.setdefault(claim, set()).update(targets)
    return assignments


def plan_cards(plan):
    """Верни содержимое карточек до следующего заголовка."""
    parts = re.split(r'^### Шаг [1-9]\d*[ \t]+[^\n]+(?:\n|$)', plan or '', flags=re.M)
    return [re.split(r'^#{1,3}[ \t]+', part, maxsplit=1, flags=re.M)[0] for part in parts[1:]]


PLAN_V7 = '<!-- sdlc-template: plan v7 -->'
CARD_PLAN_MARKERS = (PLAN_V7, '<!-- sdlc-template: plan v8 -->')
PLAN_V6 = '<!-- sdlc-template: plan v6 -->'


def plan_without_fences(plan):
    return re.sub(r'(?ms)^```[^\n]*\n.*?^```[ \t]*$', '\n', plan or '')


def numbered_plan_steps(plan):
    """Нумерованные текстовые шаги плана v6: номер и исходный текст с границами."""
    visible = plan_without_fences(plan)
    section = re.search(r'(?ms)^## Шаги\s*\n(.*?)(?=^## |\Z)', visible)
    body = section.group(1) if section else visible
    matches = list(re.finditer(r'(?m)^([1-9]\d*)\.\s+\S', body))
    steps = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        steps.append((int(match.group(1)), body[match.start():end].strip()))
    return steps


def uses_numbered_v6_steps(plan):
    visible = plan_without_fences(plan)
    if (plan or '').startswith(CARD_PLAN_MARKERS):
        return False
    if re.search(r'(?m)^### Шаг [1-9]\d*[ \t]+', visible):
        return False
    return bool(numbered_plan_steps(plan)) or (plan or '').startswith(PLAN_V6)


def plan_step_text(plan, number):
    """Выбери карточку v7 или нумерованный текстовый шаг v6 без правки плана."""
    visible = plan_without_fences(plan)
    cards = re.findall(rf'(?ms)^### Шаг {int(number)}[ \t]+.*?(?=^#{{1,3}} |\Z)', visible)
    if (plan or '').startswith(CARD_PLAN_MARKERS) or cards:
        if len(cards) != 1:
            raise ValueError('Нужна одна карточка выбранного шага')
        return cards[0].strip()
    steps = numbered_plan_steps(plan)
    if not steps:
        raise ValueError('План v6 не содержит нумерованных шагов')
    found = [text for num, text in steps if num == int(number)]
    if len(found) != 1:
        raise ValueError('Нужен один нумерованный шаг выбранного номера')
    return found[0]


def describes_multiple_chunks(plan):
    """Распознай признаки нескольких chunks в тексте или таблице назначения."""
    plan = re.sub(r'(?ms)^```[^\n]*\n.*?^```[ \t]*$', '', plan or '')
    number = r'(?:[2-9]|[1-9]\d+)'
    if re.search(r'(?im)^#{1,6}[ \t]+chunk[ \t#-]+(?:[2-9]|[1-9]\d+)\b', plan):
        return True
    if re.search(r"(?im)^-[ \t]+(?:\*\*)?(?:число|количество) chunks?:\**[ \t]*(?:[2-9]|[1-9]\d+)\b", plan):
        return True
    card_mapping = {}
    card_headers = list(re.finditer(r'(?m)^### Шаг ([1-9]\d*)[ \t]+[^\n]+(?:\n|$)', plan))
    for header in card_headers:
        card = re.split(r'(?m)^#{1,3}[ \t]+', plan[header.end():], maxsplit=1)[0]
        closure = re.search(r'(?im)^\s*-\s*закрывает\s*:\s*(.*)$', card)
        if closure:
            card_mapping[int(header.group(1))] = {
                claim.lower() for claim in re.findall(r'claim-\d+', closure.group(1), re.I)
            }
    for table in re.findall(r'(?m)(?:^\|[^\n]*\|[ \t]*(?:\n|$))+', plan):
        rows = [line.strip().strip('|').split('|') for line in table.splitlines()]
        headers = [cell.strip().casefold() for cell in rows[0]]
        step_col = next((i for i, header in enumerate(headers) if header in ('шаг', 'step')), None)
        claim_col = next((i for i, header in enumerate(headers) if 'claim' in header), None)
        has_claim_mapping = (
            step_col is not None and claim_col is not None
            and any('измен' in header or 'change' in header for header in headers)
            and any('провер' in header or 'verif' in header for header in headers)
        )
        if has_claim_mapping:
            table_mapping = {}
            for row in rows[1:]:
                if step_col >= len(row) or claim_col >= len(row):
                    continue
                step_match = re.match(r'\s*([1-9]\d*)\.', row[step_col])
                claims = {claim.lower() for claim in re.findall(r'claim-\d+', row[claim_col], re.I)}
                if step_match and claims:
                    table_mapping[int(step_match.group(1))] = claims
            if len(table_mapping) > 1 and table_mapping != card_mapping:
                return True
        for col, header in enumerate(headers):
            if header not in ('chunk', 'chunks', 'чанк', 'номер chunk'):
                continue
            if any(col < len(row) and re.fullmatch(r'(?:chunk[ \t#-]*)?' + number, row[col].strip(), re.I)
                   for row in rows[1:]):
                return True
        if any(re.fullmatch(r'chunk[ \t#-]+' + number, cell.strip(), re.I)
               for row in rows[1:] for cell in row):
            return True
    return False


LINE_ESTIMATE_V7 = re.compile(r'\d+')
LINE_ESTIMATE_V6 = re.compile(r'\+(\d+)\s*/\s*[−-](\d+)')


def parse_line_estimate(raw):
    """Современная оценка — одно число; план v6 хранит «+добавлено / −удалено»."""
    text = (raw or '').strip()
    if LINE_ESTIMATE_V7.fullmatch(text):
        return int(text)
    match = LINE_ESTIMATE_V6.fullmatch(text)
    if match:
        return int(match.group(1)) + int(match.group(2))
    raise ValueError('проверь оценку числа изменённых строк')


def card_operation(card):
    match = re.search(r'(?im)^-[ \t]+(?:операция|operation):[ \t]*([^\n]+)$', card)
    if not match:
        return None
    names = {'read': 'чтение', 'change': 'изменение', 'create': 'создание'}
    value = match.group(1).strip().casefold()
    if value in names.values():
        return value
    return names.get(value, 'неизвестно')


def chunk_assignments(plan):
    """Прочитай пути, оценку строк и claims из карточек с явным номером chunk."""
    cards = plan_cards(plan)
    if not any(re.search(r'^- chunk\s*:', card, re.M | re.I) for card in cards):
        return {}
    chunks = {}
    planned = set(files_to_touch(plan))
    for index, card in enumerate(cards, 1):
        def field(name):
            values = re.findall(r'^- ' + name + r':[ \t]*(.*)$', card, re.M | re.I)
            if len(values) != 1:
                raise ValueError(f'Карточка {index}: требуется одно поле «{name}»')
            return values[0].strip()
        number, raw_lines = field('chunk'), field('оценка строк')
        if not re.fullmatch(r'[1-9]\d*', number):
            raise ValueError(f'Карточка {index}: проверь номер chunk и оценку числа изменённых строк')
        try:
            lines = parse_line_estimate(raw_lines)
        except ValueError:
            raise ValueError(f'Карточка {index}: проверь номер chunk и оценку числа изменённых строк') from None
        path = re.sub(r'[ \t]+\((?:новый|существующий)\)$', '', field('файл')).strip('`')
        reading = card_operation(card) == 'чтение'
        if not reading and path not in planned:
            raise ValueError(f'Карточка {index}: путь «{path}» отсутствует в files_to_touch')
        closure = field('закрывает')
        if not re.fullmatch(r'нет|claim-\d+(?:\s*,\s*claim-\d+)*\.?', closure):
            raise ValueError(f'Карточка {index}: укажи «закрывает: нет» или список claim-ID')
        group = chunks.setdefault(int(number), {'paths': set(), 'lines': 0, 'claims': set()})
        if not reading:
            group['paths'].add(path)
        group['lines'] += lines
        group['claims'].update(claims_in(closure))
    if max(chunks) != len(chunks):
        raise ValueError('Нумеруй chunk подряд с 1')
    missing = planned - set.union(*(group['paths'] for group in chunks.values()))
    if missing:
        raise ValueError('Пути files_to_touch не назначены chunk: ' + ', '.join(sorted(missing)))
    for claim, numbers in deferred_claim_chunks(plan).items():
        if {n for n, group in chunks.items() if n > 1 and claim in group['claims']} != numbers:
            raise ValueError('Перенос противоречит карточкам chunk для ' + claim)
    return chunks


def tests_match_patch(evidence):
    return (not evidence.get('tests_changed_tree', False)
            and evidence.get('pre_test_diff_sha256', evidence.get('diff_sha256')) == evidence.get('diff_sha256'))


def readiness_entries(readiness, n):
    return [value.strip() for value in re.findall(
        rf'^ {{0,3}}(?:[-*+][ \t]+)?[*_`]*вердикт[ \t]+прогона[ \t]+{n}[*_`]*[ \t]*:[ \t]*[*_`]*[ \t]*(.*)$',
        readiness or '', re.I | re.M)]


def readiness_verdict(readiness, n):
    values = readiness_entries(readiness, n)
    return values[-1] if values else ''


def readiness_value(raw):
    """Верни словарное значение вердикта с допустимым оформлением и пояснением."""
    value = dictionary_value(raw)
    if not value or PLACEHOLDER in raw or re.search(rf'{READY_WORD}\s*/\s*не\s+{READY_WORD}', value):
        return None
    note = rf'\s+[{READY_SEPARATORS}]\s+\S.*'
    if re.fullmatch(rf'{re.escape(NOT_READY_WORD)}(?:{note})?', value):
        return NOT_READY_WORD
    if re.fullmatch(rf'(?:✅\s*)?{re.escape(READY_WORD)}(?:[.!]|{note})?', value):
        return READY_WORD
    return None


def readiness_ok(readiness, n):
    return readiness_value(readiness_verdict(readiness, n)) == READY_WORD


def dictionary_value(value):
    """Нормализуй оформление словарного значения без изменения его смысла."""
    return re.sub(r'\s+', ' ', re.sub(r'[*_`]', '', value.casefold().replace('ё', 'е'))).strip()


def gate_switch(value):
    """Верни словарный переключатель либо None для неизвестного значения."""
    value = dictionary_value(value)
    for token in CONSTANTS['gate_switches']['values']:
        if re.fullmatch(re.escape(token) + r'(?:\s+[—–-]\s+\S.*)?', value):
            return token
    return None


def axis_outcome_kind(value):
    """Определи вид исхода по единому словарю; адресата проверяет flow-verdict."""
    value = dictionary_value(value)
    for kind, pattern in CONSTANTS['axis_outcome_patterns'].items():
        if re.fullmatch(pattern, value):
            return kind
    return None


def approval_line(plan: str) -> str:
    return next((ln for ln in (plan or "").splitlines() if "**Одобрение:**" in ln), "")


def plan_approved(plan: str) -> bool:
    """Одобрение — значащая часть строки до « / »-альтернативы шаблона.

    «Иван · 2026-08-15 / **не одобрен — …**» (не вычищенный хвост заготовки) — одобрен;
    «не одобрен — вернуться после 2026-08-20» — НЕ одобрен, дата в причине не спасает;
    «ожидается решение к 2026-08-20» — НЕ одобрен: слово ожидания сильнее даты;
    «Тест-Оператор · 2026-08-15 · источник: файл ответов» — одобрен.
    """
    raw = approval_line(plan).split("**Одобрение:**", 1)[-1]
    # отрезаем только хвост заготовки «/ не одобрен — …» (болд необязателен, пробелы любые);
    # слэш внутри значения («Иван / Оператор») не трогаем
    value = re.split(r"\s*/\s*\*{0,2}не одобрен", raw)[0]
    # Ненужность повторного решения не отменяет ранее выданные полномочия.
    value = re.sub(r"(?:отдельное\s+)?повторное\s+согласование\s+не\s+требуется", "", value, flags=re.I)
    # решение ещё не принято: отрицание или слово ожидания в значении — не одобрение,
    # даже если рядом стоит дата; сомнение трактуется как «не одобрен» (ложный провал громкий,
    # ложное «одобрен» пропускало бы неодобренный план молча)
    if re.search(r"(?<!\w)не\s|ожида|отложен|позже|вернуться|tbd|\?", value, re.I):
        return False
    authority = re.search(r"пользовател\w*\s+(?:явно\s+)?(?:поручил|разрешил|делегировал)([^;\n]*)", value, re.I)
    execution = (r"вести\s+(?:цель|задачи)\b|"
                 r"(?:выполнить|выполнение|выполнять)\s+(?:текущ\w*\s+)?(?:план\w*|реализаци\w*|задач[уи])\b|"
                 r"реализовать\s+(?:текущ\w*\s+)?(?:план|задачу|изменения)\b")
    delegated = (bool(authority and re.search(execution, authority.group(1), re.I))
                 and not re.search(r"только\s+чтени|изучить|прочитать|исследова|\bаудит|\bанализ", authority.group(1), re.I)
                 and bool(re.search(r"\$sdlc-run|AGENTS\.md|источник:\s*сообщение", value, re.I)))
    return bool(re.search(r"20\d\d", value)) or "источник: файл ответов" in value or delegated


def _concrete_size_reason(reason):
    text = (reason or "").strip()
    return bool(text) and PLACEHOLDER not in text and "‹" not in text and not re.fullmatch(
        r"нет|н/п|не указано", text.rstrip(".!"), re.I)


def _v6_size_cause(reason):
    """Прими причинную связь размера chunk в plan v6 и отклони отрицание этой связи."""
    text = (reason or "").strip()
    if not _concrete_size_reason(text):
        return False
    if re.search(
            r"причин\w*.{0,24}не\s+в\s+раздел"
            r"|не\s+из[-\s]?за\s+раздел"
            r"|не\s+потому,?\s+что.{0,40}раздел"
            r"|раздел\w*.{0,24}не\s+(?:явля\w*\s+)?причин"
            r"|не\s+связан\w*.{0,24}раздел",
            text, re.I):
        return False
    split = re.search(r"раздел", text, re.I)
    check = re.search(r"инвариант|проверк", text, re.I)
    causal = re.search(
        r"потому\s+что|оставил\w*\s+бы|нельзя\s+разделить|иначе|между\s+путями"
        r"|без\s+потери(?:\s+проверк\w*)?|неполн\w*|(?<!не\s)из[-\s]?за",
        text, re.I)
    contrast = re.search(r"не\s+только\b.+\bно\s+и\b|а\s+не\s+количество\s+файлов", text, re.I | re.S)
    if contrast and check and (split or causal):
        return True
    if check and causal and (split or re.search(r"межпутев\w*\s+инвариант", text, re.I)):
        return True
    return False


API_TYPE = r"[a-z]\w*(?:\.[a-z]\w*)*\.[A-Z]\w*(?:\.[A-Z]\w*)*"
API_CALL = re.compile(rf"\b({API_TYPE})(?:#|\.)([A-Za-z_]\w*)\s*\(([^)]*)\)")
API_CTOR = re.compile(rf"\bnew\s+({API_TYPE})\s*\(([^)]*)\)")


def plan_external_apis(plan):
    found = []
    constructors = list(API_CTOR.finditer(plan or ""))
    for match in API_CALL.finditer(plan or ""):
        if not any(item.start() <= match.start() < item.end() for item in constructors):
            found.append((match.group(1), f"{match.group(2)}({match.group(3).strip()})"))
    for match in constructors:
        found.append((match.group(1), f"({match.group(2).strip()})"))
    return list(dict.fromkeys(found))


def _resolve_pom_property(value, properties):
    seen = set()
    pattern = re.compile(r"\$\{([^{}]+)\}")
    while value not in seen:
        seen.add(value)
        resolved = pattern.sub(lambda match: properties.get(match.group(1), match.group()), value)
        if resolved == value or len(resolved) > 4096:
            break
        value = resolved
    return value


def _local_java_type(root, fqn):
    parts = fqn.split(".")
    outer = next(index for index, part in enumerate(parts) if part[0].isupper())
    relative = Path(*parts[:outer], parts[outer] + ".java")
    return any(path.is_file() for path in Path(root).glob(f"**/src/*/java/{relative.as_posix()}"))


def _api_signature_shape(signature):
    name, _, args = signature.partition("(")
    args = args.removesuffix(")").strip()
    depth = 0
    arity = int(bool(args))
    for char in args:
        if char in "<([{":
            depth += 1
        elif char in ">)]}":
            depth -= 1
        elif char == "," and not depth:
            arity += 1
    return name, arity


def project_dependency_versions(root):
    versions = {}
    root = Path(root)
    pom = root / "pom.xml"
    if pom.is_file():
        try:
            project = ET.parse(pom).getroot()
        except ET.ParseError:
            project = ET.Element("project")
        dependencies = project.findall("{*}dependencies/{*}dependency")
        properties = {}
        for element in project.findall("{*}properties/*"):
            properties[element.tag.rsplit("}", 1)[-1]] = (element.text or "").strip()
        for key in ("groupId", "artifactId", "version"):
            properties[f"project.{key}"] = project.findtext(f"{{*}}{key}", "").strip()
        for profile in project.findall("{*}profiles/{*}profile"):
            active = profile.findtext("{*}activation/{*}activeByDefault", "")
            if active.strip().lower() == "true":
                dependencies.extend(profile.findall("{*}dependencies/{*}dependency"))
                for element in profile.findall("{*}properties/*"):
                    properties[element.tag.rsplit("}", 1)[-1]] = (element.text or "").strip()
        for dependency in dependencies:
            artifact = dependency.findtext("{*}artifactId", "").strip()
            version = dependency.findtext("{*}version", "").strip()
            if artifact and version:
                versions[artifact] = _resolve_pom_property(version, properties)
    for name in ("build.gradle", "build.gradle.kts"):
        path = root / name
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace")
            for artifact, version in re.findall(
                    r"['\"][^'\"]+:([^:'\"]+):([^'\"]+)['\"]", text):
                versions[artifact] = version
    package = root / "package.json"
    if package.is_file():
        try:
            data = json.loads(package.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
        for group in ("dependencies", "devDependencies"):
            for artifact, version in (data.get(group) or {}).items():
                versions[artifact] = str(version).lstrip("^~")
    requirements = root / "requirements.txt"
    if requirements.is_file():
        for line in requirements.read_text(encoding="utf-8", errors="replace").splitlines():
            match = re.match(r"\s*([A-Za-z0-9_.-]+)\s*==\s*([^\s#]+)", line)
            if match:
                versions[match.group(1)] = match.group(2)
    return versions


def load_api_index(root):
    for candidate in (Path(root) / ".sdlc" / "project" / "api-index.json",
                      Path(root) / "api-index.json"):
        if candidate.is_file():
            try:
                return json.loads(candidate.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                return None
    return None


def plan_api_evidence(plan):
    rows = []
    body = ""
    active = False
    for line in (plan or "").splitlines():
        if line.startswith("## "):
            active = line[3:].strip().casefold() == "внешний api"
            continue
        if not active or not line.strip().startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 4 or cells[0] in ("Версия", "") or set(cells[0]) <= {"-", ":"}:
            continue
        rows.append({"version": cells[0], "fqn": cells[1], "signature": cells[2], "source": cells[3]})
    return rows


def _indexed_api_dependencies(index, version, fqn, signature):
    if not isinstance(index, dict):
        return
    for dependency, item in index.items():
        if not isinstance(item, dict) or str(item.get("version")) != str(version):
            continue
        kind = item.get("types", {}).get(fqn) or {}
        pool = kind.get("constructors", []) if signature.startswith("(") else kind.get("methods", [])
        if signature in pool:
            yield dependency


def verify_plan_external_api(root, plan):
    """Сверь предложенный внешний API с версией зависимости и первичным свидетельством."""
    proposed = [(fqn, signature) for fqn, signature in plan_external_apis(plan)
                if not _local_java_type(root, fqn)]
    evidence = plan_api_evidence(plan)
    if not proposed and not evidence:
        return True, "внешний API в плане не заявлен"
    index = load_api_index(root)
    versions = project_dependency_versions(root)
    problems = []
    evidenced = {(row["fqn"], row["signature"]) for row in evidence}
    for fqn, signature in proposed:
        alternatives = {candidate for name, candidate in evidenced if name == fqn
                        and _api_signature_shape(candidate) == _api_signature_shape(signature)}
        if (fqn, signature) not in evidenced and len(alternatives) != 1:
            problems.append(f"{fqn} {signature}: не проверен")
    for row in evidence:
        fqn, signature = row["fqn"], row["signature"]
        if (not row["version"] or not row["source"]
                or "‹" in row["version"] or "‹" in row["source"]):
            problems.append(f"{fqn} {signature}: не проверен")
            continue
        dependencies = list(_indexed_api_dependencies(index, row["version"], fqn, signature))
        if not dependencies:
            problems.append(f"{fqn} {signature}: не проверен")
        elif not any(versions.get(dependency) == row["version"] for dependency in dependencies):
            problems.append(f"{fqn} {signature}: версия {row['version']} не разрешена проектом")
    if problems:
        return False, "; ".join(problems[:6])
    return True, f"подтверждено вызовов: {len(evidenced)}"


def size_explained(plan):
    text = re.sub(r"<!--.*?(?:-->|\Z)|^```[^\n]*\n.*?(?:^```[^\n]*|\Z)", "", plan or "", flags=re.M | re.S)
    label = "почему этот chunk больше ориентира"
    field = re.search(rf"^[ \t]*(?:[-*] +)?(?:\*\*)?{label}\**[ \t]*[:—–-]\**[ \t]*(.+)$", text, re.I | re.M)
    section = re.search(rf"^#{{2,6}} +{label}[ \t]*\n(.*?)(?=^#|\Z)", text, re.I | re.M | re.S)
    v6 = (plan or "").startswith(PLAN_V6)
    v7 = (plan or "").startswith(CARD_PLAN_MARKERS)
    for match in (field, section):
        reason = match.group(1) if match else ""
        if v6:
            if _v6_size_cause(reason):
                return True
        elif _concrete_size_reason(reason):
            return True
    if v7:
        return False
    legacy = re.search(
        r"^##[ \t]+Распределение chunk(?:['’]?ей|ов|s)?[ \t]*\n(.*?)(?=^## |\Z)",
        text, re.I | re.M | re.S)
    if not legacy:
        return False
    body = legacy.group(1)
    labeled = re.search(
        r"^[ \t]*(?:[-*] +)?(?:\*\*)?(?:почему|причина|обоснование)(?: этот chunk больше ориентира)?\**[ \t]*[:—–-]\**[ \t]*(.+)$",
        body, re.I | re.M)
    if labeled and ((v6 and _v6_size_cause(labeled.group(1)))
                    or (not v6 and _concrete_size_reason(labeled.group(1)))):
        return True
    for line in body.splitlines():
        if v6:
            if _v6_size_cause(line):
                return True
        elif re.search(r"потому что|нельзя разделить|больше ориентира|межпутев\w* инвариант", line, re.I):
            if _concrete_size_reason(line):
                return True
    return False


def task_profile(intent):
    values = re.findall(r'^\*\*Профиль задачи:\*\*[ \t]*(\S+)[ \t]*\r?$', intent or '', re.M)
    if len(values) == 1 and values[0] in ('bugfix', 'feature', 'service-from-scratch', 'docs-config'):
        return values[0]
    return None


def profile_gate_errors(intent, gates):
    profile = task_profile(intent)
    if not profile:
        return []
    enabled = {name for name, _, _ in enabled_gates(gates or '', 'этап 6')}
    required = set()
    runtime = '**Воспроизведение:** runtime' in (intent or '').splitlines()
    if profile in ('feature', 'service-from-scratch') or (profile == 'bugfix' and not runtime):
        required.add('Сверка тестов с claims')
    if profile == 'bugfix' and not runtime:
        required.add('Тесты красные на базе')
    return [f'Профиль {profile} требует гейт «{name}»' for name in sorted(required - enabled)]


def preparation_checks(intent, plan, readiness, small=False):
    """Один контракт формы и mapping для раннего и итогового этапов."""
    claim_rows = [(match.group(1), line) for line in (intent or '').splitlines()
                  if (match := re.match(r'^\s*\|\s*`?(claim-\d+)\b[^|]*\|', line))]
    rows = [line for _, line in claim_rows]
    cells = [[cell.strip() for cell in row.split('|')] for row in rows]
    ci, cp = claims_in(intent), claims_in(plan)
    checks = [
        (ci == cp and bool(ci), 'claims intent == plan',
         f'пропущены: {sorted(ci - cp)}; неизвестны: {sorted(cp - ci)}'),
        (bool(rows), 'в листе есть строки claim-N', 'таблица листа пуста или не по форме'),
        (all(len(c) > 3 and c[2] and c[3] for c in cells),
         'у каждого claim заполнено «Как проверить»', 'есть строка листа без процедуры проверки'),
        (set().union(*(claims_in(row.split("|")[1]) for row in rows)) == ci if rows else False,
         'все claim-ID заданы строками таблицы', 'claim-ID вне канонической таблицы'),
    ]
    counts = Counter(cid for cid, _ in claim_rows)
    duplicates = sorted(cid for cid, count in counts.items() if count > 1)
    if duplicates:
        checks.append((False, 'claim-ID уникальны', 'повторные ID: ' + ', '.join(duplicates)))
    if '**Профиль задачи:**' in (intent or '') or '**Маршрут:** пилотный' in (intent or '').splitlines():
        checks.append((bool(task_profile(intent)), 'профиль задачи распознан',
                       'укажи один профиль задачи на отдельной строке'))
    cards = plan_cards(plan)
    try:
        groups = chunk_assignments(plan)
        if groups:
            assigned = set.union(*(group['claims'] for group in groups.values()))
            if assigned != ci:
                raise ValueError('Проверь назначение claims карточкам: ' + ', '.join(sorted(assigned ^ ci)))
        elif not deferred_claim_chunks(plan) and describes_multiple_chunks(plan):
            raise ValueError('Используй карточки «### Шаг N» с номером chunk и полем «закрывает»')
    except ValueError as error:
        checks.append((False, 'распределение по chunk задано в плане', str(error)))
    supports, closes, malformed = set(), set(), False
    for card in cards:
        direct = [value.strip() for value in re.findall(r'^- закрывает:[^\S\n]*([^\n]*)', card, re.M)]
        related = re.findall(r'^- обеспечивает проверку:[^\S\n]*([^\n]*)', card, re.M)
        if related:
            ids = claims_in(related[0])
            malformed |= len(related) != 1 or direct != ['нет'] or not ids
            supports.update(ids)
        elif direct:
            closes.update(claims_in(direct[0]))
    if supports or malformed:
        deferred = re.search(r'^- \*\*Уходит следующим chunk.ам:\*\*([^\n]+)', plan, re.M)
        uncovered = supports - closes - claims_in(deferred[1] if deferred else '')
        checks.append((not malformed and not uncovered, 'вспомогательные шаги обеспечивают проверку',
                       'укажи «закрывает: нет» и известные claim-ID; '
                       f'без закрывающего шага или явного переноса: {sorted(uncovered)}'))
    if not small and not task_profile(intent):
        checks.append((len(rows) >= 3 and sum('[edge]' in row for row in rows) >= 2,
                       'полный контур: ≥3 пунктов, ≥2 [edge]', 'недостаточно строк или граничных случаев'))
    for n in (1, 2):
        entries = readiness_entries(readiness, n)
        if len(entries) > 1:
            checks.append((False, f'readiness: прогон {n} — неоднозначный вердикт', 'оставь одну строку вердикта для номера прогона'))
            continue
        verdict = entries[0] if entries else ''
        value = readiness_value(verdict)
        if n == 1 and value == NOT_READY_WORD:
            checks.append((True, 'readiness: прогон 1 — историческая диагностика',
                           f'вердикт: {verdict or "отсутствует"}; допуск определяет прогон 2'))
            continue
        checks.append((value == READY_WORD, f'readiness: прогон {n} — «готова»',
                       f'вердикт: {verdict or "отсутствует"}; '
                       f'ожидается: {READY_WORD} или {READY_WORD} — пояснение'))
    return checks


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="surrogateescape")).hexdigest()


def read(path: Path, default=None):
    return path.read_text(encoding="utf-8", errors="replace") if path.exists() else default


def defect_class_value(value):
    """Сними внешнее оформление класса, сохрани внутреннюю пунктуацию имени."""
    value = value.strip()
    for _ in range(3):
        match = re.fullmatch(r'(\*\*|__|`|\*|_)(.+)\1', value)
        if not match:
            break
        value = match.group(2).strip()
    return re.sub(r'\s+', ' ', value.casefold().replace('ё', 'е'))


def defect_class_catalog(gates_text=''):
    """Канонический словарь и явно объявленные проектные классы; пунктуация имён значима."""
    canonical = set(CONSTANTS.get('defect_classes', ()))
    aliases = dict(CONSTANTS.get('defect_class_aliases', {}))
    project, errors = set(), []
    section = re.search(r'^## Классы дефектов проекта\s*\n(.*?)(?=^## |\Z)', gates_text or '', re.M | re.S)
    if section:
        for line in section.group(1).splitlines():
            if not line.lstrip().startswith('- ') or line.strip() == '- своих классов нет':
                continue
            match = re.fullmatch(r'\s*-\s+(?:`([^`]+)`|(.+?))\s+—\s+(\d{4}-\d{2}-\d{2})\s*', line)
            if not match:
                errors.append('Класс проекта объявляется строкой «- `имя` — YYYY-MM-DD»: ' + line.strip())
                continue
            name = (match.group(1) or match.group(2)).strip()
            existing = {defect_class_value(item) for item in canonical | set(aliases) | project}
            if not name or defect_class_value(name) in existing:
                errors.append('Неоднозначное или повторное имя класса проекта: ' + name)
                continue
            project.add(name)
    return {'canonical': canonical, 'project': project, 'aliases': aliases, 'errors': errors}


def defect_class_name(value, catalog):
    """Общий разбор для новых записей и наблюдательных метрик без переписывания источника."""
    raw = (value or '').strip()
    if raw.strip('*`_').strip().casefold() in {'', 'н/п', 'нет', 'не применимо', 'none', 'n/a', '-'}:
        return None, None
    normalized = defect_class_value(raw)
    names = {defect_class_value(name): name for name in catalog['canonical'] | catalog['project']}
    if normalized in names:
        return names[normalized], None
    aliases = {defect_class_value(alias): name for alias, name in catalog['aliases'].items()}
    if normalized in aliases and aliases[normalized] in catalog['canonical']:
        return aliases[normalized], None
    expected = ', '.join(sorted(catalog['canonical'] | catalog['project']))
    return raw, f'Неизвестный класс дефекта «{raw}»: ожидается {expected}; проектный класс объяви в наборе проекта'


# ---------------------------------------------------------------- план и набор
def base_sha_of(plan_text: str):
    m = re.search(r"\*\*База:\*\*\s*`?([0-9a-fA-F]{7,40})", plan_text or "")
    return m.group(1) if m else None


def require_base_sha(plan_text: str) -> str:
    sha = base_sha_of(plan_text)
    if not sha:
        raise SystemExit("в plan.md нет поля «База» с sha — базу diff'а взять неоткуда")
    return sha


GATE_ROW = re.compile(r"^\|\s*([^|]+?)\s*\|\s*([^|]*?)\s*\|\s*([^|]*?)\s*\|\s*([^|]*)\|", re.M)


def gate_rows(gates_text: str):
    """[(имя, вкл, этап, чем)] по всем строкам таблицы набора (кроме заголовка и разделителя)."""
    rows = []
    for m in GATE_ROW.finditer(gates_text or ""):
        name, on, stage, how = (g.strip() for g in m.groups())
        if name in ("Гейт", "") or set(name) <= {"-", ":"}:
            continue
        rows.append((name, on, stage, how))
    return rows


def enabled(on_cell: str) -> bool:
    return gate_switch(on_cell) == CONSTANTS['gate_switches']['enabled']


def gate_configuration_errors(text: str, root=None, slug=None):
    """Проверь переключатели только в таблице набора, без таблиц долга и журнала."""
    table, active = [], False
    for line in (text or '').splitlines():
        if re.match(r'^\|\s*Гейт\s*\|\s*Вкл\s*\|', line):
            active = True
        elif active and not line.startswith('|'):
            active = False
        if active:
            table.append(line)
    debt = {}
    debt_active = False
    for line in (text or '').splitlines():
        if re.match(r'^\|\s*Гейт\s*\|\s*Где должен стоять\s*\|', line):
            debt_active = True
            continue
        if debt_active and not line.startswith('|'):
            debt_active = False
        if debt_active:
            cells = [cell.strip().replace(r'\|', '|') for cell in re.split(r'(?<!\\)\|', line.strip().strip('|'))]
            if len(cells) in (5, 7):
                debt[cells[0]] = cells[1:]
    errors = []
    rows = gate_rows('\n'.join(table))
    for name in MANDATORY_GATES:
        if not any(row[0] == name for row in rows):
            errors.append((name, 'Обязательный гейт отсутствует в наборе'))
    for name, on, _, _ in rows:
        if gate_switch(on) is None:
            expected = ', '.join(CONSTANTS['gate_switches']['values'])
            errors.append((name, f'Неизвестное значение «Вкл»: {on!r}; ожидается: {expected}'))
        elif name in MANDATORY_GATES and not enabled(on):
            errors.append((name, 'Обязательный гейт нельзя выключить'))
        elif not enabled(on):
            record = debt.get(name)
            if (not record or any(not cell or '‹' in cell or cell == NA for cell in record)
                    or not re.match(r'^(?:проверяет руками|риск принят):\s*\S', record[1])
                    or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', record[2])):
                errors.append((name, 'Выключенный гейт требует закрытия долга: способ, дата и ответственный'))
            elif len(record) != 6:
                errors.append((name, 'Старое закрытие долга не задаёт область; укажи виток или переносимый риск'))
            else:
                stage, how, date, who, scope, proof = record
                if scope == 'проект':
                    if not how.startswith('риск принят:') or not re.match(r'^пересмотр:\s*\S', proof):
                        errors.append((name, 'Переносимый риск требует причину и условие «пересмотр:»'))
                    if re.search(r'(?:\.sdlc/|artifact:)', how + ' ' + proof):
                        errors.append((name, 'Результат другого витка не является переносимым риском'))
                elif re.fullmatch(r'виток:[A-Za-z0-9][A-Za-z0-9._-]*', scope):
                    scope_slug = scope.split(':', 1)[1]
                    if root is not None and slug is None:
                        errors.append((name, 'Контекстное закрытие долга требует текущий slug; передай --slug'))
                    if slug is not None and scope_slug != slug:
                        errors.append((name, f'Закрытие долга относится к другому витку: {scope_slug}'))
                    if not proof.startswith('artifact:'):
                        errors.append((name, 'Закрытие витка требует свидетельство artifact:<путь в витке>'))
                    else:
                        relative = Path(proof[len('artifact:'):].strip().strip('`'))
                        if (relative.is_absolute() or '..' in relative.parts or not relative.parts
                                or '\\' in str(relative) or ':' in str(relative)):
                            errors.append((name, 'Путь свидетельства долга должен находиться внутри витка'))
                        elif root is not None:
                            directory = Path(root) / ARTIFACTS_DIR / scope_slug
                            target = directory / relative
                            if not target.resolve().is_relative_to(directory.resolve()) or not target.is_file():
                                errors.append((name, 'Свидетельство закрытия долга отсутствует или выходит за виток'))
                    referenced = re.findall(r'\.sdlc/([A-Za-z0-9._-]+)/', how + ' ' + proof)
                    if any(other != scope_slug for other in referenced):
                        errors.append((name, 'Закрытие долга ссылается на результат другого витка'))
                else:
                    errors.append((name, 'Область долга должна быть «виток:<slug>» или «проект»'))
    return errors


def gate_prerequisites(text: str):
    """{гейт: [предпосылки]} из секции «Предпосылки среды» и ошибки конфигурации.

    Секция необязательна: без неё гейт проверяется только по исполнимости команды.
    Предпосылки — среда сверх исполнителя (демон контейнеров, версия JDK, git-bash, ASCII-путь);
    неизвестное имя — ошибка конфигурации, а не молчаливое «повезло».
    """
    known = {row[0] for row in gate_rows(text or "")}
    allowed = CONSTANTS["gate_prerequisites"]
    mapping, errors = {}, []
    active = False
    for line in (text or "").splitlines():
        if line.strip() == "## Предпосылки среды":
            active = True
            continue
        if active and line.startswith("## "):
            break
        if not active or not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 2 or cells[0] in ("Гейт", "") or set(cells[0]) <= {"-", ":"}:
            continue
        gate, raw = cells
        if "‹" in gate or "‹" in raw:
            errors.append(f"Предпосылки гейта «{gate}» не заполнены")
            continue
        if gate not in known:
            errors.append(f"Предпосылки объявлены для гейта «{gate}», которого нет в наборе")
            continue
        if raw in ("н/п", "нет", ""):
            continue
        names = [n.strip() for n in raw.split(",") if n.strip()]
        for name in names:
            if name not in allowed:
                errors.append(f"Неизвестная предпосылка «{name}» гейта «{gate}»; "
                              f"допустимо: {', '.join(allowed)}")
        mapping[gate] = names
    return mapping, errors


def enabled_gates(gates_text: str, stage=None):
    """[(имя, этап, чем)] включённых строк; stage — фильтр по колонке «Где отчитывается»."""
    return [(n, st, how) for n, on, st, how in gate_rows(gates_text)
            if enabled(on) and (stage is None or st == stage)]


def gate_enabled(gates_text: str, name: str) -> bool:
    return any(n == name for n, _, _ in enabled_gates(gates_text))


def command_of(how_cell: str):
    """Команда — только целиком в обратных кавычках (SDLC.md: проза командой не считается)."""
    m = re.search(r"`([^`]+)`", how_cell or "")
    return m.group(1).strip() if m else None


def tests_cmd_of(gates_text: str):
    for n, _, how in enabled_gates(gates_text):
        if n == "Тесты":
            return command_of(how)
    return None


def require_tests_cmd(gates_text: str) -> str:
    cmd = tests_cmd_of(gates_text)
    if not cmd:
        raise SystemExit("в наборе нет команды «Тесты» в обратных кавычках — укажи --tests-cmd")
    return cmd


def planned_paths(plan_text: str, root=None):
    """Верни пути и явно объявленные операции из таблицы files_to_touch."""
    sec = next((s for s in re.split(r"^## ", plan_text or "", flags=re.M) if s.startswith("files_to_touch")), "")
    paths = []
    for ln in sec.splitlines():
        if not ln.startswith("|"):
            continue
        cells = [c.strip().strip("`") for c in ln.strip().strip("|").split("|")]
        if not cells or cells[0] in ("Путь", "") or set(cells[0]) <= {"-"}:
            continue
        if PLACEHOLDER in cells[0]:
            continue
        action = cells[1] if len(cells) > 1 else ''
        operation = action.split(maxsplit=1)[0] if action else ''
        if ((plan_text or '').startswith(PLAN_V6)
                and re.match(r'(?:создать|создаём|создаем|создай|добавить|добавляем|добавим)\b',
                             action, re.I)
                and not _planned_path_exists(root, cells[0])):
            operation = '[new]'
        paths.append((cells[0], operation))
    return paths


def _planned_path_exists(root, name):
    if root is None or not name:
        return False
    path = Path(root) / name
    return path.exists() or path.is_symlink()


def files_to_touch(plan_text: str):
    return [path for path, _ in planned_paths(plan_text)]


def artifact_targets(root, d):
    """Разреши точные целевые пути; материалы текущего витка не являются целью."""
    from pathlib import PurePosixPath
    targets = []
    for name in files_to_touch(read(d / 'plan.md', '')):
        if not name.startswith(ARTIFACTS_DIR + '/'):
            continue
        path = PurePosixPath(name)
        target = root / name
        if (path.is_absolute() or '..' in path.parts or '\\' in name or ':' in name
                or any(char in name for char in '*?[') or '.git' in path.parts
                or target.resolve().is_relative_to(d.resolve())
                or not target.resolve().is_relative_to(root.resolve())
                or target.is_dir() or target.is_symlink()):
            raise ValueError(f'Недопустимая цель .sdlc: {name}')
        if not artifact_observed(name, [name], d):
            raise ValueError(f'Служебный артефакт не может быть целью: {name}')
        targets.append(name)
    return sorted(set(targets))


def artifact_observed(name, targets, d=None):
    """Проверяй также соседние файлы цели, чтобы не скрывать выход за scope."""
    from pathlib import PurePosixPath
    if not targets or not name.startswith(ARTIFACTS_DIR + '/'):
        return False
    if d is not None and name.startswith(f'{ARTIFACTS_DIR}/{d.name}/'):
        return False
    parts = PurePosixPath(name).parts[1:]
    if any(part.startswith(('.chunk-', '.runner', '.snapshot-'))
           or part in ('base-snapshot', '.active', '.scope.json', '.review-lock', '.claims-lock', '.gate-run.lock',
                       '.events.ndjson')
           for part in parts):
        return False
    return not re.fullmatch(
        r'(?:intent|readiness|plan(?:-v\d+)?|handoff|exploration-report|clarification-report|acceptance-checks|seed-log|retro-report|state|git-operation(?:-[\w-]+)?)\.(?:md|json)|chunk-\d+-.*|verification-report-.*', parts[-1])


def gate_context(root, d, command, chunk=None, attempt=None, layer=None, allow_pending_patch=False):
    """Разреши только объявленные входы команды из подтверждённого контекста вызова."""
    path = root / ARTIFACTS_DIR / 'gate-context.json'
    if not path.exists():
        return {}
    contract = json.loads(path.read_text(encoding='utf-8-sig'))
    if (not isinstance(contract, dict) or contract.get('version') != 1
            or not isinstance(contract.get('commands'), list)):
        raise ValueError('Ошибка конфигурации: недопустимый gate-context.json')
    matches = [item for item in contract['commands'] if isinstance(item, dict) and item.get('command') == command]
    if len(matches) > 1:
        raise ValueError('Ошибка конфигурации: команда контекста объявлена повторно')
    if not matches:
        return {}
    inputs = matches[0].get('inputs')
    if not isinstance(inputs, dict) or not inputs:
        raise ValueError('Ошибка конфигурации: входы команды не объявлены')
    values = {'slug': d.name, 'chunk': str(chunk) if chunk is not None else None,
              'attempt': str(attempt) if attempt is not None else None, 'layer': layer,
              'patch': str(d / f'chunk-{chunk}-attempt-{attempt}-diff.patch')
              if chunk is not None and attempt is not None else None,
              'chunk_patch': str(d / f'chunk-{chunk}-attempt-{attempt}-chunk.patch')
              if chunk is not None and attempt is not None else None}
    result = {}
    for name, source in inputs.items():
        if not re.fullmatch('[A-Za-z_][A-Za-z0-9_]*', name) or not isinstance(source, str) or source not in values:
            raise ValueError('Ошибка конфигурации: неизвестный вход команды')
        value = values[source]
        if value is None or not str(value).strip():
            raise ValueError(f'Ошибка конфигурации: отсутствует подтверждённый вход {source}')
        if source in ('chunk', 'attempt') and not re.fullmatch('[1-9][0-9]*', value):
            raise ValueError(f'Ошибка конфигурации: недопустимый вход {source}')
        if source == 'slug' and (not re.fullmatch(r'[\w.-]+', value) or value in ('.', '..')):
            raise ValueError('Ошибка конфигурации: недопустимый slug')
        if source in ('patch', 'chunk_patch'):
            if not all(re.fullmatch('[1-9][0-9]*', str(item)) for item in (chunk, attempt)):
                raise ValueError('Ошибка конфигурации: недопустимый адрес патча')
            patch = Path(value)
            if not patch.resolve().is_relative_to(d.resolve()) or patch.is_symlink():
                raise ValueError('Ошибка конфигурации: патч выходит за каталог витка')
            if not allow_pending_patch and not patch.is_file():
                raise ValueError('Ошибка конфигурации: патч отсутствует')
        result[name] = value
    return result


# ---------------------------------------------------------------- git
GIT_BASE = ["git", "-c", "core.quotepath=false"]


def git_run(args, cwd, input=None):
    """(rc, stdout, stderr) — байты декодируются вручную, переводы строк не трогаются."""
    try:
        proc = subprocess.run(GIT_BASE + list(args), cwd=cwd, capture_output=True, input=input,
                              stdin=subprocess.DEVNULL if input is None else None)
    except FileNotFoundError:
        return 127, "", "git: not found"
    return proc.returncode, proc.stdout.decode("utf-8", errors="surrogateescape"), \
        proc.stderr.decode("utf-8", errors="replace")


def git_out(args, cwd):
    rc, out, _ = git_run(args, cwd)
    return out if rc == 0 else None


def git_ok(args, cwd) -> bool:
    return git_run(args, cwd)[0] == 0


_OCT = re.compile(r"\\([0-7]{3})")


def unquote_git_path(p: str) -> str:
    """Развернуть путь в кавычках с октальными эскейпами (на случай quotepath у чужого git)."""
    p = p.strip()
    if len(p) >= 2 and p[0] == '"' and p[-1] == '"':
        inner = p[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        raw = _OCT.sub(lambda m: chr(int(m.group(1), 8)), inner)
        try:
            return raw.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            return raw
    return p


# ---------------------------------------------------------------- оболочка и консоль
MISSING_TOOL_RE = re.compile(
    r"command not found|not recognized as an internal or external command|"
    r"No such file or directory|не является внутренней или внешней|"
    r"is not recognized|CreateProcess error=2|No Java runtime|JAVA_HOME is not set", re.I)
CMD_MISSING_TOOL_RE = re.compile(
    r"""^\s*(['"])(.+?)\1\s+(?:is not recognized as an internal or external command|"""
    r"не является внутренней или внешней)", re.I)


def decode_console(raw: bytes) -> str:
    """utf-8, затем кодировки консоли Windows (cmd.exe пишет в OEM cp866), последняя — с заменой."""
    candidates = ["utf-8"]
    if sys.platform.startswith("win"):
        candidates += ["cp866", "cp1251"]
    candidates.append(locale.getpreferredencoding(False) or "utf-8")
    for enc in candidates:
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def windows_path_separators(cmd: str) -> bool:
    """Найди вне кавычек разделитель пути Windows, а не POSIX-эскейп пробела."""
    quote, i, text = "", 0, cmd or ""
    while i < len(text):
        char = text[i]
        if quote:
            if char == quote:
                quote = ""
            i += 1
            continue
        if char in ("'", '"'):
            quote = char
        elif char == "\\" and i + 1 < len(text) and text[i + 1] not in " \t":
            return True
        i += 1
    return False


def windows_batch_command(cmd: str) -> bool:
    """Выбери cmd.exe только для batch-команд с синтаксисом Windows."""
    words, word, quoted = [], [], False
    text, i = cmd or "", 0
    while i < len(text):
        char = text[i]
        if char == '"':
            quoted = not quoted
        elif char == '^' and not quoted and i + 1 < len(text):
            i += 1
            word.append(text[i])
        elif char.isspace() and not quoted:
            if word:
                words.append(''.join(word))
                word = []
                if words[0].lower() not in ("call", "@call") or len(words) == 2:
                    break
        else:
            word.append(char)
        i += 1
    if word:
        words.append(''.join(word))
    if words and words[0].lower() in ("call", "@call"):
        words.pop(0)
    if not words or not words[0].lower().removeprefix("@").endswith((".bat", ".cmd")):
        return False
    # Git Bash должна обрабатывать POSIX-пути и синтаксис аргументов.
    # Иначе cmd.exe меняет смысл ./script.cmd и переменных $NAME.
    if words[0].removeprefix("@").startswith("./"):
        return False
    quote, escaped, boundary = "", False, True
    for char in text:
        if escaped:
            escaped, boundary = False, False
            continue
        if quote:
            if char == quote:
                quote = ""
            elif char in ("$", "`") and quote == '"':
                return False
            elif char == "\\" and quote == '"':
                escaped = True
            continue
        if char == "'":
            return False
        if char == '"':
            quote, boundary = char, False
        elif char in ("$", "`"):
            return False
        elif char == ";":
            return False
        elif char == "#" and boundary:
            return False
        else:
            boundary = char.isspace() or char in ";|&()"
    return True


def command_tokens(cmd: str, posix=None) -> list:
    """Разбери простую команду по правилам оболочки run_shell, без исполнения."""
    if posix is None:
        windows = sys.platform.startswith("win")
        posix = (not windows or (bool(git_bash()) and not windows_batch_command(cmd)
                                 and not windows_path_separators(cmd)))
    if posix:
        # В POSIX # начинает комментарий только в начале слова, вне кавычек.
        clean, quote, escaped, comment, boundary = [], '', False, False, True
        for char in cmd or '':
            if comment:
                if char != '\n':
                    continue
                comment = False
            if escaped:
                # shlex сохраняет эти escape в двойных кавычках, а POSIX shell снимает их.
                if quote == '"' and char in '$`':
                    clean.pop()
                clean.append(char)
                escaped, boundary = False, False
                continue
            if char == '\\' and quote != "'":
                escaped = True
            elif quote:
                if char == quote:
                    quote = ''
            elif char in ("'", '"'):
                quote = char
            elif char == '#' and boundary:
                comment = True
                continue
            clean.append(char)
            boundary = not quote and (char.isspace() or char in ';|&()')
        parts = shlex.split(''.join(clean), posix=True)
    else:
        # cmd.exe: обратная косая черта остаётся частью пути, ^ экранирует вне кавычек.
        parts, word, quoted, started = [], [], False, False
        text, i = cmd or "", 0
        while i < len(text):
            char = text[i]
            if char == '"':
                quoted, started = not quoted, True
            elif char == '^' and not quoted and i + 1 < len(text):
                i += 1
                word.append(text[i])
                started = True
            elif char.isspace() and not quoted:
                if started:
                    parts.append(''.join(word))
                    word, started = [], False
            else:
                word.append(char)
                started = True
            i += 1
        if quoted:
            raise ValueError("Незакрытые двойные кавычки")
        if started:
            parts.append(''.join(word))
    if posix:
        while parts and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", parts[0]):
            parts.pop(0)
    else:
        while parts and parts[0].lower() in ("call", "@call"):
            parts.pop(0)
        if parts and parts[0].startswith("@"):
            parts[0] = parts[0][1:]
    return parts


def first_token(cmd: str) -> str:
    parts = command_tokens(cmd)
    return parts[0] if parts else ""


def git_bash():
    """Git Bash на Windows (не WSL-заглушка из System32): рядом с git.exe или в стандартных путях."""
    if not sys.platform.startswith("win"):
        return None
    cands = []
    git_exe = shutil.which("git")
    if git_exe:
        g = Path(git_exe).resolve()
        cands += [g.parents[1] / "bin" / "bash.exe", g.parents[1] / "usr" / "bin" / "bash.exe",
                  g.parents[2] / "bin" / "bash.exe", g.parents[2] / "usr" / "bin" / "bash.exe"]
    for pf in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", "")):
        if pf:
            cands += [Path(pf) / "Git" / "bin" / "bash.exe", Path(pf) / "Git" / "usr" / "bin" / "bash.exe"]
    for c in cands:
        if c.exists():
            return str(c)
    b = shutil.which("bash")
    return None if not b or "system32" in b.lower() else b


@contextmanager
def execution_lock(path):
    """Удерживай системную блокировку до окончания операции."""
    with path.open('a+b') as lock:
        lock.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ValueError(f'Уже выполняется операция: {path.name}') from error
        yield


_execution_cancelled = None


def watch_execution_owner(pipe):
    """Свяжи запуск команды с временем жизни родителя через закрытие канала."""
    global _execution_cancelled
    _execution_cancelled = threading.Event()

    def watch():
        os.read(pipe.fileno(), 1)
        _execution_cancelled.set()

    threading.Thread(target=watch, daemon=True).start()


def require_execution_owner():
    if _execution_cancelled is not None and _execution_cancelled.is_set():
        raise ValueError('Родительская сессия закрылась; результат не опубликован')


def process_cwd(cwd):
    """Передай процессу абсолютную рабочую папку, включая не-ASCII путь."""
    if cwd is None:
        raise ValueError("Рабочая папка процесса не задана")
    path = Path(cwd).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    if not path.is_dir():
        raise ValueError(f"Рабочая папка процесса недоступна: {path}")
    return str(path)


def run_shell(cmd: str, cwd, env=None):
    """Запусти команду в оболочке, совместимой с её синтаксисом."""
    bash = git_bash()
    windows = sys.platform.startswith("win")
    windows_cmd = windows and (windows_batch_command(cmd) or windows_path_separators(cmd))
    workdir = process_cwd(cwd)
    if windows_cmd:
        comspec = (env or os.environ).get("COMSPEC", r"C:\Windows\System32\cmd.exe")
        # shell=True на Windows передаёт исходную строку в cmd /c без потери кавычек и \.
        return _run_process(cmd, workdir, env, True, executable=comspec)
    command = [bash, "-c", cmd] if bash else cmd
    use_shell = bash is None
    return _run_process(command, workdir, env, use_shell)


def _run_process(command, cwd, env, use_shell=False, executable=None):
    workdir = process_cwd(cwd)
    kwargs = {"cwd": workdir, "shell": use_shell, "env": env}
    if os.name == "nt":
        # При перенаправлении в канал Python по умолчанию использует системную кодировку Windows.
        child_env = dict(os.environ if env is None else env)
        child_env.setdefault("PYTHONIOENCODING", "utf-8")
        kwargs["env"] = child_env
    if executable is not None:
        kwargs["executable"] = executable
    if _execution_cancelled is None:
        proc = subprocess.run(command, capture_output=True, **kwargs)
        return proc.returncode, decode_console(proc.stdout + proc.stderr)
    require_execution_owner()
    with subprocess.Popen(command, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          start_new_session=os.name != 'nt', **kwargs) as proc:
        while True:
            try:
                stdout, stderr = proc.communicate(timeout=0.2)
                require_execution_owner()
                return proc.returncode, decode_console(stdout + stderr)
            except subprocess.TimeoutExpired:
                if not _execution_cancelled.is_set():
                    continue
                if os.name == 'nt':
                    stopped = subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'],
                                             capture_output=True)
                    if stopped.returncode and proc.poll() is None:
                        proc.kill()
                else:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                require_execution_owner()


def missing_tool(output: str, cmd: str, rc: int = 0):
    """Отсутствующий инструмент: строка-диагностика оболочки называет САМ инструмент команды
    (не любое «No such file» из лога тестов). Возвращает строку-улику или None."""
    if rc in (127, 9009):
        for ln in reversed(output.splitlines()):
            if MISSING_TOOL_RE.search(ln):
                return ln.strip()[:200]
        return f"код возврата {rc}"
    if rc == 1:
        for ln in reversed(output.splitlines()):
            if CMD_MISSING_TOOL_RE.match(ln):
                return ln.strip()[:200]
    try:
        tok = first_token(cmd)
    except ValueError:
        # Синтаксическая ошибка оболочки не означает отсутствие инструмента.
        return None
    base = tok.replace("\\", "/").split("/")[-1]
    for ln in output.splitlines():
        if MISSING_TOOL_RE.search(ln) and (tok in ln or (base and base in ln)):
            return ln.strip()[:200]
    return None


# ---------------------------------------------------------------- unified diff
DIFF_GIT = re.compile(r'^diff --git (?:"a/(.+?)"|a/(.+?)) (?:"b/(.+)"|b/(.+))$')


def patch_files(patch: str):
    """[{path, new, deleted, added, removed}] — заголовки читаются только до первого hunk'а файла,
    поэтому строки `++…`/`--…` внутри hunk'ов заголовками не считаются."""
    files, cur, in_header = [], None, False
    for ln in (patch or "").splitlines():
        m = DIFF_GIT.match(ln)
        if m:
            b = m.group(3) if m.group(3) is not None else m.group(4)
            cur = {"path": unquote_git_path(b or ""), "new": False, "deleted": False, "added": 0, "removed": 0}
            files.append(cur)
            in_header = True
            continue
        if cur is None:
            continue
        if in_header:
            if ln.startswith("@@"):
                in_header = False
            elif ln.startswith("--- "):
                if ln[4:].strip() == "/dev/null":
                    cur["new"] = True
            elif ln.startswith("+++ "):
                tgt = ln[4:].strip()
                if tgt == "/dev/null":
                    cur["deleted"] = True
                elif tgt.startswith("b/") or tgt.startswith('"b/'):
                    cur["path"] = unquote_git_path(tgt)[2:] if not tgt.startswith('"') else unquote_git_path(tgt)[2:]
            continue
        if ln.startswith("@@"):
            continue
        if ln.startswith("+"):
            cur["added"] += 1
        elif ln.startswith("-"):
            cur["removed"] += 1
    return files


def patch_hunks(patch: str, *, include_context=False):
    """Верни строки изменений. При include_context добавь строки контекста с номерами новой версии."""
    out, path, new_ln, old_ln, in_header = [], None, 0, 0, False
    for ln in (patch or "").splitlines():
        m = DIFF_GIT.match(ln)
        if m:
            b = m.group(3) if m.group(3) is not None else m.group(4)
            path, in_header = unquote_git_path(b or ""), True
            continue
        if path is None:
            continue
        if in_header:
            if ln.startswith("+++ ") and ln[4:].strip() != "/dev/null":
                tgt = unquote_git_path(ln[4:].strip())
                path = tgt[2:] if tgt.startswith("b/") else tgt
            if ln.startswith("@@"):
                in_header = False
            else:
                continue
        if ln.startswith("@@"):
            mm = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", ln)
            old_ln, new_ln = (int(mm.group(1)), int(mm.group(2))) if mm else (0, 0)
        elif ln.startswith("+"):
            out.append((path, new_ln, "+", ln[1:]))
            new_ln += 1
        elif ln.startswith("-"):
            out.append((path, old_ln, "-", ln[1:]))
            old_ln += 1
        elif not ln.startswith("\\"):
            if include_context and ln.startswith(" "):
                out.append((path, new_ln, " ", ln[1:]))
            new_ln += 1
            old_ln += 1
    return out


def diffstat(patch: str):
    files = patch_files(patch)
    return {
        "files": len(files),
        "added": sum(f["added"] for f in files),
        "deleted": sum(f["removed"] for f in files),
        "paths": sorted(f["path"] for f in files),
        "deleted_paths": sorted(f["path"] for f in files if f["deleted"]),
        "per_file": {f["path"]: {"added": f["added"], "deleted": f["removed"],
                                 "new": f["new"], "deleted_entirely": f["deleted"]} for f in files},
    }


def _patch_text_lines(lines):
    return [part for line in lines for part in line.removesuffix("\r").split("\r")]


def _line_delta(removed, added):
    import difflib
    old = _patch_text_lines(removed)
    new = _patch_text_lines(added)
    start = 0
    while start < min(len(old), len(new)) and old[start] == new[start]:
        start += 1
    while len(old) > start and len(new) > start and old[-1] == new[-1]:
        old.pop()
        new.pop()
    old, new = old[start:], new[start:]
    # При большой непохожей замене сохрани верхнюю оценку без квадратичного поиска.
    if len(old) * len(new) > 1_000_000:
        return len(new), len(old)
    plus = minus = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=old, b=new, autojunk=False).get_opcodes():
        if tag == "replace":
            minus += i2 - i1
            plus += j2 - j1
        elif tag == "delete":
            minus += i2 - i1
        elif tag == "insert":
            plus += j2 - j1
    return plus, minus


def content_diffstat(patch: str):
    """Размер по фактической дельте текста. Сырой патч и его счётчики не меняются."""
    raw = diffstat(patch)
    files, cur, in_header = [], None, False
    # split('\n'), а не splitlines(): одиночный CR внутри строки патча — содержимое файла.
    for ln in (patch or "").split("\n"):
        if ln.endswith("\r") and not ln.startswith(("+", "-", " ")):
            ln = ln[:-1]
        m = DIFF_GIT.match(ln)
        if m:
            b = m.group(3) if m.group(3) is not None else m.group(4)
            cur = {"path": unquote_git_path(b or ""), "blocks": []}
            files.append(cur)
            in_header = True
            continue
        if cur is None:
            continue
        if in_header:
            if ln.startswith("@@"):
                in_header = False
            elif ln.startswith("+++ "):
                tgt = ln[4:].strip()
                if tgt != "/dev/null" and (tgt.startswith("b/") or tgt.startswith('"b/')):
                    cur["path"] = unquote_git_path(tgt)[2:] if not tgt.startswith('"') else unquote_git_path(tgt)[2:]
            continue
        if ln.startswith("@@") or ln.startswith(" "):
            if cur["blocks"] and any(cur["blocks"][-1]):
                cur["blocks"].append(([], []))
            continue
        if not ln.startswith(("+", "-")):
            continue
        if not cur["blocks"]:
            cur["blocks"].append(([], []))
        if ln.startswith("+"):
            cur["blocks"][-1][1].append(ln[1:])
        else:
            cur["blocks"][-1][0].append(ln[1:])
    measured = {}
    for item in files:
        counts = [_line_delta(removed, added) for removed, added in item["blocks"]]
        measured[item["path"]] = tuple(sum(count[i] for count in counts) for i in range(2))
    per_file = {}
    added = deleted = 0
    for path, info in raw["per_file"].items():
        plus, minus = measured.get(path, (info["added"], info["deleted"]))
        added += plus
        deleted += minus
        per_file[path] = {**info, "added": plus, "deleted": minus}
    return {**raw, "added": added, "deleted": deleted, "per_file": per_file}


# кэш-мусор — тот же список, что в junk-names.sh репозитория методологии (install.sh, run-e2e.sh):
# нетракованный .pyc в проекте без .gitignore — не работа chunk'а и не тестовый файл
JUNK_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", "node_modules"}
JUNK_FILES = re.compile(r"(^|/)(\.DS_Store|Thumbs\.db)$|\.pyc$|\.pyo$")


def is_junk_path(path: str) -> bool:
    parts = (path or "").replace("\\", "/").split("/")
    return any(p in JUNK_DIRS for p in parts) or bool(JUNK_FILES.search(path or ""))


TEST_PATH = re.compile(
    r"(^|/)(tests?|spec|__tests__)(/|$)"
    r"|(^|/)test_[^/]*$"
    r"|(^|/)[^/]*_test\.[^/.]+$"
    r"|(^|/)[^/]*\.(test|spec)\.[^/]+$"
    r"|(^|/)tests?\.py$"
    r"|(^|/)[A-Za-z0-9]*Tests?\.(java|kt|cs|scala)$", re.I)


def is_test_path(path: str) -> bool:
    return bool(TEST_PATH.search(path or ""))


CONFIG_PATH = re.compile(r"(^|/)(build\.gradle(\.kts)?|pom\.xml|pytest\.ini|setup\.cfg|pyproject\.toml|tox\.ini|"
                         r"package\.json|jest\.config[^/]*|karma\.conf[^/]*|Makefile|\.github/workflows/[^/]+)$")


def is_test_or_config_path(path: str) -> bool:
    return is_test_path(path) or bool(CONFIG_PATH.search(path or ""))


# ---------------------------------------------------------------- журнал
ATTEMPT_ROW = re.compile(r"^\|\s*(\d+)\s*\|", re.M)


def attempt_nums(journal: str):
    """Номера попыток из таблицы «Попытки»: строка-образец шаблона (‹дата› во второй ячейке) — не попытка.
    Единственное определение; flow-verdict.py и scaffold.py считают одинаково."""
    nums = []
    for ln in (journal or "").splitlines():
        m = ATTEMPT_ROW.match(ln)
        if not m:
            continue
        cells = ln.split("|")
        date_cell = re.sub(r"`[^`]*`|«[^»]*»", "", cells[2] if len(cells) > 2 else "")
        if PLACEHOLDER in date_cell:
            continue
        nums.append(int(m.group(1)))
    return nums
