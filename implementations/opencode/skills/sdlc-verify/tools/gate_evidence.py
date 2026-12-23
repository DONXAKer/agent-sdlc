"""Исполнение и сверка именованного гейта Verify для конкретной попытки."""

import json
import os
import re
import shlex
import sys
import tempfile
import time
import uuid
from pathlib import Path

import snapshot_base
from sdlc_common import (ARTIFACTS_DIR, MANDATORY_GATES, command_of, enabled_gates, gate_context, read,
                         require_execution_owner, _run_process, run_shell)
import profile_guard

PATCH_GATES = {'Scope: файлы вне плана', 'Анти-обход тест-гейта'}
OTHER_RESULTS = (set(MANDATORY_GATES) - PATCH_GATES) | {'Сверка отчёта с набором'}
# Часы файловой системы и процесса могут округлять время по-разному.
REPORT_CLOCK_TOLERANCE_NS = 1_000_000_000


def needs_receipt(name, command):
    return name in PATCH_GATES or (bool(command) and name not in OTHER_RESULTS)


def gate_command(root, name):
    gates = read(root / ARTIFACTS_DIR / 'gates.md', '')
    commands = [command_of(how) for gate, _, how in enabled_gates(gates, 'этап 6') if gate == name]
    if len(commands) != 1 or not commands[0]:
        raise ValueError(f'Гейт «{name}»: нужна одна включённая команда этапа 6 из gates.md')
    return commands[0]


def configured_context(root, d, name, command, n, k, layer, pending=False):
    if not all(re.fullmatch(r'[1-9][0-9]*', str(value)) for value in (n, k)):
        raise ValueError('Недопустимый номер chunk или попытки')
    if re.search(r'chunk-\d+-attempt-\d+-.*?\.patch', command, re.IGNORECASE):
        raise ValueError(f'Гейт «{name}»: убери фиксированный путь к патчу попытки')
    inputs = gate_context(root, d, command, n, k, layer, allow_pending_patch=pending)
    if name in PATCH_GATES:
        patch = d / f'chunk-{n}-attempt-{k}-chunk.patch'
        if str(patch) not in inputs.values():
            raise ValueError(f'Гейт «{name}»: объяви вход chunk_patch текущей попытки в gate-context.json и убери фиксированный путь')
    return inputs


def input_hashes(d, n, k, context):
    patch_inputs = (d / f'chunk-{n}-attempt-{k}-diff.patch', d / f'chunk-{n}-attempt-{k}-chunk.patch')
    result = {}
    for name, value in sorted(context.items()):
        path = Path(value)
        if path in patch_inputs and path.is_symlink():
            raise ValueError(f'Вход {name} не может быть символической ссылкой')
        raw = path.read_bytes() if path in patch_inputs else str(value).encode('utf-8')
        result[name] = snapshot_base.digest(raw)
    return result


def known_attempt_producer(record):
    """Сохраняй происхождение попытки при передаче между Runner и терминалом."""
    if record.get('tool') == 'attempt-evidence.py':
        return True
    return (record.get('tool') == 'sdlc-runner' and type(record.get('version')) is int
            and record['version'] == 2 and type(record.get('chunk')) is int
            and type(record.get('attempt')) is int
            and type(record.get('tests_changed_tree')) is bool
            and all(isinstance(record.get(key), str) and re.fullmatch('[a-f0-9]{64}', record[key])
                    for key in ('diff_sha256', 'pre_test_diff_sha256', 'tests_sha256')))


def identity(d, n, k, name, command, context=None, invocation=None):
    prefix = f'chunk-{n}-attempt-{k}'
    patch = snapshot_base.safe_path(d, prefix + '-diff.patch')
    evidence = snapshot_base.safe_path(d, prefix + '-evidence.json')
    if any(not path.is_file() or path.is_symlink() for path in (patch, evidence)):
        raise ValueError('Патч и evidence попытки отсутствуют либо не являются обычными файлами')
    patch_hash = snapshot_base.digest(patch.read_bytes())
    raw = evidence.read_bytes()
    source = json.loads(raw)
    if (not isinstance(source, dict) or not known_attempt_producer(source)
            or source.get('slug') != d.name or source.get('chunk') != n or source.get('attempt') != k
            or source.get('diff_sha256') != patch_hash):
        raise ValueError('Патч и evidence не подтверждают текущую попытку')
    state = d / 'state.json'
    if state.is_file() and not state.is_symlink():
        data = json.loads(state.read_bytes())
        if (isinstance(data, dict) and data.get('schema_version') == 'agent-sdlc/state/v2'
                and (not source.get('head_sha') or source['head_sha'] != data.get('candidate', {}).get('revision'))):
            raise ValueError('Квитанция относится к другой редакции кандидата')
    base = source.get('base', {'kind': 'git', 'id': source.get('base_sha')})
    result = {'version': 2, 'tool': 'attempt-evidence.py run-gate', 'slug': d.name, 'base': base,
              'chunk': n, 'attempt': k, 'gate': name, 'command': command,
              'patch_sha256': patch_hash, 'evidence_sha256': snapshot_base.digest(raw),
              'input_sha256': input_hashes(d, n, k, context or {})}
    if invocation:
        result['profile'] = {key: invocation['source'][key] for key in ('profile_root', 'manifest_sha256', 'version')}
        result['command_source'] = {key: invocation['source'][key] for key in ('path', 'resolved_path')}
    if name in PATCH_GATES:
        chunk_patch = snapshot_base.safe_path(d, prefix + '-chunk.patch')
        chunk_diff = source.get('chunk_diff')
        if (not chunk_patch.is_file() or chunk_patch.is_symlink() or not isinstance(chunk_diff, dict)
                or chunk_diff.get('path') != chunk_patch.name):
            raise ValueError('Chunk patch отсутствует или не связан с evidence')
        chunk_hash = snapshot_base.digest(chunk_patch.read_bytes())
        if chunk_diff.get('sha256') != chunk_hash:
            raise ValueError('SHA-256 chunk patch не совпадает с evidence')
        result['chunk_patch_sha256'] = chunk_hash
    return result


def directory(d, n, k, name):
    slug = snapshot_base.digest(name.encode('utf-8'))
    relative = f'.chunk-{n}-gate-runs/attempt-{k}/{slug}'
    path = snapshot_base.safe_path(d, relative)
    if any(parent.is_symlink() for parent in (path, path.parent, path.parent.parent)):
        raise ValueError('Каталог квитанций гейта не может быть ссылкой')
    return path


def portable_context(d, n, k, inputs):
    patches = {d / f'chunk-{n}-attempt-{k}-diff.patch',
               d / f'chunk-{n}-attempt-{k}-chunk.patch'}
    return {key: Path(value).name if Path(value) in patches else value for key, value in inputs.items()}


def test_results_policy(root, name, command):
    """Прочитай объявление свежих результатов для конкретной команды тестов."""
    path = root / ARTIFACTS_DIR / 'test-results.json'
    if name != 'Тесты' or not path.exists():
        return None
    policy = json.loads(path.read_bytes())
    if (not isinstance(policy, dict) or policy.get('version') != 1 or policy.get('command') != command
            or not isinstance(policy.get('directory'), str) or not isinstance(policy.get('suffix'), str)
            or not re.fullmatch(r'\.[A-Za-z0-9]+', policy['suffix'])
            or type(policy.get('minimum_results')) is not int or policy['minimum_results'] < 1):
        raise ValueError('Недопустимая политика свежести .sdlc/test-results.json')
    snapshot_base.safe_path(root, policy['directory'])
    return policy


def result_files(root, policy):
    directory = snapshot_base.safe_path(root, policy['directory'])
    return {path.relative_to(directory).as_posix(): path.stat().st_mtime_ns
            for path in directory.rglob('*' + policy['suffix'])
            if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(directory.resolve())}


def posix_gate_command(command):
    """На не-Windows исполняет объявленную форму `py -3 "<windows path>/tools/..."` через активный Python и tools/."""
    if os.name == "nt":
        return command
    out = command.strip()
    if out.startswith("py -3 "):
        out = shlex.quote(sys.executable) + " " + out[len("py -3 "):]
    elif out.startswith("py "):
        out = shlex.quote(sys.executable) + " " + out[len("py "):]
    local_tools = str(Path(__file__).resolve().parent)
    out = re.sub(r"[A-Za-z]:/[^\"']*?/sdlc-verify/tools/", local_tools + "/", out)
    return out


def run(root, d, n, k, name, command, context, layer, current_revision):
    n, k = int(n), int(k)
    invocation = profile_guard.resolve_gate_command(command, Path(__file__).parent, root, context)
    record = identity(d, n, k, name, command, context, invocation)
    revision = record['base'], record['patch_sha256']
    if current_revision() != revision:
        raise ValueError(f'Гейт «{name}»: рабочее дерево отличается от патча текущей попытки')
    target = directory(d, n, k, name)
    target.mkdir(parents=True, exist_ok=True)
    policy = test_results_policy(root, name, command)
    before = result_files(root, policy) if policy else {}
    started_at = time.time_ns()
    started = time.monotonic_ns()
    if invocation:
        code, output = _run_process(invocation['argv'], root, env={**os.environ, **context})
    else:
        resolved = posix_gate_command(command)
        code, output = run_shell(resolved, root, env={**os.environ, **context})
        if resolved != command:
            output = ('executed command: ' + resolved + '\n') + output
    finished_at = time.time_ns()
    duration_ms = (time.monotonic_ns() - started) // 1_000_000
    if identity(d, n, k, name, command, context, invocation) != record:
        raise ValueError(f'Гейт «{name}» изменил патч или evidence попытки')
    if current_revision() != revision:
        raise ValueError(f'Гейт «{name}» изменил рабочее дерево; квитанция не выпущена')
    record['duration_ms'] = duration_ms
    record['session_id'] = os.environ.get('SDLC_CHECK_SESSION') or uuid.uuid4().hex
    record['pid'] = os.getpid()
    if policy:
        fresh = sorted(path for path, stamp in result_files(root, policy).items()
                       if started_at - REPORT_CLOCK_TOLERANCE_NS <= stamp <= finished_at + REPORT_CLOCK_TOLERANCE_NS
                       and before.get(path) != stamp)
        record['test_results'] = {'policy': policy, 'fresh': fresh}
        if len(fresh) < policy['minimum_results']:
            code = code or 1
            output += '\nНедостаточно свежих файлов результатов тестов.\n'
    raw = output.encode('utf-8', errors='surrogateescape')
    record.update(exit_code=code, output_sha256=snapshot_base.digest(raw), layer=layer,
                  context=portable_context(d, n, k, context))
    with tempfile.TemporaryDirectory(dir=target, prefix='.run-') as tmp:
        staging = Path(tmp)
        (staging / 'output.txt').write_bytes(raw)
        (staging / 'receipt.json').write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        published = target / f'run-{time.time_ns():020d}-{staging.name.removeprefix(".run-")}'
        require_execution_owner()
        staging.rename(published)
    return code, output, published / 'receipt.json'


def read_run(root, d, n, k, name):
    command = gate_command(root, name)
    runs = sorted(directory(d, n, k, name).glob('run-*'))
    if not runs:
        raise ValueError('нет квитанции запуска команды')
    latest = runs[-1]
    receipt, output = latest / 'receipt.json', latest / 'output.txt'
    if any(path.is_symlink() for path in (latest, receipt, output)):
        raise ValueError('квитанция и вывод команды должны быть обычными файлами')
    data = json.loads(receipt.read_bytes())
    raw = output.read_bytes()
    if not isinstance(data, dict):
        raise ValueError('Ожидался JSON-объект квитанции')
    context = configured_context(root, d, name, command, n, k, data.get('layer'))
    invocation = profile_guard.resolve_gate_command(command, Path(__file__).parent, root, context)
    expected = identity(d, n, k, name, command, context, invocation)
    if invocation is None and 'input_sha256' not in data and data.get('version') == 1:
        expected.pop('input_sha256')
        expected['version'] = 1
    if any(data.get(key) != value for key, value in expected.items()):
        raise ValueError('квитанция относится к другому гейту, команде или патчу попытки')
    if data.get('context') != portable_context(d, n, k, context):
        raise ValueError('Входы команды отличаются от зафиксированных при запуске')
    if type(data.get('exit_code')) is not int:
        raise ValueError(f'код выхода команды: {data.get("exit_code")!r}')
    if data.get('output_sha256') != snapshot_base.digest(raw):
        raise ValueError('SHA-256 вывода команды не совпадает')
    policy = test_results_policy(root, name, command)
    if policy and data['exit_code'] == 0:
        results = data.get('test_results')
        if not isinstance(results, dict) or results.get('policy') != policy:
            raise ValueError('Нет свидетельства по действующей политике свежести тестов')
        fresh = results.get('fresh')
        if (not isinstance(fresh, list) or any(not isinstance(path, str) for path in fresh)
                or len(set(fresh)) < policy['minimum_results']):
            raise ValueError('Недостаточно свежих файлов результатов тестов')
    last = raw.rstrip().rsplit(b'\n', 1)[-1]
    try:
        result = json.loads(last)
    except (ValueError, UnicodeError):
        result = None
    if isinstance(result, dict) and 'gate' in result:
        if result['gate'] != name:
            raise ValueError('имя гейта в выводе отличается от имени в наборе')
        expected = {0: 'pass', 1: 'fail', 3: 'skip'}.get(data['exit_code'])
        if expected is None or result.get('status') != expected:
            raise ValueError('статус гейт-скрипта расходится с кодом выхода')
        if not isinstance(result.get('detail'), str) or not result['detail'].strip():
            raise ValueError('нет описания результата гейта')
        if not isinstance(result.get('evidence'), list) or not all(isinstance(item, str) for item in result['evidence']):
            raise ValueError('ожидался список свидетельств гейта')
        if 'missing_tool' not in result or (result['missing_tool'] is not None
                and (expected != 'skip' or not isinstance(result['missing_tool'], str) or not result['missing_tool'].strip())):
            raise ValueError('некорректное поле missing_tool в результате гейта')
    return receipt, data, result


def errors(root, d, n, k, name):
    try:
        _, data, _ = read_run(root, d, n, k, name)
        if data['exit_code'] != 0:
            raise ValueError(f'код выхода команды: {data["exit_code"]!r}')
    except (OSError, TypeError, ValueError) as error:
        return [f'Гейт «{name}», chunk {n}, попытка {k}: {error}']
    return []
