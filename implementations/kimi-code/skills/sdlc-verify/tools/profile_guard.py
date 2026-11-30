"""Проверка установленного Codex-профиля по доверенному manifest поставки.

python profile_guard.py <корень установки> <manifest.json доверенной поставки>
Проверка не загружает обновления и не изменяет установку или архивы витков.
"""

import hashlib
import json
import os
import stat
import sys
from pathlib import Path


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def managed_names(files, kind):
    paths = (Path(name).parts for name in files)
    return {parts[1] for parts in paths if len(parts) > 1 and parts[0] == kind}


def has_managed_component(directory, names):
    return any((directory / name).exists() or (directory / name).is_symlink() for name in names)


def plain(base, name):
    relative = Path(name)
    if relative.is_absolute() or '..' in relative.parts or not relative.parts:
        raise ValueError('Недопустимый путь поставки: ' + str(name))
    target = base / relative
    for part in (target, *target.parents):
        if not part.is_relative_to(base):
            break
        if part.exists() or part.is_symlink():
            info = part.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0):
                raise ValueError('Ссылка в установленном профиле: ' + str(part))
    return target


def check(base, manifest_path, active_tools=None):
    base = base.resolve()
    raw = manifest_path.read_bytes()
    manifest = json.loads(raw)
    if not manifest.get('version') or not isinstance(manifest.get('files'), dict):
        raise ValueError('У доверенной поставки нет версии или списка файлов')
    record_path = plain(base, '.codex/sdlc-installation.json')
    if not record_path.is_file():
        raise ValueError(f'Нет идентификации установки: {record_path}. Выполни install-codex.py из доверенной поставки')
    record = json.loads(record_path.read_bytes())
    release = digest(raw)
    if record.get('manifest_sha256') != release:
        raise ValueError(f'Устаревшая или неопознанная установка: {record_path}; ожидается поставка {release}')
    mapped = {}
    for name, expected in manifest['files'].items():
        relative = Path(name)
        if relative.parts[0] not in ('skills', 'agents'):
            continue
        prefix = '.agents' if relative.parts[0] == 'skills' else '.codex'
        target = plain(base, Path(prefix) / relative)
        if not target.is_file() or digest(target.read_bytes()) != expected:
            raise ValueError('Компонент отличается от поставки: ' + str(target))
        mapped[name] = str(target)
    if active_tools is not None and active_tools.resolve() != (base / '.agents/skills/sdlc-verify/tools').resolve():
        raise ValueError('Инструмент загружен из другого корня: ' + str(active_tools))
    legacy = base / '.codex/skills'
    if has_managed_component(legacy, managed_names(mapped, 'skills')):
        raise ValueError('Обнаружен второй корень SDLC: ' + str(legacy) + '; сохрани копию и явно устрани конфликт загрузки')
    return {'manifest_sha256': release, 'version': manifest['version'], 'paths': mapped,
            'manifest_path': str(manifest_path.resolve())}


def before_prepare(tools, project_root=None):
    """Для Codex используй явный manifest либо сохранённый установщиком."""
    tools = tools.resolve()
    skills = tools.parent.parent
    if skills.name != 'skills' or skills.parent.name not in ('.agents', '.codex'):
        return None
    base = skills.parent.parent
    selected = os.environ.get('SDLC_PROFILE_MANIFEST')
    if selected:
        manifest_path = Path(selected).resolve()
    else:
        manifest_path = plain(base, '.codex/sdlc-profile-manifest.json')
        if not manifest_path.is_file():
            raise ValueError(f'Нет сохранённого доверенного manifest: {manifest_path}; '
                             'повтори установку из проверенной поставки')
    result = check(base, manifest_path, tools)
    if project_root is not None:
        skill_names = managed_names(result['paths'], 'skills')
        agent_names = managed_names(result['paths'], 'agents')
        project = project_root.resolve()
        for scope in (project, *project.parents):
            if scope == base:
                break
            candidates = ((scope / '.agents/skills', skill_names), (scope / '.codex/skills', skill_names),
                          (scope / '.codex/agents', agent_names))
            if any(has_managed_component(path, names) for path, names in candidates):
                raise ValueError('Конфликт project/user SDLC-профилей: ' + str(scope) + '; укажи единый корень компонентов')
    return result


if __name__ == '__main__':
    try:
        print(json.dumps(check(Path(sys.argv[1]), Path(sys.argv[2])), ensure_ascii=False, indent=2))
    except (ValueError, OSError, IndexError) as error:
        print(str(error))
        sys.exit(1)
