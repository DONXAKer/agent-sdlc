#!/usr/bin/env python3
"""check-consistency: механическая сверка потребителей констант методологии.

CLAUDE.md перечисляет сквозные инварианты («одни и те же имена и таблицы повторяются
в нескольких файлах — при изменении сверяй согласованность»); здесь каждый — проверка с адресом:

  1. таблица перечня гейтов SDLC.md ↔ sdlc-constants.json (имена, этап, переключаемость);
  2. строки gates.template.md ↔ константы (имена, порядок, пометка «да — минимум»); подсказки в
     кавычках, которые preflight принял бы за команды; набор примера содержит каждую строку канона;
  3. оси прод-готовности дословно и в каноническом порядке во всех потребителях;
  4. числа: умолчание бюджета попыток (и нет устаревшего числа рядом с «бюджет»/«умолчани»),
     ориентир размера chunk'а, порог перезаписи файла — те же в прозе и шаблонах;
  5. таблица вердикта в sdlc-verify/SKILL.md — та же, что в SDLC.md;
  6. каждый скилл и агент реализации есть в таблицах README; счёт субагентов в прозе; у агентов
     объявлены tools; у скиллов — allowed-tools, совпадающие с таблицей прав README, и шапка
     «Контракт этапа» с шестью полями;
  7. у каждого ключа sdlc-constants.json есть потребитель (код или текст);
  8. метки решений человека из констант присутствуют в шаблонах;
  9. имена файлов реализации (*.py), упомянутые в SDLC.md и шаблонах, существуют в дереве;
 10. test/README.md перечисляет все кейсы корпуса flow-verdict;
 11. каждый шаблон начинается строкой версии формы `<!-- sdlc-template: <имя> vN -->`;
     версия формы одинакова в templates/ и во всех установочных комплектах, копия есть у каждой реализации;
 12. словарь вердикта готовности readiness_verdicts согласован в константах, правилах заполнения и коде;
 13. нормативные правила разведки и плана («однократно применяемые артефакты схемы»,
     «имена объектов хранилища», «создаваемый объект») присутствуют в SDLC.md, профилях
     и скиллах всех реализаций: сверяются тема и запрет, без учёта регистра;
 14. обязательные сценарии составного claim: формы в шаблонах intent/plan/verification-report/handoff,
     правила в каноне, скиллах всех реализаций и профилях, заполненный пример;
 15. источник basis — JSON-маркер, удалённая таблица не возвращается в форму; подъём машинночитаемого
     контракта согласуется с реализацией до публикации;
 16. предпосылки среды гейта объявляются в наборе и проверяются предрейсом; отсутствующий вход гейта —
     ошибка использования; реестр уроков несёт slug витка; files_to_touch называет точные пути файлов;
 17. первичный источник факта: раздел канона «Первичные источники и сборка документов», именование
     источника в правилах заполнения каждого артефакта, аннотации в шаблонах и заполненном примере,
     раздел контракта реализации и README runner-contract.

Запуск: python tools/check-consistency.py   (код возврата 1 при расхождении)
"""

import json
import re
import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
IMPL = ROOT / "implementations" / "claude-code"
C = json.loads((ROOT / "sdlc-constants.json").read_text(encoding="utf-8"))
failures = []
current = (ROOT / "SDLC.md").read_text(encoding="utf-8")
contract = (ROOT / "implementation-contract.md").read_text(encoding="utf-8")
schema = json.loads((ROOT / "implementations/runner-contract/schemas/agent-sdlc-state-v2.schema.json").read_text(encoding="utf-8"))
if schema["$id"] not in contract or "Маршрут C" not in current:
    failures.append("Сверь контракт v2 и основную методологию")
for status in schema["properties"]["contract"]["properties"]["claims"]["items"]["properties"]["status"]["enum"]:
    if status not in contract:
        failures.append("Не описан статус C " + status)


def fail(where, what):
    failures.append(f"{where}: {what}")


def read(rel):
    # Правила этапов v1 проверяем по архиву. В действующих комплектах разрешаем только чтение.
    stage = re.fullmatch(r"implementations/([^/]+)/skills/sdlc-(intent|explore|ask|plan|chunk|verify|handoff)/SKILL.md", str(rel).replace(chr(92), "/"))
    if stage:
        kit, name = stage.groups()
        active = (ROOT / rel).read_text(encoding="utf-8")
        if "Не запускай команды этапа" not in active or "sdlc-run" not in active:
            fail(rel, "архивный этап должен запрещать исполнение и указывать переход на C v2")
        source = "claude-code" if kit == "claude-code" else "codex"
        return (ROOT / "archive/v1/skills" / source / (name + ".md")).read_text(encoding="utf-8")
    if rel in ("SDLC.md", "implementation-contract.md"):
        rel = "archive/v1/" + rel
    return (ROOT / rel).read_text(encoding="utf-8")


def table_rows(text, header_start):
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        if ln.startswith(header_start):
            rows = []
            for ln2 in lines[i + 2:]:
                if not ln2.startswith("|"):
                    break
                rows.append([c.strip() for c in ln2.strip().strip("|").split("|")])
            return rows
    return None


def norm(s):
    return re.sub(r"[*]", "", s).strip()


def section_after(text, heading):
    """Текст от строки heading до следующего заголовка того же или более высокого уровня."""
    m = re.search(rf"^{re.escape(heading)}\s*$", text, re.M)
    if not m:
        return ""
    level = len(heading) - len(heading.lstrip("#"))
    rest = text[m.end():]
    nxt = re.search(rf"^#{{1,{level}}} ", rest, re.M)
    return rest[:nxt.start()] if nxt else rest


WORDS = {1: "одна", 2: "две", 3: "три", 4: "четыре", 5: "пять", 6: "шесть"}
COUNT = {1: "один", 2: "два", 3: "три", 4: "четыре", 5: "пять", 6: "шесть"}

# --- 1. SDLC.md: перечень гейтов ------------------------------------------------------------
sdlc = read("archive/v1/SDLC.md")
rows = table_rows(sdlc, "| Гейт | Где отчитывается | Можно выключить |")
if rows is None:
    fail("SDLC.md", "таблица перечня гейтов не найдена")
else:
    expected = [(g["name"], g["stage"], g["switchable"]) for g in C["gates"]]
    actual = [(r[0], r[1], not r[2].startswith("нет")) for r in rows]
    if [a[0] for a in actual] != [e[0] for e in expected]:
        fail("SDLC.md перечень гейтов", f"имена/порядок: {[a[0] for a in actual]} ↔ константы {[e[0] for e in expected]}")
    for a, e in zip(actual, expected):
        if a[0] == e[0] and (a[1], a[2]) != (e[1], e[2]):
            fail("SDLC.md перечень гейтов", f"«{a[0]}»: этап/переключатель {a[1:]} ↔ константы {e[1:]}")
sdlc_flat = re.sub(r"\s+", " ", sdlc)
for g in C["mandatory_gates"]:
    if f"«{g}»" not in sdlc_flat:
        fail("SDLC.md", f"имя обязательного гейта «{g}» не встречается дословно")

# --- 2. gates.template.md и пример --------------------------------------------------------------
tpl = read("templates/gates.template.md")
rows = table_rows(tpl, "| Гейт | Вкл | Где отчитывается | Чем реализован |")
if rows is None:
    fail("templates/gates.template.md", "таблица набора не найдена")
else:
    names = [r[0] for r in rows]
    if names != [g["name"] for g in C["gates"]]:
        fail("templates/gates.template.md", f"имена/порядок строк ↔ константы: {names}")
    marked = [r[0] for r in rows if r[1].startswith("да — минимум")]
    if marked != C["mandatory_gates"]:
        fail("templates/gates.template.md", f"«да — минимум» стоит у {marked}, ожидалось {C['mandatory_gates']}")
    for r in rows:
        stage = next((g["stage"] for g in C["gates"] if g["name"] == r[0]), None)
        if stage and r[2] != stage:
            fail("templates/gates.template.md", f"«{r[0]}»: «{r[2]}» ↔ константы «{stage}»")
        for hint in re.findall(r"‹([^›]*)›", r[3]) if r[2] == "этап 6" else []:
            if "`" in hint:
                fail("templates/gates.template.md", f"«{r[0]}»: обратные кавычки внутри подсказки ‹…› — preflight примет их за команду")
ex_text = read("example/gates.md")
ex_names = {r[0] for r in (table_rows(ex_text, "| Гейт | Вкл | Где отчитывается | Чем реализован |") or [])}
for g in C["gates"]:
    if g["name"] not in ex_names:
        fail("example/gates.md", f"нет канонической строки «{g['name']}» (строки не удаляются — только переключаются)")
if "## Классы дефектов проекта" not in ex_text:
    fail("example/gates.md", "нет секции «Классы дефектов проекта» из шаблона")

# --- 3. Оси ----------------------------------------------------------------------------------
AXES_CONSUMERS = ["archive/v1/SDLC.md",
                  "implementations/claude-code/agents/sdlc-reviewer.md",
                  "implementations/claude-code/skills/sdlc-plan/SKILL.md",
                  "implementations/claude-code/skills/sdlc-explore/SKILL.md"]
for rel in AXES_CONSUMERS:
    text = read(rel)
    for ax in C["axes"]:
        if ax not in text:
            fail(rel, f"ось «{ax}» не упомянута дословно")
    idx = [text.find(ax) for ax in C["axes"]]
    if all(i >= 0 for i in idx) and idx != sorted(idx):
        fail(rel, "порядок первых упоминаний осей отличается от канона")

# --- 4. Числа ---------------------------------------------------------------------------------
budget = C["attempt_default_budget"]
if f"{WORDS[budget]} попытки" not in sdlc and f"{budget} попытки" not in sdlc:
    fail("SDLC.md", f"умолчание бюджета «{WORDS[budget]} попытки» не найдено")
for ln in sdlc.splitlines():
    if re.search(r"умолчани|Бюджет", ln):
        for m in re.finditer(r"\b(\w+) попыт(?:ки|ок)\b", ln):
            word = m.group(1).lower()
            if word in WORDS.values() and word != WORDS[budget]:
                fail("SDLC.md", f"рядом с бюджетом стоит «{m.group(0)}», умолчание — {WORDS[budget]}: {ln.strip()[:80]}")
if not re.search(rf"/ {budget} — умолчание", read("templates/chunk-journal.template.md")):
    fail("templates/chunk-journal.template.md", f"умолчание бюджета «{budget} — умолчание» не найдено")
if f"По умолчанию {budget} на chunk" not in read("implementations/claude-code/skills/sdlc-chunk/SKILL.md"):
    fail("sdlc-chunk/SKILL.md", f"«По умолчанию {budget} на chunk» не найдено")
if f"умолчание — {budget}" not in tpl:
    fail("templates/gates.template.md", f"«Бюджет итераций chunk'а»: «умолчание — {budget}» не найдено")
lines_, files_ = C["chunk_size_guideline"]["changed_lines"], C["chunk_size_guideline"]["files"]
for rel in ("SDLC.md", "implementations/claude-code/skills/sdlc-plan/SKILL.md"):
    if f"~{lines_} изменённых строк и до ~{files_}" not in read(rel):
        fail(rel, f"ориентир chunk'а «~{lines_} изменённых строк и до ~{files_}» не найден")
pct = C["overwrite_threshold_percent"]
for rel in ("SDLC.md", "templates/gates.template.md", "implementations/claude-code/skills/sdlc-verify/SKILL.md",
            "templates/chunk-journal.template.md"):
    if not re.search(rf"{pct} %|{pct}%|половин", read(rel)):
        fail(rel, f"порог перезаписи файла ({pct} %) не упомянут")


# --- 5. Таблица вердикта -----------------------------------------------------------------------
def verdict_rows(text):
    rows_ = table_rows(text, "| Что случилось | Статус | Вердикт |")
    return [(norm(r[0]), norm(r[1])) for r in rows_] if rows_ else None


canon = verdict_rows(sdlc)
copy = verdict_rows(read("implementations/claude-code/skills/sdlc-verify/SKILL.md"))
expected_rows = [(a, f"`{b}`" if len(b) <= 6 else b) for a, b in C["verdict_table"]]
if canon != expected_rows:
    fail("SDLC.md таблица вердикта", f"строки ↔ константы: {canon} ↔ {expected_rows}")
if copy != canon:
    fail("sdlc-verify/SKILL.md таблица вердикта", f"копия разошлась с SDLC.md: {copy} ↔ {canon}")

# --- 6. Скиллы и агенты ------------------------------------------------------------------------
readme = read("implementations/claude-code/README.md")
skills = sorted(p.parent.name for p in (IMPL / "skills").glob("sdlc-*/SKILL.md"))
agents = sorted(p.stem for p in (IMPL / "agents").glob("sdlc-*.md"))
for name in skills:
    if not re.search(rf"^\| `{re.escape(name)}` \|", readme, re.M):
        fail("implementations/claude-code/README.md", f"скилл «{name}» отсутствует в таблице «Состав»")
for name in agents:
    if not re.search(rf"^\| `{re.escape(name)}` \|", readme, re.M):
        fail("implementations/claude-code/README.md", f"агент «{name}» отсутствует в таблице агентов")
for rel in ("README.md", "CLAUDE.md"):
    for m in re.finditer(r"(\w+) субагент", read(rel)):
        word = m.group(1).lower()
        if word in COUNT.values() and word != COUNT[len(agents)]:
            fail(rel, f"«{m.group(0)}» ↔ в agents/ {len(agents)} файлов ({', '.join(agents)})")
for p in (IMPL / "agents").glob("sdlc-*.md"):
    text = p.read_text(encoding="utf-8")
    head = text.split("---", 2)[1] if text.startswith("---") else ""
    if not re.search(r"^tools:\s*\S", head, re.M):
        fail(str(p.relative_to(ROOT)), "frontmatter без строки tools: — права агента не объявлены")
rights = {r[0].strip("`"): r[1] for r in (table_rows(readme, "| Скилл | allowed-tools |") or [])}
if not rights:
    fail("implementations/claude-code/README.md", "нет таблицы прав «| Скилл | allowed-tools |»")
CONTRACT_LABELS = ["**Вход:**", "**Выход:**", "**Паузы человека:**", "**Инструменты:**", "**Останов:**", "**Дальше:**"]
for p in (IMPL / "skills").glob("sdlc-*/SKILL.md"):
    text = p.read_text(encoding="utf-8")
    rel = str(p.relative_to(ROOT))
    head = text.split("---", 2)[1] if text.startswith("---") else ""
    m = re.search(r"^allowed-tools:\s*(.+)$", head, re.M)
    if not m:
        fail(rel, "frontmatter без allowed-tools: — состав предодобренных инструментов не объявлен")
    elif rights and rights.get(p.parent.name) != m.group(1).strip():
        fail(rel, f"allowed-tools «{m.group(1).strip()}» ≠ таблица прав README «{rights.get(p.parent.name)}»")
    block = section_after(text, "## Контракт этапа")
    if not block:
        fail(rel, "нет шапки «## Контракт этапа»")
    for label in CONTRACT_LABELS:
        if block and label not in block:
            fail(rel, f"в «Контракте этапа» нет поля {label}")

# --- 7. Каждый ключ констант кому-то нужен ------------------------------------------------------
py_text = "\n".join(p.read_text(encoding="utf-8") for p in ROOT.rglob("*.py")
                    if "flow-verdict-corpus" not in str(p) and "__pycache__" not in str(p))
templates_text = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "templates").glob("*.md"))
skills_text = "\n".join(p.read_text(encoding="utf-8") for p in (IMPL / "skills").glob("sdlc-*/SKILL.md"))
CONSUMERS = {
    "placeholder": lambda: '"placeholder"' in py_text,
    "not_applicable": lambda: '"not_applicable"' in py_text,
    "claim_id_pattern": lambda: '"claim_id_pattern"' in py_text,
    "scenario_id_pattern": lambda: bool(re.search(C["scenario_id_pattern"], templates_text)) and "`sc-N`" in sdlc,
    "gate_prerequisites": lambda: "gate_prerequisites" in py_text and all(name in py_text for name in C["gate_prerequisites"]),
    "artifacts_dir": lambda: '"artifacts_dir"' in py_text,
    "attempt_default_budget": lambda: '"attempt_default_budget"' in py_text,
    "chunk_size_guideline": lambda: '"chunk_size_guideline"' in py_text,
    "mandatory_gates": lambda: '"mandatory_gates"' in py_text,
    "gates": lambda: True,
    "axes": lambda: '"axes"' in py_text,
    "axis_outcomes": lambda: all(tok.split(" ")[0] in templates_text for tok in C["axis_outcomes"]),
    "axis_outcome_patterns": lambda: set(C['axis_outcome_patterns']) == set(C['axis_outcomes']) and
                                        "axis_outcome_patterns" in py_text,
    "gate_switches": lambda: "gate_switches" in py_text and "gate_switches" in read("SDLC.md"),
    "gate_statuses": lambda: "/".join(C["gate_statuses"]) in templates_text,
    "claim_statuses": lambda: "/".join(C["claim_statuses"]) in templates_text,
    "actions": lambda: '"actions"' in py_text and " / ".join(C["actions"]) in templates_text,
    "prediction_outcomes": lambda: all(value in read('process-quality.md') and value in read('profiles/guided.md')
                                       for value in C['prediction_outcomes'].values()),
    "stability_states": lambda: all(f'`{value}`' in sdlc for value in C['stability_states']),
    "p_chart": lambda: str(C['p_chart']['minimum_n']) in read('process-quality.md') and C['p_chart']['minimum_n'] >= 20,
    "andon": lambda: C['andon']['action'] in sdlc and C['andon']['outcome'] in templates_text,
    "kano_classes": lambda: all(value in read('process-quality.md') and value in read('profiles/guided.md')
                                for value in C['kano_classes']['values']),
    "human_decision_labels": lambda: True,
    "defect_actions": lambda: all(a in templates_text for a in C["defect_actions"]),
    "verdict_table": lambda: True,
    "overwrite_threshold_percent": lambda: '"overwrite_threshold_percent"' in py_text,
    "readiness_verdicts": lambda: '"readiness_verdicts"' in py_text and
                                  "readiness_verdicts" in read("SDLC.md"),
    "defect_classes": lambda: all(cls in sdlc for cls in C["defect_classes"]),
    "defect_class_aliases": lambda: 'defect_class_aliases' in py_text and all(
        target in C['defect_classes'] and alias not in C['defect_classes']
        for alias, target in C['defect_class_aliases'].items()),
}
for key in C:
    if key.startswith("_") or key == "version":
        continue
    check = CONSUMERS.get(key)
    if check is None:
        fail("sdlc-constants.json", f"ключ «{key}» никем не потребляется и не описан в check-consistency")
    elif not check():
        fail("sdlc-constants.json", f"ключ «{key}»: потребитель не подтверждён (код или текст разошлись)")

# --- 8. Метки решений человека -----------------------------------------------------------------
for label in C["human_decision_labels"]:
    if label not in templates_text:
        fail("templates/", f"метка решения человека «{label}» не встречается ни в одном шаблоне")

# --- 9. Имена файлов реализации в первоисточнике и шаблонах существуют ---------------------------
tree_files = {p.name for p in ROOT.rglob("*.py") if "__pycache__" not in str(p)}
for rel in ["SDLC.md", "implementation-contract.md"] + [str(p.relative_to(ROOT)) for p in (ROOT / "templates").glob("*.md")]:
    for name in set(re.findall(r"\b([\w-]+\.py)\b", read(rel))):
        if name not in tree_files:
            fail(rel, f"упомянут файл «{name}», которого нет в дереве реализации")

# --- 10. README корпуса перечисляет все кейсы ---------------------------------------------------
cases = sorted(p.name for p in (ROOT / "test" / "flow-verdict-corpus").iterdir() if p.is_dir())
test_readme = read("test/README.md")
for c in cases:
    if f"`{c}`" not in test_readme:
        fail("test/README.md", f"кейс корпуса «{c}» не перечислен")

# --- 11. Версия формы в каждом шаблоне и во всех установочных комплектах -------------------------
def form_marker(path):
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        return None
    m = re.fullmatch(r"<!-- sdlc-template: ([\w-]+) v(\d+) -->", lines[0])
    return (m.group(1), int(m.group(2))) if m else None


EXPECTED_IMPLEMENTATIONS = {"claude-code", "codex", "cursor", "kimi-code", "opencode", "qwen-code"}
IMPLEMENTATIONS = sorted(p for p in (ROOT / "implementations").iterdir() if (p / "skills").is_dir())
for name in sorted(EXPECTED_IMPLEMENTATIONS - {p.name for p in IMPLEMENTATIONS}):
    fail(f"implementations/{name}", "реализация без каталога skills/ выпала из сверки версий форм и правил")
for p in (ROOT / "templates").glob("*.template.md"):
    name = p.name.replace(".template.md", "")
    marker = form_marker(p)
    if marker is None or marker[0] != name:
        fail(str(p.relative_to(ROOT)), f"первая строка не «<!-- sdlc-template: {name} vN -->»")
        continue
    for impl in IMPLEMENTATIONS:
        copies = sorted(impl.glob(f"skills/*/templates/{p.name}"))
        if not copies:
            fail(str(impl.relative_to(ROOT)), f"нет копии шаблона «{name}»")
        for copy in copies:
            copy_marker = form_marker(copy)
            if copy_marker != marker:
                got = f"{copy_marker[0]} v{copy_marker[1]}" if copy_marker else "без маркера"
                fail(str(copy.relative_to(ROOT)), f"версия формы «{got}» ↔ эталон «{name} v{marker[1]}»")

# --- 12. Словарь вердикта готовности ------------------------------------------------------------
rv = C["readiness_verdicts"]
ready_rules = read("SDLC.md").split("## readiness\n", 1)[-1].split("\n## ", 1)[0]
for value in (rv["ready"], rv["not_ready"]):
    if f"`{value}`" not in ready_rules:
        fail("SDLC.md", f"словарное значение вердикта «{value}» не названо в строгом правиле")
if "Вердикт — ровно" not in ready_rules:
    fail("SDLC.md", "нет строки строгого правила вердикта")
master_common = read("implementations/claude-code/skills/sdlc-verify/tools/sdlc_common.py")
if '"readiness_verdicts"' not in master_common:
    fail("sdlc_common.py", "readiness_ok не читает словарь readiness_verdicts из констант")

# --- 13. Нормативные правила разведки и плана во всех реализациях --------------------------------
# Тема без запрета пропускает переформулированный или вывернутый предикат, поэтому сверяются оба.
RULE_CONSUMERS = {
    "однократно применяемые артефакты схемы": (["не редактируются"], ["SDLC.md", "profiles/guided.md", "profiles/preparation-v2.md"] + [
        f"implementations/{impl.name}/skills/{skill}/SKILL.md"
        for impl in IMPLEMENTATIONS for skill in ("sdlc-explore", "sdlc-plan")]),
    "имена объектов хранилища": (["умозрительн", "запрещ"], ["SDLC.md", "profiles/guided.md", "profiles/preparation-v2.md"] + [
        f"implementations/{impl.name}/skills/sdlc-plan/SKILL.md" for impl in IMPLEMENTATIONS]),
    "создаваемый объект": (["объяви новым"], ["SDLC.md", "profiles/guided.md", "profiles/preparation-v2.md"] + [
        f"implementations/{impl.name}/skills/sdlc-plan/SKILL.md" for impl in IMPLEMENTATIONS]),
}
for phrase, (predicates, consumers) in RULE_CONSUMERS.items():
    for rel in consumers:
        if not (ROOT / rel).is_file():
            fail(rel, "файл потребителя правила отсутствует")
            continue
        text = read(rel).casefold()
        if phrase not in text:
            fail(rel, f"правило «{phrase}» не найдено")
        for predicate in predicates:
            if predicate not in text:
                fail(rel, f"правило «{phrase}» без запрета «{predicate}»")

# --- 14. Обязательные сценарии: формы, канон и скиллы ------------------------------------------
SCENARIO_FORMS = {
    "templates/intent.template.md": "## Обязательные сценарии",
    "templates/plan.template.md": "## Привязка обязательных сценариев",
    "templates/verification-report.template.md": "### Обязательные сценарии",
    "templates/handoff.template.md": "Обязательные сценарии — тот же итог, что в отчёте приёмки",
}
for rel, marker in SCENARIO_FORMS.items():
    if marker not in read(rel):
        fail(rel, f"нет формы обязательных сценариев «{marker}»")
if "остаётся открытым" not in read("templates/verification-report.template.md"):
    fail("templates/verification-report.template.md", "нет правила открытого состояния сценария")
if "Итог сценариев совпадает с отчётом приёмки" not in read("templates/handoff.template.md"):
    fail("templates/handoff.template.md", "нет сверки единого итога сценариев с отчётом приёмки")
for phrase in ("один успешный сценарий", "итог обязательных сценариев един"):
    if phrase not in sdlc.casefold():
        fail("SDLC.md", f"правило обязательных сценариев «{phrase}» не найдено")
if not (ROOT / "example" / "mandatory-scenarios.md").is_file():
    fail("example/mandatory-scenarios.md", "нет заполненного примера обязательных сценариев")
SCENARIO_SKILL_PREDICATES = {"sdlc-intent": ["составной claim", "разложи"],
                             "sdlc-plan": ["один успешный сценарий", "не закрывает"],
                             "sdlc-verify": ["свежему результату на кандидате", "остаётся открытым"],
                             "sdlc-handoff": ["из отчёта приёмки дословно", "перенеси"]}
SCENARIO_CONSUMERS = [("SDLC.md", "один успешный сценарий составной claim не закрывает")] + [
    (f"implementations/{impl.name}/skills/{skill}/SKILL.md", pred)
    for impl in IMPLEMENTATIONS for skill, pred in SCENARIO_SKILL_PREDICATES.items()] + [
    ("profiles/guided.md", "привяжи к проверке и ожидаемому результату до одобрения"),
    ("profiles/preparation-v2.md", "привяжи к проверке и ожидаемому результату до одобрения")]
for impl in IMPLEMENTATIONS:
    for reviewer in sorted((impl / "agents").glob("sdlc-reviewer.*")):
        SCENARIO_CONSUMERS.append((str(reviewer.relative_to(ROOT)), "все его обязательные сценарии из задачи"))
scenario_form = read("templates/verification-report.template.md").split("### Обязательные сценарии", 1)[1]
if "‹✅/❌/⚠/manual›" not in scenario_form:
    fail("templates/verification-report.template.md", "статусы сценария не из словаря пунктов приёмки")
if "`⏭` здесь не используется" not in scenario_form:
    fail("templates/verification-report.template.md", "нет запрета ⏭ в таблице сценариев")
for rel, predicates in SCENARIO_CONSUMERS:
    if not (ROOT / rel).is_file():
        fail(rel, "файл потребителя правила обязательных сценариев отсутствует")
        continue
    text = read(rel).casefold()
    if "обязательные сценарии" not in text:
        fail(rel, "правило «обязательные сценарии» не найдено")
        continue
    for predicate in predicates if isinstance(predicates, list) else [predicates]:
        if predicate not in text:
            fail(rel, f"правило «обязательные сценарии» без предиката «{predicate}»")

# --- 15. Источник basis и согласование машинночитаемого контракта -------------------------------
prep = read("profiles/preparation-v2.md").casefold()
if "источник basis — маркер `sdlc-json:basis`, а не markdown-секция" not in prep:
    fail("profiles/preparation-v2.md", "не назван источник basis — JSON-маркер")
if "таблица «основания и сценарии» выведена из формы" not in prep:
    fail("profiles/preparation-v2.md", "не зафиксирован вывод удалённой таблицы из формы")
if "затирать требования при пустом результате нельзя" not in prep:
    fail("profiles/preparation-v2.md", "нет запрета затирать требования при пустом basis")
if "машинночитаемый контракт" not in sdlc.casefold() or "контракт сначала согласовывается с реализацией" not in sdlc.casefold():
    fail("SDLC.md", "нет правила согласования машинночитаемого контракта до публикации подъёма формы")

# --- 16. Предпосылки среды, обязательный вход гейта и форма записи о дефекте --------------------
if "## Предпосылки среды" not in read("templates/gates.template.md"):
    fail("templates/gates.template.md", "нет секции «Предпосылки среды»")
if "| ID | Виток | Класс дефекта |" not in read("templates/retro-a3.template.md"):
    fail("templates/retro-a3.template.md", "реестр уроков не несёт slug витка для метрики повторов")
for rel, phrase in (("SDLC.md", "Объявляй их в секции «Предпосылки среды»"),
                    ("SDLC.md", "Источник метрики повторов — реестр уроков ретроспектив"),
                    ("SDLC.md", "каталог вместо файла запрещён"),
                    ("SDLC.md", "повтор текста ячейки в двух полях готовой приёмкой не считается"),
                    ("SDLC.md", "Нормализация формы входа — работа раннера, не оператора"),
                    ("implementation-contract.md", "Отсутствующий или пустой обязательный вход")):
    if phrase not in read(rel):
        fail(rel, f"правило «{phrase}» не найдено")
if "| id | Пункт | Как проверить (процедура + критерий) |" not in read("templates/intent.template.md"):
    fail("templates/intent.template.md", "форма задачи должна остаться трёхколоночной")

# --- 17. Первичный источник факта и сборка документов из состояния ------------------------------
if "## Первичные источники и сборка документов" not in sdlc:
    fail("SDLC.md", "нет раздела «Первичные источники и сборка документов»")
else:
    src_rules = section_after(sdlc, "## Первичные источники и сборка документов")
    for phrase in ("ровно один первичный источник", "без повторного вызова модели",
                   "Конфликт свидетельств блокирует приёмку", "Потерянное требование блокирует приёмку"):
        if phrase not in src_rules:
            fail("SDLC.md", f"правило первичного источника «{phrase}» не найдено")
rules_area = sdlc.split("# Правила заполнения артефактов", 1)[-1]
for artifact in ("acceptance-checks", "chunk-journal", "clarification-report", "exploration-report",
                 "gates", "handoff", "intent", "plan", "readiness", "retro-a3", "verification-report"):
    block = section_after(rules_area, f"## {artifact}").casefold()
    if not block or "первичны" not in block:
        fail("SDLC.md", f"правила заполнения «{artifact}» не называют первичный источник фактов")
for p in sorted((ROOT / "templates").glob("*.template.md")):
    head = "\n".join(p.read_text(encoding="utf-8").splitlines()[:3])
    if "<!-- Первичный источник:" not in head:
        fail(str(p.relative_to(ROOT)), "шаблон не несёт аннотацию первичного источника фактов")
for name in ("intent.md", "readiness.md", "exploration-report.md", "clarification-report.md", "plan.md",
             "gates.md", "chunk-1-journal.md", "verification-report-1-attempt-1.md", "handoff.md"):
    head = "\n".join(read(f"example/{name}").splitlines()[:4])
    if "<!-- Первичный источник:" not in head:
        fail(f"example/{name}", "заполненный пример не несёт аннотацию первичного источника фактов")
for rel, phrase in (("implementation-contract.md", "## Первичные источники и сборка документов"),
                    ("implementations/runner-contract/README.md", "Первичные источники и сборка проекций")):
    if phrase not in read(rel):
        fail(rel, f"правило «{phrase}» не найдено")

# --- Итог --------------------------------------------------------------------------------------
if failures:
    print(f"РАЗОШЛОСЬ: {len(failures)}")
    for f in failures:
        print(f"- ❌ {f}")
    sys.exit(1)
print("Согласованность: SDLC.md, шаблоны, скиллы, агенты, README, пример и константы сходятся.")
