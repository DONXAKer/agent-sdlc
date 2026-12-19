#!/usr/bin/env python3
"""Гейт «Сверка тестов с claims» — эталонная реализация.

  python tests_claims.py <корень> <slug> <патч попытки>

Конвенция, которая делает гейт механическим: **тест несёт id пункта приёмки** — в имени или
теге: `test_claim_3_empty_input`, `@Tag("claim-3")` (до или после `@Test`), `it("claim-3: …")`,
`// claim-3` строкой над декларацией. Каждая добавленная тестовая декларация обязана нести хотя
бы один `claim-N`, и этот id обязан существовать в задаче. Побочный выход — карта
`claim → тесты`, по ней handoff считает «пункты, закрытые не тестом, а diff'ом».
Контракт вывода — см. _common.py.
"""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (ARTIFACTS_DIR, JAVA_JUNIT_TEST, claims_in, emit, patch_hunks, read,  # noqa: E402
                     read_required, require_cycle)

GATE = "Сверка тестов с claims"
DECL = re.compile(r"^\s*(?:async\s+)?def (test_\w+)|@Test\b|\b(?:it|test)\s*\(\s*['\"`]([^'\"`]+)|"
                  r"^\s*func (Test\w+)|#\[test\]|\[(?:Fact|Theory|Test|TestMethod)\]|^\s*it\s+['\"]([^'\"]+)|"
                  r"^\s*(?:export\s+)?(?:async\s+)?function\s+(test\w*|claim\w*)\s*\(")
ANNOTATION_ONLY = re.compile(r"^\s*(@Test\b|#\[test\]|\[(?:Fact|Theory|Test|TestMethod)\])")
CLAIM = re.compile(r"claim[-_](\d+)", re.I)
SIGNATURE = re.compile(r"\b(?:void|fn|def|func|public|private|static|async)\b.*?\b(\w+)\s*\(")


JAVA_ANNOTATION = re.compile(r"^\s*@\w")
JAVA_METHOD = re.compile(r"^\s*[\w$.<>?,\[\] \t]+[ \t]+(\w+)\s*\(")
JAVA_ANNOTATION_TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|//.*|[()]')
JUNIT_TAG = re.compile(r"^\s*@(?:[\w.]+\.)?Tag\b")


def annotation_balance(text):
    return sum({"(": 1, ")": -1}.get(token, 0) for token in JAVA_ANNOTATION_TOKEN.findall(text))


def junit_declaration(added, index):
    path, line, text = added[index]
    window = [text]
    name = None
    for direction in (-1, 1):
        balance = annotation_balance(text) if direction == 1 else 0
        pending = []
        cursor = index + direction
        while 0 <= cursor < len(added):
            other_path, other_line, other_text = added[cursor]
            if other_path != path or other_line != line + cursor - index or JAVA_JUNIT_TEST.match(other_text):
                break
            cursor += direction
            if not other_text.strip():
                continue
            annotation = JAVA_ANNOTATION.match(other_text)
            delta = annotation_balance(other_text)
            if direction == 1:
                if annotation or balance > 0:
                    window.append(other_text)
                    balance += delta
                    continue
                signature = JAVA_METHOD.match(other_text)
                if signature:
                    name = signature.group(1)
                    window.append(other_text)
                break
            if annotation:
                if balance + delta == 0:
                    window.extend([other_text, *pending])
                    pending.clear()
                    balance = 0
                    continue
                break
            if balance < 0 or delta < 0:
                if balance + delta >= 0:
                    break
                pending.append(other_text)
                balance += delta
                continue
            if other_text.lstrip().startswith("//"):
                window.append(other_text)
            break
    return name, window


def consecutive_java(java_lines, index, cursor):
    path, line, _ = java_lines[index]
    other_path, other_line, _ = java_lines[cursor]
    return other_path == path and other_line == line + cursor - index


def junit_host_method(java_lines, index):
    """Свяжи добавленный тег с ближайшей JUnit-декларацией того же блока аннотаций."""
    if index is None or not (0 <= index < len(java_lines)):
        return None
    start = index
    cursor = index - 1
    while cursor >= 0 and consecutive_java(java_lines, index, cursor):
        text = java_lines[cursor][2]
        if not text.strip() or text.lstrip().startswith("//") or JAVA_ANNOTATION.match(text):
            start = cursor
            cursor -= 1
            continue
        break
    block = []
    cursor = start
    test_at = None
    while cursor < len(java_lines) and consecutive_java(java_lines, start, cursor):
        text = java_lines[cursor][2]
        if cursor != start and not text.strip():
            block.append(cursor)
            cursor += 1
            continue
        if JAVA_ANNOTATION.match(text) or (block and annotation_balance(" ".join(java_lines[i][2] for i in block)) > 0):
            if JAVA_JUNIT_TEST.match(text):
                test_at = cursor
            block.append(cursor)
            cursor += 1
            continue
        break
    if test_at is None:
        return None
    name, _ = junit_declaration(java_lines, test_at)
    return name


def main() -> int:
    if len(sys.argv) != 4:
        print(__doc__)
        return 2
    root, slug, patch_path = Path(sys.argv[1]).resolve(), sys.argv[2], Path(sys.argv[3])
    intent_path = require_cycle(root, slug, GATE, "intent.md")
    if intent_path is None:
        return 2
    patch_text = read_required(patch_path, GATE, "патч попытки")
    if patch_text is None:
        return 2
    intent_claims = claims_in(read(intent_path, ""))
    new_lines = [(p, ln, t, s) for p, ln, s, t in patch_hunks(patch_text, include_context=True) if s != "-"]
    java_lines = [(p, ln, t) for p, ln, t, _ in new_lines if p.endswith(".java")]
    java_positions = {(p, ln): index for index, (p, ln, _) in enumerate(java_lines)}
    added = [(p, ln, t) for p, ln, t, s in new_lines if s == "+"]
    without, unknown, mapping = [], [], {}
    for i, (path, ln, text) in enumerate(added):
        junit = path.endswith(".java") and JAVA_JUNIT_TEST.match(text)
        m = DECL.search(text)
        if not (m or junit):
            continue
        name = next((g for g in m.groups() if g), None) if m else None
        # окно: до двух добавленных строк выше (не дальше предыдущей декларации) …
        window = [text]
        for p, _, t in reversed(added[max(0, i - 2):i]):
            if p != path or DECL.search(t):
                break
            window.append(t)
        # … и, для аннотации без имени (@Test, #[test], [Fact]), до трёх строк ниже — до сигнатуры:
        # там живут @Tag("claim-N")/@DisplayName и само имя метода
        if junit:
            name, window = junit_declaration(java_lines, java_positions[path, ln])
        elif ANNOTATION_ONLY.match(text):
            for p, _, t in added[i + 1:i + 4]:
                if p != path or ANNOTATION_ONLY.match(t):
                    break
                window.append(t)
                sig = SIGNATURE.search(t)
                if sig:
                    name = name or sig.group(1)
                    break
        name = name or text.strip()[:60]
        ids = {f"claim-{n}" for n in CLAIM.findall(" ".join(window))}
        if not ids:
            without.append(f"{path}:{ln} — {name}")
            continue
        for cid in sorted(ids):
            if cid not in intent_claims:
                unknown.append(f"{path}:{ln} — {name} → {cid} нет в задаче")
            mapping.setdefault(cid, []).append(name)
    mapped = {name for names in mapping.values() for name in names}
    mapped.update(item.split(" — ", 1)[-1] for item in without)
    for path, ln, text in added:
        if not (path.endswith(".java") and JUNIT_TAG.match(text)):
            continue
        ids = {f"claim-{n}" for n in CLAIM.findall(text)}
        if not ids:
            continue
        host = junit_host_method(java_lines, java_positions.get((path, ln)))
        if not host:
            without.append(f"{path}:{ln} — тег без декларации теста")
            continue
        if host in mapped:
            continue
        mapped.add(host)
        for cid in sorted(ids):
            if cid not in intent_claims:
                unknown.append(f"{path}:{ln} — {host} → {cid} нет в задаче")
            mapping.setdefault(cid, []).append(host)
    if mapping:
        print("карта claim → тесты: " + json.dumps(mapping, ensure_ascii=False))
    if not (mapping or without or unknown):
        refs = [(p, ln) for p, ln, t in added
                if CLAIM.search(t) and re.search(r"(^|[./_-])(test|spec)([._-]|$)", p, re.I)]
        if refs:
            extra = [f"…и ещё {len(refs) - 1}"] if len(refs) > 1 else []
            return emit(GATE, "pass",
                        [f"ссылка на claim без распознанной декларации: {refs[0][0]}:{refs[0][1]}"] + extra,
                        "ВНИМАНИЕ: конвенция тестов вне грамматики DECL — карта claim→тесты пуста, "
                        "сверка не подтверждена; распознаются def test_*, @Test, it/test(...), "
                        "func Test*, #[test], [Fact|Theory|Test|TestMethod], it '...', function test*/claim*")
    evidence = [f"без claim-id: {w}" for w in without] + [f"несуществующий id: {u}" for u in unknown]
    if evidence:
        return emit(GATE, "fail", evidence,
                    f"{len(without)} тест(ов) без claim-id, {len(unknown)} с несуществующим — лист дополняет человек, id ставит исполнитель")
    return emit(GATE, "pass", [f"{c}: {', '.join(t)}" for c, t in sorted(mapping.items())],
                f"каждый новый тест несёт существующий claim-id ({len(mapping)} пунктов покрыто)")


if __name__ == "__main__":
    sys.exit(main())
