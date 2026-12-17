"""Локальная сверка перед пакетом. Не создаёт цель и не запускает модель."""
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
from contextlib import contextmanager

from ops_trace import epoch, events
from qwen_events import records
from sdlc_common import execution_lock


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def number(value):
    return value if type(value) is int and value >= 0 else None


def live_session(root, session):
    """Ищем строго текущий ID, даже если Qwen запущен до перехода в worktree."""
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', session):
        raise ValueError('Некорректный ID сессии Qwen')
    projects = Path.home() / '.qwen/projects'
    name = session + '.jsonl'
    local = projects / re.sub(r'[^a-zA-Z0-9]', '-', str(root)) / 'chats' / name
    if local.is_file() and not local.is_symlink():
        return local
    matches = [p for p in projects.glob('*/chats/' + name) if p.is_file() and not p.is_symlink()]
    if len(matches) > 1:
        raise ValueError('Журнал неоднозначен, укажите --qwen-session')
    return matches[0] if matches else None


def measure(source, window):
    """Счётчик цели среды и окно запроса независимы. Кеш не вычитаем из бюджета."""
    goal = {}
    session = None
    samples = {}
    goal_time = (-1, -1)
    for index, row in enumerate(records(source)):
        if row.get('sessionId'):
            if session and row['sessionId'] != session:
                raise ValueError('Журнал содержит несколько сессий')
            session = row['sessionId']
        payload = row.get('systemPayload') or {}
        event = payload.get('uiEvent') or {}
        # При переходе между форматами события разных файлов могут чередоваться.
        if row.get('subtype') == 'goal_state':
            stamp = (epoch(row['timestamp']) if row.get('timestamp') else -1, index)
            if stamp >= goal_time:
                goal_time = stamp
                goal = (payload.get('snapshot') or {}).get('goal') or {}
        if event.get('event.name') == 'qwen-code.api_response':
            timestamp = event.get('event.timestamp') or row.get('timestamp')
            stamp = (epoch(timestamp) if timestamp else -1, index)
            key = event['response_id']
            if key not in samples or samples[key][0] <= stamp:
                samples[key] = (stamp, event)
    if not session:
        raise ValueError('Нет идентификатора сессии Qwen')
    sidecar = source.with_suffix('.goal.json')
    if sidecar.exists():
        live = json.loads(sidecar.read_text(encoding='utf-8'))
        if live.get('status') == 'usage_limited':
            goal['status'] = 'usage_limited'
    used = number(goal.get('tokensUsed'))
    limit = number(goal.get('tokenBudget'))
    exhausted = goal.get('status') == 'usage_limited' or (
        limit is not None and used is not None and used >= limit)
    calls = [event for _, event in sorted(samples.values(), key=lambda sample: sample[0])]
    def total(name):
        values = [number(e.get(name)) for e in calls]
        return sum(values) if values and None not in values else None
    inputs, cached, outputs = map(total, ('input_token_count', 'cached_content_token_count', 'output_token_count'))
    fresh = inputs - cached if None not in (inputs, cached) and inputs >= cached else None
    last = calls[-1] if calls else {}
    size = number(last.get('input_token_count'))
    generated = number(last.get('output_token_count'))
    estimate = size + generated if None not in (size, generated) else None
    ratios = [100 * value // maximum for value, maximum in ((used, limit), (estimate, window))
              if value is not None and maximum]
    pct = max(ratios, default=None)
    remaining = max(limit - used, 0) if None not in (limit, used) else None
    risk = remaining < estimate if None not in (remaining, estimate) else None
    return dict(session=digest(session), goal=digest(goal['goalId']) if goal.get('goalId') else None,
                used=used, limit=limit, remaining=remaining, exhausted=exhausted,
                cached=cached, fresh=fresh, output=outputs, requests=len(calls),
                last_request_tokens=estimate, window=window, next_request_at_risk=risk,
                percent=pct, action='owner' if exhausted else 'unknown' if pct is None else
                'transfer' if pct >= 80 else 'checkpoint' if pct >= 70 else 'warn' if pct >= 50 else 'continue')


def git(root, *args):
    return subprocess.check_output(['git', *args], cwd=root, stderr=subprocess.PIPE)


def snapshot(a, path):
    # HEAD не отражает незакоммиченные правки. Согласования в .sdlc могут игнорироваться Git.
    revision = git(a.root, 'rev-parse', 'HEAD').decode().strip()
    tree = hashlib.sha256(git(a.root, 'diff', '--no-ext-diff', '--binary', 'HEAD', '--'))
    tree.update(git(a.root, 'ls-files', '--stage', '-z'))
    names = {a.root / os.fsdecode(n) for n in git(a.root, 'ls-files', '--others',
                                                 '--exclude-standard', '-z').split(b'\0') if n}
    d = a.root / '.sdlc' / a.slug
    approvals = {}
    for folder in (d, a.root / '.sdlc/project'):
        if folder.is_symlink():
            raise ValueError('Контекст витка не должен быть ссылкой')
        names.update(folder.rglob('*'))
    names.add(a.root / '.sdlc/gates.md')
    for item in sorted(names):
        if item.is_symlink():
            checksum = digest(os.readlink(item))
        elif item.is_file():
            checksum = hashlib.sha256(item.read_bytes()).hexdigest()
        else:
            continue
        tree.update(digest([str(item.relative_to(a.root)), item.lstat().st_mode, checksum]).encode())
        if item.parent == d and item.name in ('intent.md', 'plan.md', 'clarification-report.md', 'readiness.md'):
            approvals[item.name] = checksum
    last = None
    for event in events(path):
        if event.get('trace_id') != a.slug or event.get('category') not in ('step', 'batch'):
            continue
        if event['status'] == 'running':
            raise ValueError('Сначала дождитесь выполняемого пакета')
        if event['status'] == 'passed':
            last = {key: event.get(key) for key in ('operation', 'span_id', 'chunk', 'attempt')}
    return dict(head=revision, tree=tree.hexdigest(), artifacts=approvals, last_completed=last)


def save(path, data):
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as tmp:
        json.dump(data, tmp)
    os.replace(tmp.name, path)


@contextmanager
def before_batch(a, trace):
    """Блокировка и привязка вне --output сохраняются при смене каталога отчётов."""
    if a.op == 'doctor':
        yield {}
        return
    runtime_id = os.getenv('QWEN_CODE_SESSION_ID')
    if runtime_id and not a.qwen_session:
        a.qwen_session = live_session(a.root, runtime_id)
    if not a.qwen_session and not a.resume_context and not (a.root / '.git').exists():
        yield {}
        return
    base = a.root / os.fsdecode(git(a.root, 'rev-parse', '--git-path', 'sdlc-budget').strip())
    state = base / digest(a.slug)
    if not a.qwen_session and not state.exists():
        if a.resume_context:
            raise ValueError('Нет сохранённого контекста')
        yield dict(budget=dict(action='unknown', reason='Нет журнала текущей сессии')) if runtime_id else {}
        return
    if not a.qwen_session:
        raise ValueError('Для этого витка требуется журнал текущей сессии Qwen')
    base.mkdir(exist_ok=True, parents=True)
    with execution_lock(state.with_suffix('.lock')):
        prior = json.loads(state.read_text()) if state.exists() else {}
        stats = measure(a.root / a.qwen_session, a.context_limit)
        session = stats['session']
        if runtime_id and session != digest(runtime_id):
            raise ValueError('Журнал не соответствует активной сессии Qwen')
        binding = base / ('session-' + session)
        with execution_lock(binding.with_suffix('.lock')):
            if binding.exists() and binding.read_text() != a.slug:
                raise ValueError('Для другой задачи нужна отдельная сессия')
            binding.write_text(a.slug)
        result = dict(budget=stats)
        changing = prior and session != prior['session']
        if prior.get('goal') and not changing and prior['goal'] != stats['goal']:
            # Смена цели в прежней сессии не обнуляет ограничения предыдущей.
            stats.update(action='owner', goal=prior['goal'])
        if prior.get('blocked') == 'transfer' and not changing and stats['action'] == 'owner':
            prior.update(blocked='owner', goal=stats['goal'])
            save(state, prior)
        if prior.get('blocked') or changing or a.resume_context:
            if not prior.get('checkpoint'):
                yield dict(result, ready=False, reason='Сначала выполните handoff в прежней сессии')
                return
            if a.resume_context != digest(prior):
                yield dict(result, ready=False, checkpoint=prior.get('checkpoint'), resume_context=digest(prior),
                           reason='Требуется передача контекста')
                return
            if not changing or prior['blocked'] == 'owner' and (
                    os.getenv('SDLC_OWNER_RESTART') != digest(prior) or not stats['goal'] or stats['goal'] == prior['goal']):
                raise ValueError('Нужны свежая сессия и отдельное решение владельца для исчерпанной цели')
            check = prior['checkpoint']
            if not check.get('completed') and (a.op, a.chunk, a.attempt) != (check['operation'], check['chunk'], check['attempt']):
                raise ValueError('Сменились операция или попытка')
            if snapshot(a, trace) != check['snapshot']:
                raise ValueError('Изменились дерево, согласования или последний завершённый шаг')
            result['resumed'] = check
        # Накопительный счётчик прежней цели не уменьшается после смены окна.
        # Порог цели действует один раз, заполнение нового окна проверяем всегда.
        same_goal = bool(stats['goal']) and stats['goal'] == prior.get('goal')
        transferred = same_goal and (prior.get('transferred', False)
                                     or changing and prior.get('blocked') == 'transfer')
        window_full = bool(stats['window'] and stats['last_request_tokens'] is not None
                           and 100 * stats['last_request_tokens'] >= 80 * stats['window'])
        if transferred and stats['action'] == 'transfer' and not window_full:
            stats['action'] = 'checkpoint'
        action = stats['action']
        blocked = action in ('owner', 'transfer')
        record = dict(session=session, goal=stats['goal'], transferred=transferred, blocked=action if blocked else None)
        def checkpoint(completed=False):
            record['checkpoint'] = dict(slug=a.slug, completed=completed, operation=a.op, chunk=a.chunk, attempt=a.attempt,
                                        snapshot=snapshot(a, trace))
            result.update(checkpoint=record['checkpoint'], resume_context=digest(record))
            save(state, record)
        if blocked:
            checkpoint()
            yield dict(result, ready=False, reason='Нужна новая сессия' if action == 'transfer'
                       else 'Цель исчерпана. Требуется решение владельца')
            return
        if action == 'checkpoint' or a.op == 'handoff':
            checkpoint()
        else:
            save(state, record)
        completed = False
        try:
            yield result
            completed = True
        finally:
            if action == 'checkpoint' or a.op == 'handoff':
                checkpoint(completed)
