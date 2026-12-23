#!/usr/bin/env python3
"""Гейты «Scope: файлы вне плана» и «Scope: пути плана без правок» — эталонная реализация.

  python scope.py outside   <корень> <slug> <патч попытки>   # файлы патча, которых нет в files_to_touch
  python scope.py unchanged <корень> <slug> <патч попытки>   # пути плана, которых нет в патче

«outside»: пути `.sdlc/**` из сверки исключены (archive/v1/SDLC.md → «Раскладка артефактов»). Файл, чьё
изменение зафиксировано в базе chunk'а (`.chunk-<n>-baseline.json`: путь → sha256 содержимого)
и чей хэш с тех пор не менялся, — чужая незакоммиченная правка, не работа chunk'а: он
отчитывается отдельной строкой «вне плана, из базы chunk'а», гейт не роняет.
«unchanged»: каждый непокрытый путь плана обязан быть разобран в отчёте одной из двух
формулировок («не потребовалось, потому что …» / «не сделано») — скрипт лишь называет список,
разбор — за исполнителем и рецензентом. Пустой список — pass.
Контракт вывода — см. _common.py.
В режиме snapshot патч уже содержит только текущий слой. Снимок и его digest из evidence
проверяются до scope; исключение по старым baseline-хэшам в этом режиме не применяется.
"""

import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (ARTIFACTS_DIR, emit, files_to_touch, patch_files, read,  # noqa: E402
                     read_required, require_cycle, sha256, v2_state, confirmed_unchanged_v2)
import snapshot_base


def main() -> int:
    if len(sys.argv) != 5 or sys.argv[1] not in ("outside", "unchanged"):
        print(__doc__)
        return 2
    mode, root, slug, patch_path = sys.argv[1], Path(sys.argv[2]).resolve(), sys.argv[3], Path(sys.argv[4])
    gate = "Scope: файлы вне плана" if mode == "outside" else "Scope: пути плана без правок"
    cycle = root / ARTIFACTS_DIR / slug
    if not cycle.is_dir():
        print(f"❌ {gate}: виток «{slug}» не найден — {cycle}")
        print(f"Ошибка использования: ожидается каталог витка {cycle}")
        return 2
    state = v2_state(root, slug)
    if (state is not None and patch_path.is_file() and not patch_path.read_text(encoding="utf-8").strip()
            and confirmed_unchanged_v2(root, state)):
        return emit(gate, "pass", [], "подтверждённый unchanged-режим C v2: дерево совпадает с базой")
    patch_text = read_required(patch_path, gate, "патч попытки")
    if patch_text is None:
        return 2
    if state is not None:
        planned = list(state.get("contract", {}).get("allowed") or [])
        touched = [f["path"] for f in patch_files(patch_text) if not f["path"].startswith(ARTIFACTS_DIR + "/")]
        if mode == "outside":
            outside = sorted({p for p in touched if p not in planned})
            if outside:
                return emit(gate, "fail", outside, f"{len(outside)} файл(ов) в патче вне contract.allowed")
            return emit(gate, "pass", [], "все файлы патча названы в contract.allowed")
        missing = [p for p in planned if p not in touched]
        if missing:
            return emit(gate, "fail", missing, f"{len(missing)} путь(ей) allowed без правок")
        return emit(gate, "pass", [], "каждый путь contract.allowed есть в патче")
    plan_path = require_cycle(root, slug, gate, "plan.md")
    if plan_path is None:
        return 2
    plan = read(plan_path, "")
    try:
        snapshot_mode = snapshot_base.kind_of(plan) == 'snapshot'
        evidence = {}
        is_chunk_patch = patch_path.name.endswith('-chunk.patch')
        if patch_path.name.endswith(('-diff.patch', '-chunk.patch')):
            suffix = '-chunk.patch' if is_chunk_patch else '-diff.patch'
            evidence_path = patch_path.with_name(patch_path.name[:-len(suffix)] + '-evidence.json')
            evidence = json.loads(read(evidence_path, '{}'))
        if is_chunk_patch:
            chunk_diff = evidence.get('chunk_diff')
            patch_hash = sha256(patch_path.read_bytes().decode('utf-8', errors='surrogateescape'))
            if (not isinstance(chunk_diff, dict) or chunk_diff.get('path') != patch_path.name
                    or chunk_diff.get('sha256') != patch_hash):
                raise ValueError('Патч scope не связан с chunk_diff в evidence')
        if snapshot_mode or evidence.get('base', {}).get('kind') == 'snapshot':
            selected_base, _ = snapshot_base.load(root, root / ARTIFACTS_DIR / slug)
            if evidence.get('base') != selected_base:
                raise ValueError('Патч scope не связан со снимком в evidence')
            if not is_chunk_patch:
                patch_hash = sha256(patch_path.read_bytes().decode('utf-8', errors='surrogateescape'))
                if evidence.get('diff_sha256') != patch_hash:
                    raise ValueError('Патч scope не связан со снимком в evidence')
    except ValueError as error:
        return emit('Scope: файлы вне плана' if mode == 'outside' else 'Scope: пути плана без правок',
                    'fail', [str(error)], 'База scope не подтверждена')
    from sdlc_common import chunk_assignments
    try:
        groups = chunk_assignments(plan)
        if groups and mode == 'outside':
            match = re.fullmatch(r'chunk-([1-9]\d*)-attempt-([1-9]\d*)-(?:diff|chunk)\.patch', patch_path.name)
            if not match or int(match[1]) not in groups:
                raise ValueError('Укажи патч попытки для назначенного в плане chunk')
            chunk_name = f'chunk-{match[1]}-attempt-{match[2]}-chunk.patch'
            chunk_raw = snapshot_base.safe_path(root / ARTIFACTS_DIR / slug, chunk_name).read_bytes()
            info = evidence.get('chunk_diff') or {}
            if info.get('path') != chunk_name or snapshot_base.digest(chunk_raw) != info.get('sha256'):
                raise ValueError('Патч текущего chunk не подтверждён evidence')
            changed = patch_files(chunk_raw.decode('utf-8', errors='surrogateescape'))
            allowed = groups[int(match[1])]['paths']
            outside_chunk = sorted({entry['path'] for entry in changed} - allowed)
            if outside_chunk:
                return emit(gate, 'fail', outside_chunk, f'Пути вне области chunk-{match[1]}')
    except (OSError, ValueError, TypeError) as error:
        return emit(gate, 'fail', [str(error)], 'Область chunk не подтверждена')
    planned = files_to_touch(plan)
    directories = [p for p in planned if p.endswith("/")]
    if directories:
        return emit(gate, "fail", directories,
                    "files_to_touch называет каталоги — назови точные пути файлов: одно правило не читается двумя способами (SDLC.md → форма plan)")
    from sdlc_common import artifact_targets, artifact_observed
    try:
        targets = artifact_targets(root, root / ARTIFACTS_DIR / slug)
    except ValueError as error:
        return emit('Scope: файлы вне плана', 'fail', [str(error)], 'Цели .sdlc не подтверждены')
    touched = [f["path"] for f in patch_files(patch_text)
               if not f["path"].startswith(ARTIFACTS_DIR + "/") or artifact_observed(f["path"], targets, root / ARTIFACTS_DIR / slug)]
    if mode == "outside":
        gate = "Scope: файлы вне плана"
        baselines = [] if snapshot_mode else sorted((root / ARTIFACTS_DIR / slug).glob(".chunk-*-baseline.json"))
        base = {}
        for b in baselines:
            try:
                base.update(json.loads(read(b, "{}")))
            except json.JSONDecodeError:
                pass
        outside, foreign = [], []
        for p in touched:
            if p in planned:
                continue
            cur = root / p
            if p in base and cur.exists() and hashlib.sha256(cur.read_bytes()).hexdigest() == base[p]:
                foreign.append(f"{p} — вне плана, из базы chunk'а (чужая правка, не работа chunk'а)")
            else:
                outside.append(p)
        if outside:
            return emit(gate, "fail", outside + foreign,
                        f"{len(outside)} файл(ов) в патче вне files_to_touch")
        return emit(gate, "pass", foreign, "все файлы патча названы в files_to_touch"
                    + (f"; {len(foreign)} чужих из базы chunk'а" if foreign else ""))
    gate = "Scope: пути плана без правок"
    missing = [p for p in planned if p not in touched]
    if missing:
        return emit(gate, "fail", missing,
                    f"{len(missing)} путь(ей) плана без правок — каждому нужна строка «не потребовалось, потому что …» или «не сделано»")
    return emit(gate, "pass", [], "каждый путь files_to_touch есть в патче")


if __name__ == "__main__":
    sys.exit(main())
