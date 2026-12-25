"""Парная серия Qwen Code. По умолчанию печатает только план без запуска моделей."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'implementations/claude-code/skills/sdlc-verify/tools'))
import ops_trace

FLASH, MAX = 'qwen3.8-flash', 'qwen3.8-max'
ARMS = ('flash', 'batch', 'hybrid')
# Независимые исходные деревья, контракт и граничные примеры. Модель меняет только policy.json.
CASES = {
    'low': (
        {'day': 0, 'night': 0, 'weekend': 7},
        'Цена за час для дня и ночи. Выходные остаются без изменений.',
        'День стоит 3. Ночь вдвое дешевле дня с округлением вверх.',
        [{'day': 3, 'night': 2, 'weekend': 7}]),
    'normal': (
        {'small': 10, 'large': 20, 'cutoff': 20, 'reserve': 5},
        'Плата small до и включая cutoff, затем large. Резерв неизменен.',
        'Начиная с 12 мест берём 16. Для меньшей группы цена на четверть ниже.',
        [{'small': 12, 'large': 16, 'cutoff': 11, 'reserve': 5}]),
    'high': (
        {'cap': 50, 'hold': 0, 'max_order': 10, 'min_order': 2, 'unit': 1},
        'Лимит cap равен резерву hold плюс трём max_order и остатку меньше unit. '
        'Размер заявки кратен unit. Минимум равен одной единице отпуска.',
        'Есть 89 штук. Резерв 15 штук. Отпускаем коробками по 6. '
        'Максимизируй размер каждой из трёх одинаковых заявок. Все поля в штуках.',
        [{'cap': 89, 'hold': 15, 'max_order': 24, 'min_order': 6, 'unit': 6}]),
}
METRICS = ('requests', 'tools', 'fresh', 'cached', 'output', 'generation_ms', 'active_ms',
           'wait_ms', 'wall_ms')
STAGES = ('plan', 'chunk', 'verify')


def dump(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def digest(value):
    return hashlib.sha256(dump(value).encode()).hexdigest()


def matrix():
    for index, (risk, (initial, contract, change, accepted)) in enumerate(CASES.items()):
        tree = {'policy.json': dump(initial), 'contract.txt': contract, 'change.txt': change}
        for repeat in range(3):
            for turn in range(3):
                arm = ARMS[(index + repeat + turn) % 3]
                yield dict(risk=risk, arm=arm, repeat=repeat, source=digest(tree),
                           acceptance=digest([contract, change, accepted]), tree=tree)


def route(case, stage):
    if case['arm'] == 'hybrid' and (stage == 'verify' or stage == 'plan' and case['risk'] == 'high'):
        return MAX
    return FLASH


def gates(case, policy):
    initial, _, _, accepted = CASES[case['risk']]
    scope = isinstance(policy, dict) and policy.keys() == initial.keys()
    build = scope and all(type(value) is int and value >= 0 for value in policy.values())
    return {'scope': scope, 'build': build, 'change': build and policy != initial,
            'acceptance': build and policy in accepted}


def prompt(case, stage, plan, candidate):
    files = case['tree'].copy()
    if stage == 'chunk':
        files['plan.txt'] = plan
    if stage == 'verify':
        files['candidate.json'] = dump(candidate)
    if case['arm'] != 'flash':
        files = {'bundle.json': dump(files)}
    instruction = {
        'plan': 'Составь короткий план с расчётом новых значений. Ответ {"plan":"текст"}.',
        'chunk': 'Верни исправленный policy.json как плоский JSON-объект целых чисел. Без обёртки.',
        'verify': 'Независимо проверь candidate.json относительно policy.json и требований. '
                  'Ответ {"ok":true,"reason":"обоснование"} либо ok=false.',
    }[stage]
    return files, ('Прочти через read_file каждый из этих файлов: ' + ', '.join(files) +
                   '. Не меняй файлы. ' + instruction + ' Верни только JSON без Markdown.')


def read_trace(session, expected, sources, path):
    chats = Path.home() / '.qwen/projects'
    logs = list(chats.glob('*/chats/' + session + '.telemetry.json'))
    if not logs:
        logs = list(chats.glob('*/chats/' + session + '.jsonl'))
    if len(logs) != 1:
        raise ValueError('Нет однозначной телеметрии сессии')
    ops_trace.import_qwen(logs[0], path)
    rows = ops_trace.events(path)
    seen = set()
    for line in logs[0].read_text(encoding='utf-8').splitlines():
        event = json.loads(line).get('systemPayload', {}).get('uiEvent', {})
        if event.get('event.name') == 'qwen-code.tool_call' and event.get('success'):
            if event.get('function_name') == 'read_file':
                file = (path.parent / event['function_args']['file_path']).resolve()
                if file.parent != path.parent.resolve():
                    raise ValueError('Чтение вне снимка')
                seen.add(file.name)
    models = [r for r in rows if r['category'] == 'model']
    if not models or any(r['operation'] != expected for r in models):
        raise ValueError('Не подтверждён маршрут модели')
    return rows, seen == set(sources)


def invoke(case, stage, plan, candidate, seconds):
    session = str(uuid.uuid4())
    files, task = prompt(case, stage, plan, candidate)
    model = route(case, stage)
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        for name, body in files.items():
            (root / name).write_text(body, encoding='utf-8')
        process = subprocess.run(
            ['qwen', '--session-id', session, '--model', model, '--advisor', 'off',
             '--approval-mode', 'plan', '--bare', '--auth-type', 'qwen-subscription',
             '--chat-recording', 'true', '--max-session-turns', '2',
             '--system-prompt', 'Ответь по задаче. Для каждого указанного пути вызови read_file ровно один раз. Все чтения в одном ходе параллельно. Других вызовов не делай, затем выдай JSON.',
             '--max-tool-calls', '8', '--max-wall-time', str(seconds),
             '--output-format', 'text', '-p', task],
            env=dict(os.environ, QWEN_CODE_MAX_OUTPUT_TOKENS='1200'), capture_output=True,
            text=True, encoding='utf-8', errors='replace', cwd=root, stdin=subprocess.DEVNULL, timeout=seconds+5)
        rows, covered = read_trace(session, model, files, root / 'trace.jsonl')
        unchanged = {f.name for f in root.iterdir()} == set(files) | {'trace.jsonl'} and all(
            not (root / k).is_symlink() and (root / k).read_text(encoding='utf-8') == v
            for k, v in files.items())
        try:
            result = json.loads(process.stdout)
        except ValueError:
            result = None
        return result, rows, process.returncode == 0 and covered and unchanged


def measure(rows):
    models = [r for r in rows if r['category'] == 'model']
    fields = ('input_token_count', 'cached_content_token_count', 'output_token_count', 'generation_ms')
    if not models or any(type(r.get(k)) is not int or r[k] < 0 for r in models for k in fields):
        return None
    if any(r['cached_content_token_count'] > r['input_token_count'] for r in models):
        return None
    if any(type(r.get('duration_ms')) is not int or r['duration_ms'] < 0 for r in rows):
        return None
    stats = ops_trace.profile(rows)
    totals = [sum(r[k] for r in models) for k in fields]
    return dict(requests=len(models), tools=sum(r['category'] in ('tool', 'wait', 'human', 'build') for r in rows),
                fresh=totals[0]-totals[1], cached=totals[1], output=totals[2], generation_ms=totals[3],
                active_ms=stats['active_ms'], wait_ms=ops_trace.occupied(
                    [r for r in rows if r['category'] in ('wait', 'human')]), wall_ms=stats['wall_ms'])


def trial(case, call):
    rows, plan, candidate = [], '', None
    checks = {}
    verdict = None
    for stage in STAGES:
        result, events, valid = call(case, stage, plan, candidate, 90)
        rows.extend(events)
        checks[stage] = valid and isinstance(result, dict)
        if stage == 'plan':
            plan = result.get('plan') if checks[stage] else None
            checks[stage] = isinstance(plan, str) and bool(plan.strip())
        elif stage == 'chunk':
            candidate = result
            checks.update(gates(case, candidate))
        else:
            if (checks[stage] and type(result.get('ok')) is bool
                    and isinstance(result.get('reason'), str) and result['reason'].strip()):
                verdict = result['ok']
            checks[stage] = verdict is True
        if not checks[stage]:
            break
    return dict(passed='verify' in checks and all(checks.values()),
                checks=checks, verdict=verdict, metrics=measure(rows))


def aggregate(results):
    groups = []
    for risk in CASES:
        for arm in ARMS:
            samples = [results[(risk, arm, n)] for n in range(3) if (risk, arm, n) in results]
            passed = sum(s['passed'] for s in samples)
            missing = sum(s['metrics'] is None for s in samples)
            complete = passed == 3 and not missing
            observed = [s['metrics'] for s in samples if s['metrics'] is not None]
            medians = {k: statistics.median(s[k] for s in observed) for k in METRICS} if observed else None
            groups.append(dict(risk=risk, arm=arm, attempted=len(samples), passed=passed, comparable=complete,
                               accepted=sum(s['checks'].get('acceptance') is True for s in samples),
                               defects=sum(s['checks'].get('acceptance') is False for s in samples),
                               approved=sum(s['verdict'] is True for s in samples),
                               false_accepts=sum(s['verdict'] is True and not s['checks']['acceptance']
                                                 for s in samples),
                               false_rejects=sum(s['verdict'] is False and s['checks']['acceptance']
                                                 for s in samples),
                               missed_reviews=sum('verify' not in s['checks'] for s in samples),
                               invalid_reviews=sum('verify' in s['checks'] and s['verdict'] is None
                                                   for s in samples),
                               incomplete=missing, medians=medians))
    return dict(comparable=all(g['comparable'] for g in groups), groups=groups)


def usage_by_stage(calls):
    result = {}
    for key, (_, rows, _) in calls.items():
        usage = measure(rows)
        if usage is None:
            raise ValueError('Неполная телеметрия')
        stage = key.split('-')[-1]
        totals = result.setdefault(stage, dict(sessions=0, fresh=0, cached=0, output=0, requests=0,
                                                failed_operations=0))
        totals['sessions'] += 1
        totals['failed_operations'] += sum(row['status'] == 'failed' for row in rows)
        for metric in ('fresh', 'cached', 'output', 'requests'):
            totals[metric] += usage[metric]
    return result


# Qwen Code 0.30.6 вычитает из окна и вход, и резерв выхода (buildSessionConditionNamespace).
# Переменная MAX_OUTPUT_TOKENS не ограничивает весь фактический расход на рассуждения.
CONTEXT = 1_000_000
OUTPUT = 131_072
RESERVE = 2 * CONTEXT


def save(path, state):
    temp = path.with_suffix('.tmp')
    temp.write_text(dump(state), encoding='utf-8')
    temp.replace(path)


def revision():
    sources = [Path(__file__), Path(ops_trace.__file__), Path(ops_trace.qwen_events.__file__)]
    return digest([matrix_plan(), STAGES, RESERVE, FLASH, MAX,
                   [hashlib.sha256(p.read_bytes()).hexdigest() for p in sources]])


def cost(calls):
    return sum(stage['fresh'] + stage['cached'] + stage['output'] for stage in usage_by_stage(calls).values())


def execute(folder, budget, initial=0, call=invoke):
    path = folder / 'state.json'
    protocol = revision()
    if not 0 <= initial <= budget or budget <= 0:
        raise ValueError('Некорректный расход или лимит')
    version = subprocess.check_output(['qwen', '--version'], text=True, encoding='utf-8',
                                      errors='replace', timeout=15).strip() if call is invoke else 'test'
    if version not in ('0.30.6', 'test'):
        raise ValueError('Нужно проверить границы ходов и генерации для новой версии CLI')
    state = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {
        'protocol': protocol, 'version': version, 'initial': initial, 'spent': initial,
        'budget': budget, 'calls': {}, 'proofs': {}}
    if (state['protocol'] != protocol or budget != state['budget'] or state.get('pending')
            or state['version'] != version or state['calls'].keys() != state['proofs'].keys()):
        raise ValueError('Изменился протокол, лимит или остался незавершённый запрос. Нужна сверка.')
    if initial != state['initial'] or state['spent'] != initial + cost(state['calls']):
        raise ValueError('Расход расходится с журналом')
    results = {}

    def guarded(case, stage, plan, candidate, seconds):
        key = '-'.join([case['risk'], case['arm'], str(case['repeat']), stage])
        inputs = [case['source'], case['acceptance'], route(case, stage), prompt(case, stage, plan, candidate)]
        if key in state['calls']:
            if state['proofs'][key] != digest([inputs, state['calls'][key]]):
                raise ValueError('Изменились входы этапа или его результат')
            return state['calls'][key]
        if state['spent'] + RESERVE > budget:
            raise TimeoutError('Недостаточно бюджета для двух ходов')
        state['pending'] = key
        save(path, state)
        result = call(case, stage, plan, candidate, seconds)
        usage = measure(result[1])
        if usage is None or usage['requests'] > 2 or any(
                row['output_token_count'] > OUTPUT or row['input_token_count'] + row['output_token_count'] > CONTEXT
                for row in result[1] if row['category'] == 'model'):
            raise ValueError('Неполная телеметрия или нарушен лимит ходов. Нужна сверка бюджета.')
        state['spent'] += usage['fresh'] + usage['cached'] + usage['output']
        state['calls'][key] = result
        state['proofs'][key] = digest([inputs, result])
        del state['pending']
        save(path, state)
        print(key, state['spent'], file=sys.stderr, flush=True)
        return result

    try:
        for case in matrix():
            results[(case['risk'], case['arm'], case['repeat'])] = trial(case, guarded)
    finally:
        report = aggregate(results)
        report.update(spent=state['spent'], initial=initial, budget=budget, protocol=protocol,
                      stages=usage_by_stage(state['calls']))
        save(folder / 'summary.json', report)
    return report


def matrix_plan():
    return [{k: v for k, v in case.items() if k != 'tree'} for case in matrix()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', type=Path, help='Приватный каталог вне проекта')
    parser.add_argument('--budget', type=int, help='Подтверждённый общий лимит токенов с кешем')
    parser.add_argument('--spent', type=int, default=0, help='Расход до начала серии')
    args = parser.parse_args()
    if args.run is None:
        print(dump(matrix_plan()))
        return
    if not args.budget or args.budget <= 0 or args.spent < 0 or args.run.resolve().is_relative_to(ROOT):
        parser.error('Нужны положительный бюджет и каталог вне проекта')
    args.run.mkdir(mode=0o700, parents=True, exist_ok=True)
    from sdlc_common import execution_lock
    with execution_lock(args.run / 'series.lock'):
        print(dump(execute(args.run, args.budget, args.spent)))


if __name__ == '__main__':
    main()
