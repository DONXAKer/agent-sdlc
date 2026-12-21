"""Проверяемый перенос chunk-патча в новый виток с новой Git-базой."""

import hashlib
import json
import re
import subprocess
import tempfile
from pathlib import Path

import snapshot_base
import chunk_preconditions
from sdlc_common import ARTIFACTS_DIR, files_to_touch, git_run, patch_files


def _read_json(path, label):
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f'{label} отсутствует или повреждён: {error}') from error
    if not isinstance(value, dict):
        raise ValueError(f'{label} имеет недопустимый формат')
    return value


def _patch_blocks(raw):
    starts = list(re.finditer(r'(?m)^diff --git ', raw))
    return [raw[item.start():starts[index + 1].start() if index + 1 < len(starts) else len(raw)]
            for index, item in enumerate(starts)]


def _filter_patch(raw, allowed):
    blocks = _patch_blocks(raw)
    if not blocks:
        raise ValueError('Исходный chunk patch пуст')
    selected = []
    for block in blocks:
        rows = patch_files(block)
        if len(rows) != 1:
            raise ValueError('Не удалось однозначно определить путь patch')
        path = rows[0]['path']
        if path in allowed:
            selected.append(block)
    if not selected:
        raise ValueError('Исходный chunk patch не содержит путей плана')
    return ''.join(selected)


def _git(root, args, label):
    rc, out, err = git_run(args, root)
    if rc:
        raise ValueError(f'{label}: {err.strip()}')
    return out.strip()


def _verify_source(root, source_slug, chunk, attempt):
    source = snapshot_base.safe_path(root, f'{ARTIFACTS_DIR}/{source_slug}')
    evidence_path = source / f'chunk-{chunk}-attempt-{attempt}-evidence.json'
    evidence = _read_json(evidence_path, 'Evidence исходной попытки')
    if evidence.get('slug') != source_slug or evidence.get('chunk') != int(chunk) or evidence.get('attempt') != int(attempt):
        raise ValueError('Evidence относится к другой исходной попытке')
    if evidence.get('tests_exit') != 0:
        raise ValueError('Исходная попытка не прошла тесты')
    diff_path = source / f'chunk-{chunk}-attempt-{attempt}-diff.patch'
    tests_path = source / f'chunk-{chunk}-attempt-{attempt}-tests.txt'
    chunk_info = evidence.get('chunk_diff')
    if not isinstance(chunk_info, dict):
        raise ValueError('Evidence не содержит chunk_diff исходной попытки')
    chunk_path = snapshot_base.safe_path(source, chunk_info.get('path', ''))
    checks = ((diff_path, evidence.get('diff_sha256'), 'diff'),
              (tests_path, evidence.get('tests_sha256'), 'tests'),
              (chunk_path, chunk_info.get('sha256'), 'chunk patch'))
    for path, expected, label in checks:
        if not isinstance(expected, str) or not path.is_file() or snapshot_base.digest(path.read_bytes()) != expected:
            raise ValueError(f'Хэш {label} исходной попытки не совпадает с evidence')
    source_plan = (source / 'plan.md').read_text(encoding='utf-8')
    source_paths = set(files_to_touch(source_plan))
    receipt_hash = (evidence.get('preconditions') or {}).get('receipt_sha256')
    if not isinstance(receipt_hash, str) or not re.fullmatch(r'[0-9a-f]{64}', receipt_hash):
        raise ValueError('Evidence не закрепляет SHA-256 исходной receipt')
    problems = chunk_preconditions.errors(root, source, int(evidence.get('chunk', 0)), expected_hash=receipt_hash)
    if problems:
        raise ValueError('Квитанция исходной попытки не подтверждена: ' + '; '.join(problems))
    raw_chunk = chunk_path.read_bytes().decode('utf-8', errors='surrogateescape')
    return source, evidence, chunk_path, raw_chunk, source_paths


def _apply_and_compare(root, patch, base_files, allowed):
    with tempfile.TemporaryDirectory(prefix='sdlc-transfer-') as tmp:
        tree = Path(tmp)
        for name in sorted(allowed & base_files.keys()):
            data, mode = base_files[name]
            target = tree / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            if mode == 0o755:
                target.chmod(0o755)
        subprocess.run(['git', 'init', '-q'], cwd=tree, check=True, capture_output=True)
        subprocess.run(['git', 'config', 'core.autocrlf', 'false'], cwd=tree, check=True)
        info = tree / '.git/info/attributes'
        info.write_text('* -text -filter -ident -working-tree-encoding\n', encoding='utf-8')
        patch_bytes = patch.encode('utf-8', errors='surrogateescape')
        checked = subprocess.run(['git', 'apply', '--check', '--binary', '--ignore-space-change', '-'], cwd=tree,
                                 input=patch_bytes, capture_output=True)
        if checked.returncode:
            raise ValueError(f'Патч не применяется к новой базе: {checked.stderr.decode(errors="replace").strip()}')
        subprocess.run(['git', 'apply', '--binary', '--ignore-space-change', '-'], cwd=tree, input=patch_bytes,
                       check=True, capture_output=True)
        for name in allowed:
            expected = tree / name
            actual = snapshot_base.safe_path(root, name, follow=False)
            if not expected.exists() and not actual.exists() and not actual.is_symlink():
                continue
            if expected.is_symlink() or actual.is_symlink() or not expected.is_file() or not actual.is_file():
                raise ValueError(f'Рабочий файл не совпадает с перенесённым patch: {name}')
            expected_bytes, actual_bytes = expected.read_bytes(), actual.read_bytes()
            if b'\0' not in expected_bytes and b'\0' not in actual_bytes:
                expected_bytes = expected_bytes.replace(b'\r\n', b'\n')
                actual_bytes = actual_bytes.replace(b'\r\n', b'\n')
            if expected_bytes != actual_bytes:
                raise ValueError(f'Рабочий файл не совпадает с перенесённым patch: {name}')


def prepare_transfer(root, source_slug, source_chunk, source_attempt, target_slug, target_chunk, new_git_base):
    """Проверь старую попытку и верни snapshot-дерево до её task patch."""
    target = snapshot_base.safe_path(root, f'{ARTIFACTS_DIR}/{target_slug}')
    base, target_files = snapshot_base.load(root, target)
    if base.get('kind') != 'snapshot':
        raise ValueError('Перенос требует закреплённый snapshot нового витка')
    target_manifest = _read_json(target / 'base-snapshot/manifest.json', 'Manifest новой базы')
    current_head = _git(root, ['rev-parse', 'HEAD'], 'Не удалось прочитать HEAD')
    if new_git_base != current_head:
        raise ValueError('Новая Git-база должна совпадать с текущим HEAD')
    if target_manifest.get('git_base') != new_git_base:
        raise ValueError('Snapshot не закрепляет указанную новую Git-базу')
    source, evidence, chunk_path, source_patch, source_paths = _verify_source(
        root, source_slug, source_chunk, source_attempt)
    target_paths = set(files_to_touch((target / 'plan.md').read_text(encoding='utf-8')))
    if not target_paths or source_paths != target_paths:
        raise ValueError('Пути нового плана не совпадают с исходным chunk')
    source_base = evidence.get('base') or {'kind': 'git', 'id': evidence.get('base_sha')}
    if source_base.get('kind') != 'git' or not re.fullmatch(r'[0-9a-f]{40,64}', str(source_base.get('id', ''))):
        raise ValueError('Исходная попытка не закрепляет Git-базу')
    _git(root, ['merge-base', '--is-ancestor', source_base['id'], new_git_base],
         'Новая база не является потомком исходной базы')
    intervening = _git(root, ['diff', '--name-only', source_base['id'], new_git_base],
                       'Не удалось проверить изменения между базами').splitlines()
    overlap = sorted(set(intervening) & target_paths)
    if overlap:
        raise ValueError('Между базами изменились пути плана: ' + ', '.join(overlap))
    filtered = _filter_patch(source_patch, target_paths)
    _apply_and_compare(root, filtered, target_files, target_paths)
    source_evidence_path = source / f'chunk-{source_chunk}-attempt-{source_attempt}-evidence.json'
    manifest_path = target / 'base-snapshot/manifest.json'
    repair_patch = subprocess.run(['git', 'diff', '--binary', source_base['id'], new_git_base], cwd=root,
                                  capture_output=True)
    if repair_patch.returncode:
        raise ValueError('Не удалось закрепить patch между Git-базами')
    metadata = {
        'version': 1,
        'source': {'slug': source_slug, 'chunk': source_chunk, 'attempt': source_attempt,
                   'evidence_sha256': snapshot_base.digest(source_evidence_path.read_bytes()),
                   'diff_patch_sha256': evidence['diff_sha256'],
                   'tests_sha256': evidence['tests_sha256'],
                   'chunk_patch_sha256': snapshot_base.digest(chunk_path.read_bytes()),
                   'base': source_base},
        'new_git_base': new_git_base,
        'repair_patch_sha256': hashlib.sha256(repair_patch.stdout).hexdigest(),
        'new_snapshot_sha256': snapshot_base.digest(manifest_path.read_bytes()),
        'paths': sorted({item['path'] for item in patch_files(filtered)}),
        'filtered_patch_sha256': hashlib.sha256(filtered.encode('utf-8', errors='surrogateescape')).hexdigest(),
    }
    return target_files, metadata
