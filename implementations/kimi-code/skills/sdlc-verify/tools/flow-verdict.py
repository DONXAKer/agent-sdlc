#!/usr/bin/env python3
"""flow-verdict: механическая проверка артефактов витка Agent-SDLC.

Исполнение гейтов «Сверка отчёта с набором» и механической части «Заполненности артефактов»,
а также вердикт e2e-прогона: нет артефакта — нет шага; решения человека записаны; попытки
не затёрты; claims сквозные. Каждое падение мапится на слабость флоу.

Запуск:
  python3 flow-verdict.py [--at verify|handoff] <корень проекта> <slug>
    --at handoff (умолчание) — полный контракт завершённого витка;
    --at verify — середина витка, этап 6: без проверок handoff'а.
  python3 flow-verdict.py --print budget|attempts|action|approved|chunk|readiness2|reports|next_chunk|all <корень> <slug>
    печатает одно значение для оркестраторов (раннер e2e) — единственный парсер артефактов;
    `all` печатает все значения разом строками key=value (один субпроцесс на итерацию раннера);
    и --print, и вердикт зовут ОДНИ И ТЕ ЖЕ хелперы разбора, форматы не расходятся.
  python3 flow-verdict.py --metrics <корень проекта>
    наблюдения по всем виткам проекта разом — вход /sdlc-retro, не гейт; код возврата
    всегда 0, ничего не роняет (см. do_metrics).
Код возврата: 0 — контракт цел / значение напечатано; 1 — есть провалы; 2 — неверный вызов.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sdlc_common import (  # noqa: E402  — константы и разбор: один источник на все инструменты
    ACTIONS, AXES, CARD_PLAN_MARKERS, CHUNK_FILES, CHUNK_LINES, CONSTANTS, DEFAULT_BUDGET as _DEFAULT_BUDGET,
    MANDATORY_GATES as MANDATORY_FALLBACK, PLACEHOLDER, attempt_nums as _attempt_nums, claims_in as _claims_in,
    plan_approved, approval_line, size_explained, gate_configuration_errors, patch_files, DIFF_GIT, unquote_git_path, preparation_checks,
    readiness_verdict, readiness_ok, diffstat, content_diffstat, defect_class_catalog, defect_class_name, axis_outcome_kind,
    chunk_assignments, deferred_claim_chunks, describes_multiple_chunks, plan_cards,
    enabled as switch_enabled, gate_rows, dictionary_value, command_of, tests_match_patch,
    strip_literal_spans, holes_in, git_run,
)
import snapshot_base
import chunk_preconditions
import gate_evidence

DEFAULT_BUDGET = str(_DEFAULT_BUDGET)  # норма SDLC.md → этап 6; шаблон журнала сверяет tools/check-consistency.py

ATTEMPT_ROW = re.compile(r"^\|\s*(\d+)\s*\|", re.M)
# [^0-9\n‹] — не перескакивать на цифры следующих строк и не принимать ‹плейсхолдер› за значение
BUDGET_RE = re.compile(r"Бюджет попыток\*{0,2}:\*{0,2}[^0-9\n‹]*(\d+)")
# принять «retry — причина…» и «retry / см. отчёт», отвергнуть заготовку-триплет
# «continue / retry / escalate» (слэш + другое action-слово). `blocked_env` —
# четвёртое законное значение (SDLC.md → этап 6, «Красный из-за окружения»;
# шаблон отчёта его перечисляет наравне с остальными) — отсутствовало здесь,
# отчёт с ним не распознавался как заполненный.
_ACT = "|".join(re.escape(a) for a in ACTIONS)
ACTION_RE = re.compile(r"\*\*action:\*\*\s*(" + _ACT + r")\b(?!\s*/\s*(?:" + _ACT + r"))", re.M)
# «да» с человеческим комментарием («да (с 2026-08)», «да, см. журнал») — тоже включён:
# жёсткое «ровно да» молча выводило бы такой гейт из-под сверки. (?!\w) отсекает слова на «да…»
MANDATORY_ROW = re.compile(r"^\|\s*([^|]+?)\s*\|\s*да — минимум(?!\w)[^|]*\|", re.M)


def natsorted(paths):
    """attempt-10 позже attempt-9, а не раньше attempt-2."""
    return sorted(paths, key=lambda p: [int(t) if t.isdigit() else t
                                        for t in re.split(r"(\d+)", p.name)])


def report_paths(d):
    return natsorted(p for p in d.glob('verification-report-*-attempt-*.md')
                     if re.fullmatch(r'verification-report-[1-9]\d*-attempt-[1-9]\d*\.md', p.name))


def read(p: Path):
    return p.read_text(encoding="utf-8") if p.exists() else None


PASSED_FIELD = re.compile(r'\*\*passed:\*\*[ \t]*([^\n]*)')
ACCEPT_VERB_THEN_NAME = re.compile(
    r'^- \*\*Приёмка:\*\*\s*принял(?:а|и)?\s+[^\n·]+\s*·\s*\d{4}-\d{2}-\d{2}\s*$', re.M | re.I)
ACCEPT_NAME_THEN_VERB = re.compile(
    r'^- \*\*Приёмка:\*\*[ \t]*(?![^\n·]*\bне\b)[^\n·]+?[ \t]+принял(?:а|и)?[ \t]*·[ \t]*\d{4}-\d{2}-\d{2}[ \t]*$', re.M | re.I)


def passed_field(text):
    """Верни true/false только для заполненного поля. Шаблон `true / false` не является вердиктом."""
    match = PASSED_FIELD.search(text or '')
    if not match:
        return None
    value = match.group(1).strip()
    if not value or '/' in value or '‹' in value or '›' in value:
        return None
    lowered = value.casefold()
    return lowered if lowered in {'true', 'false'} else None


def report_passed(text):
    return passed_field(text) == 'true'


def acceptance_recorded(text):
    body = text or ''
    return bool(ACCEPT_VERB_THEN_NAME.search(body) or ACCEPT_NAME_THEN_VERB.search(body))


def approval_state(plan):
    if not (plan or '').strip():
        return 'invalid'
    if plan_approved(plan):
        return 'approved'
    if '**Одобрение:**' in plan:
        return 'waiting'
    return 'invalid'


def cycle_fingerprint(d):
    chunks = []
    for name in ('intent.md', 'plan.md', 'handoff.md', 'state.json'):
        path = d / name
        chunks.append(path.read_bytes() if path.is_file() else b'')
    for path in list(report_paths(d)) + natsorted(d.glob('chunk-*-journal.md')):
        chunks.append(path.read_bytes())
    return snapshot_base.digest(b'\0'.join(chunks))


def leftover_worktree_cycles(root):
    """Найди копии витка в оставшихся рабочих деревьях того же репозитория."""
    copies = {}
    rc, listing, _ = git_run(['worktree', 'list', '--porcelain'], root)
    if rc:
        return copies
    current = root.resolve()
    for line in listing.splitlines():
        if not line.startswith('worktree '):
            continue
        tree = Path(line.split(' ', 1)[1]).resolve()
        if tree == current:
            continue
        sdlc = tree / '.sdlc'
        if not sdlc.is_dir():
            continue
        for cycle in sdlc.iterdir():
            if cycle.is_dir() and (cycle / 'intent.md').exists():
                copies.setdefault(cycle.name, []).append(cycle)
    return copies


# ------------------------------------------------------------------ разбор артефактов (единый)
# strip_literal_spans / holes_in — в sdlc_common: один детектор ‹…› для prepare и flow-verdict.


def attempt_nums(journal: str):
    return _attempt_nums(journal)


def budget_of(journal: str) -> str:
    m = BUDGET_RE.search(journal or "")
    return m.group(1) if m else DEFAULT_BUDGET


def action_of(report: str) -> str:
    """Последнее записанное значение — то же правило, что у readiness_verdict:
    артефакт может содержать историю, действует свежая запись."""
    vals = ACTION_RE.findall(report or "")
    return vals[-1] if vals else "none"


def retry_instruction_errors(report):
    if action_of(report) != 'retry':
        return []
    values = re.findall(r'^[^\S\n]*(?:[-*] +)?\*\*retry_instruction:\*\*[^\S\n]*([^\n]*)', report, re.M)
    value = re.sub(r'[`*_]', '', values[-1]).strip() if values else ''
    placeholder = r'(?:н\s*/\s*п|n\s*/\s*a|нет|none|не применимо|не указано|todo|tbd|[-—–.…]+)'
    if not value or '‹' in value or re.fullmatch(rf'{placeholder}(?:\s*/\s*{placeholder})*', value, re.I):
        return ['Заполни retry_instruction конкретным действием в отчёте текущей попытки']
    return []


def journal_chunk_num(p: Path):
    m = re.search(r"chunk-(\d+)-journal", p.name)
    return m.group(1) if m else None


def small_scope_errors(d, intent, patches=None):
    """Проверь область всего витка. Смена подписи не отменяет историческое отклонение."""
    paths, problems = set(), []
    documentation_config = {'.md', '.rst', '.txt', '.json', '.yaml', '.yml', '.toml', '.ini', '.cfg',
                            '.properties', '.conf', '.xml', '.env'}
    config_names = {'.gitignore', '.gitattributes', '.editorconfig'}
    code_types = {'.py', '.js', '.ts', '.jsx', '.tsx', '.c', '.cpp', '.h', '.hpp', '.java', '.go', '.rs',
                  '.cs', '.php', '.rb', '.lua', '.luau', '.sh', '.bash', '.ps1', '.bat', '.cmd', '.sql',
                  '.swift', '.kt', '.kts', '.scala', '.r', '.m', '.mm', '.v', '.vb', '.ipynb', '.vue',
                  '.svelte', '.css', '.scss', '.sass', '.wasm'}
    for patch in patches if patches is not None else natsorted(d.glob('chunk-*-attempt-*-diff.patch')):
        match = re.fullmatch(r'chunk-(\d+)-attempt-\d+-diff.patch', patch.name)
        selected = chunk_preconditions.contour(intent)
        profile = None
        try:
            rec = json.loads(chunk_preconditions.receipt_path(d, match.group(1)).read_text(encoding='utf-8'))
            selected = rec.get('contour', selected)
            profile = rec.get('task_profile')
        except (OSError, ValueError, AttributeError):
            pass  # Повреждение квитанции проверяет отдельный гейт.
        raw = patch.read_bytes()
        text = raw.decode('utf-8', errors='surrogateescape')
        paths.update(record['path'] for record in patch_files(text))
        for line in text.splitlines():
            header = DIFF_GIT.match(line)
            if header:
                paths.add(unquote_git_path(header.group(1) if header.group(1) is not None else header.group(2)))
        if profile in ('bugfix', 'feature', 'docs-config') or selected != 'мелкий' or len(paths) <= 1:
            continue
        code = sorted(name for name in paths if Path(name).suffix.casefold() in code_types)
        unknown = {name for name in paths if Path(name).suffix.casefold() not in documentation_config
                   and Path(name).name not in config_names and not Path(name).name.startswith('.env.')}
        unknown.difference_update(code)
        # Неизвестное расширение само по себе не является программным кодом.
        # Рецензент связывает пофайловую классификацию с конкретным патчем, а не подписью плана.
        review = read(patch.with_name(patch.name.replace('-diff.patch', '-review.md'))) or ''
        pin = re.search(r'\*\*SHA-256 патча классификации:\*\*\s*`?([0-9a-f]{64})', review)
        signer = re.search(r'\*\*Классификацию подтвердил:\*\*[^\S\n]*([^\n]*)$', review, re.M)
        source = re.search(r'\*\*Источник классификации:\*\*[^\S\n]*(человек|независимый рецензент)[^\S\n]*$', review, re.M)
        signed = bool(signer and signer.group(1).strip()
                      and signer.group(1).strip().casefold() not in {'нет', 'н/п', '-', 'none', 'n/a'}
                      and not re.search(r'(?<!\w)не\s|ожида|tbd|\?', signer.group(1), re.I)
                      and not holes_in(signer.group(1)))
        if pin and pin.group(1) == snapshot_base.digest(raw) and signed and source:
            classified = {name.strip() for name, _, reason in re.findall(
                r'^\|[^\S\n]*([^|\n]+?)[^\S\n]*\|[^\S\n]*(документация|конфигурация)[^\S\n]*\|[^\S\n]*([^|\n]+?)[^\S\n]*\|[^\S\n]*$', review, re.M)
                          if reason.strip() and not holes_in(reason)}
            unknown.difference_update(classified)
        if code or unknown:
            detail = ('программный код: ' + ', '.join(code) if code else '')
            if unknown:
                detail += ('; ' if detail else '') + 'назначение не подтверждено: ' + ', '.join(sorted(unknown))
            problems.append(f'{patch.name}: {len(paths)} файлов; {detail}. '
                            'Сохрани отклонение; переход на полный контур не меняет историю этой попытки')
    return problems


def plan_more_chunks(plan: str, cur: str) -> bool:
    """План оставляет пункты chunk'ам с номером больше текущего?

    Читает строку плана «Уходит следующим chunk'ам»: «нет — …» или отсутствие
    упоминаний chunk-N с номером выше текущего означает, что план закрыт."""
    line = next((ln for ln in (plan or "").splitlines()
                 if "Уходит следующим chunk'ам" in ln), "")
    nums = [int(x) for x in re.findall(r"chunk\s*-?\s*(\d+)", line, re.I)]
    try:
        cur_n = int(cur)
    except (TypeError, ValueError):
        cur_n = 0
    return any(x > cur_n for x in nums)


def gate_row_in(report: str, gate: str) -> bool:
    statuses = re.findall(rf'^\|[ \t]*{re.escape(gate)}[ \t]*\|([^|\n]*)\|', report, re.M)
    return any(row_glyphs(status) & set('✅❌⚠⏭') for status in statuses)


def gate_passed(report, gate):
    return any('✅' in row_glyphs(status) for status in
               re.findall(rf'^\|[ \t]*{re.escape(gate)}[ \t]*\|([^|\n]*)\|', report, re.M))


def inapplicable_gates(report):
    section = next((part for part in md_sections(report) if part.splitlines()[:1] == ['Гейты']), '')
    signed = set()
    in_table = False
    for line in section.splitlines():
        if not line.lstrip().startswith('|'):
            in_table = False
            continue
        cells = [cell.strip().strip('`*_').strip() for cell in line.strip().strip('|').split('|')]
        if cells == ['Гейт', "Почему бессмыслен для этого diff'а", 'Утвердил (человек)']:
            in_table = True
            continue
        if (in_table and len(cells) == 3 and
                all(cell and PLACEHOLDER not in cell and not re.fullmatch(r'[-–—:]+|нет|н/п', cell, re.I)
                    for cell in cells)):
            signed.add(cells[0])
    return signed



LOSS_HEADERS = ('Артефакт', 'Дата', 'Причина', 'Дефект инструмента', 'Утвердил (человек)')


def lost_attempt_artifacts(texts):
    """Подписанная утрата артефактов попытки (аналог неприменимости гейта).

    Источник — `attempt-artifact-loss.md` или секция «Утрата артефактов попыток» в любом
    markdown витка. Строка засчитывается только с пятью непустыми ячейками без плейсхолдеров.
    """
    signed = set()
    bodies = []
    loss_doc = texts.get('attempt-artifact-loss.md')
    if loss_doc:
        bodies.append(loss_doc)
    for name, body in texts.items():
        if name == 'attempt-artifact-loss.md' or not body:
            continue
        for part in md_sections(body):
            if part.splitlines()[:1] == ['Утрата артефактов попыток']:
                bodies.append(part)
    for body in bodies:
        in_table = False
        for line in body.splitlines():
            if not line.lstrip().startswith('|'):
                in_table = False
                continue
            cells = [cell.strip().strip('`*_').strip() for cell in line.strip().strip('|').split('|')]
            if cells == list(LOSS_HEADERS):
                in_table = True
                continue
            if (in_table and len(cells) == 5 and
                    all(cell and PLACEHOLDER not in cell and not re.fullmatch(r'[-–—:]+|нет|н/п', cell, re.I)
                        for cell in cells)):
                signed.add(cells[0])
    return signed


def early_gate_status(d, report, gate, stage, expected_artifact=None):
    section = next((part for part in md_sections(report) if part.splitlines()[:1] == ['Гейты']), '')
    table = re.split(r'(?m)^### Гейты ранних этапов[^\S\n]*$', section, maxsplit=1)
    if len(table) != 2:
        return set()
    rows = re.findall(
        rf'^[ \t]*\|[ \t]*{re.escape(gate)}[ \t]*\|[ \t]*(?:этап[ \t]+)?{stage}[ \t]*\|([^|\n]*)\|([^|\n]*)\|',
        table[1].split('\n### ', 1)[0], re.M)
    if len(rows) != 1:
        return set()
    status, artifact = rows[0]
    glyphs = row_glyphs(status) & set('✅❌⚠⏭')
    if not artifact.strip() or PLACEHOLDER in artifact:
        return set()
    if glyphs != {'✅'}:
        return glyphs
    link = re.match(r'^\s*\[[^\]]+\]\(([^)]+)\)|^\s*`([^`]+)`|^\s*([^\s]+)', artifact)
    if link is None:
        return set()
    name = next(group for group in link.groups() if group is not None).strip('<>').split('#', 1)[0]
    if expected_artifact is not None and Path(name) != Path(expected_artifact):
        return set()
    try:
        path = chunk_preconditions.artifact(d, name)
        source = read(path) or ''
        label = rf'(?m)^\s*(?:-\s+)?(?:\*\*)?(?:Гейт\s+)?«?{re.escape(gate)}»?\s*:\s*(?:\*\*)?\s*(.+)$'
        table_row = rf'(?m)^\s*\|\s*{re.escape(gate)}\s*\|([^|\n]*)\|'
        statuses = set().union(*(row_glyphs(value) for value in
                                 re.findall(label, source) + re.findall(table_row, source))) & set('✅❌⚠⏭')
        return glyphs if source.strip() and (not statuses or statuses == glyphs) else set()
    except (OSError, ValueError):
        return set()


def plan_gate_status(plan, section_name):
    section = next((part for part in md_sections(plan) if part.splitlines()[:1] == [section_name]), '')
    status = re.search(r'(?m)^- \*\*Статус:\*\*[ \t]*(.+)$', section)
    return row_glyphs(status.group(1)) & set('✅❌⚠⏭') if status else set()


def row_glyphs(ln: str) -> set:
    """Статусные глифы, которые несёт эта строка таблицы — первые непробельные
    символы её `|`-ячеек после снятия обрамления `*`/`` ` ``/`_` и variation
    selector U+FE0F (например `{"❌"}` или `{"⏭"}`); единственный источник этой
    нормализации в файле — вызывай отсюда, не копируй тело.

    Отчёты оборачивают статус в bold (`**❌**`), в обратные кавычки (`` `⚠` ``),
    в курсив (`_❌_`) и иногда несут аннотацию рядом (`⚠ частично`,
    `⚠️` с variation selector U+FE0F) — точное совпадение «только пробелы и символ»
    ловит форму из шаблона, но не все допустимые варианты. Сверяем по первому непробельному символу
    ячейки после снятия обрамления — тот же компромисс (ложноотрицательный экзотический
    формат вместо ложноположительного совпадения в прозе), что `holes_in()` уже
    принимает для сканирования плейсхолдеров."""
    glyphs = set()
    for cell in ln.split("|"):
        c = cell.strip().strip("*`_").strip().replace("️", "")
        if c:
            glyphs.add(c[0])
    return glyphs


def mandatory_gates(gates: str):
    """Минимум = канонический фолбэк ∪ пометки набора: пометка расширяет минимум,
    но снятая с канонической строки пометка НЕ выводит её из-под проверки —
    иначе проверка самореферентна (список из проверяемого же файла)."""
    marked = [g.strip() for g in MANDATORY_ROW.findall(gates or "")]
    return sorted(set(marked) | set(MANDATORY_FALLBACK))


def split_md_row(line: str):
    text = line.strip()
    if not text.startswith("|"):
        return []
    cells, current, ticks = [], [], False
    for char in text.strip("|"):
        if char == "`":
            ticks = not ticks
            current.append(char)
        elif char == "|" and not ticks:
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    cells.append("".join(current).strip())
    return cells


def md_sections(text: str):
    return re.split(r"^## ", text or "", flags=re.M)


def claims_in(text):
    return _claims_in(text)


def acceptance_claim_errors(report, expected):
    section = next((part for part in md_sections(report or '') if part.startswith('1. Пункты приёмки')), '')
    ids = [match.group(1) for line in section.splitlines()
           if (match := re.match(r'^\|\s*(claim-\d+)\b[^|]*\|', line))]
    repeated = sorted(cid for cid in set(ids) if ids.count(cid) > 1)
    unknown = sorted(set(ids) - set(expected))
    missing = sorted(set(expected) - set(ids))
    problems = []
    if repeated:
        problems.append('повторные ID: ' + ', '.join(repeated))
    if unknown:
        problems.append('неизвестные ID: ' + ', '.join(unknown))
    if missing:
        problems.append('отсутствуют ID: ' + ', '.join(missing))
    return problems


def acceptance_claim_ids(report):
    section = next((part for part in md_sections(report or '') if part.startswith('1. Пункты приёмки')), '')
    return [match.group(1) for line in section.splitlines()
            if (match := re.match(r'^\|\s*(claim-\d+)\b[^|]*\|', line))]


def chunk_context(d, chunk):
    """Верни сохранённые для chunk план и intent либо актуальные версии."""
    plan = d / f'.chunk-{chunk}-plan.md'
    intent = d / f'.chunk-{chunk}-intent.md'
    return (read(plan) if plan.is_file() else read(d / 'plan.md') or '',
            read(intent) if intent.is_file() else read(d / 'intent.md') or '')


def claims_for_chunk(plan, chunk, all_claims=None, *, local_plan=False):
    """Верни claims карточек «Шаг» с учётом канонического переноса."""
    plan = plan or ''
    chunk = int(chunk)
    try:
        groups = chunk_assignments(plan)
    except ValueError as error:
        return set(), [str(error)]
    if groups:
        if chunk not in groups:
            return set(), [f'В плане нет карточек для chunk-{chunk}']
        assigned = set.union(*(group['claims'] for group in groups.values()))
        mismatch = assigned ^ set(all_claims) if all_claims is not None else set()
        problems = ['Проверь назначение claims карточкам: ' + ', '.join(sorted(mismatch))] if mismatch else []
        return groups[chunk]['claims'], problems
    steps = plan_cards(plan)
    deferred = deferred_claim_chunks(plan)
    if deferred and not local_plan and chunk > max({1}.union(*deferred.values())):
        return set(), [f'в плане нет назначения claims для chunk-{chunk}']
    if not deferred and describes_multiple_chunks(plan):
        return set(), ['Используй карточки «### Шаг N» с номером chunk и полем «закрывает»']
    if not steps and not deferred:
        return set(all_claims or []), []
    direct = set()
    for body in steps:
        assigned = re.search(r'(?im)^\s*-\s*закрывает:\s*(.*)$', body)
        if assigned:
            direct.update(claims_in(assigned.group(1)))
    expected = direct - deferred.keys() if local_plan or chunk == 1 or not deferred else set()
    expected.update(claim for claim, targets in deferred.items() if chunk in targets)
    if not steps and all_claims is not None and chunk == 1:
        expected.update(set(all_claims) - deferred.keys())
    errors = []
    if all_claims is not None:
        all_claims = set(all_claims)
        assigned = direct | deferred.keys()
        unknown = sorted(assigned - all_claims)
        if unknown:
            errors.append('план назначает неизвестные ID: ' + ', '.join(unknown))
        missing = sorted(all_claims - assigned) if steps else []
        if missing:
            errors.append('план не назначает ID: ' + ', '.join(missing))
    return expected, errors


PROGRESS_MARK = '<!-- sdlc-progress v1 -->'
GLYPHS = {'✅': 'passed', '❌': 'failed', '⚠': 'uncertain', 'manual': 'manual'}


def table_rows(text, pattern):
    for line in text.splitlines():
        if line.startswith('|'):
            cells = [c.strip() for c in re.split(r'(?<!\\)\|', line.strip().strip('|'))]
            if re.fullmatch(pattern, cells[0]):
                yield cells


def claim_definitions(intent):
    from state_contract import legacy_claims
    section = next((s for s in md_sections(intent) if s.startswith('Приёмочный лист')), intent)
    return {c['id']: c for c in legacy_claims(section)}


def report_results(report, intent):
    section = next((s for s in md_sections(report) if s.startswith('1. Пункты приёмки')), '')
    scenarios = list(table_rows(section, r'sc-\d+'))
    results = {}
    errors = []
    for row in table_rows(section, r'claim-\d+'):
        cid = row[0]
        if len(row) != 5 or row[2].replace('️', '') not in GLYPHS or cid in results:
            errors.append(f'{cid}: проверь строку и статус')
            continue
        status = GLYPHS[row[2].replace('️', '')]
        basis = row[3]
        if status == 'passed':
            parts = [part.strip() for part in basis.split('→', 3)]
            if len(parts) != 4 or any(p in ('', 'н/п', 'нет', '—') or '‹' in p for p in parts):
                errors.append(f'{cid}: нужны способ → ожидание → факт → источник')
            for sc in table_rows(intent, r'sc-\d+'):
                if len(sc) < 2 or cid not in claims_in(sc[1]):
                    continue
                matches = [r for r in scenarios if r[0] == sc[0]]
                if (len(matches) != 1 or len(matches[0]) < 4 or matches[0][1:3] != [cid, '✅']
                        or matches[0][3] in ('', 'н/п') or 'нет свежего результата' in matches[0][3]):
                    errors.append(f'{cid}: не подтверждён {sc[0]}')
        else:
            basis = ' · '.join(p for p in row[3:] if p and p != 'н/п')
            if not basis:
                errors.append(f'{cid}: укажи причину и условие продолжения')
        results[cid] = status, basis
    return results, errors


def input_hashes(d, n, k):
    names = ['intent.md', 'plan.md', 'clarification-report.md', '../gates.md',
             f'.chunk-{n}-intent.md', f'.chunk-{n}-plan.md', f'.review-validation-{n}-attempt-{k}.json']
    names += [f'chunk-{n}-attempt-{k}-{suffix}' for suffix in ('evidence.json', 'diff.patch', 'tests.txt')]
    return {name: snapshot_base.digest((d / name).read_bytes()) for name in names if (d / name).is_file()}


def current_attempt_matches(d, n, k):
    probe = subprocess.run(
        [sys.executable, '-X', 'utf8', str(Path(__file__).with_name('attempt-evidence.py')), 'verify',
         str(d.parent.parent), d.name, str(n), str(k)], capture_output=True)
    return probe.returncode == 0


def state_claim_rows(d, state):
    """Переноси только адресованные наблюдения и номера связанных попыток."""
    definitions = {c['id']: c for c in state['claims']}
    reports = {}
    intent = read(d / 'intent.md') or ''
    strict = uses_progress(d)
    latest = {}
    by_path = {}
    for attempt in state['attempts']:
        n, k = attempt['chunk'], attempt['number']
        if n not in latest or k > latest[n]['number']:
            latest[n] = attempt
        for field in ('tests', 'diff'):
            if field in attempt:
                by_path.setdefault(attempt[field]['path'], set()).add((n, k))
    pending = (state['stage'] not in ('verify', 'handoff')
               or any(a['status'] == 'open' for a in latest.values()))
    for item in state['verification']['review']['claims']:
        cid, status = item['id'], item['status']
        claim = definitions[cid]
        refs, observations, related = [], [], set()
        for ref in item['evidence']:
            path, anchor = ref['path'], ref['anchor']
            refs.append(f'{path}:{anchor}')
            related.update(by_path.get(path, ()))
            match = re.fullmatch(r'artifact:(verification-report-([1-9]\d*)-attempt-([1-9]\d*)\.md)', path)
            if not match or anchor != cid or status != 'passed':
                continue
            related.add((int(match[2]), int(match[3])))
            if path not in reports:
                report = chunk_preconditions.artifact(d, match[1]).read_text(encoding='utf-8')
                reports[path] = report_results(report, intent)
            rows, errors = reports[path]
            if not errors and cid in rows and rows[cid][0] == status:
                observations.append(rows[cid][1])
            elif strict:
                raise ValueError(f'{cid}: конфликт с адресованным отчётом {path}')
        stale = bool(latest) and any(n not in latest or latest[n]['number'] != k
                                     or latest[n]['status'] != 'passed' for n, k in related)
        if status == 'passed' and (pending or stale or (latest and not related and not state['verification']['passed'])):
            yield cid, claim['text'], 'uncertain', 'требуется проверка текущей попытки'
            continue
        refs.extend(f'chunk {n}, попытка {k}' for n, k in sorted(related))
        details = observations or [claim['verification']]
        basis = ' · '.join(filter(None, [*details, *refs, item.get('remediation')]))
        yield cid, claim['text'], status, basis


def progress_rows(d, state=None, *, tree_ok=None):
    if state is not None:
        yield from state_claim_rows(d, state)
        return
    intent = read(d / 'intent.md') or ''
    names = claim_definitions(intent)
    latest = {}
    for path in report_paths(d):
        n, k = map(int, re.findall(r'\d+', path.name))
        latest[n] = k, path
    results = {cid: [] for cid in names}
    try:
        assignments = chunk_assignments(read(d / 'plan.md') or '')
    except ValueError:
        assignments = {}
        tree_ok = False
    if tree_ok is None and latest:
        last_chunk = max(latest)
        tree_ok = current_attempt_matches(d, last_chunk, latest[last_chunk][0])
    for n, group in assignments.items():
        if n not in latest:
            for cid in group['claims'] & names.keys():
                if 'manual' not in names[cid].get('tags', []):
                    results[cid].append(('uncertain', f'chunk-{n}: проверка ещё не выполнена'))
    for n, (k, path) in latest.items():
        plan, local = chunk_context(d, n)
        ids, problems = claims_for_chunk(plan, n, claims_in(local), local_plan=(d / f'.chunk-{n}-plan.md').exists())
        report = read(path)
        rows, errors = report_results(report, local)
        attempts = attempt_nums(read(d / f'chunk-{n}-journal.md') or '')
        receipts = natsorted(d.glob(f'verify-result-{n}-attempt-{k}-run-*.json'))
        try:
            rec = json.loads(receipts[-1].read_bytes()) if receipts else {}
            fresh = (isinstance(rec, dict) and rec.get('tool') == 'flow-verdict.py'
                     and rec.get('slug') == d.name and rec.get('at') == 'verify'
                     and rec.get('chunk') == n and rec.get('attempt') == k and rec.get('report') == path.name
                     and rec.get('inputs') == input_hashes(d, n, k)
                     and rec.get('report_sha256') == snapshot_base.digest(path.read_bytes())
                     and rec.get('exit_code') == 0 and max(attempts, default=k) == k)
        except (ValueError, OSError):
            fresh = False
        if n in assignments:
            if assignments[n]['claims'] != ids:
                problems.append('назначение изменилось')
            ids = ids | assignments[n]['claims']
        for cid in ids & names.keys():
            status, basis = rows.get(cid, ('uncertain', 'нет результата'))
            manual = 'manual' in names[cid].get('tags', [])
            if (problems or errors or set(rows) != ids or manual != (status == 'manual')
                    or (status == 'passed' and not (fresh and tree_ok))):
                status, basis = 'uncertain', 'повторить проверку актуальной редакции'
            results[cid].append((status, f'{basis} · {path.name}'))
    priority = {'passed': 0, 'manual': 1, 'uncertain': 2, 'failed': 3}
    for cid, claim in names.items():
        entries = results[cid]
        if not entries:
            entries.append(('manual', claim['verification']) if 'manual' in claim.get('tags', [])
                           else ('uncertain', 'проверка ещё не выполнена'))
        status = max((value for value, _ in entries), key=priority.get)
        yield cid, claim['text'], status, ' · '.join(basis for _, basis in entries)


def cell(value):
    return value.replace('\n', ' ').replace('|', '&#124;')


def handoff_rows(rows):
    return [f'| {cid} | {status} | {cell(basis)} |' for cid, _, status, basis in rows]


def write_progress(d, rows):
    import tempfile
    target = d / 'progress.md'
    if target.is_symlink() or (target.exists() and not read(target).startswith(PROGRESS_MARK)):
        raise ValueError('progress.md занят другим документом')
    lines = [PROGRESS_MARK, '# Выполнение задачи', '', '| Claim | Требование | Статус | Основание / что осталось |',
             '|---|---|---|---|']
    lines.extend(f'| {cid} | {cell(name)} | {status} | {cell(basis)} |' for cid, name, status, basis in rows)
    with tempfile.NamedTemporaryFile('w', dir=d, encoding='utf-8', delete=False) as out:
        out.write('\n'.join(lines) + '\n')
    Path(out.name).replace(target)


def progress_errors(d, handoff, state=None, *, tree_ok=None):
    recent = re.split(r'^## Виток\b', handoff or '', flags=re.M)[-1]
    expected = handoff_rows(progress_rows(d, state, tree_ok=tree_ok))
    actual = [line.rstrip() for line in recent.splitlines() if re.match(r'^\|\s*claim-\d+\s*\|', line)]
    if not expected or actual != expected:
        return ['статусы или свидетельства handoff расходятся с проверками']
    if any(line.split('|')[2].strip() in ('uncertain', 'failed') for line in expected):
        return ['есть открытые автоматические проверки']
    return []


def uses_progress(d):
    return (read(d / 'plan.md') or '').startswith(CARD_PLAN_MARKERS)


def multi_chunk_context(d, plan, reports=()):
    if deferred_claim_chunks(plan) or describes_multiple_chunks(plan) or re.search(r'(?im)^- chunk:[ \t]*(?:[2-9]|[1-9]\d+)[ \t]*$', plan):
        return True
    if any(deferred_claim_chunks(read(path) or '') for path in d.glob('.chunk-*-plan.md')):
        return True
    paths = [item[0] if isinstance(item, tuple) else item for item in reports]
    chunks = {int(match.group(1)) for path in paths
              if (match := re.search(r'verification-report-(\d+)-attempt-\d+', path.name))}
    return bool(chunks - {1}) or any(re.fullmatch(r'\.chunk-(?:[2-9]|[1-9]\d+)-plan\.md', path.name)
                                    for path in d.glob('.chunk-*-plan.md'))


def handoff_claim_errors(d, reports):
    """Сверь последние отчёты chunk'ов с их назначением в плане."""
    latest = {}
    for path, report in reports:
        match = re.search(r'verification-report-(\d+)-attempt-(\d+)', path.name)
        if not match:
            continue
        chunk, attempt = map(int, match.groups())
        if chunk not in latest or attempt > latest[chunk][0]:
            latest[chunk] = (attempt, report)

    errors = []
    for chunk, (_, report) in sorted(latest.items()):
        plan, intent = chunk_context(d, chunk)
        expected, assignment_errors = claims_for_chunk(
            plan, chunk, claims_in(intent), local_plan=(d / f'.chunk-{chunk}-plan.md').is_file())
        local_errors = acceptance_claim_errors(report, expected)
        if assignment_errors or local_errors:
            details = '; '.join(assignment_errors + local_errors)
            errors.append(f'chunk-{chunk}: {details}')
    return errors


def handoff_claim_status_errors(handoff, intent, required):
    """Проверь сквозной список claims и статусов в handoff."""
    if not required:
        return []
    text = handoff or ''
    if re.search(r'(?m)^<!-- sdlc-template: handoff v4 -->$', text):
        return []
    cycles = list(re.finditer(r'(?m)^## Виток\b', text))
    if cycles:
        text = text[cycles[-1].start():]
    rows = None
    lines = text.splitlines()
    for index, line in enumerate(lines):
        cells = [cell.strip().strip('`*_') for cell in line.strip().strip('|').split('|')]
        if (len(cells) < 3 or [cell.casefold() for cell in cells[:2]] != ['claim', 'статус']
                or not cells[2].casefold().startswith('основание')):
            continue
        table_rows = []
        for row in lines[index + 2:]:
            if not row.strip().startswith('|'):
                break
            values = [cell.strip().strip('`*_') for cell in row.strip().strip('|').split('|')]
            if len(values) >= 3 and re.fullmatch(r'claim-\d+', values[0]):
                table_rows.append((values[0], values[1].casefold(), values[2]))
        rows = table_rows
    if not rows:
        return ['handoff не содержит полной таблицы claims']
    expected = claims_in(intent)
    ids = [claim for claim, _, _ in rows]
    repeated = sorted(claim for claim in set(ids) if ids.count(claim) > 1)
    unknown = sorted(set(ids) - expected)
    missing = sorted(expected - set(ids))
    bad_status = sorted({status for _, status, _ in rows
                         if status not in {'passed', 'failed', 'uncertain', 'manual'}})
    empty_basis = sorted({claim for claim, _, basis in rows if not basis})
    problems = []
    if repeated:
        problems.append('повторные ID: ' + ', '.join(repeated))
    if unknown:
        problems.append('неизвестные ID: ' + ', '.join(unknown))
    if missing:
        problems.append('отсутствуют ID: ' + ', '.join(missing))
    if bad_status:
        problems.append('неизвестные статусы: ' + ', '.join(bad_status))
    if empty_basis:
        problems.append('нет основания: ' + ', '.join(empty_basis))
    return problems


# ---------------------------------------------------------------- --print для оркестраторов

def do_print(what: str, root: Path, slug: str) -> int:
    try:
        state = canonical_state(root, slug)
        if state is not None:
            values = {"action": state["verification"]["action"],
                      "attempts": len(state["attempts"]),
                      "chunk": max((a["chunk"] for a in state["attempts"]), default=1)}
            if what not in values:
                raise ValueError(f"--print {what}: v1 state не содержит надёжной проекции; Markdown не используется")
            print(values[what])
            return 0
    except (ValueError, OSError, TypeError, KeyError, AttributeError) as exc:
        print(f"❌ state-first: {exc}", file=sys.stderr)
        return 1
    d = root / ".sdlc" / slug
    journals = natsorted(d.glob("chunk-*-journal.md"))
    j = read(journals[-1]) if journals else None
    reports = report_paths(d)
    chunk = (journal_chunk_num(journals[-1]) if journals else None) or "1"
    report = (read(reports[-1]) or '') if reports else ''
    retry_problems = retry_instruction_errors(report)
    if what in ('all', 'action') and retry_problems:
        print(f'❌ {reports[-1].name}: {retry_problems[0]}', file=sys.stderr)
        return 1
    vals = {
        "budget": lambda: budget_of(j),
        "attempts": lambda: len(attempt_nums(j)),
        "chunk": lambda: chunk,
        "action": lambda: action_of(report),
        "approved": lambda: "yes" if plan_approved(read(d / "plan.md") or "") else "no",
        "approval": lambda: approval_state(read(d / "plan.md") or ""),
        "readiness2": lambda: "yes" if readiness_ok(read(d / "readiness.md") or "", 2) else "no",
        # число отчётов приёмки: раннер НЕ глобит имена сам — формат имён знает только этот файл
        "reports": lambda: len(reports),
        # план оставляет пункты следующим chunk'ам? (маршрут continue: chunk или handoff)
        "next_chunk": lambda: "yes" if plan_more_chunks(read(d / "plan.md") or "", chunk) else "no",
    }
    if what == "all":
        for k in sorted(vals):
            print(f"{k}={vals[k]()}")
        return 0
    if what not in vals:
        print(__doc__)
        return 2
    print(vals[what]())
    return 0


# ---------------------------------------------------------------- --metrics для /sdlc-retro

def do_metrics(root: Path) -> int:
    """Наблюдения по всем виткам проекта. НЕ гейт: код возврата всегда 0, ничего не роняет —
    это вход `/sdlc-retro`, а не проверка витка. Норматив из этих чисел не делается
    (SDLC.md → «Долой лозунги и квоты» + Гудхарт): числа существуют, чтобы повтор одного
    класса отказа был виден по сохранённым артефактам между витками."""
    sdlc = root / ".sdlc"
    if not sdlc.is_dir():
        print("нет .sdlc/ — метрик считать не из чего")
        return 0
    rows = []
    v2_rows = []
    catalog = defect_class_catalog(read(sdlc / 'gates.md') or '')
    diagnostics = list(catalog['errors'])
    copies = leftover_worktree_cycles(root)
    for d in sorted(p for p in sdlc.iterdir() if p.is_dir()):
        state_path = d / "state.json"
        if state_path.is_file():
            try:
                payload = json.loads(state_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                payload = None
            if isinstance(payload, dict) and payload.get("schema_version") == "agent-sdlc/state/v2":
                claims = payload.get("contract", {}).get("claims", [])
                proven = sum(1 for c in claims if isinstance(c, dict) and c.get("status") == "PROVEN")
                v2_rows.append(dict(
                    slug=d.name, step=payload.get("step", "?"),
                    attempts=len(payload.get("attempts") or []),
                    budget=(payload.get("budget") or {}).get("limit", "-"),
                    proven=proven, claims=len(claims)))
                continue
        if not (d / "intent.md").exists():
            continue
        current_hash = cycle_fingerprint(d)
        for copy in copies.get(d.name, []):
            if cycle_fingerprint(copy) != current_hash:
                diagnostics.append(f'{d.name}: конфликт копий витка с разной историей')
        journals = natsorted(d.glob("chunk-*-journal.md"))
        reports = report_paths(d)
        j = read(journals[-1]) if journals else None
        nums = attempt_nums(j) if j else []
        first_pass = next((index for index, report in enumerate(reports, 1)
                           if confirmed_verify(d, report)), None)
        textual = any(report_passed(read(p) or '') for p in reports)
        ho = read(d / "handoff.md")
        status = handoff_status(d, ho, reports)
        classes = set()
        for value in re.findall(r'^-\s*\*\*Класс:\*\*[^\S\n]*([^\n]*)', ho or '', re.M):
            name, diagnostic = defect_class_name(value, catalog)
            if name is not None:
                classes.add(name)
            if diagnostic:
                diagnostics.append(f'{d.name}/handoff.md: {diagnostic}')
        rows.append(dict(
            slug=d.name, attempts=len(nums), reports=len(reports),
            budget=budget_of(j) if j else "-", passed_at=first_pass,
            handoff=status, classes=classes, unconfirmed=textual and first_pass is None,
            first=bool(reports) and reports[0].name == 'verification-report-1-attempt-1.md'
                  and first_pass == 1 and first_verify_succeeded(d, reports[0]),
        ))
    if not rows and not v2_rows:
        print("витков в .sdlc/ не найдено")
    if v2_rows:
        print(f"Витков C v2: {len(v2_rows)}")
        for item in v2_rows:
            print(f"  {item['slug']} · шаг {item['step']} · попытки {item['attempts']}/{item['budget']} · PROVEN {item['proven']}/{item['claims']}")
    if rows:
        done = sum(r['handoff'] == 'accepted' for r in rows)
        interrupted = sum(r['handoff'] == 'interrupted' for r in rows)
        missing = sum(r['handoff'] == 'missing' for r in rows)
        first = [r for r in rows if r['first']]
        reached = [r for r in rows if r["passed_at"] is not None]
        print(f'Витков: {len(rows)} · успешно завершено: {done} · незавершённых: {len(rows) - done}')
        print(f'Незавершённых с handoff: {interrupted} · без handoff: {missing}')
        print(f"Подтверждённый verify с первой попытки: {len(first)}/{len(rows)}")
        print(f"Подтверждённый успешный verify: {len(reached)}/{len(rows)}")
        print(f"Текстовый passed=true без подтверждения: {sum(r['unconfirmed'] for r in rows)}/{len(rows)}")
        over = [r for r in rows if str(r["budget"]).isdigit() and r["attempts"] > int(r["budget"])]
        print(f"Превысили бюджет попыток: {len(over)}/{len(rows)}"
              f" ({', '.join(r['slug'] for r in over) or 'нет'})")
    # Реестр уроков ретроспектив переживает смену handoff: класс + slug витка из таблицы A3.
    retro_classes = {}
    retros = root / "retros"
    if retros.is_dir():
        for path in sorted(retros.glob("*.md")):
            text = read(path) or ""
            section = next((s for s in md_sections(text) if s.startswith("Текущее состояние")), "")
            header = None
            excluded = 0
            for line in section.splitlines():
                cells = split_md_row(line)
                if not cells:
                    continue
                joined = " ".join(cells).casefold()
                if "класс" in joined and "id" in joined:
                    header = [c.casefold() for c in cells]
                    continue
                if not re.fullmatch(r"lesson-\d+", cells[0]):
                    continue
                if header and "виток" in header:
                    slug = cells[header.index("виток")] if len(cells) > header.index("виток") else ""
                    raw = cells[header.index("класс дефекта")] if "класс дефекта" in header and len(cells) > header.index("класс дефекта") else ""
                elif len(cells) >= 5:
                    slug, raw = cells[1], cells[2]
                else:
                    excluded += 1
                    continue
                name, diagnostic = defect_class_name(raw, catalog)
                if diagnostic:
                    diagnostics.append(f"retros/{path.name}: {diagnostic}")
                if name is not None and slug and "‹" not in slug and slug != "н/п":
                    retro_classes.setdefault(name, set()).add(slug)
            if excluded:
                diagnostics.append(f"retros/{path.name}: невключённых уроков без колонки Виток: {excluded}")
    seen = {}
    for r in rows:
        for c in r["classes"]:
            seen.setdefault(c, set()).add(r["slug"])
    for c, slugs in retro_classes.items():
        seen.setdefault(c, set()).update(slugs)
    repeated = {c: sorted(v) for c, v in seen.items() if len(v) > 1}
    print(f"Классов дефектов с полем «Класс»: {len(seen)} · "
          f"повторившихся на ≥2 витках: {len(repeated)}")
    for c, v in sorted(repeated.items()):
        print(f"  ПОВТОР «{c}» — {', '.join(v)} → archive/v1/SDLC.md → «Когда дефект проскочил»: "
              f"править систему, не случай")
    for diagnostic in diagnostics:
        print('Диагностика классов: ' + diagnostic)
    return 0


def handoff_status(d, handoff, reports):
    if not (handoff or '').strip():
        return 'missing'
    loops = re.split(r'^## Виток ', handoff, flags=re.M)
    recent = loops[-1]
    accepted = acceptance_recorded(recent)
    state = re.search(r'^## Состояние \(машиночитаемое\)[ \t]*\n\s*```yaml[ \t]*\n(.*?)^```[ \t]*$', recent, re.M | re.S)
    if accepted and state and reports and confirmed_verify(d, reports[-1]):
        n, k = re.findall(r'\d+', reports[-1].name)
        if all([item.strip() for item in re.findall(rf'^{field}:[ \t]*([^#\n]*)', state[1], re.M)] == [value]
               for field, value in (('verdict', 'passed'), ('chunk', n), ('attempts', k))):
            return 'accepted'
    return 'interrupted'


def verify_receipt(d, report, result):
    """Сохрани каждый машинный результат. Не исправляй прежний отказ новой записью."""
    match = re.fullmatch(r'verification-report-(\d+)-attempt-(\d+)\.md', report.name)
    n, k = map(int, match.groups())
    prefix = f'verify-result-{n}-attempt-{k}-run-'
    number = max((int(p.stem[len(prefix):]) for p in d.glob(prefix + '*.json')
                  if p.stem[len(prefix):].isdigit()), default=0) + 1
    record = {'version': 1, 'tool': 'flow-verdict.py', 'at': 'verify', 'slug': d.name,
              'chunk': n, 'attempt': k, 'report': report.name,
              'report_sha256': snapshot_base.digest(report.read_bytes()), 'exit_code': result,
              'passed': result == 0 and report_passed(read(report) or '')}
    if uses_progress(d):
        record['inputs'] = input_hashes(d, n, k)
    with (d / f'{prefix}{number}.json').open('x', encoding='utf-8') as output:
        json.dump(record, output, ensure_ascii=False, indent=2)
    journal = d / f'chunk-{n}-journal.md'
    if uses_progress(d) and journal.is_file() and not journal.is_symlink():
        text = read(journal)
        action = action_of(read(report))
        outcome = 'passed' if record['passed'] else (action if result == 0 and action in ACTIONS else 'проверка не пройдена')
        previous = rf'(?:ещё не проверялась|(?:passed|{_ACT}|проверка не пройдена) · {re.escape(report.name)})'
        updated = re.sub(rf'(?m)^(\|\s*{k}\s*\|[^\n]*\|) {previous} \|$',
                         lambda m: f'{m[1]} {outcome} · {report.name} |', text)
        if updated != text:
            journal.write_text(updated, encoding='utf-8')


def confirmed_verify(d, report):
    match = re.fullmatch(r'verification-report-(\d+)-attempt-(\d+)\.md', report.name)
    n, k = map(int, match.groups())
    receipts = natsorted(d.glob(f'verify-result-{n}-attempt-{k}-run-*.json'))
    if not receipts:
        return False
    try:
        rec = json.loads(receipts[-1].read_bytes())
        return verify_receipt_matches(rec, d, report)
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def verify_receipt_matches(rec, d, report):
    n, k = map(int, re.findall(r'\d+', report.name))
    return (rec.get('version') == 1 and rec.get('tool') == 'flow-verdict.py'
            and rec.get('at') == 'verify' and rec.get('slug') == d.name
            and rec.get('chunk') == n and rec.get('attempt') == k and rec.get('report') == report.name
            and rec.get('report_sha256') == snapshot_base.digest(report.read_bytes())
            and rec.get('exit_code') == 0 and rec.get('passed') is True
            and report_passed(read(report) or ''))


def first_verify_succeeded(d, report):
    receipts = natsorted(d.glob('verify-result-1-attempt-1-run-*.json'))
    if not receipts or not confirmed_verify(d, report):
        return False
    try:
        rec = json.loads(receipts[0].read_bytes())
        return verify_receipt_matches(rec, d, report)
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def review_validator():
    import importlib.util
    spec = importlib.util.spec_from_file_location('defect_review', Path(__file__).with_name('review-validate.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def confirmed_review_path(module, d, rec, n, k):
    path = module.confirmed_answer(d, rec, n, k)
    patch = chunk_preconditions.artifact(d, f'chunk-{n}-attempt-{k}-diff.patch')
    if (rec.get('tool') != 'review-validate.py' or rec.get('slug') != d.name
            or rec.get('chunk') != n or rec.get('attempt') != k
            or rec.get('review_sha256') != snapshot_base.digest(path.read_bytes())
            or rec.get('patch_sha256') != snapshot_base.digest(patch.read_bytes())):
        raise ValueError('Хэши или область подтверждённого ревью изменены')
    return path


def uses_gate_receipts(d, n):
    try:
        value = json.loads(chunk_preconditions.receipt_path(d, n).read_bytes())
        return isinstance(value, dict) and value.get('version') == chunk_preconditions.PREPARE_VERSION
    except (OSError, ValueError):
        return False  # повреждённую квитанцию отклоняет проверка предусловий


def review_report_errors(d, report_path, report):
    name = 'Ревью независимым агентом'
    if not gate_passed(report, name):
        return []
    n, k = map(int, re.findall(r'\d+', report_path.name))
    validation = d / f'.review-validation-{n}-attempt-{k}.json'
    if validation.exists() or validation.is_symlink():
        try:
            module = review_validator()
            rec = json.loads(chunk_preconditions.artifact(d, validation.name).read_bytes())
            path = confirmed_review_path(module, d, rec, n, k)
            review, error = module.extract_json(read(path) or '')
            if error or not isinstance(review, dict):
                raise ValueError(error or 'Подтверждённый ответ ревью должен быть объектом')
            claims = review.get('claims', [])
            plan, intent = chunk_context(d, n)
            intent_claims = claims_in(intent)
            expected, assignment_errors = claims_for_chunk(
                plan, n, intent_claims, local_plan=(d / f'.chunk-{n}-plan.md').is_file())
            claim_ids = [claim.get('id') for claim in claims if isinstance(claim, dict)]
            repeated = sorted({str(cid) for cid in claim_ids if claim_ids.count(cid) > 1})
            missing = sorted(expected - set(claim_ids))
            foreign = sorted({str(cid) for cid in claim_ids if cid not in expected})
            unknown = sorted({cid for cid in claim_ids
                              if not isinstance(cid, str) or cid not in intent_claims}, key=str)
            invalid_status = sorted({str(claim.get('status')) for claim in claims
                                     if not isinstance(claim, dict) or claim.get('status') not in
                                     {'passed', 'failed', 'uncertain', 'manual'}})
            deferred = set()
            git_config_path = d / 'git-operation.json'
            before_postcheck = not report_passed(report)
            if before_postcheck and git_config_path.exists():
                try:
                    git_config = json.loads(chunk_preconditions.artifact(d, git_config_path.name).read_bytes())
                    deferred_map = git_config.get('deferred', {})
                    if isinstance(deferred_map, dict):
                        deferred = set()
                        for cid, kind in deferred_map.items():
                            if not isinstance(cid, str) or kind not in {'commit', 'parents', 'ancestry', 'paths'}:
                                continue
                            row = next((line for line in intent.splitlines()
                                        if re.match(rf'^\|\s*{re.escape(cid)}\b', line)), '')
                            if f'[git-result:{kind}]' in row and '[manual]' not in row:
                                deferred.add(cid)
                except (OSError, ValueError, TypeError):
                    deferred = set()
            manual = set()
            for line in intent.splitlines():
                match = re.match(r'^\s*\|\s*`?(claim-\d+)\b([^|]*)\|([^|]*)\|([^|]*)\|', line)
                if match and ('[manual]' in match[2] or any(
                        re.match(r'^\s*`?(?:\[[a-z][a-z0-9-]*\]\s*)*\[manual\]', cell) for cell in match.groups()[2:])):
                    manual.add(match[1])
            bad_status = sorted(claim.get('id', '?') for claim in claims
                                if isinstance(claim, dict) and claim.get('id') in expected
                                and claim.get('status') != 'passed'
                                and not (claim.get('id') in manual and claim.get('status') == 'manual')
                                and not (claim.get('id') in deferred and claim.get('status') == 'uncertain'))
            if assignment_errors or repeated or missing or foreign or unknown or invalid_status or bad_status:
                details = assignment_errors[:]
                if repeated:
                    details.append('повторные ID текущего chunk: ' + ', '.join(repeated))
                if missing:
                    details.append('отсутствуют ID текущего chunk: ' + ', '.join(missing))
                if foreign:
                    details.append('чужие ID текущего chunk: ' + ', '.join(foreign))
                if unknown:
                    details.append('неизвестные ID: ' + ', '.join(unknown))
                if invalid_status:
                    details.append('неизвестные статусы: ' + ', '.join(invalid_status))
                if bad_status:
                    details.append('непринятый статус текущего chunk: ' + ', '.join(bad_status))
                return ['Квитанция ревью не подтверждает claims chunk: ' + '; '.join(details)]
            blockers = module.blocking_errors(review)
            if blockers:
                return ['Квитанция этой попытки подтверждает ответ с блокирующей находкой: '
                        + '; '.join(blockers)]
        except (OSError, ValueError, TypeError, AttributeError) as error:
            return [f'Квитанция ревью этой попытки не подтверждена: {error}']
    if action_of(report) not in ('retry', 'escalate'):
        return []
    placeholders = r'(?:н\s*/\s*п|нет|не применимо|отсутствует)(?:[.:]|\s+[—–-].*)?'
    for section in md_sections(report):
        if section.startswith('2. Ревью:'):
            for value in re.findall(r'^- (?:Подтверждённое расхождение|Поведение, не покрытое ни одним пунктом):[ \t]*([^\n]+)', section, re.M):
                if not re.fullmatch(placeholders, value.strip().strip('*_`'), re.I):
                    return ['Раздел ревью отчёта фиксирует блокирующее замечание']
    cause = re.search(r'\*\*По каким условиям упал:\*\*[ \t]*([^\n]*)', report)
    failure = r'(?:❌|⚠|не\s+прош\w*|провал\w*|упал\w*|блокирующ\w*)'
    review_cause = rf'(?:^|[;,])[ \t]*{re.escape(name)}(?:[ \t]*(?:$|[;,.])|[ \t]*[:—-]?[ \t]*{failure})'
    blocker = r'(?:^|[;,])[ \t]*(?:есть[ \t]+)?блокирующ\w+[ \t]+(?:замечани\w+|находк\w+)[ \t]+(?:независим\w+[ \t]+)?ревью'
    if cause and (re.search(review_cause, cause[1], re.I) or re.search(blocker, cause[1], re.I)):
        return ['Отчёт называет независимое ревью причиной возврата или эскалации']
    return []


def defect_record_errors(d, handoff):
    """Не превращай любой failed-отчёт в дефект. Требуй подтверждённую находку или явную запись."""
    module = review_validator()
    required, history_errors = set(), []
    catalog = defect_class_catalog(read(d.parent / 'gates.md') or '')
    history_errors.extend(catalog['errors'])
    for validation in d.glob('.review-validation-*-attempt-*.json'):
        try:
            n, k = map(int, re.findall(r'\d+', validation.name))
            rec = json.loads(validation.read_bytes())
            confirmed_review_path(module, d, rec, n, k)
        except (OSError, ValueError, TypeError, AttributeError) as error:
            history_errors.append(f'История подтверждённого ревью повреждена: {validation.name}: {error}')
    for path in d.glob('chunk-*-attempt-*-review.md'):
        text = read(path) or ''
        match = re.search(r'```json\s*\n(.*?)\n```', text, re.S)
        try:
            review = json.loads(match.group(1) if match else text)
        except ValueError:
            continue
        if not isinstance(review, dict):
            continue
        findings = review.get('findings')
        if not isinstance(findings, list) or not isinstance(review.get('claims'), list):
            continue
        patch = path.with_name(path.name.replace('-review.md', '-diff.patch'))
        if not patch.is_file():
            continue
        artifact_paths = module.artifact_aliases(d.name)
        try:
            n, k = map(int, re.findall(r'\d+', path.name))
            validation = d / f'.review-validation-{n}-attempt-{k}.json'
            primary_paths = set()
            archived_intent = d / f'.chunk-{n}-intent.md'
            claim_ids = claims_in(read(archived_intent if archived_intent.exists() else d / 'intent.md') or '')
            if validation.exists():
                rec = json.loads(validation.read_bytes())
                if confirmed_review_path(module, d, rec, n, k) != path:
                    continue
                claim_ids = set(rec['claim_ids'])
                primary_paths = set(rec['primary_paths'])
            errors, _ = module.validate(review, claim_ids,
                                         set(diffstat(patch.read_bytes().decode('utf-8', errors='surrogateescape'))['paths']),
                                         primary_paths=primary_paths, artifact_paths=artifact_paths)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue
        if errors:
            continue
        for finding in findings:
            if (isinstance(finding, dict) and finding.get('summary')
                    and (finding.get('kind') == 'uncovered_behavior'
                         or finding.get('kind') == 'mismatch' and review.get('claims')
                         and all(c.get('status') == 'passed' for c in review['claims']))):
                required.add(f'{path.name}#{snapshot_base.digest(finding["summary"].encode("utf-8"))[:16]}')
    for report in report_paths(d):
        required.update(re.findall(r'^- \*\*Проскочивший дефект:\*\*\s*(\S+)', read(report) or '', re.M))
    blocks = re.split(r'(?=^- \*\*Имя:\*\*)', handoff or '', flags=re.M)[1:]
    errors, covered = list(history_errors), set()
    # Запись вне блока невидима для разбора полей: «записей нет» и «запись есть, но нечитаема» — разные исходы.
    compact = len(re.findall(r'\*\*Класс:\*\*', handoff or ''))
    parsed = sum(len(re.findall(r'\*\*Класс:\*\*', block)) for block in blocks)
    if compact > parsed:
        errors.append('Запись о дефекте вне блока «- **Имя:**» не разобрана: '
                      'вынеси поля отдельными строками блока (Имя, Класс, Повтор, Что проскочило, '
                      'Какой гейт должен был поймать и почему не поймал, Действие, Кто утвердил, '
                      'Где реализовано, Чем закреплено)')
    fields = ('Имя', 'Класс', 'Повтор', 'Что проскочило',
              'Какой гейт должен был поймать и почему не поймал', 'Действие', 'Кто утвердил',
              'Где реализовано', 'Чем закреплено')
    for block in blocks:
        values = {name: (re.search(rf'^- \*\*{re.escape(name)}:\*\*[^\S\n]*([^\n]*)', block, re.M)
                         or [None, ''])[1].strip() for name in fields}
        if values['Имя'] in ('нет', 'н/п', ''):
            continue
        class_name, class_error = defect_class_name(values['Класс'], catalog)
        if class_error:
            errors.append(class_error)
        if class_name is None:
            errors.append('Для реального дефекта требуется класс из канонического или проектного словаря')
        for name, value in values.items():
            if (name == 'Кто утвердил' and values['Действие'] != 'принятие риска'
                    and value.strip('*') == '(не утверждено — классификация агента по умолчанию)'):
                continue
            if (not value or '‹' in value or 'не утверждено' in value
                    or value == 'н/п' and name != 'Повтор'):
                errors.append(f'Запись «{values["Имя"]}»: не заполнено поле «{name}»')
        if values['Действие'] not in ('конструкция', 'проверка', 'принятие риска'):
            errors.append('Запись о дефекте требует одно допустимое действие')
        sources = re.findall(r'^- \*\*Источник дефекта:\*\*\s*(\S+)', block, re.M)
        for source in sources:
            if source.endswith('.'):
                source = source[:-1]
            if source.startswith('`') and source.endswith('`'):
                source = source[1:-1]
            covered.add(source)
    missing = required - covered
    if missing:
        errors.append('Нет обязательных записей о дефектах: ' + ', '.join(sorted(missing)))
    return errors


# ---------------------------------------------------------------- вердикт

class Verdict:
    def __init__(self):
        self.passed = []
        self.failed = []

    def ok(self, check):
        self.passed.append(check)

    def fail(self, check, detail, improvement):
        self.failed.append((check, detail, improvement))

    def check(self, cond, name, detail, improvement):
        if cond:
            self.ok(name)
        else:
            self.fail(name, detail, improvement)


def canonical_state(root, slug):
    """None means legacy; a present but invalid canonical file never falls back."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", slug):
        raise ValueError("недопустимый slug витка")
    path = root / ".sdlc" / slug / "state.json"
    if not path.exists() and not path.is_symlink():
        return None
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("state.json выходит за корень проекта")
    import importlib.util
    local_tool = Path(__file__).resolve().parent / "state_contract.py"
    tool = local_tool if local_tool.is_file() else next(
        (parent / "runner-contract" / "tools" / "state_contract.py"
         for parent in Path(__file__).resolve().parents
         if (parent / "runner-contract" / "tools" / "state_contract.py").is_file()), None)
    if tool is None:
        raise ValueError("state.json существует, но reference validator не установлен рядом с реализацией")
    spec = importlib.util.spec_from_file_location("agent_sdlc_state", tool)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    state = module.load(path)
    if state.get("schema_version") == "agent-sdlc/state/v2":
        proof_path = Path(__file__).resolve().parent / "proof_cycle.py"
        proof_spec = importlib.util.spec_from_file_location("agent_sdlc_proof", proof_path)
        proof = importlib.util.module_from_spec(proof_spec)
        proof_spec.loader.exec_module(proof)
        try:
            proof.validate(state, path.parent)
        except ValueError as error:
            raise ValueError(str(error)) from error
        if state.get("slug") not in (None, slug):
            raise ValueError("state.slug не совпадает с каталогом витка")
        return state
    errors = module.validate_state(state)
    if not errors:
        if state["slug"] != slug:
            errors.append("state.slug не совпадает с каталогом витка")
        errors.extend(module.evidence_errors(state, root, path.parent))
    if errors:
        raise ValueError("; ".join(errors))
    return state


def state_verdict(root, slug, at):
    try:
        state = canonical_state(root, slug)
        if state is None:
            return None
        errors = []
        d = root / '.sdlc' / slug
        if state.get("schema_version") == "agent-sdlc/state/v2":
            import proof_cycle
            if at == "handoff":
                if "sourceTextRef" in state["contract"]:
                    proof_cycle.completion(state, d)
                else:
                    proof_cycle.check_retro(state, d)
            elif state["step"] not in ("verified", "approved", "applied"):
                raise ValueError("Нет подтверждённой проверки C v2")
            print(f"✅ Проверен контракт C v2 ({slug}, {at})")
            return 0
        if uses_progress(d):
            errors.extend(chunk_preconditions.branch_errors(root, read(d / 'intent.md') or '', read(d / 'plan.md')))
            if state['verification']['passed'] and any(row[2] == 'uncertain' for row in state_claim_rows(d, state)):
                errors.append('Устаревшие подтверждения в state.json')
        if state["stage"] != at:
            errors.append(f"ожидался stage={at}, получен {state['stage']}")
        if not state["verification"]["passed"]:
            errors.append("verification.passed=false")
        limit = 7 if at == "handoff" else 6
        enabled = {g["name"] for g in state["gates"] if g["enabled"] and g["stage"] <= limit}
        for name in MANDATORY_FALLBACK:
            if name not in enabled:
                errors.append(f"нет обязательного гейта: {name}")
        if at == 'handoff':
            d = root / '.sdlc' / slug
            errors.extend(defect_record_errors(d, read(d / 'handoff.md') or ''))
            if uses_progress(d):
                errors.extend(progress_errors(d, read(d / 'handoff.md'), state))
            if (d / 'git-operation.json').exists():
                import git_operation
                errors.extend(git_operation.completion_errors(root, d))
        print(f"# Вердикт state-first: {slug} (--at {at})")
        for error in errors:
            print(f"❌ {error}")
        if not errors:
            print("✅ Канонический контракт и доступные evidence проверены")
        return 1 if errors else 0
    except (ValueError, OSError, TypeError, KeyError, AttributeError) as exc:
        print(f"❌ state-first: {exc}", file=sys.stderr)
        return 1


def check_flow(root: Path, slug: str, at: str = "handoff") -> int:
    canonical = state_verdict(root, slug, at)
    if canonical is not None:
        return canonical
    v = Verdict()
    full = at == "handoff"
    sdlc = root / ".sdlc"
    d = sdlc / slug

    # единственное чтение: все md витка + набор
    texts = {p.name: read(p) for p in natsorted(d.glob("*.md"))}
    gates = read(sdlc / "gates.md")
    texts["gates.md"] = gates
    for name, detail in gate_configuration_errors(gates, root=root, slug=slug):
        v.check(False, f"конфигурация гейта {name}", detail, "заполни состояние переключателя явно")
    intent = texts.get("intent.md")
    for error in chunk_preconditions.profile_gate_errors(intent, gates):
        v.check(False, 'гейты профиля задачи', error, 'восстанови согласованный набор гейтов')
    readiness = texts.get("readiness.md")
    plan = texts.get("plan.md")
    handoff = texts.get("handoff.md")
    journals = natsorted(d.glob("chunk-*-journal.md"))
    reports = report_paths(d)
    last_report = texts.get(reports[-1].name) if reports else None
    attempts_by_name = {path.name: path for path in d.glob('chunk-*-attempt-*-*')}
    history = {}
    for journal in journals:
        number = journal_chunk_num(journal)
        if number is None or not chunk_preconditions.receipt_path(d, number).is_file():
            continue
        try:
            previous, history[int(number)] = chunk_preconditions.history_files(d, number)
            attempts_by_name.update(previous)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            v.fail(f'история chunk-{number} подтверждена', str(error), 'восстанови исходные байты истории')
    diffs = natsorted(p for p in attempts_by_name.values() if p.name.endswith('-diff.patch'))
    tests_out = natsorted(p for p in attempts_by_name.values() if p.name.endswith('-tests.txt'))
    current_chunk = max((int(journal_chunk_num(path) or 0) for path in journals), default=0)
    tree_ok = False
    if uses_progress(d):
        for problem in chunk_preconditions.branch_errors(root, intent or '', plan or ''):
            v.fail('ветка задачи', problem, 'проверь ветку до повторной верификации')
    if (at == 'verify' or uses_progress(d)) and current_chunk:
        journal = next(path for path in journals if int(journal_chunk_num(path) or 0) == current_chunk)
        attempts = attempt_nums(read(journal) or '')
        if attempts:
            latest = max(int(number) for number in attempts)
            tree_ok = current_attempt_matches(d, current_chunk, latest)
            if uses_progress(d) and (not reports or reports[-1].name != f'verification-report-{current_chunk}-attempt-{latest}.md'):
                v.fail('отчёт последней попытки', 'номер отчёта расходится с журналом', 'проверь текущую попытку')
            v.check(tree_ok, 'evidence последней попытки соответствует дереву',
                    f'Устаревшее, отсутствующее или повреждённое evidence chunk-{current_chunk}, попытка {latest}',
                    'сохрани новую попытку с актуальным патчем и квитанцией тестов')
    if diffs:
        scope_problems = small_scope_errors(d, intent, diffs)
        v.check(not scope_problems, 'контур допустим по фактическому diff', '; '.join(scope_problems),
                'подпись в плане не заменяет проверку области; позднее изменение контура не исправляет историю')

    # --- 1. Артефакты на месте и непусты -----------------------------------------------------
    for name, obj, imp in [
        ("gates.md", gates, "виток стартовал без набора гейтов — усилить предусловие /sdlc-intent"),
        ("intent.md", intent, "этап 1 не оставил задачи"),
        ("readiness.md", readiness,
         "решение о готовности не записано — перенос статуса «Готовность задачи» слеп"),
        ("plan.md", plan, "этап 4 не оставил плана"),
    ] + ([("handoff.md", handoff,
           "виток оборвался без передачи контекста — усилить правило обрыва")] if full else []):
        v.check(bool(obj), f"артефакт {name}", "файла нет или он пуст", imp)
    v.check(bool(journals), "журнал chunk'а",
            "chunk-N-journal.md нет — место правки и счёт попыток нигде не записаны",
            "журнал должен заводиться с первой попытки")
    v.check(bool(reports), "отчёт(ы) приёмки", "ни одного verification-report-*-attempt-*.md",
            "этап 6 не оставил артефакта")
    lost_early = lost_attempt_artifacts(texts)
    v.check((bool(diffs) and bool(tests_out)) or bool(lost_early), "diff и вывод тестов попыток",
            "нет файлов attempt-K", "артефакты попыток не сохраняются — детект прогресса слеп; "
            "при утрате подпиши attempt-artifact-loss.md")

    # --- 2. Плейсхолдеры — по всем артефактам витка, кроме улик и архива ------------------------
    # chunk-N-attempt-K-review.md — сырой ответ рецензента (он вправе цитировать «‹причина›»),
    # plan-vK.md — прежняя редакция плана; оба не форма, скан их не судит.
    for name, text in texts.items():
        if (not text or name == "progress.md" or name.endswith("-review.md") or re.match(r"plan-v\d+\.md$", name)
                or re.fullmatch(r"\.chunk-\d+-initial-journal\.md", name)):
            continue
        holes = holes_in(text)
        detail = (f"{len(holes)} строк с плейсхолдером, первая: {holes[0].strip()[:60]}"
                  if holes else "")
        v.check(not holes, f"нет ‹…› в {name}", detail,
                "«заполненность артефактов» не выдерживается")

    # --- 3. Решения человека записаны ---------------------------------------------------------
    if plan:
        v.check(plan_approved(plan), "одобрение плана записано",
                f"строка «Одобрение»: {approval_line(plan).strip()[:70] or 'отсутствует'}",
                "одобрение живёт в чате или план явно не одобрен — чинить /sdlc-plan Phase 5")
    if handoff and full:
        if (d / 'git-operation.json').exists():
            import git_operation
            operation_errors = git_operation.completion_errors(root, d)
            v.check(not operation_errors, 'результат Git-операции проверен', '; '.join(operation_errors),
                    'выполни postcheck; ошибка оставляет задачу открытой с процедурой исправления')
        defects = defect_record_errors(d, handoff)
        v.check(not defects, 'обязательные записи о дефектах завершены', '; '.join(defects),
                'запиши подтверждённую находку, действие, утверждение и закрепляющую проверку')
        # handoff дописывается новой секцией на каждый виток той же задачи (SDLC.md → «Раскладка
        # артефактов»): действует ПОСЛЕДНЯЯ запись «Приёмка», а не первая попавшаяся — иначе
        # приёмка прошлого витка засчитывалась бы новому (у которого поля может не быть вовсе)
        acc_lines = [ln for ln in handoff.splitlines() if "**Приёмка:**" in ln]
        last_acc = acc_lines[-1].split("**Приёмка:**", 1)[-1].strip() if acc_lines else ""
        loops = [s_ for s_ in md_sections(handoff) if s_.startswith("Виток ")]
        last_loop = loops[-1] if loops else handoff
        v.check(bool(acc_lines) and "**Приёмка:**" in last_loop
                and bool(last_acc) and PLACEHOLDER not in strip_literal_spans(last_acc),
                "приёмка записана в handoff (последний виток)",
                "поля «Приёмка» нет в последней секции витка или оно не заполнено",
                "приёмка человеком не фиксируется — чинить /sdlc-handoff Phase 1")
    for p in journals:
        j = texts.get(p.name) or ""
        sig_line = next((ln for ln in j.splitlines() if "Подтвердил:" in ln), "")
        sig = sig_line.split("Подтвердил:", 1)[-1]
        v.check(bool(sig) and PLACEHOLDER not in strip_literal_spans(sig),
                f"подпись места правки записана ({p.name})", "секция «Место правки» без подписи",
                "подтверждение места правки не записывается — чинить /sdlc-chunk Phase 2")
        n = journal_chunk_num(p)
        if n is not None:
            problems = chunk_preconditions.errors(root, d, n, historical=int(n) < current_chunk)
            v.check(not problems, f'предусловия chunk-{n} подтверждены квитанцией', '; '.join(problems),
                    'выполни prepare до правок; позднее отклонение сохрани явно, не объявляй порядок доказанным')
    # --- 4. Попытки: нумерация цела — по каждому chunk'у ---------------------------------------
    lost = lost_attempt_artifacts(texts)
    for p in journals:
        j = texts.get(p.name) or ""
        n = journal_chunk_num(p)
        if n is None:
            v.fail(f"имя журнала {p.name}", "нет номера chunk'а в имени",
                   "журналы именуются chunk-N-journal.md — иначе сверки слепнут")
            continue
        nums = attempt_nums(j)
        v.check(bool(nums), f"в журнале chunk-{n} есть строки попыток",
                "таблица «Попытки» пуста", "счёт попыток не ведётся")
        # та же K подряд законна после blocked_env (SDLC.md → «blocked_env в этот счёт не входит»):
        # повтор номера — не дубль, дыра — по-прежнему затёртая попытка
        uniq = sorted(set(nums))
        v.check(uniq == list(range(1, len(uniq) + 1)) and nums == sorted(nums),
                f"нумерация попыток chunk-{n} непрерывна", f"номера: {nums}",
                "дыра в номерах или номер не по порядку: затёртая попытка — или строка с ‹…› в ячейке даты")
        if not nums:
            continue
        last_k = max(nums)
        for k in nums:  # по фактическим номерам из таблицы, не по range
            for kind, label, tip in (
                    ('diff.patch', 'diff', 'попытки перезаписывают друг друга — детект прогресса слеп'),
                    ('tests.txt', 'вывод тестов', 'вывод тестов попытки потерян — сверка итогов этапа 6 слепа')):
                name = f"chunk-{n}-attempt-{k}-{kind}"
                present = name in attempts_by_name
                acknowledged = name in lost
                status = 'сохранён' if present else ('учтен как утраченный' if acknowledged else 'сохранён')
                v.check(present or acknowledged,
                        f"{label} chunk-{n} попытки {k} {status}",
                        "файла нет — подпиши утрату в attempt-artifact-loss.md "
                        "(артефакт, дата, причина, дефект, утвердил)",
                        tip)
            if full and k == last_k:
                # retry без verify фиксируется в журнале; полный отчёт — на последнюю попытку chunk'а
                v.check((d / f"verification-report-{n}-attempt-{k}.md").exists(),
                        f"отчёт приёмки chunk-{n} попытки {k} сохранён", "файла нет",
                        "история возвратов стирается — отчёт финальной попытки затёрт или не записан")

    # --- 5. Claims сквозные + структура листа --------------------------------------------------
    if intent and plan and last_report and full:
        report_errors = handoff_claim_errors(
            d, [(path, texts.get(path.name) or '') for path in reports])
        v.check(not report_errors, "claims verification соответствуют chunk",
                '; '.join(report_errors),
                "каждый отчёт приёмки должен содержать claims назначенного chunk ровно по одному")
        status_errors = handoff_claim_status_errors(
            handoff, intent, multi_chunk_context(d, plan, reports))
        if uses_progress(d):
            status_errors.extend(progress_errors(d, handoff, tree_ok=tree_ok))
        v.check(not status_errors, "полный список claims в handoff",
                '; '.join(status_errors),
                "заполни таблицу handoff для каждого claim из intent с итоговым статусом и основанием")
    elif intent and plan and last_report:
        report_chunk = re.search(r"verification-report-(\d+)-attempt-\d+", reports[-1].name)
        report_chunk_number = int(report_chunk.group(1) if report_chunk else current_chunk)
        report_plan, report_intent = chunk_context(d, report_chunk_number)
        expected_claims, assignment_problems = claims_for_chunk(
            report_plan, report_chunk_number, claims_in(report_intent),
            local_plan=(d / f'.chunk-{report_chunk_number}-plan.md').is_file())
        if uses_progress(d):
            results, problems = report_results(last_report, report_intent)
            for cid, (status, _) in results.items():
                manual = 'manual' in claim_definitions(report_intent).get(cid, {}).get('tags', [])
                if manual != (status == 'manual'):
                    problems.append(f'{cid}: статус manual расходится с intent')
            v.check(not problems, 'основания claims', ', '.join(problems), 'сверь с первичными свидетельствами')
        cr = set(acceptance_claim_ids(last_report))
        claim_problems = acceptance_claim_errors(last_report, expected_claims)
        v.check(cr == expected_claims and not claim_problems and not assignment_problems,
                "claims intent == verification",
                f"разница: {sorted(expected_claims ^ cr)}"
                + (('; ' + '; '.join(assignment_problems + claim_problems))
                   if assignment_problems or claim_problems else ''),
                "отчёт приёмки должен содержать только назначенные claims chunk ровно по одному")
    if intent and plan and readiness:
        for ok, name, detail in preparation_checks(intent, plan, readiness,
                                                  chunk_preconditions.contour(intent) == 'мелкий'):
            v.check(ok, name, detail, 'исправь форму до prepare; сохрани прежние отказы')

    # --- 6. Гейты: минимум включён; включённые «этап 6» имеют строку в отчёте -------------------
    if gates:
        for g in mandatory_gates(gates):
            v.check(any(name == g and switch_enabled(on) for name, on, _, _ in gate_rows(gates)),
                    f"минимум: «{g}» включён", "строки нет или в ней не «да» / «да — минимум»",
                    "обязательный минимум выключен среди витка — набор не собран")
    if gates and last_report:
        enabled = [(name, stage[-1], command_of(how)) for name, on, stage, how in gate_rows(gates)
                   if re.fullmatch(r'этап [1-6]', stage) and switch_enabled(on)]
        n, k = map(int, re.findall(r'\d+', reports[-1].name))
        require_receipts = uses_gate_receipts(d, n)
        header = next((ln for ln in last_report.splitlines() if "Набор гейтов:" in ln), "")
        _m = re.search(r"(\d{4}-\d{2}-\d{2})", header)
        report_gates_date = _m.group(1) if _m else None
        v.check(bool(report_gates_date), "дата набора в шапке отчёта читается",
                f"строка шапки: {header.strip()[:60] or 'отсутствует'}",
                "без даты набора нельзя отличить гейт, введённый после отчёта")
        enabled_rows = {}
        # «нет → да — минимум» (включение сразу в минимум) — тоже включение: [^|]* после «да»
        for m in re.finditer(
                r"^\|\s*(\d{4}-\d{2}-\d{2})\s*\|\s*([^|]+?)\s*\|[^|]*→\s*([^|]*)\|\s*([^|]*)\|",
                gates, flags=re.M):
            if not switch_enabled(m.group(3)):
                continue
            g, date, reason = m.group(2).strip(), m.group(1), m.group(4)
            if date >= enabled_rows.get(g, ("", ""))[0]:
                enabled_rows[g] = (date, reason)
        early_artifacts = {
            'Готовность задачи': 'readiness.md',
            'Заполненность артефактов': 'exploration-report.md',
            'Независимый вывод claims вторым агентом': 'exploration-report.md',
            'Полнота приёмочного листа': 'plan.md',
            'Разбор последствий': 'plan.md',
            "Бюджет итераций chunk'а": f'chunk-{n}-journal.md',
            "Граница scope hook'ом": f'chunk-{n}-journal.md',
        }
        for g, stage, command in enabled:
            date, reason = enabled_rows.get(g, ("", ""))
            # позже даты набора из отчёта — введён после; та же дата различима только по причине:
            # запись ссылается на ТЕКУЩИЙ виток целым словом (slug-подстрока не считается)
            late = bool(report_gates_date) and (
                date > report_gates_date
                or (date == report_gates_date
                    and re.search(rf"(?<![\w-]){re.escape(slug)}(?![\w-])", reason)))
            reported = (gate_row_in(last_report, g) if stage == '6'
                        else early_gate_status(d, last_report, g, stage, early_artifacts.get(g)))
            if late and not reported:
                v.ok(f"гейт «{g}» включён после отчёта ({date}) — строка не требуется")
                continue
            if stage != '6':
                plan_section = {'Полнота приёмочного листа': 'Полнота листа',
                                'Разбор последствий': 'Последствия шагов'}.get(g) if stage == '4' else None
                if not reported or (plan_section and reported != plan_gate_status(plan, plan_section)):
                    v.fail(f'результат раннего гейта «{g}»', 'нет согласованного статуса раннего гейта',
                           'запиши статус и артефакт в таблице ранних гейтов и в указанном артефакте')
                continue
            v.check(reported, f"строка гейта «{g}» в отчёте", "строки нет",
                    "включённый гейт без строки — сверка отчёта с набором должна быть механической")
            needs_freshness = g == 'Тесты' and (d.parent / 'test-results.json').exists()
            needs_receipt = needs_freshness or (require_receipts and gate_evidence.needs_receipt(g, command))
            if needs_receipt and gate_passed(last_report, g):
                problems = gate_evidence.errors(root, d, n, k, g)
                v.check(not problems, f'квитанция гейта «{g}», chunk {n}, попытка {k}', '; '.join(problems),
                        'прогони гейт по патчу текущей попытки и сохрани результат через run-gate --gate')
        v.check(bool(re.search(r"\*\*passed:\*\*", last_report)), "вердикт в отчёте",
                "поля **passed:** нет", "вердикт не посчитан")

    # --- 6b. Вердикт согласован со статусами таблиц отчёта --------------------------------------
    # Единственное правило, ради которого существует этап 6 (SDLC.md → таблица вердикта), само
    # никогда не проверялось механически: passed=true проходило и при ❌/⚠ в таблицах отчёта.
    if last_report:
        if not full:
            problems = retry_instruction_errors(last_report)
            if problems:
                v.fail(f'инструкция retry ({reports[-1].name})', '; '.join(problems),
                       'дополни отчёт, повтори Verify с тем же номером попытки')
        for report in reports if full else reports[-1:]:
            body = texts.get(report.name) or ''
            problems = review_report_errors(d, report, body)
            if problems:
                v.fail(f'статус независимого ревью ({report.name})', '; '.join(problems),
                       'согласуй строку гейта с ответом ревьюера этой попытки и причиной отрицательного вердикта')
        claimed = passed_field(last_report)
        bad_rows, unexcused_skips = [], []
        signed = inapplicable_gates(last_report) & {name for name, on, _, _ in gate_rows(gates or '')
                                                   if switch_enabled(on)}
        for section in md_sections(last_report):
            gate_section = section.splitlines()[:1] == ['Гейты']
            for row in section.splitlines():
                if not row.strip().startswith('|'):
                    continue
                glyphs = row_glyphs(row)
                if glyphs & set("❌⚠"):
                    bad_rows.append(row)
                name = row.strip().split('|')[1].strip().strip('`*_').strip()
                if "⏭" in glyphs and not (gate_section and name in signed):
                    unexcused_skips.append(row)
        v.check(not (claimed == "true" and (bad_rows or unexcused_skips)),
                "passed согласован со статусами таблиц",
                f"passed=true при {len(bad_rows)} строк(е) ❌/⚠"
                + (f" и {len(unexcused_skips)} строк(е) ⏭ без подписанной неприменимости"
                   if unexcused_skips else ""),
                "главное правило вердикта (SDLC.md → этап 6, таблица) не проверялось "
                "механически — passed=true могло стоять рядом с непройденным гейтом или пунктом")

    # --- 7. Scope: .sdlc не в files_to_touch ----------------------------------------------------
    if plan:
        section = next((s for s in md_sections(plan) if s.startswith("files_to_touch")), "")
        table_rows = [ln for ln in section.splitlines() if ln.strip().startswith("|")]
        from sdlc_common import artifact_targets
        try:
            artifact_targets(root, d)
            targets_ok = True
        except ValueError:
            targets_ok = False
        v.check(targets_ok,
                "files_to_touch без .sdlc/**", ".sdlc в таблице путей",
                "артефакты процесса попали в scope кода")

    # --- 8. Разбор последствий: строка на каждую ось, адресат каждого исхода существует ------------
    # SDLC.md → этап 4: «Адресат исхода обязан существовать … Проверка механическая» — до этой
    # секции обещание держалось прозой: шесть осей закрывались «claim-99» и «гейт «Такого нет»».
    if gates and plan and intent and any(name == 'Разбор последствий' and switch_enabled(on)
            for name, on, _, _ in gate_rows(gates)):
        section = next((s_ for s_ in md_sections(plan) if s_.startswith("Последствия шагов")), "")
        # две таблицы секции различаются заголовком, а не порядком: «| Ось | Затронута шагами |»
        # и «| Ось | Риск словами |»
        axis_rows, risk_axes, current = {}, set(), None
        for ln in section.splitlines():
            if not ln.strip().startswith("|"):
                continue
            r = [c.strip() for c in ln.strip().strip("|").split("|")]
            if len(r) >= 2 and r[0] == "Ось":
                current = "axes" if r[1].startswith("Затронута") else ("risks" if r[1].startswith("Риск") else None)
                continue
            if not r or r[0] not in AXES or set(r[0]) <= {"-"}:
                continue
            if current == "axes" and r[0] not in axis_rows:
                axis_rows[r[0]] = r
            elif current == "risks":
                risk_axes.add(r[0])
        missing = [a for a in AXES if a not in axis_rows]
        v.check(not missing, "разбор последствий: строка на каждую ось канона",
                f"нет строк: {missing}" if missing else "",
                "сокращённая таблица делает «оси нет» неотличимым от «не подумали» (SDLC.md → этап 4)")
        open_q = bool(re.search(r"^- \[ \] \*\*\[неблокирующий\]\*\*", intent, re.M))
        inv_section = next((s_ for s_ in md_sections(intent) if s_.startswith("Инварианты")), "")
        has_invariant = any(ln.startswith("- ") and not ln.startswith("- н/п")
                            and PLACEHOLDER not in strip_literal_spans(ln)
                            for ln in inv_section.splitlines())
        ci = claims_in(intent)
        problems = []
        for axis, r in axis_rows.items():
            raw = r[3] if len(r) > 3 else ""
            outcome = strip_literal_spans(raw).strip()
            kind = axis_outcome_kind(raw)
            if kind is None and raw.strip().casefold() == 'н/п':
                problems.append(f"{axis}: «н/п» без причины")
            elif kind is None:
                expected = ', '.join(CONSTANTS['axis_outcomes'])
                problems.append(f"{axis}: исход «{outcome[:40]}» вне словаря; ожидается: {expected}")
            elif kind == "claim-N":
                for cid in sorted(claims_in(dictionary_value(raw))):
                    if cid not in ci:
                        problems.append(f"{axis}: {cid} нет в задаче")
            elif kind == 'гейт «имя»':
                m = re.search(r"«([^»]+)»", raw)
                name = m.group(1) if m else ""
                if not name or not any(g == name and switch_enabled(on) for g, on, _, _ in gate_rows(gates)):
                    problems.append(f"{axis}: гейт «{name}» не включён в наборе")
            elif kind == "следующий виток":
                if not open_q:
                    problems.append(f"{axis}: «следующий виток» без открытого неблокирующего вопроса в задаче")
            elif kind == "риск":
                if axis not in risk_axes:
                    problems.append(f"{axis}: «риск» без строки в таблице принятых рисков")
            elif kind == "инвариант":
                if not has_invariant:
                    problems.append(f"{axis}: «инвариант» при пустой секции «Инварианты» задачи")
        v.check(not problems, "разбор последствий: адресаты исходов существуют",
                "; ".join(problems),
                "исход без адресата — то же ключевое слово вместо решения (SDLC.md → этап 4)")

    # --- 9. Размер chunk'а: ориентир измерим, молчаливое превышение — нет ---------------------------
    # SDLC.md → этап 4: до ~400 строк и ~8 файлов; больше — законно только со строкой плана
    # «почему этот chunk больше ориентира». Diff попытки кумулятивен от base_sha витка (SDLC.md →
    # этап 6), поэтому chunk'у приписывается ПРИРАЩЕНИЕ: его последняя попытка минус последняя
    # попытка предыдущего chunk'а. Свидетельств нет — проверять нечего, и это не провал.
    by_chunk = {}
    selected_base = None
    try:
        if snapshot_base.kind_of(plan) == 'snapshot':
            selected_base, _ = snapshot_base.load(root, d)
            v.check(True, 'снимок базы сохранён и цел', '', '')
    except ValueError as error:
        v.fail('снимок базы сохранён и цел', str(error), 'восстанови исходный снимок; не подменяй базу')
    for ev in natsorted(p for p in attempts_by_name.values() if p.name.endswith('-evidence.json')):
        m = re.fullmatch(r"chunk-(\d+)-attempt-(\d+)-evidence\.json", ev.name)
        if not m:
            continue
        try:
            rec = json.loads(read(ev) or "{}")
            if not isinstance(rec, dict):
                raise ValueError('Ожидался JSON-объект')
            for field in ('base', 'preconditions', 'diffstat'):
                if field in rec and not isinstance(rec[field], dict):
                    raise ValueError(f'Некорректное поле {field}')
            stat = rec.get('diffstat', {})
            if any(type(stat.get(key, 0)) is not int for key in ('added', 'deleted', 'files')):
                raise ValueError('Некорректные счётчики diffstat')
        except (ValueError, OSError) as error:
            v.fail(f"свидетельство {ev.name} читается", str(error), "evidence.json пишет инструмент, не агент")
            continue
        report_name = f'verification-report-{m.group(1)}-attempt-{m.group(2)}.md'
        if not tests_match_patch(rec) and report_passed(texts.get(report_name) or ''):
            v.fail(f'тесты {ev.name} относятся к итоговому патчу',
                    'команда тестов изменила дерево', 'выполни новую попытку с тестами на итоговой редакции')
        if selected_base is not None or rec.get('base', {}).get('kind') == 'snapshot':
            v.check(selected_base is not None and rec.get('base') == selected_base,
                    f'база {ev.name} совпадает с планом', 'вид или хэш базы изменён',
                    'все попытки витка используют один снимок')
        if m:
            readiness = rec.get('preconditions') or {}
            receipt_hash = readiness.get('receipt_sha256')
            # Только историческая сверка принимает архивные квитанции. Проверка текущей
            # попытки инструментом verify по-прежнему требует живой квитанции.
            expected = None if isinstance(receipt_hash, str) and receipt_hash in history.get(int(m.group(1)), set()) else receipt_hash
            problems = chunk_preconditions.errors(root, d, m.group(1), expected_hash=expected,
                                                 historical=int(m.group(1)) < current_chunk)
            v.check(bool(receipt_hash) and not readiness.get('errors') and not problems,
                    f'квитанция {ev.name} сохранена до попытки', '; '.join(problems) or 'квитанция не закреплена в evidence',
                    'не создавай свидетельство готовности задним числом')
        if m:
            stat = rec.get('diffstat') or {}
            chunk_diff = rec.get('chunk_diff')
            if chunk_diff:
                try:
                    selected_patch = attempts_by_name[chunk_diff['path']]
                    raw = chunk_preconditions.artifact(d, selected_patch.relative_to(d)).read_bytes()
                    if (chunk_diff['path'] != f'chunk-{m.group(1)}-attempt-{m.group(2)}-chunk.patch'
                            or snapshot_base.digest(raw) != chunk_diff['sha256']):
                        raise ValueError('Патч chunk изменён')
                    raw_text = raw.decode('utf-8', errors='surrogateescape')
                    raw_stat = diffstat(raw_text)
                    if raw_stat != chunk_diff['diffstat']:
                        raise ValueError('Размер chunk не совпадает с патчем')
                    # Сырой патч закрепляет байты. Ориентир размера считает фактическую дельту текста.
                    stat = content_diffstat(raw_text)
                except (OSError, ValueError, KeyError, TypeError) as error:
                    v.fail(f'размер {ev.name} подтверждён', str(error), 'восстанови свидетельства; не переписывай историю')
            by_chunk.setdefault(int(m.group(1)), {})[int(m.group(2))] = (stat, bool(chunk_diff))
    explained = size_explained(plan)
    prev_lines, prev_files = 0, 0
    prev_cn = None
    for cn in sorted(by_chunk):
        stat, measured = by_chunk[cn][max(by_chunk[cn])]
        total_lines = int(stat.get("added", 0)) + int(stat.get("deleted", 0))
        total_files = int(stat.get("files", 0))
        if measured:
            lines, files = total_lines, total_files
        elif prev_cn == cn - 1:
            lines, files = max(0, total_lines - prev_lines), max(0, total_files - prev_files)
        elif prev_cn is None and cn == 1:
            # только chunk-1 без chunk_diff: абсолютный размер (исторический путь)
            lines, files = total_lines, total_files
        else:
            v.fail(f'размер chunk-{cn} измерим',
                   'нет chunk_diff и нет непрерывного свидетельства предыдущего chunk для дельты',
                   'восстанови chunk-*-chunk.patch или evidence предыдущего chunk; '
                   'кумулятивный diff попытки размером chunk не считается')
            prev_lines, prev_files, prev_cn = total_lines, total_files, cn
            continue
        prev_lines, prev_files, prev_cn = total_lines, total_files, cn
        over = lines > CHUNK_LINES or files > CHUNK_FILES
        try:
            budget_plan = read(d / f'.chunk-{cn}-plan.md') or plan
            explicit_scope = bool(chunk_assignments(budget_plan))
        except ValueError as error:
            v.fail(f'область chunk-{cn} задана', str(error), 'исправь распределение путей в плане')
            explicit_scope = True
        limit_reason = ('раздели назначенный chunk' if explicit_scope else
                        'строки «почему этот chunk больше ориентира» в плане нет')
        size_check = f'размер chunk-{cn} в ориентире' + ('' if explicit_scope else ' или объяснён')
        v.check(not over or (explained and not explicit_scope), size_check,
                f"{lines} строк / {files} файлов при ориентире {CHUNK_LINES} / {CHUNK_FILES}, {limit_reason}",
                "раздели изменения на проверяемые chunks" if explicit_scope else
                "молчаливое превышение ориентира — рецензент вправе вернуть diff как непроверяемый целиком")

    # --- Отчёт -----------------------------------------------------------------------------------
    print(f"# Вердикт флоу: {slug} (--at {at})\n")
    import verification_runs
    if verification_runs.policy_declared(d):
        try:
            config, config_hash = verification_runs.policy(d, current_chunk)
            sources = verification_runs.source_history(d, config_hash)
            used = sources[-1][1]['candidate_attempt'] if sources else 0
            initial = config['candidate_budget']
            if used > initial:
                approval = verification_runs.continuation(d, current_chunk, config, config_hash, sources)
                if used > approval['limit']:
                    raise ValueError('История превысила одобренный предел')
                print(f"Бюджет кандидатов: исходный {initial}, разрешённый {approval['limit']}, использовано {used}.")
                print(f"Решение владельца: {approval['decision_sha256']}. Открытые риски: {approval['risks']}")
            else:
                print(f"Бюджет кандидатов: исходный {initial}, использовано {used}.")
        except (ValueError, OSError, KeyError, TypeError) as error:
            v.fail('продолжение соответствует бюджету и решению владельца', str(error),
                   'сверь историю, архив плана и подписанное решение')
    print(f"Пройдено проверок: {len(v.passed)} · Провалено: {len(v.failed)}\n")
    if v.failed:
        print("## Провалы и что улучшить во флоу\n")
        for check, detail, imp in v.failed:
            print(f"- ❌ **{check}** — {detail}\n  → улучшение: {imp}")
    else:
        print("Контракт флоу цел: все артефакты на месте, решения человека записаны, "
              "попытки не затёрты, claims сквозные, гейты отчитались.")
    print("\n## Пройдено\n")
    for c in v.passed:
        print(f"- ✅ {c}")
    return 1 if v.failed else 0


def main(root: Path, slug: str, at: str = 'handoff') -> int:
    result = check_flow(root, slug, at)
    d = root / '.sdlc' / slug
    reports = report_paths(d)
    if at == 'verify' and reports and not (d / 'state.json').exists() and not (d / 'state.json').is_symlink():
        verify_receipt(d, reports[-1], result)
    if d.is_dir() and not d.is_symlink() and d.resolve().is_relative_to(root.resolve()) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', slug):
        try:
            state = canonical_state(root, slug)
            if state is not None and state.get("schema_version") == "agent-sdlc/state/v2":
                return result
            if uses_progress(d) or state is not None:
                rows = list(progress_rows(d, state, tree_ok=True if result == 0 else None))
                write_progress(d, rows)
        except (ValueError, OSError, TypeError, KeyError, AttributeError) as exc:
            target = d / 'progress.md'
            if target.is_file() and not target.is_symlink() and read(target).startswith(PROGRESS_MARK):
                write_progress(d, [('—', 'Повтори проверку', 'uncertain', 'источники недоступны')])
            print(f'Прогресс недоступен: {exc}', file=sys.stderr)
            return 1
    return result


if __name__ == "__main__":
    args = sys.argv[1:]
    at, mode, metrics = "handoff", None, False
    pos = []
    i = 0
    while i < len(args):
        if args[i] == "--at" and i + 1 < len(args):
            at = args[i + 1]; i += 2
        elif args[i] == "--print" and i + 1 < len(args):
            mode = args[i + 1]; i += 2
        elif args[i] == "--metrics":
            metrics = True; i += 1
        else:
            pos.append(args[i]); i += 1
    if metrics:
        if len(pos) != 1:
            print(__doc__)
            sys.exit(2)
        sys.exit(do_metrics(Path(pos[0])))
    if at not in ("verify", "handoff") or len(pos) != 2:
        print(__doc__)
        sys.exit(2)
    if mode:
        sys.exit(do_print(mode, Path(pos[0]), pos[1]))
    sys.exit(main(Path(pos[0]), pos[1], at))
