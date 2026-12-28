"""Квитанция предусловий: связывает раннюю подготовку с базой и свидетельствами попыток."""

import json
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import snapshot_base
from sdlc_common import profile_gate_errors, task_profile
from sdlc_common import ARTIFACTS_DIR, CHUNK_FILES, artifact_targets, defect_class_catalog, files_to_touch, holes_in, patch_files, plan_approved, preparation_checks, read, size_explained
from sdlc_common import CARD_PLAN_MARKERS, CHUNK_LINES, chunk_assignments, deferred_claim_chunks, git_run, planned_paths
from sdlc_common import card_operation, plan_cards, plan_step_text, plan_without_fences, uses_numbered_v6_steps, verify_plan_external_api

PREPARE_VERSION = 2
PROJECT_BLOB_STORE = '.chunk-blobs'
SUPERSEDED_DIR = 'superseded'


CARD_FILE_RE = re.compile(r'(?im)^- файл:[ \t]*(.+?)(?:[ \t]+\((новый|существующий)\))?[ \t]*$')


def plan_path_errors(root, plan):
    """Сверь отметку создания в карточке с операцией того же пути до одобрения и prepare."""
    operations = {}
    for path, operation in planned_paths(plan, root):
        operations.setdefault(path, set()).add(operation)
    errors = []
    created = set()
    writes = set()
    reads = set()
    cards = plan_cards(plan_without_fences(plan))
    parsed = []
    for card in cards:
        operation = card_operation(card)
        files = [(match.group(1).strip().strip('`'), (match.group(2) or '').casefold())
                 for match in CARD_FILE_RE.finditer(card)]
        parsed.append((card, operation, files))
        if operation == 'неизвестно':
            errors.append('Неизвестная операция карточки не расширяет разрешения на запись.')
        for name, kind_value in files:
            if operation == 'чтение':
                reads.add(name)
            elif operation == 'неизвестно':
                continue
            elif operation in ('изменение', 'создание') or kind_value in ('новый', 'существующий') or operations.get(name):
                writes.add(name)
    for card, operation, files in parsed:
        for name, kind_value in files:
            declared = operations.get(name, set())
            if operation == 'чтение':
                if declared and name not in writes:
                    errors.append(f'Карточка читает {name}: путь не должен входить в files_to_touch.')
                continue
            if operation == 'создание' or kind_value == 'новый':
                created.add(name)
                if declared != {'[new]'}:
                    errors.append(f'Карточка объявляет новый путь {name}. Укажи [new] в files_to_touch для этого пути.')
            elif kind_value == 'существующий' or operation == 'изменение':
                if name not in created and '[new]' in declared:
                    errors.append(f'Карточка объявляет существующий путь {name}, а files_to_touch указывает [new].')
                elif not declared:
                    errors.append(f'Путь карточки {name} отсутствует в files_to_touch.')
            if operation == 'создание' and kind_value == 'существующий':
                errors.append(f'Карточка создаёт существующий путь {name}.')
            if operation == 'изменение' and kind_value == 'новый':
                errors.append(f'Карточка изменяет новый путь {name}. Укажи создание.')
    for name in reads:
        if name in operations and name not in writes:
            errors.append(f'Путь {name} заявлен только для чтения и не получает разрешение на запись.')
    return list(dict.fromkeys(errors))


def branch_errors(root, intent, plan):
    if not plan.startswith(CARD_PLAN_MARKERS) or not (root / '.git').exists():
        return []
    rc, top, _ = git_run(['rev-parse', '--show-toplevel'], root)
    if rc or not top.strip() or Path(top.rstrip()).resolve() != root.resolve():
        return ['Выбери корень текущего рабочего дерева Git']
    expected = re.search(r'(?m)^- \*\*Ветка витка:\*\*[ \t]*`?([^\s`]+)', intent)
    rc, branch, _ = git_run(['symbolic-ref', '--quiet', '--short', 'HEAD'], root)
    if rc or not expected or branch.strip() in ('main', 'master') or branch.strip() != expected[1]:
        return ['Переключись в ветку задачи из intent.md в текущем каталоге']
    return []


def receipt_path(d, n):
    return d / f'.chunk-{n}-preconditions.json'


def text_digest(path):
    return snapshot_base.digest(path.read_text(encoding='utf-8').encode('utf-8'))


def contour(intent):
    """Машинное поле «Контур» с формы intent v8: три значения.

    Исторические витки на форме v7 и ниже записывали обычный контур значением «полный»;
    их квитанции и артефакты дочитываются по прежним правилам, автоматической миграции нет.
    Неопознанное значение нормализуется в «полный» — прежняя совместимость."""
    match = re.search(r'\*\*Контур:\*\*[^\S\n]*([^\n]*)', intent or '', re.I)
    value = match.group(1).strip().casefold() if match else ''
    if re.fullmatch(r'мелкий(?:\s+—\s+[^/\n]+)?', value):
        return 'мелкий'
    if re.fullmatch(r'обычный(?:\s+—\s+[^/\n]+)?', value):
        return 'обычный'
    return 'полный'


def artifact(d, name):
    path = Path(name)
    target = d / path
    if path.is_absolute() or '..' in path.parts or not target.resolve().is_relative_to(d.resolve()):
        raise ValueError('Артефакт предусловий должен находиться внутри витка')
    if not target.is_file():
        raise ValueError(f'Артефакт предусловий отсутствует: {name}')
    return target


def preparation_files(d, n, locator, check_previous):
    """Собери независимые ошибки перед записью квитанции."""
    errors, paths = [], []
    for name, message in ((locator, "Отчёт locator пуст"),
                          (f"chunk-{n}-journal.md", "Журнал chunk пуст; создай его до prepare и первой попытки")):
        try:
            path = artifact(d, name)
            if not path.read_bytes().strip():
                errors.append(f"{message} ({name})")
            paths.append(path)
        except (ValueError, OSError) as exc:
            errors.append(str(exc))
    if int(n) > 1 and check_previous:
        prev = int(n) - 1
        if not any(path.is_file() and re.fullmatch(rf"chunk-{prev}-attempt-\d+-evidence\.json", path.name)
                   for path in d.glob(f"chunk-{prev}-attempt-*-evidence.json")):
            errors.append(f"Нет evidence предыдущего chunk; порядок подготовки не доказан (chunk-{prev}-attempt-*-evidence.json)")
    if errors:
        raise ValueError("\n".join(errors))
    return paths


def publish(path, raw, expected_sha=None):
    with tempfile.TemporaryDirectory(dir=path.parent, prefix='.prepare-') as tmp:
        staged = Path(tmp) / path.name
        staged.write_bytes(raw)
        if expected_sha is not None and snapshot_base.digest(staged.read_bytes()) != expected_sha:
            raise ValueError('Хэш записанного объекта базы chunk отличается')
        staged.replace(path)


def project_blob_store(root):
    return snapshot_base.safe_path(root, f'{ARTIFACTS_DIR}/{PROJECT_BLOB_STORE}')


def prepare_editions(d, n):
    """Редакции, закреплённые prepare за chunk N: их переносит в архив замена квитанции."""
    editions = [receipt_path(d, n).name, f'.chunk-{n}-plan.md', f'.chunk-{n}-intent.md',
                f'.chunk-{n}-readiness.md', f'.chunk-{n}-tree.json', f'.chunk-{n}-initial-journal.md',
                f'.chunk-{n}-baseline.json']
    # Завершённые попытки остаются по адресам журнала. Их входы проверяются отдельно.
    return editions


def supersede_prepare(d, n, owner, reason):
    """Архивировать прежнюю квитанцию и её редакции программой, не вручную.

    Переносит квитанцию chunk N и закреплённые ею редакции в `superseded/chunk-N-<sha>/`,
    фиксирует причину и владельца в журнале chunk и возвращает ссылку на архив для поля
    `supersedes` новой квитанции. Порядок доказывает цепочка архивов + запись в журнале,
    а не удаление файлов. Вызывается после прохождения проверок новой подготовки — чтобы
    неудачная замена не разрушила живую квитанцию."""
    if not (owner or '').strip() or not (reason or '').strip():
        raise ValueError('Укажи владельца решения и причину замены квитанции')
    target = receipt_path(d, n)
    if target.is_symlink():
        raise ValueError('Квитанция предусловий не должна быть ссылкой')
    if not target.is_file():
        raise ValueError(f'Нечего заменять: квитанция chunk-{n} отсутствует — используй prepare без --amend')
    prior = target.read_bytes()
    sha = snapshot_base.digest(prior)
    archive_dir = snapshot_base.safe_path(d, f'{SUPERSEDED_DIR}/chunk-{n}-{sha}')
    if archive_dir.exists() or archive_dir.is_symlink():
        raise ValueError('Замещённая редакция с этим хэшем уже архивирована')
    moved = []
    for name in prepare_editions(d, n):
        source = snapshot_base.safe_path(d, name, follow=False)
        if source.is_symlink():
            raise ValueError(f'Редакция {name} не должна быть ссылкой')
        if source.is_file():
            archive_dir.mkdir(parents=True, exist_ok=True)
            source.replace(archive_dir / name)
            moved.append(name)
    journal = artifact(d, f'chunk-{n}-journal.md')
    record = {'version': 1, 'chunk': int(n), 'supersedes_sha256': sha,
              'owner': owner.strip(), 'reason': reason.strip(), 'moved': sorted(moved)}
    line = 'Замена квитанции: ' + json.dumps(record, ensure_ascii=False, sort_keys=True)
    raw = journal.read_bytes()
    if line.encode('utf-8') not in raw.splitlines():
        with tempfile.TemporaryDirectory(dir=d, prefix='.supersede-') as tmp:
            staged = Path(tmp) / 'journal.md'
            staged.write_bytes(raw.rstrip(b'\r\n') + ('\n\n' + line + '\n').encode('utf-8'))
            staged.replace(journal)
    return {'path': f'{SUPERSEDED_DIR}/chunk-{n}-{sha}/{target.name}', 'sha256': sha}


def normalized_readiness(raw):
    return raw.replace(b'\r\n', b'\n').rstrip(b'\n')


def amendment_record(receipt, before, after, owner, reason):
    return {'version': 1, 'artifact': 'readiness.md', 'prepare_sha256': snapshot_base.digest(receipt),
            'before_sha256': snapshot_base.digest(before), 'after_sha256': snapshot_base.digest(after),
            'owner': owner, 'reason': reason}


def amendment_line(receipt, before, after, owner, reason):
    record = amendment_record(receipt, before, after, owner, reason)
    return 'Поправка готовности: ' + json.dumps(record, ensure_ascii=False, sort_keys=True)


def valid_readiness_amendment(d, n, receipt, before, current):
    if normalized_readiness(before) != normalized_readiness(current):
        return False
    journal = artifact(d, f'chunk-{n}-journal.md').read_text(encoding='utf-8')
    for line in journal.splitlines():
        if not line.startswith('Поправка готовности: '):
            continue
        try:
            record = json.loads(line.removeprefix('Поправка готовности: '))
            owner, reason = record['owner'], record['reason']
            if (isinstance(owner, str) and owner.strip() and isinstance(reason, str) and reason.strip()
                    and record == amendment_record(receipt, before, current, owner, reason)):
                return True
        except (KeyError, ValueError, TypeError):
            continue
    return False


def amend_readiness(root, d, n, replacement, owner, reason):
    if not owner.strip() or not reason.strip():
        raise ValueError('Укажи владельца решения и причину поправки')
    problems = errors(root, d, n)
    if problems:
        raise ValueError('\n'.join(problems))
    receipt = receipt_path(d, n).read_bytes()
    recorded = json.loads(receipt).get('documents', {}).get('readiness.md')
    if not recorded:
        raise ValueError('Исходная квитанция не закрепляет readiness.md')
    before = artifact(d, recorded['path']).read_bytes()
    current = artifact(d, 'readiness.md')
    after = replacement.read_bytes()
    if normalized_readiness(before) != normalized_readiness(after):
        raise ValueError('Допустима поправка переводов строк и пустых строк в конце readiness.md')
    if current.read_bytes() == after:
        return
    journal = artifact(d, f'chunk-{n}-journal.md')
    line = amendment_line(receipt, before, after, owner.strip(), reason.strip())
    with tempfile.TemporaryDirectory(dir=d, prefix='.readiness-') as tmp:
        staged = Path(tmp)
        (staged / 'readiness.md').write_bytes(after)
        raw = journal.read_bytes()
        addition = ('\n\n' + line + '\n').encode('utf-8')
        if line.encode('utf-8') not in raw.splitlines():
            (staged / 'journal.md').write_bytes(raw.rstrip(b'\r\n') + addition)
            (staged / 'journal.md').replace(journal)
        (staged / 'readiness.md').replace(current)


def prepare_chain(d, n):
    """От живой квитанции до первого допуска. Произвольные каталоги в архиве не учитывай."""
    path = receipt_path(d, n)
    base = None
    seen = set()
    while True:
        raw = path.read_bytes()
        sha = snapshot_base.digest(raw)
        rec = json.loads(raw)
        if (sha in seen or not isinstance(rec, dict) or rec.get('slug') != d.name
                or rec.get('chunk') != int(n) or rec.get('tool') != 'attempt-evidence.py prepare'
                or rec.get('status') != 'ready' or (base is not None and rec.get('base') != base)):
            raise ValueError('Недопустимая цепочка supersedes')
        seen.add(sha)
        base = rec['base']
        yield sha, path.parent, rec
        link = rec.get('supersedes')
        if link is None:
            break
        if not isinstance(link, dict) or not re.fullmatch('[a-f0-9]{64}', str(link.get('sha256'))):
            raise ValueError('Недопустимая ссылка supersedes')
        name = f"{SUPERSEDED_DIR}/chunk-{n}-{link['sha256']}/{path.name}"
        if link.get('path') != name:
            raise ValueError('Неверный путь supersedes')
        path = artifact(d, name)
        if snapshot_base.digest(path.read_bytes()) != link['sha256']:
            raise ValueError('Замещённая квитанция изменена: цепочка supersedes нарушена')


def history_files(d, n):
    """Старые версии переносили попытки вместе с квитанцией. Проверяй их по всей цепочке."""
    chain = list(prepare_chain(d, n))
    if len(chain) == 1:
        return {}, set()
    files, pinned = {}, {}
    for sha, folder, rec in chain:
        pinned.update(rec.get('attempt_hashes', {}))
        for path in folder.glob(f'chunk-{n}-attempt-*-*'):
            if not re.fullmatch(rf'chunk-{n}-attempt-\d+-(?:diff\.patch|chunk\.patch|tests\.txt|evidence\.json)', path.name):
                continue
            if path.is_symlink() or not path.is_file():
                raise ValueError(f'Некорректный файл попытки {path.name}')
            if path.name in files and files[path.name].read_bytes() != path.read_bytes():
                raise ValueError(f'Конфликт копий {path.name}')
            files.setdefault(path.name, path)
    for name, digest in pinned.items():
        if name not in files or snapshot_base.digest(files[name].read_bytes()) != digest:
            raise ValueError(f'Свидетельство изменено после amend: {name}')
    hashes = {sha for sha, _, _ in chain}
    for name, path in files.items():
        if not name.endswith('-evidence.json'):
            continue
        ev = json.loads(path.read_bytes())
        key = name.removesuffix('evidence.json')
        receipt = ev['preconditions']['receipt_sha256']
        if (not isinstance(receipt, str) or receipt not in hashes or ev.get('slug') != d.name
                or key != f"chunk-{ev['chunk']}-attempt-{ev['attempt']}-"
                or path.parent != d and path.parent.name != f'chunk-{n}-{receipt}'):
            raise ValueError(f'Неверная связь с квитанцией {name}')
        for suffix, attr in [('diff.patch', 'diff_sha256'), ('tests.txt', 'tests_sha256')]:
            if key + suffix not in files or snapshot_base.digest(files[key + suffix].read_bytes()) != ev[attr]:
                raise ValueError(f'Свидетельство отсутствует или изменено: {key + suffix}')
    for name, path in files.items():
        if path.parent != d and name.rsplit('-', 1)[0] + '-evidence.json' not in files:
            raise ValueError(f'Архив без квитанции попытки: {name}')
    return files, hashes


def create(root, d, n, locator, current_diff, capture_baseline, profile=None, amend=False, owner=None, reason=None,
           rebase_tree=None, transfer_metadata=None):
    target = receipt_path(d, n)
    if amend:
        if not (target.is_file() or target.is_symlink()):
            raise ValueError(f'Нечего заменять: квитанция chunk-{n} отсутствует — используй prepare без --amend')
        if not (owner or '').strip() or not (reason or '').strip():
            raise ValueError('Укажи владельца решения и причину замены квитанции')
    elif target.exists() or list(d.glob(f'chunk-{n}-attempt-*')):
        raise ValueError('Квитанция уже существует или попытки начаты; поздняя запись не доказывает порядок')
    plan = read(d / 'plan.md', '')
    intent, readiness = read(d / 'intent.md', ''), read(d / 'readiness.md', '')
    problems = [f'{name}: {detail}' for ok, name, detail in
                preparation_checks(intent, plan, readiness, contour(intent) == 'мелкий') if not ok]
    problems.extend(branch_errors(root, intent, plan))
    problems.extend(plan_path_errors(root, plan))
    api_ok, api_ev = verify_plan_external_api(root, plan)
    if not api_ok:
        problems.append(api_ev)
    # Fail-fast #201: prepare закрепляет редакцию хэшем. Незаполненный ‹…› в закрепляемом
    # артефакте иначе всплывёт гейтом «нет ‹…›» лишь на handoff, когда архив уже неизменяем.
    # Заполни секцию до квитанции — тот же детектор дыр, что и у flow-verdict этапа 6.
    for document, body in (('intent.md', intent), ('plan.md', plan), ('readiness.md', readiness)):
        holes = holes_in(body)
        if holes:
            problems.append(f'{document}: незаполненный плейсхолдер ‹…› до квитанции '
                            f'(prepare закрепит редакцию хэшем); заполни секцию, '
                            f'первая дыра: {holes[0].strip()[:60]}')
    catalog = defect_class_catalog(read(root / ARTIFACTS_DIR / 'gates.md', ''))
    problems.extend(profile_gate_errors(intent, read(root / ARTIFACTS_DIR / 'gates.md', '')))
    problems.extend(f'Классы дефектов проекта: {error}' for error in catalog['errors'])
    if problems:
        raise ValueError('; '.join(problems))
    planned = set(files_to_touch(plan))
    if not plan_approved(plan):
        raise ValueError('Проверь поле «Одобрение» до prepare')
    groups = chunk_assignments(plan)
    if groups:
        if int(n) not in groups:
            raise ValueError(f'В плане нет области chunk-{n}')
        scope = groups[int(n)]
        if len(scope['paths']) > CHUNK_FILES or scope['lines'] > CHUNK_LINES:
            raise ValueError(f'Раздели chunk-{n}: {len(scope["paths"])} файлов и {scope["lines"]} строк '
                             f'при ориентире {CHUNK_FILES} файлов и {CHUNK_LINES} строк')
    elif deferred_claim_chunks(plan):
        raise ValueError('Перенос claims размера не уменьшает. Назначь пути и оценку строк карточкам chunk.')
    elif len(planned) > CHUNK_FILES and not size_explained(plan):
        raise ValueError('Раздели план или укажи: почему этот chunk больше ориентира')
    targets = artifact_targets(root, d)
    if not planned:
        raise ValueError('План не содержит files_to_touch; предусловия не доказаны')
    base, _ = snapshot_base.load(root, d)
    locator_path, journal = preparation_files(d, n, locator, rebase_tree is None)
    selected_step = None
    if uses_numbered_v6_steps(plan):
        journal_text = journal.read_text(encoding='utf-8')
        chosen = re.search(r'(?im)^Выбранный шаг:\s*([1-9]\d*)\s*$', journal_text)
        if not chosen or 'миграция плана не требуется' not in journal_text:
            raise ValueError('Для плана v6 запиши в журнал выбранный шаг и основание: миграция плана не требуется')
        step_text = plan_step_text(plan, int(chosen.group(1)))
        selected_step = {
            'number': int(chosen.group(1)),
            'text_sha256': snapshot_base.digest(step_text.encode('utf-8')),
            'reason': 'миграция плана не требуется',
        }
    if int(n) == 1:
        # Санкционированная замена квитанции допускает уже написанный код: проверка «пути
        # плана изменены до квитанции» относится к нетронутому дереву и для --amend снимается.
        touched = {record['path'] for record in patch_files(current_diff)}
        if touched & planned and not amend and rebase_tree is None:
            raise ValueError('До квитанции уже изменены пути плана; порядок не доказан. Сохрани отклонение в журнале')
    elif rebase_tree is None:
        previous = [path for path in d.glob(f'chunk-{int(n) - 1}-attempt-*-evidence.json')
                    if re.fullmatch(rf'chunk-{int(n) - 1}-attempt-\d+-evidence\.json', path.name)]
        if not previous:
            raise ValueError('Нет evidence предыдущего chunk; порядок подготовки не доказан')
        previous.sort(key=lambda path: int(path.name.split('-')[3]))
        rec = json.loads(previous[-1].read_text(encoding='utf-8'))
        previous_base = rec.get('base', {'kind': 'git', 'id': rec.get('base_sha')})
        patch = previous[-1].with_name(previous[-1].name.replace('-evidence.json', '-diff.patch'))
        stale = previous_base != base
        if not amend:
            stale = stale or (snapshot_base.digest(current_diff.encode('utf-8', errors='surrogateescape')) != rec.get('diff_sha256')
                              or not patch.is_file() or snapshot_base.digest(patch.read_bytes()) != rec.get('diff_sha256'))
        if stale:
            raise ValueError('Дерево отличается от предыдущей попытки; поздняя подготовка не доказывает порядок')
    original_paths = load_tree(root, d, 1) if int(n) > 1 and (d / '.chunk-1-tree.json').is_file() else None
    path_operations = list(planned_paths(plan, root))
    new_paths = {name for name, operation in path_operations if operation == '[new]'}
    for name, operation in path_operations:
        if any(char in name for char in '*?['):
            raise ValueError(f'Укажи точный путь плана: {name}')
        if amend or rebase_tree is not None:
            # Код chunk уже написан — проверки «путь ещё не занят / уже существует»
            # относятся к нетронутому дереву и не применимы к замене квитанции или переносу базы.
            continue
        path = snapshot_base.safe_path(root, name, follow=False)
        exists_as_file = path.is_file() or path.is_symlink()
        if not exists_as_file and path.is_dir() and base['kind'] == 'git':
            rc, index, _ = git_run(['--literal-pathspecs', 'ls-files', '--stage', '-z', '--', name], root)
            exists_as_file = rc == 0 and any(
                row.startswith('160000 ') and row.partition('\t')[2] == name for row in index.split('\0'))
        present = name in original_paths if original_paths is not None else exists_as_file
        if operation == '[new]':
            if present or (original_paths is None and path.exists()):
                raise ValueError(f'Новый путь плана уже занят: {name}')
        elif not present and not exists_as_file:
            if name in new_paths:
                raise ValueError(f'Конфликт строк плана для {name}: путь отсутствует, указаны [new] и {operation}. '
                                 'Укажи [new] для создания, а последовательность правок опиши в chunk.')
            raise ValueError(f'Путь плана не существует: {name}. Для создания укажи [new].')
    baseline = d / f'.chunk-{n}-baseline.json'
    if amend:
        # При изменении плана нельзя объявлять уже написанный код исходной базой.
        try:
            chain = list(prepare_chain(d, n))
            initial_sha, folder, first = chain[-1]
            old_baseline = artifact(folder, baseline.name)
            if first['base'] != base or text_digest(old_baseline) != first['baseline_sha256']:
                raise ValueError('Исходная база не совпадает с квитанцией')
            load_tree(root, d, n, first, folder)
            initial_tree = artifact(folder, first['tree']['path']).read_bytes()
            if not first.get('initial_diff_sha256'):
                raise ValueError('Нет хэша исходной редакции')
            history_files(d, n)
            original_bytes = old_baseline.read_bytes()
            pins = {item.name: snapshot_base.digest(item.read_bytes())
                    for item in d.glob(f'chunk-{n}-attempt-*-evidence.json')
                    if re.fullmatch(rf'chunk-{n}-attempt-\d+-evidence\.json', item.name)}
        except (OSError, KeyError, TypeError, ValueError) as error:
            raise ValueError(f'Не удалось подтвердить исходную базу: {error}. Восстановите архив '
                             'или сохраните изменения, сбросьте пути плана к HEAD и начните новый виток') from error
        supersedes = supersede_prepare(d, n, owner, reason)
        publish(baseline, original_bytes)
    else:
        if not baseline.exists():
            capture_baseline()
        original = json.loads(baseline.read_text(encoding='utf-8'))
        for name, digest in original.items():
            path = snapshot_base.safe_path(root, name)
            if not path.is_file() or snapshot_base.digest(path.read_bytes()) != digest:
                raise ValueError('Dirty-база изменилась после baseline; предусловия не доказаны')
    record = {'version': PREPARE_VERSION, 'tool': 'attempt-evidence.py prepare', 'status': 'ready', 'artifact_targets': targets,
              'profile': profile,
              'task_profile': task_profile(intent),
              'slug': d.name, 'chunk': int(n), 'base': base,
              'plan_sha256': text_digest(d / 'plan.md'),
              'locator': {'path': locator, 'sha256': text_digest(locator_path)},
              'baseline_sha256': text_digest(baseline),
              'initial_diff_sha256': snapshot_base.digest(current_diff.encode('utf-8', errors='surrogateescape')),
              'contour': contour(read(d / 'intent.md', '')),
              'recorded_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
    if transfer_metadata is not None:
        record['transfer'] = transfer_metadata
    if (root / '.git').is_file():
        record['worktree_root'] = str(root.resolve())
    if selected_step:
        record['selected_step'] = selected_step
    if amend:
        record.update(supersedes=supersedes, initial_receipt_sha256=initial_sha,
                      initial_diff_sha256=first['initial_diff_sha256'], attempt_hashes=pins)
    plan_archive = d / f'.chunk-{n}-plan.md'
    if plan_archive.exists() and text_digest(plan_archive) != record['plan_sha256']:
        raise ValueError('Историческая редакция плана уже существует и отличается')
    if not plan_archive.exists():
        publish(plan_archive, (d / 'plan.md').read_bytes())
    record['plan_path'] = plan_archive.name
    record['documents'] = {}
    for name in ('intent.md', 'readiness.md'):
        archive = d / f'.chunk-{n}-{name}'
        raw = (d / name).read_bytes()
        if archive.exists() and archive.read_bytes() != raw:
            raise ValueError('Историческая редакция документа уже существует и отличается')
        if not archive.exists():
            publish(archive, raw)
        record['documents'][name] = {'path': archive.name, 'sha256': snapshot_base.digest(raw)}
    if amend:
        publish(d / f'.chunk-{n}-tree.json', initial_tree)
        record['tree'] = first['tree']
    else:
        tree = {}
        blobs = project_blob_store(root)
        blobs.mkdir(exist_ok=True)
        files = rebase_tree
        if files is None:
            files = snapshot_base.project_files(root, git_special=base['kind'] == 'git', d=d)
        for name, (data, mode) in files.items():
            digest = snapshot_base.digest(data)
            blob = blobs / digest
            if blob.exists() or blob.is_symlink():
                if artifact(blobs, digest).read_bytes() != data:
                    raise ValueError('Байты базы chunk изменены')
            else:
                publish(blob, data, digest)
            tree[name] = {'sha256': digest, 'mode': mode}
        tree_path = d / f'.chunk-{n}-tree.json'
        raw = (json.dumps(tree, sort_keys=True) + '\n').encode('utf-8')
        if tree_path.exists() and tree_path.read_bytes() != raw:
            raise ValueError('Историческая база chunk уже существует и отличается')
        if not tree_path.exists():
            publish(tree_path, raw)
        record['tree'] = {'path': tree_path.name, 'sha256': snapshot_base.digest(raw), 'storage': 'project'}
    journal_archive = d / f'.chunk-{n}-initial-journal.md'
    if journal_archive.exists() and text_digest(journal_archive) != text_digest(journal):
        raise ValueError('Начальная редакция журнала уже существует и отличается')
    if not journal_archive.exists():
        publish(journal_archive, journal.read_bytes())
    record['journal'] = {'path': journal_archive.name, 'sha256': text_digest(journal_archive)}
    publish(target, (json.dumps(record, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
    return record


def errors(root, d, n, expected_hash=None, historical=False):
    """Не используй время файлов как доказательство. Проверяй связи и неизменность входов."""
    target = receipt_path(d, n)
    if not target.is_file():
        return ['Нет программной квитанции предусловий; подпись не доказывает порядок locator/baseline']
    try:
        raw = target.read_bytes()
        rec = json.loads(raw)
        if expected_hash is not None and snapshot_base.digest(raw) != expected_hash:
            return ['Квитанция изменена после записи evidence']
        if 'worktree_root' in rec and not historical:
            if rec['worktree_root'] != str(root.resolve()):
                return ['Квитанция создана в другом рабочем дереве']
            problems = branch_errors(root, read(d / 'intent.md', ''), read(d / 'plan.md', ''))
            if problems:
                return problems
        if (rec.get('tool') != 'attempt-evidence.py prepare' or rec.get('status') != 'ready'
                or rec.get('slug') != d.name or rec.get('chunk') != int(n)):
            return ['Недопустимая квитанция предусловий']
        version = rec.get('version')
        if type(version) is not int or version not in (1, PREPARE_VERSION):
            return [f'Неподдерживаемая версия квитанции prepare: {version!r}; ожидается v{PREPARE_VERSION}']
        if version == 1 and 'contour' not in rec:
            return [f'Квитанция prepare v1 без contour несовместима с профилем v{PREPARE_VERSION}; '
                    'проверь архив исходным комплектом, выпустившим квитанцию']
        # Словарь contour расширен значением «обычный» (форма intent v8) без смены формата квитанции.
        # Историческая v1 несёт только «мелкий» или «полный»: выпускавший её комплект не знал третьего
        # значения. Незаполненное поле формы нормализуется в «полный» — отказ в сторону большей глубины.
        allowed_contours = ('мелкий', 'полный') if version == 1 else ('мелкий', 'обычный', 'полный')
        if rec.get('contour') not in allowed_contours:
            return [f'Квитанция prepare v{version}: недопустимое поле contour']
        base, _ = snapshot_base.load(root, d)
        if rec.get('artifact_targets', []) != artifact_targets(root, d):
            return ['Цели .sdlc изменились после prepare']
        archived = artifact(d, rec['plan_path'])
        if rec.get('plan_sha256') != text_digest(archived):
            return ['Историческая редакция плана изменена']
        if rec.get('base') != base or (not historical and rec.get('plan_sha256') != text_digest(d / 'plan.md')):
            return ['База или план изменились после квитанции']
        if 'documents' in rec:
            for name in ('intent.md', 'readiness.md'):
                saved = rec['documents'][name]
                raw = artifact(d, saved['path']).read_bytes()
                if snapshot_base.digest(raw) != saved['sha256']:
                    return ['Историческая редакция документа изменена']
                if name == 'intent.md' and rec.get('task_profile') != task_profile(raw.decode('utf-8')):
                    return ['Профиль квитанции отличается от закреплённого intent']
                if not historical:
                    current = (d / name).read_bytes()
                    if current != raw and (name != 'readiness.md' or not valid_readiness_amendment(
                            d, n, target.read_bytes(), raw, current)):
                        return ['Intent или readiness изменились после квитанции; требуется новая подготовка']
        if 'tree' in rec:
            load_tree(root, d, n)
        initial_journal = rec.get('journal')
        if not isinstance(initial_journal, dict):
            return ['Нет начальной редакции журнала в квитанции; порядок его создания не доказан']
        archived_journal = artifact(d, initial_journal['path'])
        if (initial_journal['path'] != f'.chunk-{n}-initial-journal.md'
                or not archived_journal.read_bytes().strip()
                or text_digest(archived_journal) != initial_journal.get('sha256')):
            return ['Начальная редакция журнала изменена или пуста']
        if not artifact(d, f'chunk-{n}-journal.md').read_bytes().strip():
            return ['Журнал chunk пуст']
        selected = rec.get('selected_step')
        if selected is not None:
            journal_now = artifact(d, f'chunk-{n}-journal.md').read_text(encoding='utf-8')
            try:
                step_text = plan_step_text(read(d / 'plan.md', ''), selected['number'])
            except (KeyError, TypeError, ValueError):
                return ['Квитанция плана v6 не связана с выбранным шагом']
            if (not isinstance(selected, dict)
                    or selected.get('reason') != 'миграция плана не требуется'
                    or selected.get('text_sha256') != snapshot_base.digest(step_text.encode('utf-8'))
                    or f"Выбранный шаг: {selected['number']}" not in journal_now):
                return ['Квитанция плана v6 не связана с выбранным шагом']
        locator = rec['locator']
        if text_digest(artifact(d, locator['path'])) != locator['sha256']:
            return ['Отчёт locator изменился после квитанции']
        baseline = artifact(d, f'.chunk-{n}-baseline.json')
        if text_digest(baseline) != rec.get('baseline_sha256'):
            return ['Baseline изменился после квитанции']
        supersedes = rec.get('supersedes')
        if supersedes is not None:
            if (not isinstance(supersedes, dict) or not isinstance(supersedes.get('path'), str)
                    or not re.fullmatch('[0-9a-f]{64}', str(supersedes.get('sha256')))):
                return ['Недопустимая ссылка supersedes в квитанции']
            archived = artifact(d, supersedes['path'])
            if snapshot_base.digest(archived.read_bytes()) != supersedes['sha256']:
                return ['Замещённая квитанция изменена: цепочка supersedes нарушена']
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        return [f'Квитанция предусловий не подтверждена: {error}']
    return []


def load_tree(root, d, n, rec=None, folder=None):
    """Прочитай исходные байты chunk по закреплённому manifest."""
    if rec is None:
        rec = json.loads(receipt_path(d, n).read_bytes())
    tree = rec['tree']
    if tree['path'] != f'.chunk-{n}-tree.json':
        raise ValueError('Неверный путь дерева chunk')
    storage = tree.get('storage', 'cycle')
    if storage not in ('cycle', 'project'):
        raise ValueError('Недопустимое хранилище базы chunk')
    blobs = project_blob_store(root) if storage == 'project' else d
    raw = artifact(folder or d, tree['path']).read_bytes()
    if snapshot_base.digest(raw) != tree['sha256']:
        raise ValueError('Manifest базы chunk изменён')
    result = {}
    for name, item in json.loads(raw).items():
        sha, mode = item['sha256'], item['mode']
        snapshot_base.safe_path(root, name, follow=mode != 0o120000)
        if not re.fullmatch('[0-9a-f]{64}', sha) or mode not in (0o644, 0o755, 0o120000, 0o160000):
            raise ValueError('Недопустимая запись базы chunk')
        data = artifact(blobs, sha if storage == 'project' else '.chunk-blobs/' + sha).read_bytes()
        if snapshot_base.digest(data) != sha:
            raise ValueError('Байты базы chunk изменены')
        result[name] = (data, mode)
    return result
