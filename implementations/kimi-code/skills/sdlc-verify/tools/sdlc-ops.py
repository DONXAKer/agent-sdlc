"""Пакетные операции и профиль. Все пути проекта отсчитываются от --root."""
import argparse
import contextlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

import batch_ops
import ops_budget
import ops_trace as trace

OPS = 'doctor context inspect prepare check review-pack review-validate retry-context verdict handoff status profile import-qwen'.split()
ROLES = ['sdlc-'+r for r in ('claims','reviewer','locator','methodologist')]


def git(root, *args):
    return subprocess.check_output(['git', *args], cwd=root, text=True, encoding='utf-8',
                                   errors='replace', stderr=subprocess.PIPE).strip()


def options():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('op', choices=OPS)
    p.add_argument('--root', type=Path, default=Path.cwd())
    p.add_argument('--slug', required=True)
    p.add_argument('--output', type=Path, help='Каталог телеметрии конкретного витка')
    p.add_argument('--source', type=Path, help='Журнал Qwen, манифест пакета или ответ ревьюера')
    p.add_argument('--chunk', type=int, default=1)
    p.add_argument('--attempt', type=int, default=1)
    p.add_argument('--after', action='append', default=[], metavar='SPAN_ID',
                   help='Завершённый предшественник в той же попытке. Повторите для каждой ветви.')
    p.add_argument('--request-id', help='ID запроса модели. В журнале сохраняется только хеш.')
    p.add_argument('--available-role', action='append', default=[])
    p.add_argument('--require-tool', action='append', default=[], metavar='NAME',
                   help='Дополнительная обязательная программа из PATH')
    p.add_argument('--available-skill', action='append', default=[])
    p.add_argument('--locator')
    p.add_argument('--layer')
    p.add_argument('--executor-model')
    p.add_argument('--resume-gates', action='store_true')
    p.add_argument('--builtin-review', action='store_true')
    p.add_argument('--json', action='store_true', help='Все операции уже возвращают JSON')
    p.add_argument('--qwen-session', type=Path, default=os.getenv('SDLC_QWEN_SESSION'))
    p.add_argument('--context-limit', type=int, default=os.getenv('SDLC_CONTEXT_LIMIT'))
    p.add_argument('--resume-context', help='Код передачи из предыдущего ответа')
    a = p.parse_args()
    if a.context_limit is not None and a.context_limit < 1:
        p.error('Нужен положительный размер окна контекста')
    a.root = a.root.resolve()
    if not re.fullmatch(r'[\w-][\w.-]*',a.slug) or min(a.chunk,a.attempt)<1:
        p.error('Недопустимый адрес попытки')
    if a.op in ('import-qwen','review-validate','review-pack') and not a.source:
        p.error('Требуется --source')
    if a.op=='prepare' and not a.locator or a.op=='check' and not a.executor_model:
        p.error('Для prepare нужен --locator, для check нужен --executor-model')
    if a.source:
        a.source = a.root / a.source
    if a.output:
        a.output = a.root / a.output
    elif a.op == 'doctor' and not shutil.which('git'):
        # Без Git нельзя надёжно выбрать игнорируемое место для отчёта.
        return a
    else:
        ignored = subprocess.run(['git','check-ignore','-q','out/sdlc-ops/trace.jsonl'],
                                 cwd=a.root,stderr=subprocess.DEVNULL).returncode == 0
        base = 'out/sdlc-ops' if ignored else git(a.root,'rev-parse','--git-path','sdlc-ops')
        a.output = a.root/base/a.slug
    return a


@contextlib.contextmanager
def capture(path):
    # Дочерние процессы наследуют дескрипторы. Их полный вывод остаётся локально.
    sys.stdout.flush()
    sys.stderr.flush()
    with path.open('xb') as log:
        out, err = os.dup(1), os.dup(2)
        try:
            os.chmod(path,0o600)
            os.dup2(log.fileno(),1)
            os.dup2(log.fileno(),2)
            yield
        finally:
            sys.stdout.flush()
            sys.stderr.flush()
            os.dup2(out,1)
            os.dup2(err,2)
            os.close(out)
            os.close(err)


def inspect(a,d):
    result = {'head':git(a.root,'rev-parse','HEAD'),
              'changes':git(a.root,'status','--porcelain').splitlines()[:80],
              'artifacts':sorted(p.name for p in d.glob('*.md'))}
    warnings = []
    file = ''
    for line in git(a.root,'diff','HEAD','--unified=0').splitlines():
        if line.startswith('+++ '):
            file = line[6:]
        elif 'test' in file.lower() and re.search(r'(?i)^(?:\+.*(?:due_at|update\s+\w+\s+set|@disabled|\.skip\()|-.*assert)',line):
            warnings.append(file)
    result['tests_to_review'] = sorted(set(warnings))
    return result


def doctor(a):
    roles = Path(__file__).resolve().parents[3] / 'agents'
    missing = sorted(set(ROLES) - set(a.available_role))
    required = {'git', *a.require_tool}
    tools = {name: bool(shutil.which(name)) for name in sorted(required | {'node','java','docker','qwen'})}
    absent = sorted(name for name in required if not tools[name])
    # Используем тот же контракт предпосылок, что при подготовке попытки.
    preflight = 'not_configured'
    blocked = []
    if (a.root / '.sdlc/gates.md').is_file():
        cmd = [sys.executable, str(Path(__file__).with_name('gates-preflight.py')),
               str(a.root), '--slug', a.slug, '--json']
        if a.builtin_review or 'sdlc-reviewer' in a.available_role:
            cmd.append('--builtin-review')
        for skill in a.available_skill:
            cmd.extend(['--available-skill', skill])
        result = subprocess.run(cmd, cwd=a.root, capture_output=True, encoding='utf-8')
        preflight = 'blocked' if result.returncode else 'passed'
        if result.stdout.lstrip().startswith('{'):
            blocked = [r['gate'] for r in json.loads(result.stdout)['rows']
                       if r['status'] in ('missing','invalid-command','no-command','drift')]
    return dict(python=sys.version.split()[0], tools=tools, required_tools=sorted(required),
                optional_tools=sorted(set(tools)-required), missing_tools=absent,
                role_files=[k for k in ROLES if list(roles.glob(k+'.*'))],
                missing_runtime_roles=missing, preflight=preflight, blocked_gates=blocked,
                ready=not missing and not absent and preflight!='blocked')


def execute(a, d, path, parent, meta):
    op = a.op
    cycle = [str(a.root),a.slug]
    attempt = [*cycle,str(a.chunk),str(a.attempt)]
    steps = []
    previous = []
    def run(script,*args):
        nonlocal previous
        name = script.removesuffix('.py')
        if script=='attempt-evidence.py':
            name = args[0]
            if '--gate' in args:
                gate = args[args.index('--gate')+1]
                name += '.' + (gate if gate in ('Сборка','Тесты') else trace.digest(gate))
        with trace.span(path,name,'step',parent_span_id=parent,depends_on=previous,**meta) as step:
            log = a.output/(step['span_id']+'.log')
            steps.append({'operation':name,'log':str(log),'span_id':step['span_id']})
            try:
                with capture(log):
                    batch_ops.run(script,*args,cwd=a.root)
            except subprocess.CalledProcessError as exc:
                comparison = next((s['log'] for s in steps if s['operation'] == 'base-check'), None)
                hint = f', сравнение с базой {comparison}' if comparison and comparison != str(log) else ''
                raise ValueError(f'Ошибка шага {name}, код {exc.returncode}, журнал {log}{hint}') from exc
        previous = [step['span_id']]
    if op=='doctor':
        return doctor(a)
    if op in ('inspect','context','retry-context','handoff'):
        result = inspect(a,d)
        if op=='context':
            files = [a.root/'.sdlc/project/index.md',a.root/'tools/sdlc/context.md',d/'intent.md']
        elif op=='retry-context':
            files = [d/f'chunk-{a.chunk}-attempt-{a.attempt}-review.md',d/f'verification-report-{a.chunk}-attempt-{a.attempt}.md']
        else:
            files = []
        result['context'] = {str(f.relative_to(a.root)):f.read_text(encoding='utf-8') for f in files if f.is_file() and not f.is_symlink()}
        if op=='handoff':
            (a.output/'checkpoint.json').write_text(json.dumps(dict(meta,**result),ensure_ascii=False,indent=2),encoding='utf-8')
        return result
    if op=='review-pack':
        run('attempt-evidence.py','verify',*attempt)
        run('review_evidence.py',*attempt,str(a.source))
        run('review_evidence.py','--context',*attempt)
    else:
        argv = ['review' if op=='review-validate' else op,*cycle]
        if op!='verdict':
            argv += [str(a.chunk)]
        if op=='prepare':
            argv += ['--locator',a.locator]
            if a.builtin_review:
                argv += ['--builtin-review']
            for name in a.available_skill:
                argv += ['--available-skill',name]
        if op=='check':
            argv += [str(a.attempt),'--executor-model',a.executor_model]
            if a.layer:
                argv += ['--layer',a.layer]
            if a.resume_gates:
                argv += ['--resume-gates']
        if op=='review-validate':
            argv += [str(a.attempt),str(a.source)]
        try:
            batch_ops.main(argv,run)
        except SystemExit as exc:
            if exc.code:
                raise ValueError('Не выполнены предусловия пакета') from exc
    return dict(steps=steps)


def main():
    a = options()
    if a.output is None:
        return dict(status='blocked', **doctor(a))
    path = a.output/'trace.jsonl'
    d = a.root/'.sdlc'/a.slug
    if d.resolve()!=d:
        raise ValueError('Недопустимая ссылка на каталог витка')
    if a.op=='import-qwen':
        if path.exists() and any(row['trace_id']!=trace.digest(a.source.stem) for row in trace.events(path)):
            raise ValueError('Выберите отдельный каталог для импорта')
        trace.import_qwen(a.source,path)
    if a.op in ('profile','import-qwen','status'):
        rows = trace.events(path)
        if a.op=='status':
            return dict(running=[dict(r,elapsed_ms=time.time_ns()//1000000-r['start_ms'])
                                 for r in rows if r['status']=='running'],last=rows[-3:])
        return trace.report(rows,a.output)
    meta = dict(trace_id=a.slug,chunk=a.chunk,attempt=a.attempt,
                stage={'context':'explore','prepare':'chunk','handoff':'handoff'}.get(a.op,'verify'))
    if a.op in ('inspect','context','retry-context','handoff'):
        meta['stage'] = {'inspect':'explore','context':'explore','retry-context':'chunk','handoff':'handoff'}[a.op]
    if a.op=='doctor':
        meta['stage']='preflight'
    if a.request_id:
        meta['request_id'] = trace.digest(a.request_id)
    if a.after:
        completed = {r['span_id'] for r in trace.events(path)
                     if trace.scope(r) == trace.scope(meta) and r['category'] != 'step'
                     and r['status'] == 'passed' and r.get('duration_ms') is not None}
        if set(a.after) - completed:
            raise ValueError('Зависимость не завершилась успешно или не принадлежит попытке')
    with ops_budget.before_batch(a, path) as guard:
        if guard.get('ready') is False:
            return dict(status='blocked', **guard)
        with trace.span(path,a.op,'batch',depends_on=a.after,**meta) as parent:
            result = execute(a,d,path,parent['span_id'],meta)
            if result.get('ready') is False:
                parent.update(status='blocked', exit_code=2)
        if a.op=='handoff':
            result['profile'] = trace.report(trace.events(path),a.output)
    result.update(guard)
    return dict(status=parent['status'],span_id=parent['span_id'],duration_ms=parent['duration_ms'],trace=str(path),**result)


if __name__=='__main__':
    try:
        result = main()
        print(json.dumps(result,ensure_ascii=False))
        if result.get('ready') is False:
            sys.exit(2)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(json.dumps(dict(status='failed',error=str(exc)),ensure_ascii=False))
        sys.exit(getattr(exc,'returncode',1))
