"""Проверяемый переход непринятого chunk на новую Git-базу."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import chunk_preconditions
import snapshot_base
from sdlc_common import ARTIFACTS_DIR, git_out, git_run, patch_files, read, sha256

SKIP_NAMES = re.compile(
    r'^(?:chunk-\d+-attempt-.*|\.chunk-\d+-.*|rebase-receipt\.json)$'
)
SKIP_DIRS = {'superseded', 'base-snapshot'}


def _full_sha(root, value):
    rc, out, err = git_run(['rev-parse', '--verify', f'{value}^{{commit}}'], root)
    if rc:
        raise ValueError(f'Коммит базы не найден: {value}. {err.strip()}')
    return out.strip()


def _digest_bytes(data: bytes) -> str:
    return snapshot_base.digest(data)


def _patch_paths(patch_text: str) -> set[str]:
    return {item['path'] for item in patch_files(patch_text) if item.get('path')}


def _apply_check(root, base, patch: bytes, *, tree=False):
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, 'GIT_INDEX_FILE': str(Path(tmp) / 'index')}
        read_tree = subprocess.run(
            ['git', '-c', 'core.quotepath=false', 'read-tree', base],
            cwd=root, env=env, capture_output=True)
        if read_tree.returncode:
            raise ValueError('Не удалось прочитать дерево базы для проверки патча')
        applied = subprocess.run(
            ['git', '-c', 'core.quotepath=false', 'apply', '--cached',
             *([] if tree else ['--check']), '-'],
            cwd=root, env=env, input=patch, capture_output=True)
        if applied.returncode:
            detail = (applied.stderr or applied.stdout).decode('utf-8', errors='replace').strip()
            raise ValueError('Патч не применяется к указанной базе' + (f': {detail}' if detail else ''))
        if tree:
            result = subprocess.run(['git', 'ls-files', '--stage', '-z'], cwd=root, env=env, capture_output=True)
            if result.returncode:
                raise ValueError('Не удалось прочитать результат применения патча')
            return result.stdout


def _copy_cycle(source: Path, dest: Path):
    dest.mkdir(parents=True)
    for item in source.iterdir():
        if item.name in SKIP_DIRS or SKIP_NAMES.match(item.name):
            continue
        target = dest / item.name
        if item.is_dir():
            shutil.copytree(item, target)
        else:
            shutil.copy2(item, target)


def _replace_base(plan: str, new_base: str) -> str:
    updated, count = re.subn(
        r'(\*\*База:\*\*\s*`?)([0-9a-fA-F]{7,40})(`?)',
        rf'\g<1>{new_base}\g<3>',
        plan,
        count=1,
    )
    if count != 1:
        raise ValueError('В plan.md нет поля «База» с sha')
    return updated


def _write_rebase_baseline(root, dest, chunk, skip_paths):
    """Чужие dirty-файлы без перенесённого слоя задачи, иначе дальнейшая правка ломает baseline."""
    rc, status, err = git_run(
        ['status', '--porcelain', '--untracked-files=all', '--', '.', f':(exclude){ARTIFACTS_DIR}'], root)
    if rc:
        raise ValueError(f'Не удалось снять baseline нового цикла: {err}')
    base = {}
    for line in status.splitlines():
        path = line[3:].strip()
        if ' -> ' in path:
            path = path.split(' -> ', 1)[1]
        if path in skip_paths:
            continue
        candidate = root / path
        if candidate.is_file():
            base[path] = hashlib.sha256(candidate.read_bytes()).hexdigest()
    target = dest / f'.chunk-{chunk}-baseline.json'
    data = (json.dumps(base, ensure_ascii=False, indent=2, sort_keys=True) + '\n').encode('utf-8')
    chunk_preconditions.publish(target, data)


def rebase_cycle(root, source_slug, chunk, attempt, new_slug, new_base=None, reason=None,
                 regenerate_diff=None, baseline_mode=None, profile=None):
    if not all(re.fullmatch(r'[\w.-]+', value) and value not in ('.', '..')
               for value in (source_slug, new_slug)):
        raise ValueError('Недопустимый slug')
    if source_slug == new_slug:
        raise ValueError('Новый slug должен отличаться от исходного цикла')
    if not re.fullmatch(r'[1-9][0-9]*', str(chunk)) or not re.fullmatch(r'[1-9][0-9]*', str(attempt)):
        raise ValueError('Недопустимый номер chunk или попытки')
    if not (reason or '').strip():
        raise ValueError('Укажи причину перехода на новую базу')

    source = root / ARTIFACTS_DIR / source_slug
    dest = root / ARTIFACTS_DIR / new_slug
    if not source.is_dir():
        raise ValueError(f'Исходный цикл отсутствует: {source_slug}')
    if dest.exists():
        raise ValueError(f'Новый цикл уже существует: {new_slug}')

    plan = read(source / 'plan.md', '')
    if snapshot_base.kind_of(plan) != 'git':
        raise ValueError('Переход на новую базу поддержан только для Git-режима')

    receipt_path = chunk_preconditions.receipt_path(source, chunk)
    evidence_path = source / f'chunk-{chunk}-attempt-{attempt}-evidence.json'
    patch_path = source / f'chunk-{chunk}-attempt-{attempt}-diff.patch'
    if not receipt_path.is_file():
        raise ValueError('Нет квитанции исходного chunk')
    if not evidence_path.is_file() or not patch_path.is_file():
        raise ValueError('Нет evidence или патча предыдущей попытки')

    receipt_raw = receipt_path.read_bytes()
    evidence_raw = evidence_path.read_bytes()
    patch_raw = patch_path.read_bytes()
    try:
        receipt = json.loads(receipt_raw)
        evidence = json.loads(evidence_raw)
    except json.JSONDecodeError as error:
        raise ValueError('Повреждены квитанция или evidence исходного цикла') from error

    patch_hash = _digest_bytes(patch_raw)
    if evidence.get('diff_sha256') != patch_hash:
        raise ValueError('Хэш патча попытки не совпадает с evidence')
    if receipt.get('status') != 'ready' or (
            evidence.get('preconditions', {}).get('receipt_sha256') != _digest_bytes(receipt_raw)):
        raise ValueError('Исходная квитанция не подтверждена evidence попытки')
    if receipt.get('base', {}).get('kind') not in (None, 'git') and receipt.get('base', {}).get('kind') != 'git':
        raise ValueError('Исходная квитанция закреплена не на Git-базе')

    old_base = _full_sha(root, (evidence.get('base') or {}).get('id') or evidence.get('base_sha')
                         or (receipt.get('base') or {}).get('id'))
    plan_base = _full_sha(root, snapshot_base.load(root, source)[0]['id'])
    if old_base != plan_base or receipt.get('base', {}).get('id') != old_base:
        raise ValueError('База плана не совпадает с базой попытки')

    head = _full_sha(root, 'HEAD')
    target_base = _full_sha(root, new_base or head)
    if target_base == old_base:
        raise ValueError('Новая база совпадает с исходной')
    if head != target_base:
        raise ValueError('HEAD должен совпадать с новой базой')
    rc, _, _ = git_run(['merge-base', '--is-ancestor', old_base, target_base], root)
    if rc:
        raise ValueError('Новая база не является потомком исходной базы')

    repair_rc, repair_patch, repair_err = git_run(
        ['diff', '--no-color', '--no-ext-diff', '--no-textconv', '--no-renames',
         old_base, target_base, '--', '.', f':(exclude){ARTIFACTS_DIR}'], root)
    if repair_rc:
        raise ValueError(f'Не удалось построить патч ремонта: {repair_err}')
    repair_raw = repair_patch.encode('utf-8', errors='surrogateescape')

    _apply_check(root, old_base, patch_raw)
    _apply_check(root, old_base, repair_raw)
    try:
        expected_tree = _apply_check(root, target_base, patch_raw, tree=True)
    except ValueError as error:
        overlap = sorted(_patch_paths(patch_raw.decode('utf-8', errors='surrogateescape'))
                         & _patch_paths(repair_patch))
        if overlap:
            raise ValueError('Патчи пересекаются по путям: ' + ', '.join(overlap)
                             + '. Нужно явное решение о переносе') from error
        raise

    if regenerate_diff is None:
        raise ValueError('Не задан способ построения текущего diff')
    current = regenerate_diff(root, target_base, canonical=True, d=source)
    current_paths = _patch_paths(current)
    task_paths = _patch_paths(patch_raw.decode('utf-8', errors='surrogateescape'))
    extra = sorted(current_paths - task_paths)
    if extra:
        raise ValueError('В дереве есть изменения вне патча задачи: ' + ', '.join(extra))
    missing = sorted(task_paths - current_paths)
    if missing:
        raise ValueError('Непринятый слой задачи отсутствует в дереве: ' + ', '.join(missing))
    repair_paths = _patch_paths(repair_patch)
    leaked = sorted(current_paths & repair_paths)
    if leaked:
        raise ValueError('Отдельный коммит новой базы попал в diff задачи: ' + ', '.join(leaked))
    if _apply_check(root, target_base, current.encode('utf-8', errors='surrogateescape'),
                    tree=True) != expected_tree:
        raise ValueError('Рабочее дерево отличается от перенесённого патча задачи')
    source_tree = chunk_preconditions.load_tree(root, source, chunk, rec=receipt)
    rebase_tree = snapshot_base.project_files(root, git_special=True, d=source)
    for path in task_paths:
        if path in source_tree:
            rebase_tree[path] = source_tree[path]
        else:
            rebase_tree.pop(path, None)

    source_hashes = {
        'receipt': _digest_bytes(receipt_raw),
        'evidence': _digest_bytes(evidence_raw),
        'patch': patch_hash,
        'repair': _digest_bytes(repair_raw),
    }

    try:
        if receipt_path.read_bytes() != receipt_raw or evidence_path.read_bytes() != evidence_raw \
                or patch_path.read_bytes() != patch_raw:
            raise ValueError('Исходные receipts, patch или evidence изменились во время перехода')
        _copy_cycle(source, dest)
        new_plan = _replace_base(read(dest / 'plan.md', ''), target_base)
        (dest / 'plan.md').write_text(new_plan, encoding='utf-8')
        locator = dest / f'locator-{chunk}.md'
        if not locator.is_file():
            found = next(dest.glob('*locator*'), None)
            if found is None:
                raise ValueError('В исходном цикле нет отчёта locator')
            locator = found
        journal = dest / f'chunk-{chunk}-journal.md'
        if not journal.is_file():
            journal.write_text('**Подтвердил:** Оператор\n## Попытки\n', encoding='utf-8')

        rebase_record = {
            'tool': 'attempt-evidence.py rebase-cycle',
            'source_slug': source_slug,
            'new_slug': new_slug,
            'chunk': int(chunk),
            'attempt': int(attempt),
            'reason': reason.strip(),
            'old_base': old_base,
            'new_base': target_base,
            'source': source_hashes,
            'plan_sha256': sha256(new_plan),
        }
        (dest / 'rebase-receipt.json').write_text(
            json.dumps(rebase_record, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

        _write_rebase_baseline(root, dest, chunk, task_paths)
        current_new = regenerate_diff(root, target_base, canonical=True, d=dest)
        receipt_new = chunk_preconditions.create(
            root, dest, chunk, locator.name, current_new,
            lambda: None, profile=profile, rebase_tree=rebase_tree)
        receipt_new['rebase'] = {
            'path': 'rebase-receipt.json',
            'sha256': _digest_bytes((dest / 'rebase-receipt.json').read_bytes()),
            'source_slug': source_slug,
            'old_base': old_base,
            'new_base': target_base,
        }
        chunk_preconditions.receipt_path(dest, chunk).write_text(
            json.dumps(receipt_new, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        problems = chunk_preconditions.errors(root, dest, chunk)
        if problems:
            raise ValueError('Новая квитанция не подтверждена: ' + '; '.join(problems))
    except Exception:
        if dest.exists():
            shutil.rmtree(dest)
        raise

    return receipt_new
