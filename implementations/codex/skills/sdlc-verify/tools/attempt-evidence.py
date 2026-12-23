#!/usr/bin/env python3
"""attempt-evidence: свидетельства попытки chunk'а производит программа, а не агент.

SDLC.md → «Свидетельства производит программа, а не агент»: патч попытки и запись о прогоне
тестов — улики, по которым этап 6 судит этап 5; пока их пишет тот, чью работу они удостоверяют,
вопрос лишь в том, когда их подделают (измерено: «PASS ✓» без единого запуска тестов).

Проверка совместимости (до Chunk):
  python attempt-evidence.py --version
    JSON: tool, version и capabilities. Для snapshot-плана требуются возможности snapshot и prepare.
    Старая копия без этого вызова либо без нужных возможностей несовместима; Git-режим не является fallback.

Режим записи (этап 5, Phase 5 /sdlc-chunk):
  python attempt-evidence.py write <корень> <slug> <n> <k> [--tests-cmd "<команда>"]
                                   [--executor-model <имя>] [--force]
    - `chunk-<n>-attempt-<k>-diff.patch` — итоговый diff после команды тестов, без `.sdlc/**`,
      плюс новые нетракованные файлы; байты патча не трогаются (CR/LF как в дереве), пути не
      экранируются (`core.quotepath=false`) — патч применим `git apply` и на CRLF-репозиториях;
      начальный diff сохраняется до тестов, итоговый отражает файлы, созданные командой тестов;
    - `chunk-<n>-attempt-<k>-tests.txt` — ПОЛНЫЙ вывод команды «Тесты» из набора (или --tests-cmd);
      команда запускается в корне проекта: на Windows пути с `\\` и `.bat`/`.cmd` идут через cmd.exe,
      POSIX-команды — через Git Bash, если он есть. Исходная строка команды, кавычки и код возврата
      сохраняются без переписывания;
    - `chunk-<n>-attempt-<k>-evidence.json` — base_sha, HEAD, sha256 патча и вывода, команда, код
      возврата, улика отсутствующего инструмента, diffstat (в т.ч. удалённые файлы и счёт по
      файлам — вход гейта «Перезапись файла»), модель исполнителя: `--executor-model` (в сессии —
      самоотчёт исполнителя, под раннером — факт рантайма; источник записывается рядом).
    Файлы попытки не перезаписываются: попытка K уже есть — отказ без --force.

Режим готовности (до реализации каждого chunk):
  python attempt-evidence.py prepare <корень> <slug> <n> --locator <отчёт внутри витка>
    До prepare создай журнал chunk. Создаёт .chunk-N-preconditions.json и архив начальной редакции журнала.
    Хэши связывают план, базу, locator, baseline и начальную редакцию журнала.
    Новые scoped-правки до prepare отклоняются; для следующего chunk требуется прежний evidence.
    write сохраняет также отсутствие квитанции, чтобы честное отклонение не потерялось.
    flow-verdict требует квитанцию и её закреплённый хэш; текстовая подпись не доказывает порядок.

Переход непринятого chunk на новую Git-базу:
  python attempt-evidence.py rebase-cycle <корень> <slug> <n> <k> --new-slug <новый slug> --reason <зачем>
                                   [--new-base <sha>]
    Проверяет исходную базу, хэши патча попытки и патча ремонта, ancestry и применимость патчей.
    Исходные receipts, patch и evidence не меняет. Новый цикл получает новую базу и квитанцию
    со связью на исходный цикл. Diff нового цикла содержит только изменения задачи.

Санкционированная переподготовка chunk (правка плана посреди chunk, добавление пути в files_to_touch):
  python attempt-evidence.py prepare <корень> <slug> <n> --locator <отчёт> --amend --owner <кто> --reason <зачем>
    Архивирует прежнюю квитанцию и её редакции в `.sdlc/<slug>/superseded/chunk-N-<sha>/`, фиксирует
    причину и владельца в журнале chunk и выпускает новую квитанцию с полем `supersedes` (путь и хэш
    прежней). Проверки новой подготовки проходят до переноса — неудачная замена не рушит живую квитанцию.
    Машинный вердикт принимает цепочку supersedes и проверяет её целостность; ручного удаления не нужно.

Режим именованного гейта (Verify):
  python attempt-evidence.py run-gate <корень> <slug> <n> <k> --gate <имя из набора> [--layer <слой>]
    Запускает указанную команду этапа 6, сохраняет вывод и квитанцию, связанную с патчем и evidence попытки.
    `preflight ... --gate <имя>` проверяет конфигурацию без запуска и записи квитанции.

Режим базы (этап 5, Phase 2 /sdlc-chunk — перед первой правкой):
  python attempt-evidence.py baseline <корень> <slug> <n>
    Пишет `.chunk-<n>-baseline.json`: {путь → sha256 байтов} для всех изменённых и нетракованных
    файлов дерева (`git status --porcelain`) — единственный формат, который читает gates/scope.py.
    Это хэши, а не снимок исходных байтов. Прежние и текущие правки одного файла не разделяются.
    Для такого файла до правок согласуй отдельную Git-базу либо изолированное рабочее дерево.

Режим снимка рабочего дерева (явный **Вид базы:** snapshot в плане):
  python attempt-evidence.py snapshot <корень> <slug>
    Сохраняет исходные байты до первой правки в base-snapshot, закрепляет SHA-256 manifest в плане.
    Все chunk и попытки используют один снимок. Существующий снимок не заменяется.
    write/verify, scope и base-check проверяют его целость и связь с evidence.
    В snapshot-режиме патч содержит только изменения относительно снимка, включая untracked и binary.
    Игнорируемые untracked, .sdlc и cache/junk исключаются. Symlink и submodule отклоняются.

Режим сравнения попыток (этап 5, Phase 0 — детект отсутствия прогресса):
  python attempt-evidence.py compare <корень> <slug> <n> <k1> <k2>
    JSON: identical, similarity 0..1, changed_files.

Режим сверки (этап 6, Phase 0 /sdlc-verify):
  python attempt-evidence.py verify <корень> <slug> <n> <k>
    Перегенерирует diff тем же способом и сравнивает с патчем попытки и evidence.json;
    JSON: diff_matches_tree, patch_matches_evidence, tests_matches_evidence, tests_match_patch,
    missing_tool, diffstat.
    Код возврата 1, если перегенерированный diff не совпал с патчем (условие `passed=false`).

Старые формы вызова (`<корень> <slug> <n> <k>`, `--verify`, `--compare`) принимаются.
"""

import argparse
import difflib
import json
import os
import re
import sys
from tempfile import NamedTemporaryFile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sdlc_common import (  # noqa: E402
    ARTIFACTS_DIR, diffstat, git_out, git_run, is_junk_path, missing_tool, read, require_base_sha,
    require_tests_cmd, run_shell, sha256, artifact_targets, artifact_observed, gate_context, tests_match_patch,
)
import snapshot_base
import chunk_preconditions
import cycle_rebase
import cycle_transfer
import gate_evidence
from sdlc_common import CARD_PLAN_MARKERS, execution_lock, planned_paths, require_execution_owner, watch_execution_owner
import profile_guard

TOOL = "attempt-evidence.py"
VERSION = 4
CAPABILITIES = ("amend-readiness", "baseline", "compare", "git", "preflight", "prepare", "prepare-amend", "rebase-cycle", "run-gate", "snapshot", "snapshot-git-base", "transfer", "verify", "write")


def write_bytes_text(path: Path, text: str):
    """Записать текст как есть: без перевода \\n → \\r\\n и без потери \\r."""
    with NamedTemporaryFile(dir=path.parent, prefix='.write-', delete=False) as tmp:
        staging = Path(tmp.name)
        tmp.write(text.encode("utf-8", errors="surrogateescape"))
    try:
        staging.replace(path)
    finally:
        staging.unlink(missing_ok=True)


def attempt_lock(directory, n, k):
    """Блокировка ядра освобождается также при аварийном завершении процесса."""
    if not all(re.fullmatch(r'[1-9][0-9]*', str(value)) for value in (n, k)):
        raise ValueError('Недопустимый номер попытки')
    lock = snapshot_base.safe_path(directory, f'.chunk-{n}-attempt-{k}.lock')
    return execution_lock(lock)


def read_bytes_text(path: Path) -> str:
    return path.read_bytes().decode("utf-8", errors="surrogateescape")


def regenerate_diff(root: Path, base_sha: str, canonical=True, d=None) -> str:
    """git diff от базы без .sdlc/** плюс новые нетракованные файлы (как добавленные)."""
    formatting = (['--no-color', '--no-ext-diff', '--no-textconv', '--no-renames', '--src-prefix=a/', '--dst-prefix=b/',
                   '--output-indicator-new=+', '--output-indicator-old=-', '--output-indicator-context= ']
                  if canonical else [])
    rc, diff, err = git_run(["diff", *formatting, base_sha, "--", ".", f":(exclude){ARTIFACTS_DIR}"], root)
    if rc != 0:
        raise SystemExit(f"git diff {base_sha}: код {rc}\n{err}")
    targets = artifact_targets(root, d) if d else []
    observed = set(targets)
    if targets:
        tracked = git_out(['ls-files', '--', ARTIFACTS_DIR], root) or ''
        observed.update(name for name in tracked.splitlines() if artifact_observed(name, targets, d))
        for name in targets:
            parent = (root / name).parent
            if parent.is_dir():
                observed.update(str(path.relative_to(root)).replace('\\', '/') for path in parent.iterdir() if path.is_file())
        observed.update(str(path.relative_to(root)).replace('\\', '/')
                        for path in (root / ARTIFACTS_DIR).rglob('*')
                        if path.is_file() and artifact_observed(str(path.relative_to(root)).replace('\\', '/'), targets, d))
        observed = {name for name in observed if artifact_observed(name, targets, d)}
        for name in sorted(observed):
            snapshot_base.safe_path(root, name)
            rc, extra, err = git_run(['diff', *formatting, base_sha, '--', ':(literal)' + name], root)
            if rc:
                raise ValueError(f'Не удалось построить патч цели: {err}')
            diff += extra
    untracked = git_out(["ls-files", "--others", "--exclude-standard", "--", ".",
                         f":(exclude){ARTIFACTS_DIR}"], root) or ""
    extra_untracked = {name for name in observed if (root / name).is_file()
                       and not (git_out(['ls-files', '--', ':(literal)' + name], root) or '').strip()}
    for path in sorted(p for p in set(untracked.splitlines()) | extra_untracked if p.strip() and not is_junk_path(p)):
        rc, out, err = git_run(["diff", "--no-index", *formatting, "--", "/dev/null", path], root)
        if rc not in (0, 1):
            raise SystemExit(f"git diff --no-index {path}: код {rc}\n{err}")
        diff += out
    return diff


def paths_for(d: Path, n: str, k: str):
    return (d / f"chunk-{n}-attempt-{k}-diff.patch", d / f"chunk-{n}-attempt-{k}-tests.txt",
            d / f"chunk-{n}-attempt-{k}-evidence.json")


def c_v2_state(d):
    """Верни состояние C v2, если виток ведётся по agent-sdlc/state/v2 без плана v1."""
    path = Path(d) / "state.json"
    if not path.is_file() or path.is_symlink():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and data.get("schema_version") == "agent-sdlc/state/v2":
        return data
    return None


def c_v2_revisions(state):
    base = (state.get("baseline") or {}).get("revision")
    head = (state.get("candidate") or {}).get("revision")
    if not all(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value)
               for value in (base, head)):
        raise ValueError("C v2: нужны Git-редакции baseline.revision и candidate.revision")
    return base, head


def c_v2_diff(root, base_sha, cand_sha):
    formatting = ["--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "--src-prefix=a/", "--dst-prefix=b/",
                  "--output-indicator-new=+", "--output-indicator-old=-", "--output-indicator-context= "]
    rc, diff, err = git_run(["diff", *formatting, base_sha, cand_sha, "--", ".", f":(exclude){ARTIFACTS_DIR}"], root)
    if rc != 0:
        raise ValueError(f"C v2 git diff {base_sha}..{cand_sha} код {rc}: {err}")
    return diff


def attempt_base(root, d):
    """Для C v2 база берётся из состояния витка; иначе действует план v1."""
    state = c_v2_state(d)
    if state is None:
        return snapshot_base.load(root, d)
    base, head = c_v2_revisions(state)
    current = (git_out(["rev-parse", "HEAD"], root) or "").strip()
    if current != head:
        raise ValueError(f"C v2: HEAD ({current}) не совпадает с candidate.revision ({head})")
    if git_run(["merge-base", "--is-ancestor", base, head], root)[0]:
        raise ValueError("C v2: baseline.revision не является предком candidate.revision")
    dirty = git_out(["status", "--porcelain", "--untracked-files=all", "--", ".", f":(exclude){ARTIFACTS_DIR}"], root)
    if dirty and dirty.strip():
        raise ValueError("C v2: рабочее дерево вне .sdlc не чистое: " + dirty.strip()[:300])
    return {"kind": "git", "id": base}, None


def write_c_v2_mode(root, d, n, k, tests_cmd, executor_model, force):
    state = c_v2_state(d)
    base_sha, cand_sha = c_v2_revisions(state)
    attempt_base(root, d)
    tests_cmd = tests_cmd or require_tests_cmd(read(root / ARTIFACTS_DIR / "gates.md", ""))
    patch, tests_out, evidence = paths_for(d, n, k)
    chunk_patch = d / f"chunk-{n}-attempt-{k}-chunk.patch"
    if evidence.exists() and not force:
        raise ValueError(f"Попытка {n}/{k} уже записана — используй следующий k или осознанный --force")
    diff = c_v2_diff(root, base_sha, cand_sha)
    write_bytes_text(patch, diff)
    write_bytes_text(chunk_patch, diff)
    rc, output = run_shell(tests_cmd, root, env={**os.environ})
    require_execution_owner()
    post_diff = c_v2_diff(root, base_sha, cand_sha)
    missing = missing_tool(output, tests_cmd, rc)
    diff_sha = sha256(post_diff)
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    record = {
        "tool": TOOL, "version": VERSION, "generated_at": started,
        "slug": d.name, "chunk": int(n), "attempt": int(k),
        "base_sha": base_sha, "head_sha": cand_sha, "base": {"kind": "git", "id": base_sha},
        "preconditions": {"errors": [], "receipt_sha256": None},
        "pre_test_diff_sha256": sha256(diff), "tests_changed_tree": post_diff != diff,
        "diff_sha256": diff_sha, "diff_empty": not post_diff.strip(), "diffstat": diffstat(post_diff),
        "tests_cmd": tests_cmd, "tests_exit": rc, "tests_sha256": sha256(output),
        "tests_last_line": next((ln for ln in reversed(output.splitlines()) if ln.strip()), "")[:200],
        "missing_tool": missing, "executor_model": executor_model or "unknown",
        "executor_model_source": "самоотчёт (--executor-model)" if executor_model else "не записана",
        "chunk_diff": {"path": chunk_patch.name, "sha256": diff_sha, "diffstat": diffstat(post_diff)},
        "c_v2_candidate_revision": cand_sha,
    }
    write_bytes_text(patch, post_diff)
    write_bytes_text(chunk_patch, post_diff)
    write_bytes_text(tests_out, output)
    write_bytes_text(evidence, json.dumps(record, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"diff_empty": record["diff_empty"], "tests_exit": rc, "missing_tool": missing},
                     ensure_ascii=False))
    return 0


def current_diff(root, d, base, snapshot):
    state = c_v2_state(d)
    if state is not None:
        base_sha, cand_sha = c_v2_revisions(state)
        if base.get("id") != base_sha:
            raise ValueError("C v2: база попытки не совпадает с baseline.revision")
        return c_v2_diff(root, base_sha, cand_sha)
    if snapshot is None:
        return regenerate_diff(root, base['id'], d=d)
    return snapshot_base.snapshot_diff(root, snapshot, d=d)


def current_revision(root, d):
    base, snapshot = attempt_base(root, d)
    return base, sha256(current_diff(root, d, base, snapshot))


def record_attempt(d, n, k, record):
    """Заполни только механическую строку. Существующую запись оператора сохраняй."""
    journal = d / f'chunk-{n}-journal.md'
    if (not journal.is_file() or journal.is_symlink()
            or not read(d / 'plan.md', '').startswith(CARD_PLAN_MARKERS)):
        return
    text = journal.read_text(encoding='utf-8')
    table = re.search(r'(?m)^## Попытки[ \t]*\n\s*(?:^\|[^\n]*\|[ \t]*(?:\n|$))+', text)
    if not table:
        return
    lines = table[0].rstrip().splitlines()
    matches = [i for i, line in enumerate(lines) if re.match(rf'^\|\s*{k}\s*\|', line)]
    if matches and '‹дата›' not in lines[matches[-1]]:
        return
    previous = int(k) - 1
    reason = f'verification-report-{n}-attempt-{previous}.md · retry_instruction' if previous else 'первая попытка'
    diff = f'chunk-{n}-attempt-{k}-diff.patch' if previous else 'н/п'
    row = f"| {k} | {record['generated_at'][:10]} | {reason} | {diff} | ещё не проверялась |"
    if matches:
        lines[matches[-1]] = row
    else:
        lines.append(row)
    journal.write_text(text[:table.start()] + '\n'.join(lines) + '\n' + text[table.end():], encoding='utf-8')


def write_mode(root: Path, slug: str, n: str, k: str, tests_cmd, executor_model, force: bool, layer=None, resume=False) -> int:
    d = root / ARTIFACTS_DIR / slug
    if c_v2_state(d) is not None:
        return write_c_v2_mode(root, d, n, k, tests_cmd, executor_model, force)
    branch_errors = chunk_preconditions.branch_errors(root, read(d / 'intent.md', ''), read(d / 'plan.md', ''))
    if branch_errors:
        raise ValueError('; '.join(branch_errors))
    base, snapshot = snapshot_base.load(root, d)
    base_sha = base['id'] if base['kind'] == 'git' else None
    tests_cmd = tests_cmd or require_tests_cmd(read(root / ARTIFACTS_DIR / "gates.md", ""))
    context = gate_context(root, d, tests_cmd, n, k, layer, allow_pending_patch=True)
    patch, tests_out, evidence = paths_for(d, n, k)
    if not force and (evidence.exists() or (not resume and any(p.exists() for p in (patch, tests_out)))):
        print(f"попытка {k} chunk'а {n} уже имеет свидетельства — они не перезаписываются "
              f"(следующая попытка = следующий номер; --force только осознанно)")
        return 1
    receipt = chunk_preconditions.receipt_path(d, n)
    if receipt.exists() or receipt.is_symlink():
        problems = chunk_preconditions.errors(root, d, n)
        if problems:
            print('Предусловия попытки не выполнены: ' + '; '.join(problems), file=sys.stderr)
            return 1
    tracking = None
    import verification_runs
    if verification_runs.policy_declared(d):
        if force:
            raise ValueError('Политика повторной верификации запрещает --force и замену истории')
        tracking = verification_runs.track_source(root, d, n, tests_cmd, layer, context)
    # История всех попыток должна ссылаться на один и тот же вид и идентификатор базы.
    for previous in d.glob('chunk-*-attempt-*-evidence.json'):
        if not re.fullmatch(r'chunk-\d+-attempt-\d+-evidence\.json', previous.name):
            continue
        record = json.loads(read(previous, '{}'))
        previous_base = record.get('base', {'kind': 'git', 'id': record.get('base_sha')})
        if previous_base != base:
            raise ValueError('База отличается от истории попыток; создай новый виток')
    pre_test_diff = current_diff(root, d, base, snapshot)
    chunk_patch = d / f'chunk-{n}-attempt-{k}-chunk.patch'
    pending_record = d / f'chunk-{n}-attempt-{k}-pre-test.json'

    def current_chunk_diff():
        if not chunk_preconditions.receipt_path(d, n).is_file():
            return None
        receipt = json.loads(chunk_preconditions.receipt_path(d, n).read_bytes())
        if 'tree' not in receipt:
            return None
        return snapshot_base.snapshot_diff(root, chunk_preconditions.load_tree(root, d, n),
                                           git_special=base['kind'] == 'git', d=d)

    pre_chunk_diff = current_chunk_diff()
    if chunk_patch.is_symlink():
        raise ValueError('Патч chunk не должен быть ссылкой')
    if chunk_patch.exists() and not (force or resume):
        raise ValueError('Патч chunk уже существует')
    if resume and any(p.exists() for p in (patch, tests_out, chunk_patch)):
        pending = None
        if pending_record.is_file() and not pending_record.is_symlink():
            pending = json.loads(pending_record.read_bytes())
        saved_hash = snapshot_base.digest(patch.read_bytes()) if patch.is_file() else None
        expected_pending = {'version': 1, 'base': base, 'tests_cmd': tests_cmd,
                            'patch_sha256': saved_hash,
                            'chunk_patch_sha256': snapshot_base.digest(chunk_patch.read_bytes())
                            if chunk_patch.is_file() else None}
        patch_matches = patch.is_file() and read_bytes_text(patch) == pre_test_diff
        if not patch_matches and pending != expected_pending:
            raise ValueError('Незавершённая попытка относится к другой редакции патча')
        if chunk_patch.exists():
            chunk_matches = read_bytes_text(chunk_patch) == pre_chunk_diff
            if not chunk_matches and (not isinstance(pending, dict)
                                      or pending.get('chunk_patch_sha256') != snapshot_base.digest(chunk_patch.read_bytes())):
                raise ValueError('Патч chunk отличается от незавершённой попытки')
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    write_bytes_text(patch, pre_test_diff)
    pending = {'version': 1, 'base': base, 'tests_cmd': tests_cmd,
               'patch_sha256': snapshot_base.digest(patch.read_bytes()),
               'chunk_patch_sha256': snapshot_base.digest(chunk_patch.read_bytes())
               if chunk_patch.is_file() else None}
    write_bytes_text(pending_record, json.dumps(pending, ensure_ascii=False, indent=2) + '\n')
    rc, output = run_shell(tests_cmd, root, env={**os.environ, **context})
    require_execution_owner()
    missing = missing_tool(output, tests_cmd, rc)
    diff = current_diff(root, d, base, snapshot)
    chunk_diff = current_chunk_diff()
    write_bytes_text(patch, diff)
    write_bytes_text(tests_out, output)
    last_line = next((ln for ln in reversed(output.splitlines()) if ln.strip()), "")
    record = {
        "tool": TOOL, "version": VERSION, "generated_at": started,
        "slug": slug, "chunk": int(n), "attempt": int(k),
        "base_sha": base_sha, "head_sha": (git_out(["rev-parse", "HEAD"], root) or "").strip(),
        "base": base,
        'preconditions': {'errors': chunk_preconditions.errors(root, d, n),
                          'receipt_sha256': snapshot_base.digest(chunk_preconditions.receipt_path(d, n).read_bytes())
                          if chunk_preconditions.receipt_path(d, n).is_file() else None},
        "pre_test_diff_sha256": sha256(pre_test_diff), "tests_changed_tree": pre_test_diff != diff,
        "diff_sha256": sha256(diff), "diff_empty": not diff.strip(), "diffstat": diffstat(diff),
        "tests_cmd": tests_cmd, "tests_exit": rc, "tests_sha256": sha256(output), 'gate_context': context, 'layer': layer,
        "tests_last_line": last_line[:200], "missing_tool": missing,
        "executor_model": executor_model or "unknown",
        "executor_model_source": "самоотчёт исполнителя (--executor-model)" if executor_model else "не записана",
    }
    if tracking is not None:
        record['candidate_tracking'] = tracking
    if chunk_diff is not None:
        if chunk_patch.is_symlink():
            raise ValueError('Патч chunk не должен быть ссылкой')
        if chunk_patch.exists() and not (force or resume):
            raise ValueError('Патч chunk уже существует')
        write_bytes_text(chunk_patch, chunk_diff)
        record['chunk_diff'] = {'path': chunk_patch.name, 'sha256': sha256(chunk_diff),
                                'diffstat': diffstat(chunk_diff)}
    write_bytes_text(evidence, json.dumps(record, ensure_ascii=False, indent=2) + "\n")
    pending_record.unlink(missing_ok=True)
    record_attempt(d, n, k, record)
    print(json.dumps({key: record[key] for key in ("diff_empty", "diffstat", "tests_exit", "missing_tool")},
                     ensure_ascii=False))
    print(f"записано: {patch.name}, {tests_out.name}, {evidence.name}")
    if record["diff_empty"]:
        print("ВНИМАНИЕ: патч пуст — этап не изменил дерево; молчать об этом нельзя (SDLC.md)")
    if missing:
        print(f"ВНИМАНИЕ: оболочка не нашла инструмент команды тестов — кандидат в blocked_env: {missing}")
    return 0


def workspace_status(root):
    status = git_out(["status", "--porcelain", "--untracked-files=all", "--", ".", f":(exclude){ARTIFACTS_DIR}"], root)
    if status is None:
        raise SystemExit("git status не выполнился — база chunk'а не снята")
    return status


def baseline_mode(root: Path, slug: str, n: str, snapshot_status=None) -> int:
    import hashlib
    d = root / ARTIFACTS_DIR / slug
    # После prepare квитанция пинит sha256 baseline. Повторная съёмка (модель зовёт
    # `baseline` «на всякий случай») перезаписывает файл и ломает pin — be-foundation-r3/r4.
    receipt = d / f".chunk-{n}-preconditions.json"
    if receipt.is_file():
        raise SystemExit(
            f"квитанция {receipt.name} уже есть — baseline после prepare заморожен; "
            "пересъёмка ломает pin («Baseline изменён после подготовки»)"
        )
    status = workspace_status(root) if snapshot_status is None else snapshot_status
    base = {}
    for ln in status.splitlines():
        path = ln[3:].strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        p = root / path
        if p.is_file():
            base[path] = hashlib.sha256(p.read_bytes()).hexdigest()
    target = d / f".chunk-{n}-baseline.json"
    data = (json.dumps(base, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    chunk_preconditions.publish(target, data)
    print(json.dumps({"baseline": target.name, "dirty_files": sorted(base)}, ensure_ascii=False))
    if snapshot_status is None and base:
        print(f"дерево грязное: {len(base)} чужих незакоммиченных файлов — назови их человеку до правок")
    return 0


def normalize_patch(text: str) -> str:
    return "\n".join(ln.rstrip() for ln in text.splitlines()
                     if not ln.startswith(("index ", "similarity index", "@@")))


def compare_mode(root: Path, slug: str, n: str, k1: str, k2: str) -> int:
    d = root / ARTIFACTS_DIR / slug
    p1, p2 = d / f"chunk-{n}-attempt-{k1}-diff.patch", d / f"chunk-{n}-attempt-{k2}-diff.patch"
    for p in (p1, p2):
        if not p.exists():
            print(json.dumps({"error": f"нет {p.name}"}, ensure_ascii=False))
            return 2
    a, b = normalize_patch(read_bytes_text(p1)), normalize_patch(read_bytes_text(p2))
    ratio = difflib.SequenceMatcher(None, a.splitlines(), b.splitlines()).ratio()
    fa, fb = set(diffstat(a)["paths"]), set(diffstat(b)["paths"])
    print(json.dumps({"attempts": [int(k1), int(k2)], "identical": sha256(a) == sha256(b),
                      "similarity": round(ratio, 3), "changed_files": sorted(fa ^ fb),
                      "files_k1": sorted(fa), "files_k2": sorted(fb)}, ensure_ascii=False, indent=2))
    return 0


def verify_mode(root: Path, slug: str, n: str, k: str) -> int:
    d = root / ARTIFACTS_DIR / slug
    base, snapshot = attempt_base(root, d)
    patch, tests_out, evidence = paths_for(d, n, k)
    if not patch.exists():
        print(json.dumps({"error": f"нет {patch.name} — верификация не начинается"}, ensure_ascii=False))
        return 2
    current = current_diff(root, d, base, snapshot)
    patch_text = read_bytes_text(patch)
    patch_hash = sha256(patch_text)
    rec = json.loads(evidence.read_text(encoding="utf-8")) if evidence.exists() else None
    if rec is not None and (not isinstance(rec, dict) or not isinstance(rec.get('preconditions', {}), dict)):
        raise ValueError('Некорректная структура evidence текущей попытки')
    prepare_hash = (rec or {}).get('preconditions', {}).get('receipt_sha256')
    problems = []
    if prepare_hash:
        later_chunks = [int(match.group(1)) for path in d.glob('.chunk-*-preconditions.json')
                        if (match := re.fullmatch(r'\.chunk-(\d+)-preconditions\.json', path.name))]
        latest = max(later_chunks, default=int(n))
        historical = latest > int(n) and not chunk_preconditions.errors(root, d, latest)
        problems = chunk_preconditions.errors(root, d, n, expected_hash=prepare_hash, historical=historical)
    result = {
        "base_matches_evidence": rec is not None and rec.get('base', {'kind': 'git', 'id': rec.get('base_sha')}) == base,
        "base": base,
        "diff_matches_tree": sha256(current) == patch_hash,
        "evidence_present": rec is not None,
        "attempt_matches_evidence": rec is not None and (
            gate_evidence.known_attempt_producer(rec) and rec.get('slug') == slug
            and str(rec.get('chunk')) == str(n) and str(rec.get('attempt')) == str(k)),
        "patch_matches_evidence": rec is not None and rec.get("diff_sha256") == patch_hash,
        "tests_matches_evidence": (rec is not None and tests_out.exists()
                                   and rec.get("tests_sha256") == sha256(read_bytes_text(tests_out))),
        "tests_match_patch": rec is not None and tests_match_patch(rec),
        "missing_tool": rec.get("missing_tool") if rec else None,
        "tests_exit": rec.get("tests_exit") if rec else None,
        "executor_model": rec.get("executor_model") if rec else None,
        "diffstat": diffstat(current),
        "produced_by": (rec or {}).get("tool", "не программой — файлы написал агент, свидетельством не считаются"),
    }
    if problems:
        result['precondition_errors'] = problems
    print(json.dumps(result, ensure_ascii=False, indent=2))
    intact = ('attempt_matches_evidence', 'diff_matches_tree', 'base_matches_evidence', 'patch_matches_evidence',
              'tests_matches_evidence', 'tests_match_patch')
    return 0 if not problems and all(result[key] for key in intact) else 1


def main() -> int:
    argv = sys.argv[1:]
    if argv == ['--version']:
        print(json.dumps({'tool': TOOL, 'version': VERSION, 'capabilities': list(CAPABILITIES)}, ensure_ascii=False))
        return 0
    # старые формы: `--verify …`, `--compare …`, `<root> <slug> <n> <k>` без подкоманды
    if argv and argv[0] == "--verify":
        argv = ["verify"] + argv[1:]
    elif argv and argv[0] == "--compare":
        argv = ["compare"] + argv[1:]
    elif argv and argv[0] not in ("write", "baseline", "snapshot", "prepare", "compare", "verify", "run-gate", "preflight", "amend-readiness", "rebase-cycle", "-h", "--help"):
        argv = ["write"] + argv
    ap = argparse.ArgumentParser(prog=TOOL, description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="mode", required=True)
    w = sub.add_parser("write")
    w.add_argument("root"); w.add_argument("slug"); w.add_argument("n"); w.add_argument("k")
    w.add_argument("--tests-cmd"); w.add_argument("--executor-model"); w.add_argument("--force", action="store_true")
    w.add_argument('--layer')
    w.add_argument('--resume', action='store_true', help='Продолжить прерванную запись для того же патча')
    for mode in ('preflight', 'run-gate'):
        runner = sub.add_parser(mode)
        runner.add_argument('root'); runner.add_argument('slug'); runner.add_argument('n'); runner.add_argument('k')
        selector = runner.add_mutually_exclusive_group(required=True)
        if mode == 'preflight':
            selector.add_argument('--command')
        selector.add_argument('--gate', help='Имя включённого гейта этапа 6 из gates.md')
        runner.add_argument('--layer')
        runner.add_argument('--phase', choices=('chunk', 'verify'), default='verify')
    b = sub.add_parser("baseline")
    b.add_argument("root"); b.add_argument("slug"); b.add_argument("n")
    s = sub.add_parser('snapshot')
    s.add_argument('root'); s.add_argument('slug')
    s.add_argument('--git-base', help='Коммит для исходных версий плановых файлов')
    p = sub.add_parser('prepare')
    p.add_argument('root'); p.add_argument('slug'); p.add_argument('n'); p.add_argument('--locator', required=True)
    p.add_argument('--amend', action='store_true',
                   help='Санкционированная переподготовка chunk: архивирует прежнюю квитанцию и редакции, '
                        'связывает новую через supersedes')
    p.add_argument('--owner', help='Владелец решения о замене квитанции (требуется с --amend)')
    p.add_argument('--reason', help='Причина замены квитанции (требуется с --amend)')
    p.add_argument('--transfer-from', help='Slug исходного витка для переноса в снимок')
    p.add_argument('--source-chunk', type=int, default=None)
    p.add_argument('--source-attempt', type=int, default=None)
    p.add_argument('--new-git-base', help='Git-база, закреплённая в снимке')
    r = sub.add_parser('rebase-cycle', help='Перенеси непринятый chunk на новую Git-базу')
    r.add_argument('root'); r.add_argument('slug'); r.add_argument('n'); r.add_argument('k')
    r.add_argument('--new-slug', required=True)
    r.add_argument('--reason', required=True)
    r.add_argument('--new-base', help='Новая Git-база; по умолчанию текущий HEAD')
    a = sub.add_parser('amend-readiness', help='Запиши одобренную техническую поправку readiness')
    a.add_argument('root'); a.add_argument('slug'); a.add_argument('n', type=int)
    a.add_argument('replacement', type=Path); a.add_argument('--owner', required=True); a.add_argument('--reason', required=True)
    c = sub.add_parser("compare")
    c.add_argument("root"); c.add_argument("slug"); c.add_argument("n"); c.add_argument("k1"); c.add_argument("k2")
    v = sub.add_parser("verify")
    v.add_argument("root"); v.add_argument("slug"); v.add_argument("n"); v.add_argument("k")
    try:
        a = ap.parse_args(argv)
    except SystemExit:
        return 2
    root = Path(os.path.abspath(a.root))
    if a.mode in ('write', 'run-gate') and os.environ.pop('SDLC_CHECK_LEASE', '') == 'stdin':
        watch_execution_owner(sys.stdin.buffer)
    if not re.fullmatch(r'[\w.-]+', a.slug) or a.slug in ('.', '..'):
        raise ValueError('Недопустимый slug')
    snapshot_base.safe_path(root, f'{ARTIFACTS_DIR}/{a.slug}')
    if a.mode == 'amend-readiness':
        if a.n < 1:
            raise ValueError('Недопустимый номер chunk')
        d = snapshot_base.safe_path(root, f'.sdlc/{a.slug}')
        with execution_lock(snapshot_base.safe_path(root, '.sdlc/.gate-run.lock')):
            chunk_preconditions.amend_readiness(root, d, a.n, a.replacement, a.owner, a.reason)
        return 0
    if a.mode in ('preflight', 'run-gate'):
        d = root / ARTIFACTS_DIR / a.slug
        pending = a.mode == 'preflight' and a.phase == 'chunk'
        command = gate_evidence.gate_command(root, a.gate) if a.gate else a.command
        if a.gate:
            context = gate_evidence.configured_context(root, d, a.gate, command, a.n, a.k, a.layer, pending)
        else:
            context = gate_context(root, d, command, a.n, a.k, a.layer, allow_pending_patch=pending)
        if a.mode == 'preflight':
            invocation = profile_guard.resolve_gate_command(command, Path(__file__).parent, root, context) if a.gate else None
            print(json.dumps({'status': 'configured', 'inputs': context,
                              'profile': invocation['source'] if invocation else None}, ensure_ascii=False))
            return 0
        if a.phase != 'verify':
            raise ValueError('Именованный запуск с квитанцией выполняется на Verify')
        with attempt_lock(d, a.n, a.k), execution_lock(snapshot_base.safe_path(root, '.sdlc/.gate-run.lock')):
            rc, output, receipt = gate_evidence.run(root, d, a.n, a.k, a.gate, command, context, a.layer,
                                                   lambda: current_revision(root, d))
        print(f'Квитанция гейта: {receipt.relative_to(d)}', file=sys.stderr)
        print(output.replace('\r\n', '\n'), end='')
        return rc
    if a.mode == 'rebase-cycle':
        profile = profile_guard.before_prepare(Path(__file__).parent, root)
        with execution_lock(snapshot_base.safe_path(root, '.sdlc/.gate-run.lock')):
            receipt = cycle_rebase.rebase_cycle(
                root, a.slug, a.n, a.k, a.new_slug, new_base=a.new_base, reason=a.reason,
                regenerate_diff=regenerate_diff, baseline_mode=baseline_mode, profile=profile)
        print(json.dumps(receipt, ensure_ascii=False))
        return 0
    if a.mode == 'prepare':
        profile = profile_guard.before_prepare(Path(__file__).parent, root)
        d = root / ARTIFACTS_DIR / a.slug
        with execution_lock(snapshot_base.safe_path(root, '.sdlc/.gate-run.lock')):
            base, snapshot = snapshot_base.load(root, d)
            current = regenerate_diff(root, base['id'], canonical=True, d=d) if snapshot is None else snapshot_base.snapshot_diff(root, snapshot, d=d)
            snapshot_status = None
            if snapshot is not None:
                snapshot_status = workspace_status(root)
                print(f'Отличия рабочего дерева от Git HEAD: {len(snapshot_status.splitlines())} путей')
                paths = diffstat(current)['paths']
                print(f'Изменения относительно снимка: {len(paths)} путей' + (': ' + ', '.join(paths) if paths else ''))
            transferred_tree = transfer_metadata = None
            if a.transfer_from:
                if (a.amend or int(a.n) != 1 or a.source_attempt is None or a.source_attempt < 1
                        or (a.source_chunk is not None and a.source_chunk < 1) or not a.new_git_base
                        or not re.fullmatch(r'[\w.-]+', a.transfer_from)
                        or a.transfer_from in ('.', '..', a.slug)):
                    raise ValueError('Перенос требует другой исходный виток, исходную попытку, Git-базу и первый chunk')
                transferred_tree, transfer_metadata = cycle_transfer.prepare_transfer(
                    root, a.transfer_from, a.source_chunk or 1, a.source_attempt, a.slug, 1, a.new_git_base)
            elif any(value is not None for value in (a.source_chunk, a.source_attempt, a.new_git_base)):
                raise ValueError('Параметры исходной попытки требуют --transfer-from')
            receipt = chunk_preconditions.create(root, d, a.n, a.locator, current,
                                                 lambda: baseline_mode(root, a.slug, a.n, snapshot_status),
                                                 profile=profile, amend=a.amend, owner=a.owner, reason=a.reason,
                                                 rebase_tree=transferred_tree, transfer_metadata=transfer_metadata)
        print(json.dumps(receipt, ensure_ascii=False))
        return 0
    if a.mode == 'snapshot':
        d = root / ARTIFACTS_DIR / a.slug
        paths = list(planned_paths(read(d / 'plan.md', ''), root)) if a.git_base else []
        with execution_lock(snapshot_base.safe_path(root, '.sdlc/.gate-run.lock')):
            snapshot_id = snapshot_base.create(root, d, git_base=a.git_base,
                                               planned_paths=[name for name, _ in paths],
                                               new_paths={name for name, op in paths if op == '[new]'})
        print(json.dumps({'kind': 'snapshot', 'id': snapshot_id}))
        return 0
    if a.mode == "write":
        if a.force and a.resume:
            raise ValueError('Выбери один режим записи')
        with attempt_lock(root / ARTIFACTS_DIR / a.slug, a.n, a.k), execution_lock(
                snapshot_base.safe_path(root, '.sdlc/.gate-run.lock')):
            return write_mode(root, a.slug, a.n, a.k, a.tests_cmd, a.executor_model, a.force, a.layer, a.resume)
    if a.mode == "baseline":
        with execution_lock(snapshot_base.safe_path(root, '.sdlc/.gate-run.lock')):
            return baseline_mode(root, a.slug, a.n)
    if a.mode == "compare":
        return compare_mode(root, a.slug, a.n, a.k1, a.k2)
    return verify_mode(root, a.slug, a.n, a.k)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ValueError as error:
        print(json.dumps({'error': str(error)}, ensure_ascii=False))
        sys.exit(1)
