"""Контракт вывода эталонных гейт-скриптов Agent-SDLC; разбор артефактов — в ../sdlc_common.py.

Контракт (SDLC.md → «Набор гейтов проекта», «Контракт гейт-скрипта»):
  - последняя строка stdout — JSON одной строкой:
      {"gate": "<имя дословно из набора>", "status": "pass"|"fail"|"skip",
       "evidence": ["<путь:строка / hunk / имя теста>", …], "detail": "<одна фраза>",
       "missing_tool": null | "<что отсутствует в среде>"}
  - статус считается по АРТЕФАКТУ прогона, не по коду возврата чужой команды; отказ инструмента
    среды — "skip" с "missing_tool", никогда "pass";
  - код возврата: 0 — pass, 1 — fail, 3 — skip (исполнить нечем), 2 — неверный вызов;
  - отсутствующий или пустой обязательный вход (патч попытки, виток, её артефакт) — неверный
    вызов (код 2) с явным сообщением и ожидаемым путём, никогда `pass`: сбой вызова не
    доказательство отсутствия нарушений.
"""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sdlc_common import (  # noqa: E402,F401  — реэкспорт для гейт-скриптов
    ARTIFACTS_DIR, PLACEHOLDER, claims_in, diffstat, files_to_touch, git_out, git_run,
    is_test_or_config_path, is_test_path, patch_files, patch_hunks, read, sha256,
)

EXIT = {"pass": 0, "fail": 1, "skip": 3}
JAVA_JUNIT_TEST = re.compile(
    r"^\s*@(?:(?:org\.junit\.(?:jupiter\.api\.)?)?Test"
    r"|(?:org\.junit\.jupiter\.api\.)?(?:RepeatedTest|TestFactory|TestTemplate)"
    r"|(?:org\.junit\.jupiter\.params\.)?ParameterizedTest)(?![\w$.])"
)


def read_required(path: Path, gate: str, what: str):
    """Обязательный вход гейта. Отсутствие или пустота — ошибка использования (код 2), не pass.

    Возвращает текст входа либо None; вызывающий гейт при None обязан вернуть 2.
    «Вход есть и нарушений нет» и «входа нет» — разные исходы: сбой вызова (неверная
    переменная окружения, опечатка в пути, ещё не записанный патч) не зелёный гейт.
    """
    if not path.is_file():
        print(f"❌ {gate}: {what} не найден — {path}")
        print(f"Ошибка использования: ожидается существующий непустой {what} по пути {path}; "
              "отсутствующий вход не подтверждает отсутствие нарушений")
        return None
    text = read(path, "")
    if not text.strip():
        print(f"❌ {gate}: {what} пуст — {path}")
        print(f"Ошибка использования: пустой {what} не подтверждает отсутствие нарушений; "
              f"ожидается непустой вход по пути {path}")
        return None
    return text


def v2_state(root: Path, slug: str):
    """Верни состояние C v2 или None, если виток ведётся Markdown-артефактами v1."""
    path = root / ARTIFACTS_DIR / slug / "state.json"
    if not path.is_file() or path.is_symlink():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and data.get("schema_version") == "agent-sdlc/state/v2":
        return data
    return None


def confirmed_unchanged_v2(root: Path, state: dict) -> bool:
    """Явно подтверждённый unchanged-режим C v2: пустые paths, ревизия базы, чистое дерево."""
    candidate = state.get("candidate") or {}
    baseline = state.get("baseline") or {}
    if candidate.get("paths") != []:
        return False
    revision = candidate.get("revision")
    if not revision or revision != baseline.get("revision"):
        return False
    head = git_out(["rev-parse", "--verify", "HEAD"], root)
    if not head:
        return False
    if isinstance(revision, str) and re.fullmatch(r"[a-fA-F0-9]{40}|[a-fA-F0-9]{64}", revision):
        if len(revision) == len(head.strip()):
            if head.strip() != revision.lower():
                return False
        elif len(revision) == 64:
            from proof_cycle import revision_of, snapshot_files
            if revision_of(snapshot_files(root)) != revision.lower():
                return False
        else:
            return False
    else:
        return False
    status = git_out(["status", "--porcelain"], root)
    if status is None:
        return False
    dirty = [line for line in status.splitlines() if line[3:] and not line[3:].startswith(ARTIFACTS_DIR + "/")]
    return not dirty


def require_cycle(root: Path, slug: str, gate: str, artifact: str):
    """Виток и её обязательный артефакт должны существовать: иначе это ошибка вызова, не pass."""
    cycle = root / ARTIFACTS_DIR / slug
    if not cycle.is_dir():
        print(f"❌ {gate}: виток «{slug}» не найден — {cycle}")
        print(f"Ошибка использования: ожидается каталог витка {cycle}")
        return None
    path = cycle / artifact
    if not path.is_file():
        print(f"❌ {gate}: {artifact} витка «{slug}» не найден — {path}")
        print(f"Ошибка использования: ожидается существующий {artifact} по пути {path}")
        return None
    return path


def emit(gate: str, status: str, evidence, detail: str, missing_tool=None) -> int:
    """Печатает человекочитаемый итог и последней строкой — JSON контракта; возвращает код."""
    glyph = {"pass": "✅", "fail": "❌", "skip": "⏭"}[status]
    print(f"{glyph} {gate}: {detail}")
    for e in evidence:
        print(f"  - {e}")
    print(json.dumps({"gate": gate, "status": status, "evidence": list(evidence),
                      "detail": detail, "missing_tool": missing_tool}, ensure_ascii=False))
    return EXIT[status]
