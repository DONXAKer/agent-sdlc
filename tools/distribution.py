"""Синхронизация и воспроизводимая упаковка установочных ресурсов SDLC."""

# Вывод не должен зависеть от системной кодировки Windows и перенаправления в CI.
import sys
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, 'reconfigure'):
        _stream.reconfigure(encoding='utf-8', errors='replace')

import argparse
import difflib
import hashlib
import json
import posixpath
import re
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLAUDE = Path('implementations/claude-code')
CODEX = Path('implementations/codex')
CURSOR = Path('implementations/cursor')
KIMI = Path('implementations/kimi-code')
OPENCODE = Path('implementations/opencode')
QWEN = Path('implementations/qwen-code')
QWEN_SKILL_FOOTER = (
    '\nНавыки вызываются как /sdlc-<этап> или инструментом skill по имени sdlc-*.\n'
    'Роли вызываются инструментом agent с subagent_type sdlc-claims, sdlc-locator, sdlc-reviewer или sdlc-methodologist.\n'
)
# Проверка профиля перед prepare описана для установки Codex. Среды без сохранённого
# profile manifest получают собственный текст: пропуск с явным основанием в квитанции.
CODEX_PROFILE_GUARD = (
    'Если skills установлены в `.agents/skills`, перед prepare проверь `profile_guard.py <корень установки> <корень установки>/.codex/sdlc-profile-manifest.json`.\n'
    'Без `SDLC_PROFILE_MANIFEST` guard использует этот сохранённый установщиком manifest; явная переменная имеет приоритет. Не собирай manifest из текущих установленных файлов.\n'
    'Отсутствие или расхождение сохранённого manifest, неверный явный путь и смешанная установка блокируют ready-квитанцию. Повтори установку из проверенной поставки.'
)


def no_manifest_guard(skills_dir, environment, extra=''):
    """Текст проверки профиля для среды без сохранённого manifest."""
    return (
        f'Навыки установлены в `{skills_dir}`; комплект {environment} не сохраняет profile manifest.\n'
        'Проверка профиля перед prepare пропускается с явным основанием: квитанция prepare фиксирует отсутствие профиля. Не собирай manifest из установленных файлов.\n'
        + (extra or f'Гейт `profile-gate` в {environment} недоступен: отсутствующий проверяющий — блокер. Не объявляй такой этап пройденным.')
    )


CURSOR_PROFILE_GUARD = no_manifest_guard('.cursor/skills', 'Cursor')
KIMI_PROFILE_GUARD = no_manifest_guard(
    '.kimi-code/skills', 'Kimi Code',
    extra='Установщик сохраняет запись `.kimi-code/sdlc-installation.json`. Гейт `profile-gate` в Kimi Code недоступен: отсутствующий проверяющий — блокер. Не объявляй такой этап пройденным.')
OPENCODE_PROFILE_GUARD = no_manifest_guard('.opencode/skills', 'OpenCode')
QWEN_PROFILE_GUARD = no_manifest_guard(
    '.qwen/skills', 'Qwen Code',
    extra='Установщик сохраняет запись `.qwen/sdlc-installation.json`. Для гейта `profile-gate` укажи путь к доверенному manifest поставки в `SDLC_PROFILE_MANIFEST`; без переменной гейт недоступен, отсутствующий проверяющий — блокер.')


def cursor_skill_text(text):
    return (text.replace(CODEX_PROFILE_GUARD, CURSOR_PROFILE_GUARD)
                .replace('Codex', 'Cursor')
                .replace('$sdlc-', '/sdlc-'))


def kimi_skill_text(text):
    return (text.replace(CODEX_PROFILE_GUARD, KIMI_PROFILE_GUARD)
                .replace('Общий контракт Codex', 'Общий контракт Kimi Code')
                .replace('../sdlc-', '${KIMI_SKILL_DIR}/../sdlc-')
                .replace('$sdlc-', '/skill:sdlc-'))


def qwen_skill_text(text):
    return (text.replace(CODEX_PROFILE_GUARD, QWEN_PROFILE_GUARD)
                .replace('Общий контракт Codex', 'Общий контракт Qwen Code')
                .replace('$sdlc-', '/sdlc-')
                + QWEN_SKILL_FOOTER)


def opencode_skill_text(text):
    return (text.replace(CODEX_PROFILE_GUARD, OPENCODE_PROFILE_GUARD)
                .replace('Codex', 'OpenCode')
                .replace('$sdlc-', 'sdlc-')
                + '\nЗагрузи нужный навык инструментом skill по имени sdlc-*.\nВызывай роли инструментом subagent с новым контекстом.\nПередай роли абсолютный путь к установленному ../sdlc-run/references/SDLC.md.\n')
TEMPLATES = {
    'intent': ('intent',), 'gates': ('intent',),
    'readiness': ('intent', 'plan'), 'exploration-report': ('explore',),
    'clarification-report': ('ask',), 'plan': ('plan',),
    'acceptance-checks': ('plan', 'verify'), 'chunk-journal': ('chunk',),
    'verification-report': ('verify',), 'handoff': ('handoff',),
    'retro-a3': ('retro',),
    'project-api': ('context',),
    'project-architecture': ('context',),
    'project-database': ('context',),
    'project-domain': ('context',),
    'project-glossary': ('context',),
    'project-index': ('context',),
    'project-integrations': ('context',),
    'project-product': ('context',),

}
RESOURCE_RECORD = CODEX / 'generated-resources.json'
GUIDES = ('SDLC.md', 'process-quality.md', 'implementation-contract.md', 'runtime-verification.md',
          'review-workflow.md', 'profiles/guided.md')
# Опубликованные материалы, на которые ссылаются автономные комплекты.
SOURCE_URL = 'https://github.com/DONXAKer/agent-sdlc/blob/7b4439613295d145a0c37a210b62f9bca42f892f/'


def canonical_bytes(path):
    """Приведи распространяемый UTF-8 текст к LF до копирования и хэширования."""
    return path.read_text(encoding='utf-8').replace('\r\n', '\n').encode('utf-8')


def inventory(root):
    data = json.loads((root / 'distribution-files.json').read_text(encoding='utf-8'))
    for paths in data.values():
        if len(paths) != len(set(paths)):
            raise ValueError('Повтор пути в списке распространения')
        for name in paths:
            path = Path(name)
            if path.is_absolute() or '..' in path.parts or not path.parts:
                raise ValueError(f'Недопустимый путь комплекта: {name}')
    return data


def selected_files(root, paths, overrides=None):
    root = root.resolve()
    result = {}
    overrides = overrides or {}
    for name in paths:
        path = Path(name)
        target = root / path
        if not target.resolve().is_relative_to(root.resolve()) or any(p.is_symlink() for p in (target, *target.parents) if p.is_relative_to(root)):
            raise ValueError(f'Символьная ссылка в комплекте: {path}')
        result[path] = overrides[path] if path in overrides else canonical_bytes(target)
    return result


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + '\n').encode('utf-8')


def guide_bytes(root, name, destination, skills, claude=False):
    """Разреши ссылки от фактического места справочника в комплекте."""
    def link(match):
        target = match[1]
        if target.startswith('templates/'):
            filename = target.split('/')[1]
            stage = TEMPLATES[filename.split('.')[0]][0] if claude else 'verify'
            target = posixpath.relpath(f'{skills}/sdlc-{stage}/templates/{filename}', posixpath.dirname(destination))
        elif target in ('example/gates.md', 'profiles/preparation-v2.md', 'example/plan-checks-and-gates.md',
                        'example/mandatory-scenarios.md'):
            target = SOURCE_URL + target
        elif target == '../model-runs/guided-history.md':
            target = SOURCE_URL + 'profiles/guided.md#приёмка-профиля'
        return '](' + target + ')'
    content = canonical_bytes(root / name).decode('utf-8')
    return re.sub(r'\]\(([^()\s]+)\)', link, content).encode('utf-8')


def stage_skills(root):
    """Подставь только роль текущего этапа, сохрани ручную часть навыка."""
    roles = json.loads((root / 'stage-roles.json').read_text(encoding='utf-8'))
    if set(roles) != {'intent', 'explore', 'ask', 'plan', 'chunk', 'verify', 'handoff'}:
        raise ValueError('Ожидаются роли семи этапов SDLC')
    start, end = '<!-- stage-role:start -->', '<!-- stage-role:end -->'
    for stage, role in roles.items():
        if not isinstance(role, str) or not role.strip() or len(role.splitlines()) != 1 or '<!--' in role:
            raise ValueError(f'Некорректная роль этапа {stage}')
        for variant in (CLAUDE, CODEX):
            path = variant / f'skills/sdlc-{stage}/SKILL.md'
            text = canonical_bytes(root / path).decode('utf-8')
            header, separator, body = text.partition('\n---\n')
            if not separator:
                raise ValueError(f'Нет заголовка навыка {path}')
            block = f'{start}\n{role}\n{end}'
            if start in body or end in body:
                if body.count(start) != 1 or body.count(end) != 1:
                    raise ValueError(f'Повреждены границы роли {path}')
                prefix, _, tail = body.partition(start)
                previous, marker, suffix = tail.partition(end)
                if not marker or len(previous.strip().splitlines()) > 1:
                    raise ValueError(f'Повреждён текст роли {path}')
                body = prefix + block + suffix
            else:
                body = '\n' + block + '\n' + body
            yield path, (header + separator + body).encode('utf-8')


def generated(root):
    desired = dict(stage_skills(root))
    for variant, stage in ((CLAUDE, 'verify'), (CODEX, 'run')):
        for name in GUIDES:
            dest = f'skills/sdlc-{stage}/references/{name}'
            desired[variant / dest] = guide_bytes(root, name, dest, 'skills', variant == CLAUDE)
    for name, skills in TEMPLATES.items():
        source = Path('templates') / (name + '.template.md')
        for skill in skills:
            desired[CLAUDE / 'skills' / ('sdlc-' + skill) / 'templates' / source.name] = canonical_bytes(root / source)
    tools = CLAUDE / 'skills/sdlc-verify/tools'
    desired[tools / 'sdlc-constants.json'] = canonical_bytes(root / 'sdlc-constants.json')
    contract = Path('implementations/runner-contract')
    desired[tools / 'state_contract.py'] = canonical_bytes(root / contract / 'tools/state_contract.py')
    for name in ('agent-sdlc-state-v1.schema.json', 'verify-review-v1.schema.json', 'review-evidence-v1.schema.json',
                 'stop-report-v1.schema.json', 'transition-v1.schema.json',
                 'transition-history-compatibility-v1.schema.json'):
        desired[tools / 'state_contract/schemas' / name] = canonical_bytes(root / contract / 'schemas' / name)
    # Инструменты Claude Code остаются первоисточником общей реализации.
    desired[tools / 'proof_cycle.py'] = canonical_bytes(root / contract / 'tools/proof_cycle.py')
    for name in ('agent-sdlc-state-v2.schema.json', 'transition-v2.schema.json'):
        desired[tools / 'state_contract/schemas' / name] = canonical_bytes(root / contract / 'schemas' / name)
    desired[tools / 'state_contract/schemas/initial-v2.json'] = canonical_bytes(root / 'templates/initial-v2.json')
    for variant, stage in ((CLAUDE, 'verify'), (CODEX, 'run')):
        desired[variant / f'skills/sdlc-{stage}/references/archive/v1/SDLC.md'] = canonical_bytes(root / 'archive/v1/SDLC.md')
    desired[CODEX / 'skills/sdlc-run/references/archive/v1/run.md'] = canonical_bytes(root / 'archive/v1/run.md')
    tool_files = selected_files(root, inventory(root)['shared_tools'], desired)
    tool_files.update({p: data for p, data in desired.items() if p.is_relative_to(tools)})
    for path, data in tool_files.items():
        desired[CODEX / 'skills/sdlc-verify/tools' / path.relative_to(tools)] = data
    for name in TEMPLATES:
        path = Path('templates') / (name + '.template.md')
        desired[CODEX / 'skills/sdlc-verify/templates' / path.name] = canonical_bytes(root / path)
    codex_skills = selected_files(root, [name for name in inventory(root)['codex'] if Path(name).is_relative_to(CODEX / 'skills')], desired)
    # Cursor использует те же ресурсы. Меняются только обращения к среде и вызовы навыков.
    for path, data in codex_skills.items():
        if path.name == 'SKILL.md':
            data = cursor_skill_text(data.decode('utf-8')).encode('utf-8')
        desired[CURSOR / path.relative_to(CODEX)] = data
    # Kimi Code дополнительно получает абсолютные ссылки на ресурсы через KIMI_SKILL_DIR.
    for path, data in codex_skills.items():
        if path.name == 'SKILL.md':
            data = kimi_skill_text(data.decode('utf-8')).encode('utf-8')
        desired[KIMI / path.relative_to(CODEX)] = data
    # Qwen Code загружает навыки из .qwen/skills и роли из .qwen/agents; относительные пути ресурсов сохраняются.
    for path, data in codex_skills.items():
        if path.name == 'SKILL.md':
            data = qwen_skill_text(data.decode('utf-8')).encode('utf-8')
        desired[QWEN / path.relative_to(CODEX)] = data
    # OpenCode загружает навыки по имени через инструмент skill.
    for path, data in codex_skills.items():
        if path.name == 'SKILL.md':
            data = opencode_skill_text(data.decode('utf-8')).encode('utf-8')
        desired[OPENCODE / path.relative_to(CODEX)] = data
    return desired


def _planned_changes(root):
    root = root.resolve()
    desired = generated(root)
    owned = set()
    if (root / RESOURCE_RECORD).exists():
        owned = {Path(p) for p in json.loads((root / RESOURCE_RECORD).read_text(encoding='utf-8'))}
    for path in owned:
        if '..' in path.parts or path.is_absolute() or not any(path.is_relative_to(p / 'skills') for p in (CLAUDE, CODEX, CURSOR, KIMI, OPENCODE, QWEN)):
            raise ValueError(f'Недопустимый путь ресурса: {path}')
    stale = owned - desired.keys()
    desired[RESOURCE_RECORD] = encoded(sorted(p.as_posix() for p in desired))
    codex_files = selected_files(root, inventory(root)['codex'], desired)
    for path in stale:
        codex_files.pop(path, None)
    codex_files.update({p: data for p, data in desired.items() if p.is_relative_to(CODEX)})
    # Запиши те же LF-байты, которые получит чистый checkout.
    desired.update({p: data for p, data in codex_files.items() if p != CODEX / 'manifest.json'})
    manifest_path = CODEX / 'manifest.json'
    manifest = json.loads((root / manifest_path).read_text(encoding='utf-8'))
    manifest.pop('revision', None)
    manifest['files'] = {p.relative_to(CODEX).as_posix(): hashlib.sha256(data).hexdigest()
                         for p, data in sorted(codex_files.items()) if p != manifest_path}
    desired[manifest_path] = encoded(manifest)
    cursor_files = {p.relative_to(CURSOR).as_posix(): data for p, data in desired.items() if p.is_relative_to(CURSOR)}
    for name in ('agents/sdlc-claims.md', 'agents/sdlc-locator.md', 'agents/sdlc-reviewer.md',
                 'agents/sdlc-methodologist.md', 'rules/agent-sdlc.mdc'):
        cursor_files[name] = canonical_bytes(root / CURSOR / name)
    desired[CURSOR / 'manifest.json'] = encoded({'version': manifest['version'], 'files': {
        name: hashlib.sha256(data).hexdigest() for name, data in sorted(cursor_files.items())}})
    kimi_files = {p.relative_to(KIMI).as_posix(): data for p, data in desired.items() if p.is_relative_to(KIMI)}
    for name in inventory(root)['kimi-code']:
        path = Path(name)
        if path.is_relative_to(KIMI / 'skills') or path == KIMI / 'manifest.json':
            continue
        kimi_files[path.relative_to(KIMI).as_posix()] = canonical_bytes(root / path)
    desired.update({KIMI / name: data for name, data in kimi_files.items()})
    desired[KIMI / 'manifest.json'] = encoded({'version': manifest['version'], 'files': {
        name: hashlib.sha256(data).hexdigest() for name, data in sorted(kimi_files.items())}})
    opencode_files = {p.relative_to(OPENCODE).as_posix(): data for p, data in desired.items() if p.is_relative_to(OPENCODE)}
    for name in inventory(root)['opencode']:
        path = Path(name)
        if path.is_relative_to(OPENCODE / 'skills') or path == OPENCODE / 'manifest.json':
            continue
        if path.is_relative_to(OPENCODE / 'agents') or path.is_relative_to(OPENCODE / 'commands'):
            opencode_files[path.relative_to(OPENCODE).as_posix()] = canonical_bytes(root / path)
    desired.update({OPENCODE / name: data for name, data in opencode_files.items()})
    desired[OPENCODE / 'manifest.json'] = encoded({'version': manifest['version'], 'files': {
        name: hashlib.sha256(data).hexdigest() for name, data in sorted(opencode_files.items())}})
    qwen_files = {p.relative_to(QWEN).as_posix(): data for p, data in desired.items() if p.is_relative_to(QWEN)}
    for name in inventory(root)['qwen-code']:
        path = Path(name)
        if path.is_relative_to(QWEN / 'skills') or path == QWEN / 'manifest.json':
            continue
        qwen_files[path.relative_to(QWEN).as_posix()] = canonical_bytes(root / path)
    desired.update({QWEN / name: data for name, data in qwen_files.items()})
    desired[QWEN / 'manifest.json'] = encoded({'version': manifest['version'], 'files': {
        name: hashlib.sha256(data).hexdigest() for name, data in sorted(qwen_files.items())}})
    changes = [p for p, data in desired.items() if not (root / p).is_file() or (root / p).read_bytes() != data]
    removed = [p for p in stale if (root / p).exists()]
    return root, desired, changes, removed


def _validate_targets(root, paths):
    for path in paths:
        target = root / path
        if not target.resolve().is_relative_to(root.resolve()) or any(p.is_symlink() for p in (target, *target.parents) if p.is_relative_to(root)):
            raise ValueError(f'Недопустимая цель: {target}')


def _preview_lines(data):
    # Сохрани границы строк и покажи невидимые различия в окончаниях.
    text = data.decode('utf-8', errors='backslashreplace')
    lines = text.split('\n')
    tail = lines.pop()
    result = [line.replace('\r', r'\r') + '\n' for line in lines]
    if tail:
        result.append(tail.replace('\r', r'\r') + ' [нет перевода строки]\n')
    return result


def preview(root=ROOT):
    root, desired, changes, removed = _planned_changes(root)
    _validate_targets(root, changes + removed)
    for path in sorted(changes + removed, key=lambda item: item.as_posix()):
        target = root / path
        old = target.read_bytes() if target.is_file() else None
        new = desired.get(path)
        # Отсутствие файла отличается от файла с нулевой длиной.
        print(f'ПУТЬ {path.as_posix()}')
        for label, content in (('ДО', old), ('ПОСЛЕ', new)):
            digest = hashlib.sha256(content).hexdigest() if content is not None else 'отсутствует'
            print(f'{label} {digest}')
        old_name = '/dev/null' if old is None else 'a/' + path.as_posix()
        new_name = '/dev/null' if new is None else 'b/' + path.as_posix()
        for line in difflib.unified_diff(_preview_lines(old or b''), _preview_lines(new or b''),
                                         fromfile=old_name, tofile=new_name):
            print(line, end='')


def _proof_cycle_contract(data):
    """Верни объявленную версию контракта proof_cycle.py."""
    if data is None:
        return None
    text = data.decode('utf-8', errors='replace') if isinstance(data, (bytes, bytearray)) else str(data)
    match = re.search(r'CURRENT_CONTRACT = ["\'](\d+\.\d+)["\']', text)
    return match.group(1) if match else None


def _contract_version_key(version):
    if version is None:
        return None
    return tuple(int(part) for part in version.split('.'))


def _guard_c_v22_kits(root, desired, changes, removed):
    """Не понижай установленный validator при синхронизации дистрибуции."""
    for path in list(changes) + list(removed):
        if path.name != 'proof_cycle.py':
            continue
        current = root / path
        if not current.is_file():
            continue
        installed = _proof_cycle_contract(current.read_bytes())
        incoming = _proof_cycle_contract(desired.get(path))
        if installed and (incoming is None or _contract_version_key(incoming) < _contract_version_key(installed)):
            raise ValueError(
                'В комплекте ' + path.as_posix() + ' установлен proof_cycle.py C v' + installed + ', '
                'а синхронизация предлагает версию ' + (incoming or 'без номера') + '. '
                'Запись остановлена, чтобы не понизить контракт установленного валидатора.'
            )


def sync(root=ROOT, check=False):
    root, desired, changes, removed = _planned_changes(root)
    _guard_c_v22_kits(root, desired, changes, removed)
    if check:
        for path in changes + removed:
            print(f'РАСХОЖДЕНИЕ: {path}')
        return not (changes or removed)
    # Проверь цели до записи и удаления. Не переходи через символические ссылки.
    _validate_targets(root, changes + removed)
    for path in changes:
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(desired[path])
    for path in removed:
        (root / path).unlink()
    print(f'Обновлено: {len(changes)}; удалено: {len(removed)}')
    return True


def package(root=ROOT, revision=None):
    root = root.resolve()
    if not sync(root, check=True):
        raise ValueError('Установочные ресурсы устарели. Выполни команду sync.')
    if revision is None:
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True,
                                           encoding='utf-8').strip()
    dest = root / 'dist'
    dest.mkdir(exist_ok=True)
    version = json.loads((root / CODEX / 'manifest.json').read_text(encoding='utf-8'))['version']
    archives = []
    for variant, base in (('codex', CODEX), ('cursor', CURSOR), ('claude-code', CLAUDE), ('kimi-code', KIMI), ('opencode', OPENCODE), ('qwen-code', QWEN)):
        payload = selected_files(root, inventory(root)[variant])
        if variant in ('codex', 'cursor', 'kimi-code', 'opencode', 'qwen-code'):
            entries = {p.relative_to(base).as_posix(): data for p, data in payload.items()}
        else:
            entries = {p.as_posix(): data for p, data in payload.items()}
            for name in ('install.sh', 'junk-names.sh'):
                entries[name] = canonical_bytes(root / name)
            for name in GUIDES:
                entries[name] = guide_bytes(root, name, name, (CLAUDE / 'skills').as_posix(), claude=True)
        entries['build.json'] = encoded({'revision': revision, 'version': version,
                                        'sha256': {n: hashlib.sha256(b).hexdigest() for n, b in sorted(entries.items())}})
        archive = dest / f'agent-sdlc-{variant}.zip'
        with zipfile.ZipFile(archive, 'w') as output:
            for name, data in sorted(entries.items()):
                info = zipfile.ZipInfo(f'agent-sdlc-{variant}/{name}', (2020, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = (0o100755 if name.endswith('.sh') else 0o100644) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                output.writestr(info, data)
        archives.append(archive)
    (dest / 'SHA256SUMS').write_bytes(''.join(hashlib.sha256(p.read_bytes()).hexdigest() + '  ' + p.name + '\n' for p in archives).encode('ascii'))
    return archives


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('sync', 'check', 'preview', 'package'))
    args = parser.parse_args()
    if args.command == 'package':
        package()
    elif args.command == 'preview':
        preview()
    else:
        return int(not sync(check=args.command == 'check'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
