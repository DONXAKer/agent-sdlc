"""Локальные измерения. В журнал не попадают аргументы команд и их вывод."""
import collections
import contextlib
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
import uuid

from sdlc_common import execution_lock

HEARTBEAT_SECONDS = 5
_writing = threading.Lock()


def write(path, event):
    path.parent.mkdir(parents=True, exist_ok=True)
    with _writing, path.open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(event, ensure_ascii=False) + '\n')


@contextlib.contextmanager
def span(path, operation, category, **meta):
    start = time.monotonic_ns()
    record = dict(meta, operation=operation, category=category, start_ms=time.time_ns() // 1000000,
                  span_id=uuid.uuid4().hex, status='running', pid=os.getpid())
    # Отдельная блокировка привязана к операции. Повторное использование PID безопасно.
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_name(record['span_id'] + '.lock')
    stopped = threading.Event()
    sample = dict(record, lease=True)

    def heartbeat():
        while not stopped.wait(HEARTBEAT_SECONDS):
            write(path, dict(sample, lower_bound_ms=(time.monotonic_ns() - start) // 1000000))

    try:
        with execution_lock(lock):
            write(path, sample)
            worker = threading.Thread(target=heartbeat, daemon=True)
            worker.start()
            try:
                yield record
                if record['status'] == 'running':
                    record['status'] = 'passed'
            except BaseException as exc:
                record['status'] = 'interrupted' if isinstance(exc, KeyboardInterrupt) else 'failed'
                record['exit_code'] = getattr(exc.__cause__ or exc, 'returncode', 1)
                raise
            finally:
                stopped.set()
                worker.join()
                record.setdefault('exit_code', 0)
                record['duration_ms'] = (time.monotonic_ns() - start) // 1000000
                write(path, record)
    finally:
        # Windows может временно удерживать дескриптор параллельного читателя.
        with contextlib.suppress(OSError):
            lock.unlink()


def operation_status(path, row):
    # Старые записи не доказывают, что процесс с этим PID всё ещё владеет шагом.
    if not row.get('lease') or not re.fullmatch('[0-9a-f]{32}', row['span_id']):
        return 'unconfirmed'
    lock = path.with_name(row['span_id'] + '.lock')
    if not lock.is_file() or lock.is_symlink():
        return 'unconfirmed'
    try:
        with execution_lock(lock):
            return 'interrupted'
    except ValueError:
        return 'running'
    except OSError:
        return 'unconfirmed'


def events(path):
    if not path.exists():
        return []
    last = {}
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                if line.endswith('\n'):
                    raise
                break
            last[row['span_id']] = row
    for row in last.values():
        if row['status'] == 'running':
            row['status'] = operation_status(path, row)
    return sorted(last.values(), key=lambda x: x['start_ms'])


def label(command):
    if 'background-shells/' in command and '.status' in command:
        return 'poll'
    match = re.search(r'\b(attempt-evidence|review-validate|flow-verdict|review_evidence|gates-preflight|runner-lite|sdlc-ops)\.py\b', command)
    if match:
        return match[1]
    if 'gradlew' in command:
        return 'gradle'
    cmd = re.sub(r'^cd [^;&]+(?:&&|;)\s*', '', command.strip()).split()
    if cmd and cmd[0] in 'grep sed cat head tail git ls rg find python3 node npm sleep gh docker curl'.split():
        return cmd[0]
    return 'shell'


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def import_qwen(source, dest):
    """Потоковый импорт. Используем только разрешённые поля телеметрии."""
    names = set('read_file edit write_file grep_search glob agent ask_user_question tool_search task_stop list_agents send_message skill monitor get_goal update_goal'.split())
    agents = {}
    rows = {}
    session = digest(source.stem)
    def put(key, start, duration, operation, category, status='passed', **data):
        rows[key] = dict(trace_id=session, span_id=key, start_ms=max(0, int(start)),
                         duration_ms=max(0, int(duration)), operation=operation,
                         category=category, status=status, **data)

    with source.open(encoding='utf-8') as stream:
        for line in stream:
            try:
                x = json.loads(line)
            except json.JSONDecodeError:
                if line.endswith('\n'):
                    raise
                break
            payload = x.get('systemPayload') or {}
            e = payload.get('uiEvent') or {}
            kind = e.get('event.name')
            if kind not in ('qwen-code.api_response', 'qwen-code.tool_call'):
                if x.get('subtype') == 'chat_compression':
                    info = payload['info']
                    put(digest(x['uuid']), epoch(x['timestamp']), 0, 'compression', 'context',
                        before=info.get('originalTokenCount'), after=info.get('newTokenCount'))
                elif x.get('subtype') == 'goal_state':
                    goal = payload['snapshot']['goal']
                    put(digest(x['uuid']), epoch(x['timestamp']), 0, 'goal', 'budget',
                        used=goal.get('tokensUsed'), budget=goal.get('tokenBudget'))
                continue
            duration = e.get('duration_ms') or 0
            start = epoch(e['event.timestamp']) - duration
            response = digest(e['response_id'])
            if kind == 'qwen-code.api_response':
                model = e.get('model','')
                if not re.fullmatch(r'qwen[\w.-]{1,60}', model):
                    model = 'other'
                put(response, start, duration, model, 'model',
                    'passed' if e.get('status_code') == 200 else 'failed',
                    **{k: e.get(k) for k in ('input_token_count','cached_content_token_count',
                       'output_token_count','ttft_ms','generation_ms')})
                continue
            name = e['function_name']
            args = e.get('function_args') or {}
            command = args.get('command','')
            op = label(command) if name == 'run_shell_command' else name if name in names else 'tool'
            category = {'ask_user_question':'human','poll':'wait','sleep':'wait','gradle':'build'}.get(op,'tool')
            extra = {}
            if op == 'agent':
                role = args.get('subagent_type')
                agents[e['call_id']] = digest(e['call_id'])
                extra['role'] = role if role in ('sdlc-reviewer','sdlc-claims','sdlc-locator','sdlc-methodologist','Explore','general-purpose') else 'unknown'
            path = args.get('file_path','')
            issues = set(re.findall(r'(?:worktrees/|\.sdlc/)issue-(\d{1,9})-', command+' '+path))
            if len(issues)==1:
                extra['issue'] = int(issues.pop())
            if path:
                extra['area'] = 'sdlc' if '.sdlc/' in path else 'project'
            if command or op == 'read_file':
                extra['fingerprint'] = digest(command or path)
            put(digest(e['call_id']), e.get('started_at_ms') or start, duration, op, category,
                'passed' if e.get('success') else 'failed', parent_span_id=response,
                size=e.get('content_length'), **extra)
    folder = source.parent.parent / 'subagents' / source.stem
    for file in folder.glob('agent-*.jsonl'):
        parent = agents.get(file.stem.split('-')[-1])
        if not parent:
            continue
        times = []
        agent_id = digest(file.name)
        with file.open(encoding='utf-8') as stream:
            for line in stream:
                if not line.strip():
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    if line.endswith('\n'):
                        raise
                    break
                times.append(epoch(msg['timestamp']))
                for part in msg.get('message',{}).get('parts',[]):
                    call_id = part.get('functionCall',{}).get('id')
                    call = rows.get(digest(call_id)) if call_id else None
                    if call:
                        call['agent_id'] = agent_id
                        response = rows.get(call.get('parent_span_id'))
                        if response:
                            response['parent_span_id'] = agent_id
        if times:
            put(agent_id, min(times), max(times)-min(times), rows[parent]['role'],
                'agent', 'observed', parent_span_id=parent)
    dest.parent.mkdir(parents=True, exist_ok=True)
    for row in rows.values():
        if 'issue' in row:
            response = rows.get(row.get('parent_span_id'))
            if response and response['category']=='model':
                response.setdefault('issues',[]).append(row['issue'])
    temp = dest.with_name(uuid.uuid4().hex)
    with temp.open('x', encoding='utf-8') as stream:
        for row in sorted(rows.values(), key=lambda r:r['start_ms']):
            stream.write(json.dumps(row) + '\n')
    temp.replace(dest)


def epoch(value):
    return int(datetime.datetime.fromisoformat(value.replace('Z','+00:00')).timestamp()*1000)


def measured(row):
    return row.get('duration_ms', row.get('lower_bound_ms', 0))


def occupied(rows):
    end = total = 0
    for row in sorted(rows, key=lambda x:x['start_ms']):
        left = row['start_ms']
        right = left + measured(row)
        total += max(0, right-max(left,end))
        end = max(right,end)
    return total


def profile(rows):
    groups = collections.defaultdict(list)
    for r in rows:
        groups[r['category']].append(r)
    totals = {k:occupied(v) for k,v in groups.items()}
    active = [r for r in rows if r['category'] not in ('human','wait','agent')]
    end = max((x['start_ms'] + measured(x) for x in rows),default=0)
    incomplete = [r for r in rows if 'duration_ms' not in r]
    return dict(incomplete_count=len(incomplete), times_are_lower_bounds=bool(incomplete),
                counts={k:len(v) for k,v in groups.items()}, occupied_ms=totals,
                wall_ms=end-min((r['start_ms'] for r in rows),default=0),
                covered_ms=occupied(rows), active_ms=occupied(active),
                failed=sum(r['status']=='failed' for r in rows),
                tokens={k:sum(r.get(k) or 0 for r in rows) for k in
                        ('input_token_count','cached_content_token_count','output_token_count')},
                slowest=[r['span_id'] for r in sorted(rows,key=lambda x:-measured(x))[:10]])


def report(rows, folder):
    stats = profile(rows)
    lines = ['# Профиль операций', '', 'Интервалы внутри категории объединены. Категории могут пересекаться.',
             '', '| Категория | Событий | Занято, с |','|---|---:|---:|']
    for k,n in stats['counts'].items():
        partial = any('duration_ms' not in r for r in rows if r['category'] == k)
        ms = stats['occupied_ms'][k]
        value = ('≥ ' if partial else '') + f'{ms/1000:.3f}'
        lines.append(f"| {k} | {n} | {'—' if partial and not ms else value} |")
    if stats['incomplete_count']:
        lines.append(f"\nОпераций без точного времени окончания — {stats['incomplete_count']}. "
                     "Суммы показывают нижнюю границу. Прочерк означает отсутствие замеров.")
    lines += ['', '## Что проверить', '']
    calls = [r for r in rows if r.get('parent_span_id') and r['category'] not in ('agent','step')]
    def suggest(text, hits, threshold):
        if len(hits)>=threshold:
            lines.append(f"- {text} ({len(hits)}). Пример — {hits[0]['span_id']}.")
    suggest('Перейти на уведомления', [r for r in calls if r['operation']=='poll'],6)
    suggest('Проверить формат ревью', [r for r in rows if r['operation']=='review-validate' and r['status']=='failed'],1)
    suggest('Сохранить контекст', [r for r in rows if (r.get('input_token_count') or 0)>700000],1)
    suggest('Сверить бюджет цели', [r for r in rows if r.get('budget') and r['used']>r['budget']],1)
    if occupied([r for r in calls if r.get('area')=='sdlc']) > stats['active_ms']*.2:
        lines.append('- Проверить автоматизацию работы с документами SDLC.')
    for width in (1,4):
        patterns = collections.defaultdict(list)
        for i in range(len(calls)-width+1):
            seq = calls[i:i+width]
            key = seq[0].get('fingerprint') if width==1 else tuple(r['operation'] for r in seq)
            if key:
                patterns[key].append(seq[0])
        for key,hits in sorted(patterns.items(), key=lambda item:-len(item[1]))[:10]:
            suggest('Сверить входы перед повтором '+hits[0]['operation'] if width==1 else
                    'Кандидат на пакет '+' → '.join(key),hits,3 if width==1 else 2)
    folder.mkdir(parents=True,exist_ok=True)
    (folder/'optimization-report.md').write_text('\n'.join(lines)+'\n', encoding='utf-8')
    template = Path(__file__).with_name('ops-report.html').read_text(encoding='utf-8')
    data = json.dumps(rows,ensure_ascii=False).replace('<','\\u003c')
    (folder/'index.html').write_text(template.replace('/*DATA*/',data),encoding='utf-8')
    return stats
