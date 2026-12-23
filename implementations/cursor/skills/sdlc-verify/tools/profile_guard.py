"""Проверка установленного Codex-профиля по доверенному manifest поставки.

python profile_guard.py <корень установки> <manifest.json доверенной поставки>
Проверка не загружает обновления и не изменяет установку или архивы витков.
"""

import hashlib
import json
import os
import re
import shlex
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
            'manifest_path': str(manifest_path.resolve()), 'root': str(base)}


def resolve_gate_command(command, tools, root, context):
    """Разреши объявленный helper относительно активной установки."""
    # Старые таблицы задают путь py -3 на машине автора. Допускаем только штатные гейты.
    legacy = re.fullmatch(r'py -3 "[A-Za-z]:/[^"]*/sdlc-verify/tools/gates/(scope|anti_bypass|tests_claims)\.py"( .*)?', command)
    if legacy:
        command = 'profile-gate ' + legacy[1] + '.py' + (legacy[2] or '')
    if command.split(maxsplit=1)[:1] != ['profile-gate']:
        return None
    parts = shlex.split(command)
    if len(parts) < 2 or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*\.py', parts[1]):
        raise ValueError('Укажи имя Python-файла из tools/gates активного профиля')
    key = 'skills/sdlc-verify/tools/gates/' + parts[1]
    tools = tools.resolve()
    vendor = tools.parents[2]
    if vendor.name == '.qwen':
        manifest_path = os.environ.get('SDLC_PROFILE_MANIFEST')
        if not manifest_path:
            raise ValueError('Для Qwen укажи доверенный manifest через SDLC_PROFILE_MANIFEST')
        raw = Path(manifest_path).read_bytes()
        manifest = json.loads(raw)
        record = json.loads(plain(vendor, 'sdlc-installation.json').read_bytes())
        target = plain(vendor, key)
        files = manifest.get('files', {})
        if (not manifest.get('version') or record.get('version') != manifest['version']
                or key not in files):
            raise ValueError('Helper не подтверждён установленным Qwen-профилем')
        for component, expected in files.items():
            if component.startswith('skills/sdlc-verify/tools/'):
                if ('.qwen/' + component not in record.get('files', [])
                        or digest(plain(vendor, component).read_bytes()) != expected):
                    raise ValueError('Компонент отличается от проверенного Qwen-профиля: ' + component)
        version, release = manifest['version'], digest(raw)
    elif legacy and vendor.name not in ('.agents', '.codex'):
        target = plain(vendor, key)
        version = 'local-tools-v1'
        release = digest(b''.join(digest(plain(tools, name).read_bytes()).encode('ascii')
                                  for name in ('attempt-evidence.py', 'gate_evidence.py', 'profile_guard.py',
                                               'sdlc_common.py', 'gates/_common.py', 'gates/' + parts[1])))
    else:
        profile = before_prepare(tools, root)
        if not profile or key not in profile['paths']:
            raise ValueError('Helper отсутствует в зарегистрированном skill-профиле')
        target = Path(profile['paths'][key])
        version, release = profile['version'], profile['manifest_sha256']
    argv = [sys.executable, str(target)]
    for arg in parts[2:]:
        if arg.startswith('$') and arg[1:] in context:
            argv.append(context[arg[1:]])
        elif re.fullmatch(r'[A-Za-z0-9_./:=+-]+', arg):
            argv.append(arg)
        else:
            raise ValueError(f'Неподдерживаемый аргумент или незаявленный вход: {arg}')
    source = {'profile_root': str(vendor.parent), 'manifest_sha256': release,
              'version': version, 'path': key, 'resolved_path': str(target)}
    return {'argv': argv, 'source': source}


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
