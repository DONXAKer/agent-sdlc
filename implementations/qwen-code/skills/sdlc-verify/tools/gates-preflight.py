#!/usr/bin/env python3
"""gates-preflight: исполним ли набор гейтов в этой среде — ДО того, как потрачена попытка.

SDLC.md → «Набор гейтов проекта»: «Runner-реализация обязана проверять это на старте каждого
этапа». И → этап 6, «Красный из-за окружения»: `blocked_env` — когда инструмента для гейта
класса «Сборка»/«Тесты» в среде нет физически.

Что делает: читает `.sdlc/gates.md`, берёт включённые строки заданного этапа, из колонки
«Чем реализован» — команду в обратных кавычках (проза командой не считается), и проверяет:
  - первое слово исполнимо: в PATH, либо путь от корня проекта (`./gradlew`, `make -C test`);
  - для интерпретаторов (`python`, `python3`, `node`, `bash`, `sh`) — что скрипт-аргумент
    существует: от корня проекта, абсолютно, либо через `~` (эталоны методологии живут в
    `~/.claude/skills/sdlc-verify/tools/`);
  - для Scope и Анти-обхода — что команда объявляет динамический вход `chunk_patch`;
  - объявленные в секции «Предпосылки среды» предпосылки гейта — по факту ОС и окружения
    (демон контейнеров, версия JDK, git-bash, ASCII-путь), без запуска команды гейта.
Ничего не запускает.

  python gates-preflight.py <корень проекта> [--stage "этап 6"] [--json]
       [--available-skill <id>]...
  Для контекстного закрытия долга передай --slug <текущий виток>. Без slug такое закрытие не подтверждается.
Slash-skill `/sdlc-intent` доступен только при явном `--available-skill sdlc-intent`; файлы на диске не учитываются.
Для встроенной роли claims передай `--available-skill sdlc-claims`, только если среда может вызвать её независимо.
Код возврата: 0 — исполнители доступны; 1 — отсутствует инструмент или ошибочна конфигурация;
2 — набора нет. Встроенное ревью регистрирует вызывающая среда флагом --builtin-review.
"""

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sdlc_common import (ARTIFACTS_DIR, command_of, command_tokens, defect_class_catalog,  # noqa: E402
                         enabled_gates, gate_configuration_errors, gate_prerequisites, read)
import gate_evidence  # noqa: E402
import profile_guard  # noqa: E402

INTERPRETERS = {"python", "python3", "py", "node", "bash", "sh"}
BUILTINS = {"true", "false", "echo", "cd", "export", "set", "test"}


def _docker(root: Path):
    if shutil.which("docker") is None:
        return False, "исполнитель «docker» не найден в PATH"
    endpoint = r"\\.\pipe\docker_engine" if os.name == "nt" else "/var/run/docker.sock"
    if not Path(endpoint).exists():
        return False, f"демон контейнеров недоступен: нет {endpoint}"
    return True, ""


def _podman(root: Path):
    if shutil.which("podman") is None:
        return False, "исполнитель «podman» не найден в PATH"
    endpoints = ([r"\\.\pipe\podman-machine"] if os.name == "nt" else
                 ["/run/podman/podman.sock",
                  str(Path(os.environ.get("XDG_RUNTIME_DIR", "")) / "podman" / "podman.sock")])
    if not any(Path(e).exists() for e in endpoints if e):
        return False, "сокет podman не найден: демон/машина не поднята"
    return True, ""


def _git_bash(root: Path):
    if os.name == "nt":
        for candidate in (Path(r"C:\Program Files\Git\bin\bash.exe"),
                          Path(r"C:\Program Files (x86)\Git\bin\bash.exe")):
            if candidate.exists():
                return True, ""
        return False, r"git-bash не найден: нет C:\Program Files\Git\bin\bash.exe"
    if shutil.which("bash") is None:
        return False, "«bash» не найден в PATH"
    return True, ""


def _ascii_path(root: Path):
    if not str(root).isascii():
        return False, f"путь проекта содержит не-ASCII символы: {root}"
    return True, ""


def _jdk(version: str):
    def check(root: Path):
        candidates = []
        home = os.environ.get("JAVA_HOME")
        if home:
            candidates.append(Path(home))
        java = shutil.which("java")
        if java:
            candidates.append(Path(java).resolve().parent.parent)
        for candidate in candidates:
            release = candidate / "release"
            if release.is_file():
                match = re.search(r'JAVA_VERSION="(\d+)', read(release, ""))
                if match and match.group(1) == version:
                    return True, ""
        return False, (f"JDK {version} не подтверждён: JAVA_HOME или каталог «java» "
                       f'не содержит release с JAVA_VERSION="{version}"')
    return check


PREREQUISITE_CHECKS = {
    "docker": _docker, "podman": _podman, "git-bash": _git_bash,
    "ascii-path": _ascii_path, "jdk-17": _jdk("17"), "jdk-21": _jdk("21"),
}


def path_exists(token: str, root: Path) -> bool:
    p = Path(token.replace("\\", "/")).expanduser()
    if not p.is_absolute():
        p = root / p
    return p.exists() or Path(str(p) + ".bat").exists() or Path(str(p) + ".cmd").exists()


def executable(token: str, root: Path) -> bool:
    if not token:
        return False
    if token in BUILTINS:
        return True
    if token.startswith(("./", ".\\", "/", "~")) or "/" in token or "\\" in token:
        return path_exists(token, root)
    return shutil.which(token) is not None


def script_of(parts: list):
    """Для интерпретатора — путь скрипта (первый аргумент не с `-`), иначе None."""
    tok = parts[0] if parts else ""
    if tok.replace("\\", "/").split("/")[-1].split(".")[0] not in INTERPRETERS:
        return None
    for p in parts[1:]:
        if p.startswith("-"):
            if p in ("-m", "-c"):
                return None  # модуль/строка кода — файла нет
            continue
        return p
    return None


def preflight(root: Path, stage: str = "этап 6", builtin_review=False, slug=None, available_skills=None):
    available_skills = set(available_skills or ())
    gates = root / ARTIFACTS_DIR / "gates.md"
    if not gates.exists():
        return None
    text = read(gates, "")
    problems = gate_configuration_errors(text, root=root, slug=slug)
    problems.extend(("Классы дефектов проекта", error) for error in defect_class_catalog(text)['errors'])
    prerequisites, prereq_errors = gate_prerequisites(text)
    problems.extend(("Предпосылки среды", error) for error in prereq_errors)
    rows = [{"gate": name, "command": None, "status": "invalid-command", "detail": detail}
            for name, detail in problems]
    for name, _, how in enabled_gates(text, stage):
        for prereq in prerequisites.get(name, []):
            check = PREREQUISITE_CHECKS.get(prereq)
            if check is None:
                continue
            ok_pr, detail_pr = check(root)
            if not ok_pr:
                rows.append({"gate": name, "command": None, "token": prereq, "status": "missing",
                             "detail": f"предпосылка «{prereq}» не подтверждена: {detail_pr}"})
        cmd = command_of(how)
        if cmd is None:
            if name == "Ревью независимым агентом" and builtin_review:
                rows.append({"gate": name, "command": None, "status": "ok",
                             "detail": "Зарегистрирован встроенный исполнитель независимого ревью"})
                continue
            rows.append({"gate": name, "command": None, "status": "no-command",
                         "detail": "команды в обратных кавычках нет — при прогоне даст ⏭ «исполнить нечем», "
                                   "если нет встроенной реализации"})
            continue
        try:
            context_root = root / ARTIFACTS_DIR / (slug or 'preflight')
            inputs = gate_evidence.configured_context(root, context_root, name, cmd, 1, 1, 'preflight', pending=True)
            invocation = profile_guard.resolve_gate_command(cmd, Path(__file__).parent, root, inputs)
            if invocation:
                rows.append({'gate': name, 'command': cmd, 'token': invocation['source']['path'],
                             'status': 'ok', 'detail': 'Helper найден в проверенном manifest профиля'})
                continue
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as error:
            rows.append({"gate": name, "command": cmd, "status": "invalid-command", "detail": str(error)})
            continue
        try:
            parts = command_tokens(cmd)
        except ValueError as error:
            rows.append({"gate": name, "command": cmd, "status": "invalid-command", "detail": str(error)})
            continue
        tok = parts[0] if parts else ""
        builtin_claims = (parts == ['sdlc-claims'] and name == 'Независимый вывод claims вторым агентом')
        if builtin_claims or re.fullmatch(r'/[A-Za-z0-9][A-Za-z0-9_-]*', tok):
            skill = tok.removeprefix('/')
            registered = skill in available_skills
            cli = builtin_claims and not registered and executable(tok, root)
            ok = registered or cli
            kind = 'роль' if builtin_claims else 'slash-skill'
            detail = (f'Зарегистрирован исполнитель «{skill}»' if registered else
                      f'Найден CLI «{skill}»' if cli else
                      f'{kind} «{skill}» не зарегистрирован вызывающей средой; '
                      f'при фактической доступности передай --available-skill {skill}')
            rows.append({"gate": name, "command": cmd, "token": tok,
                         "status": "ok" if ok else "missing", "detail": detail})
            continue
        ok = executable(tok, root)
        detail = "" if ok else f"«{tok}» не найден: ни в PATH, ни как путь от корня проекта"
        script = script_of(parts) if ok else None
        if script and not path_exists(script, root):
            ok, detail = False, f"скрипт «{script}» не найден: ни от корня проекта, ни по абсолютному пути, ни через ~"
        rows.append({"gate": name, "command": cmd, "token": tok, "status": "ok" if ok else "missing",
                     "detail": detail})
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(prog="gates-preflight.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root"); ap.add_argument("--stage", default="этап 6"); ap.add_argument("--json", action="store_true")
    ap.add_argument("--builtin-review", action="store_true",
                    help="Вызывающая среда зарегистрировала доступного независимого агента ревью")
    ap.add_argument('--available-skill', action='append', default=[], metavar='ID',
                    help='Подтверди доступный slash-skill или роль sdlc-claims. Повторяй для каждого ID')
    ap.add_argument('--slug', help='Текущий виток для проверки области закрытия долга')
    try:
        a = ap.parse_args()
    except SystemExit:
        return 2
    root = Path(a.root).resolve()
    rows = preflight(root, a.stage, a.builtin_review, a.slug, a.available_skill)
    if rows is None:
        print(f"нет {root / ARTIFACTS_DIR / 'gates.md'} — набор не собран, виток не стартует")
        return 2
    missing = [r for r in rows if r["status"] == "missing"]
    invalid = [r for r in rows if r["status"] in ("no-command", "invalid-command")]
    if a.json:
        print(json.dumps({"stage": a.stage, "rows": rows, "blocked_env": bool(missing),
                          "configuration_error": bool(invalid)}, ensure_ascii=False, indent=2))
        return 1 if missing or invalid else 0
    print(f"# Preflight набора гейтов ({a.stage}): {root}\n")
    for r in rows:
        glyph = {"ok": "✅", "missing": "❌", "no-command": "⚠", "invalid-command": "❌"}[r["status"]]
        print(f"- {glyph} {r['gate']}: `{r['command']}`" if r["command"] else f"- {glyph} {r['gate']}: {r['detail']}")
        if r["status"] in ("missing", "invalid-command"):
            print(f"    {r['detail']}")
    if any(r['gate'] == 'Ревью независимым агентом' and r['status'] == 'no-command' for r in invalid):
        print('Если доступен независимый агент ревью, повтори запуск с флагом --builtin-review.', file=sys.stderr)
    if missing:
        print("\nСреды для гейта физически нет — это `blocked_env` ДО попытки, не после (SDLC.md → этап 6).")
        print("Строка долга набора (заводится один раз на проект, не на каждый виток):")
        for r in missing:
            print(f"| {r['gate']}: нет «{r['token']}» в среде исполнения | этап 6 | "
                  f"‹кто и чем закрывает: ставит инструмент / собирает образ› | ‹дата› | ‹имя› |")
        return 1
    if invalid:
        print("\nОшибка конфигурации: укажи допустимую команду или зарегистрируй встроенное ревью.")
        return 1
    print("\nВсе команды включённых гейтов исполнимы в этой среде.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
