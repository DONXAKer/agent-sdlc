"""Установка переносимого комплекта Agent-SDLC. Требуется Python 3.11+."""
import argparse
import hashlib
import json
import os
import shlex
import shutil
import stat
import sys
import time
from pathlib import Path

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, 'reconfigure'):
        stream.reconfigure(encoding='utf-8', errors='replace')


def plain_path(base, name):
    """Проверь весь путь внутри корня до чтения, записи или удаления."""
    relative = Path(name)
    if relative.is_absolute() or '..' in relative.parts or not relative.parts:
        raise ValueError('Недопустимый относительный путь: ' + str(name))
    target = base / relative
    for part in (target, *target.parents):
        if not part.is_relative_to(base):
            break
        try:
            metadata = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(metadata.st_mode) or getattr(metadata, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0):
            raise ValueError('Символьная ссылка в пути: ' + str(part))
    if not target.resolve().is_relative_to(base):
        raise ValueError('Путь выходит за корень: ' + str(target))
    return target


def proof_cycle_contract(path):
    if not path.is_file():
        return None
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("CURRENT_CONTRACT = "):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return "2.0"


def contract_version_key(version):
    if version is None:
        return None
    try:
        return tuple(int(part) for part in version.split("."))
    except ValueError:
        return None


def unfinished_c_v22(project):
    root = Path(project) / '.sdlc'
    if not root.is_dir():
        return False
    for state in root.glob('*/state.json'):
        try:
            data = json.loads(state.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        contract = data.get('contract') if isinstance(data, dict) else None
        version = None
        if isinstance(contract, dict):
            version = contract.get('contractVersion')
        if version is None and isinstance(data, dict):
            version = data.get('contractVersion')
        if version == '2.2' and data.get('step') != 'applied':
            return True
    return False


def refuse_incompatible_update(installed, incoming, project=None):
    current = proof_cycle_contract(installed)
    nxt = proof_cycle_contract(incoming)
    if current and (contract_version_key(current) is None or contract_version_key(nxt) is None
                    or contract_version_key(nxt) < contract_version_key(current)):
        raise ValueError(
            'Установлен proof_cycle.py C v' + current + ', а входящий комплект имеет версию '
            + (nxt or 'без номера') + '. Обновление остановлено, чтобы не понизить контракт.'
        )
    if project is not None and (nxt is None or contract_version_key(nxt) is None
                                or contract_version_key(nxt) < contract_version_key('2.2')) \
            and unfinished_c_v22(project):
        raise ValueError(
            'В проекте есть незавершённый виток C v2.2. '
            'Обновление комплекта без contractVersion 2.2 остановлено.'
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument('--user', action='store_true')
    scope.add_argument('--project', type=Path)
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--doctor', action='store_true')
    args = parser.parse_args()
    if args.doctor:
        missing = [name for name in ('git', 'codex') if not shutil.which(name)]
        print('Python:', sys.version.split()[0])
        print('Не найдены: ' + ', '.join(missing) if missing else 'Git и Codex доступны. Проверь авторизацию Codex и инструменты проекта.')
        return int(bool(missing) or sys.version_info < (3, 11))
    if not args.user and not args.project:
        parser.print_help()
        return 2
    source = Path(__file__).resolve().parent
    manifest_raw = (source / 'manifest.json').read_bytes()
    manifest = json.loads(manifest_raw)
    verified = {}
    for name, digest in manifest['files'].items():
        item = plain_path(source, name)
        if not item.is_file() or hashlib.sha256(item.read_bytes()).hexdigest() != digest:
            raise ValueError('Повреждён комплект: ' + name)
        verified[Path(name)] = item
    base = (Path.home() if args.user else args.project).resolve()
    targets = {'skills': base / '.agents/skills', 'agents': base / '.codex/agents'}
    record = plain_path(base, '.codex/sdlc-installation.json')
    saved_manifest = plain_path(base, '.codex/sdlc-profile-manifest.json')
    if saved_manifest.exists() and not saved_manifest.is_file():
        raise ValueError('Вместо файла найден каталог: ' + str(saved_manifest))
    old = json.loads(record.read_text(encoding='utf-8')) if record.is_file() else {'files': []}
    manifest_changed = not saved_manifest.is_file() or saved_manifest.read_bytes() != manifest_raw
    owned = []
    changes = []
    for relative, item in verified.items():
        if relative.parts[0] not in targets or len(relative.parts) < 2:
            continue
        dest = targets[relative.parts[0]] / Path(*relative.parts[1:])
        dest = plain_path(base, dest.relative_to(base))
        if dest.exists() and not dest.is_file():
            raise ValueError('Вместо файла найден каталог: ' + str(dest))
        owned.append(dest.relative_to(base).as_posix())
        if not dest.is_file() or dest.read_bytes() != item.read_bytes():
            changes.append((item, dest))
    stale = []
    for name in old['files']:
        dest = plain_path(base, name)
        if not any(dest.is_relative_to(target) and len(dest.relative_to(target).parts) >= (2 if kind == 'skills' else 1) for kind, target in targets.items()):
            raise ValueError('Недопустимый путь в манифесте установки')
        if name not in owned and dest.is_file():
            stale.append(dest)
    refuse_incompatible_update(
        targets['skills'] / 'sdlc-verify/tools/proof_cycle.py',
        source / 'skills/sdlc-verify/tools/proof_cycle.py',
        None if args.user else base,
    )
    if args.check:
        identity_changed = old.get('manifest_sha256') != hashlib.sha256(manifest_raw).hexdigest()
        installed = targets['skills']
        version = old.get('version') or manifest.get('version')
        contract = proof_cycle_contract(installed / 'sdlc-verify/tools/proof_cycle.py')
        print('Путь:', installed)
        print('Версия:', version)
        print('Контракт:', contract or 'неизвестен')
        project_arg = f'"{base}"' if os.name == "nt" else shlex.quote(str(base))
        print('Обновление: python install-codex.py ' + ('--user' if args.user else '--project ' + project_arg))
        print('Расхождений:', len(changes) + len(stale) + int(identity_changed) + int(manifest_changed))
        return int(bool(changes or stale or identity_changed or manifest_changed))
    backup = plain_path(base, '.codex/sdlc-backup-' + str(time.time_ns()))
    for item, dest in changes:
        if dest.exists():
            saved = plain_path(base, (backup / dest.relative_to(base)).relative_to(base))
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dest, saved)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, dest)
    for dest in stale:
        saved = plain_path(base, (backup / dest.relative_to(base)).relative_to(base))
        saved.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dest, saved)
        dest.unlink()
    if manifest_changed:
        if saved_manifest.exists():
            saved = plain_path(base, (backup / saved_manifest.relative_to(base)).relative_to(base))
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(saved_manifest, saved)
        saved_manifest.parent.mkdir(parents=True, exist_ok=True)
        saved_manifest.write_bytes(manifest_raw)
    record.parent.mkdir(parents=True, exist_ok=True)
    value = json.dumps({'version': manifest['version'], 'files': sorted(owned),
                        'manifest_sha256': hashlib.sha256(manifest_raw).hexdigest()},
                       ensure_ascii=False, indent=2)
    if not record.exists() or record.read_text(encoding='utf-8') != value:
        record.write_text(value, encoding='utf-8')
    print('Установлено файлов:', len(changes) + int(manifest_changed))
    print('Открой Codex в проекте и вызови $sdlc-run <slug> <задача>.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
