#!/usr/bin/env python3
"""base-check: прогон тестов на базе chunk'а — два вопроса, на которые diff не отвечает.

  python base-check.py <корень> <slug> <n> <k> [--tests-cmd "<команда>"]

1. **Чужие падающие тесты.** Полный прогон команды «Тесты» на выбранной базе:
   Git `base_sha` в отдельном временном репозитории либо исходные байты snapshot во временном каталоге.
   Тест, красный на базе, — не регрессия chunk'а, а условие
   «падает тест, причина которого не в текущих изменениях» из SDLC.md → «Когда остановиться
   и спросить». Список печатается как `base_failures`.
2. **Гейт «Тесты красные на базе».** На ту же базу накладываются только hunk'и тестовых файлов
   патча попытки, и команда прогоняется ещё раз. Гейт `pass`, если тестовые hunk'и дали НОВЫЕ
   падения относительно чистой базы. Сравниваются идентификаторы упавших тестов.
   Один код возврата или общая строка ошибки оставляет гейт неподтверждённым (`fail`).
   Семантику утверждения теста проверяет независимое ревью.
   Тестовых файлов в патче нет — `skip`; инструмент тестов отсутствует —
   `skip` с `missing_tool` (никогда `pass`).
Вывод — JSON последней строкой (контракт gates/_common.py); строкой выше — JSON с
base_exit, base_failures, tests_on_base, new_failures.
"""

import argparse
import json
import re
import shutil
import sys
import tempfile
import hashlib
import os
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "gates"))
from _common import emit  # noqa: E402
from sdlc_common import (  # noqa: E402
    ARTIFACTS_DIR, git_run, is_test_path, missing_tool, read, require_base_sha, require_tests_cmd, run_shell, gate_context,
)
import snapshot_base
from sdlc_common import tests_match_patch

GATE = "Тесты красные на базе"
FAIL_LINE = re.compile(
    r"^FAILED[ \t]+(\S+::\S+)"                       # pytest: FAILED tests/x.py::test_a
    r"|^FAIL:[ \t]+(\S+[ \t]+\([^\r\n]+\))$"         # unittest: FAIL: test_a (mod.Cls)
    r"|^[ \t]*(?:✕|×|✘)[ \t]+(.+?)(?:[ \t]+\(\d+(?:\.\d+)?[ \t]*(?:ms|s)\))?$"  # Jest/Vitest
    r"|^(\S+[ \t]+>[ \t]+[^\r\n]+)[ \t]+FAILED$"     # Gradle: Class > method FAILED
    r"|^--- FAIL:[ \t]+(\S+)", re.M)                   # Go: --- FAIL: TestFoo


def failures_of(output: str):
    ids = set()
    for m in FAIL_LINE.finditer(output.replace('\r\n', '\n')):
        ident = next(g for g in m.groups() if g).strip()
        ids.add(ident)
    return ids


def compare_runs(candidate, baseline, candidate_exit, base_exit):
    """Диагностика по идентификаторам. Совпадение имени не подтверждает одинаковую причину."""
    current, previous = failures_of(candidate), failures_of(baseline)
    def recognized(output, status, failures):
        counts = re.findall(r'(?m)^([0-9]+) tests? completed, ([0-9]+) failed', output)
        if counts and (len(counts) != 1 or int(counts[0][1]) != len(failures)):
            return False
        return (status == 0 and not failures) or (status == 1 and bool(failures))

    comparable = recognized(candidate, candidate_exit, current) and recognized(baseline, base_exit, previous)
    return dict(candidate_exit=candidate_exit, base_exit=base_exit,
                comparison='by_test_id' if comparable else 'inconclusive',
                observed_on_both=sorted(current & previous),
                candidate_only=sorted(current - previous) if comparable else None,
                baseline_only=sorted(previous - current) if comparable else None)


def test_only_patch(patch: str) -> str:
    out, keep = [], False
    for ln in patch.splitlines(keepends=True):
        if ln.startswith("diff --git "):
            m = re.match(r'diff --git (?:"a/(.+?)"|a/(.+?)) (?:"b/(.+)"|b/(.+))$', ln.rstrip("\r\n"))
            target = (m.group(3) or m.group(4)) if m else ""
            keep = is_test_path(target)
        if keep:
            out.append(ln)
    return "".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(prog="base-check.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root"); ap.add_argument("slug"); ap.add_argument("n"); ap.add_argument("k")
    ap.add_argument("--tests-cmd")
    ap.add_argument('--compare-attempt', action='store_true',
                    help='Сравнить записанный прогон с чистой базой без применения тестового патча и выдачи вердикта')
    ap.add_argument('--layer')
    try:
        a = ap.parse_args()
    except SystemExit:
        return 2
    root, slug, n, k = Path(a.root).resolve(), a.slug, a.n, a.k
    d = root / ARTIFACTS_DIR / slug
    patch_path = d / f"chunk-{n}-attempt-{k}-diff.patch"
    try:
        patch_bytes = patch_path.read_bytes()
    except OSError:
        patch_bytes = b''
    if not patch_bytes.strip():
        print(f"Ошибка использования: ожидается доступный непустой патч попытки по пути {patch_path}")
        return 2
    patch_text = patch_bytes.decode("utf-8", errors="surrogateescape")
    base = require_base_sha(read(d / "plan.md", ""))
    try:
        selected_base, snapshot = snapshot_base.load(root, d)
        evidence = json.loads(read(d / f'chunk-{n}-attempt-{k}-evidence.json', '{}'))
        if snapshot is not None or evidence.get('base', {}).get('kind') == 'snapshot':
            if evidence.get('base') != selected_base:
                raise ValueError('База отличается от evidence попытки')
    except ValueError as error:
        return emit(GATE, 'fail', [str(error)], 'Не удалось подтвердить базу попытки')
    tests_cmd = a.tests_cmd or require_tests_cmd(read(root / ARTIFACTS_DIR / "gates.md", ""))
    try:
        context = gate_context(root, d, tests_cmd, n, k, a.layer)
    except ValueError as error:
        return emit(GATE, 'fail', [str(error)], 'Входы команды не подтверждены')
    if snapshot is not None and evidence.get('diff_sha256') != hashlib.sha256(patch_bytes).hexdigest():
        return emit(GATE, 'fail', [], 'Патч изменён после записи evidence')
    if a.compare_attempt:
        output = d / f'chunk-{n}-attempt-{k}-tests.txt'
        if not output.is_file() or output.is_symlink():
            print(json.dumps(dict(comparison='inconclusive', error='Нет вывода тестов попытки'), ensure_ascii=False))
            return 2
        candidate = output.read_bytes()
        if (a.tests_cmd or evidence.get('base') != selected_base or evidence.get('tests_cmd') != tests_cmd
                or evidence.get('layer') != a.layer or evidence.get('gate_context') != context
                or evidence.get('diff_sha256') != snapshot_base.digest(patch_bytes)
                or evidence.get('tests_sha256') != snapshot_base.digest(candidate)
                or not tests_match_patch(evidence) or not isinstance(evidence.get('tests_exit'), int)):
            print(json.dumps(dict(comparison='inconclusive', error='Входы сравнения отличаются от свидетельства попытки'), ensure_ascii=False))
            return 2
    tests_patch = test_only_patch(patch_text)
    if shutil.which("git") is None:
        return emit(GATE, "skip", [], "git недоступен — исполнить нечем", missing_tool="git")
    with tempfile.TemporaryDirectory() as tmp:
        wt = Path(tmp) / "base"
        wt.mkdir()
        if snapshot is not None:
            snapshot_base.materialize(snapshot, wt)
        commands = [['init', '-q']]
        if snapshot is None:
            rc, commit, err = git_run(['rev-parse', '--verify', f'{base}^{{commit}}'], root)
            if rc:
                return emit(GATE, 'fail', [err.strip()[:200]], 'Не удалось определить коммит базы')
            commands.extend([['fetch', '-q', '--depth=1', '--no-tags', str(root), commit.strip()],
                             ['checkout', '-q', '-b', 'sdlc-base', 'FETCH_HEAD']])
        for command in commands:
            rc, _, err = git_run(command, wt)
            if rc != 0:
                return emit(GATE, "skip", [err.strip()[:200]], "Не удалось подготовить копию базы",
                            missing_tool="git")
        # Изменённый тест той же длины не должен прочитать pyc от первого прогона.
        test_env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', **context}
        rc_clean, out_clean = run_shell(tests_cmd, wt, env=test_env)
        tool_missing = missing_tool(out_clean, tests_cmd, rc_clean)
        if a.compare_attempt:
            comparison = compare_runs(candidate.decode('utf-8', 'replace'), out_clean,
                                      evidence['tests_exit'], rc_clean)
            comparison['base'] = selected_base
            print(json.dumps(comparison, ensure_ascii=False))
            return 0 if comparison['comparison'] == 'by_test_id' else 2
        fails_clean = failures_of(out_clean)
        info = {"base_exit": rc_clean, "base_failures": sorted(fails_clean)[:50],
                "tests_on_base": None, "new_failures": []}
        if tool_missing:
            print(json.dumps(info, ensure_ascii=False))
            return emit(GATE, "skip", [tool_missing], "инструмент тестов отсутствует в среде — исполнить нечем",
                        missing_tool=tool_missing)
        if not tests_patch.strip():
            print(json.dumps(info, ensure_ascii=False))
            return emit(GATE, "skip", [], "в патче нет тестовых файлов — гейту нечего проверять")
        tp = Path(tmp) / "tests.patch"
        tp.write_bytes(tests_patch.encode("utf-8", errors="surrogateescape"))
        rc_ap, _, err = git_run(["apply", "--3way", str(tp)], wt)
        if rc_ap != 0:
            rc_ap, _, err = git_run(["apply", str(tp)], wt)
        if rc_ap != 0:
            return emit(GATE, "skip", [err.strip()[:200]], "тестовые hunk'и не легли на базу — проверить нечем")
        rc_tests, out_tests = run_shell(tests_cmd, wt, env=test_env)
    fails_tests = failures_of(out_tests)
    new_failures = sorted(fails_tests - fails_clean)
    info.update({"tests_on_base": rc_tests, "new_failures": new_failures[:50]})
    print(json.dumps(info, ensure_ascii=False))
    if fails_clean:
        print(f"на чистой базе уже красные ({len(fails_clean)}): чужие падающие тесты, не регрессия chunk'а")
    if rc_clean != 0 and not fails_clean:
        return emit(GATE, "fail", [], "прогон чистой базы завершился без распознанных падений тестов")
    if rc_tests == 1 and new_failures:
        return emit(GATE, "pass", new_failures,
                    "тесты попытки красные на базе — правка кода им нужна")
    if rc_tests != 0:
        return emit(GATE, "fail", [], "прогон не подтвердил новое падение теста на базе")
    return emit(GATE, "fail", ["тестовые hunk'и патча не дали новых падений на базе без правок кода"],
                "новые/изменённые тесты проходят ДО правки — они не доказывают пункты, которые закрывают")


if __name__ == "__main__":
    sys.exit(main())
