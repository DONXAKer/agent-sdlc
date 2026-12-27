#!/usr/bin/env bash
# Единственная команда установки скиллов и агентов Agent-SDLC в глобальный ~/.claude.
# Семантика честной синхронизации (одна на README, CLAUDE.md и e2e-раннер):
#   - расходящиеся глобальные версии СНАЧАЛА бэкапятся в ~/.claude/sdlc-backup-<время>/;
#   - sdlc-* скиллы заменяются целиком, агенты sdlc-*.md и hooks sdlc-*.py — так же (симлинки
#     заменяются, а не перезаписываются сквозь);
#   - СИРОТЫ (sdlc-* сущности, которых больше нет в репо, включая файлы-тёзки скиллов)
#     детектятся, бэкапятся и удаляются;
#   - кэш-мусор игнорируется при сверке и вычищается из установки при каждом запуске.
# Ничего, кроме sdlc-*, не трогается. `--check` — только сверить, exit 1 при расхождении.
set -euo pipefail

IMPL="$(cd "$(dirname "$0")/implementations/claude-code" && pwd)"
SKILLS_DST="$HOME/.claude/skills"
AGENTS_DST="$HOME/.claude/agents"
HOOKS_DST="$HOME/.claude/hooks"
# Единый список кэш-мусора живёт в junk-names.sh: сверка (-x) и зачистка (find) строятся
# из него циклами — расширение списка расширяет обе автоматически
source "$(cd "$(dirname "$0")" && pwd)/junk-names.sh"
DIFF=(diff -rq)
for j in "${JUNK_DIRS[@]}" "${JUNK_FILES[@]}"; do DIFF+=(-x "$j"); done

cleanup_junk() {
  # выполняется при каждом запуске (и при no-op): мусор не должен жить в установке.
  # без -delete: он включает -depth и ломает -prune. Симлинки не чистим насквозь —
  # цель симлинка (например, рабочее дерево репо) не наша установка
  for d in "$SKILLS_DST/"sdlc-*/; do
    [ -e "$d" ] || continue
    [ -L "${d%/}" ] && continue
    for j in "${JUNK_DIRS[@]}"; do
      find "$d" -name "$j" -type d -prune -exec rm -rf {} + 2>/dev/null || true
    done
    for j in "${JUNK_FILES[@]}"; do
      find "$d" -name "$j" -type f -exec rm -f {} + 2>/dev/null || true
    done
  done
}

# --- один проход детекта: списки расходящихся и сирот -------------------------------------------
stale_skills=(); stale_agents=(); orphan_skills=(); orphan_agents=(); stale_hooks=(); orphan_hooks=()
for src in "$IMPL/skills/"sdlc-*/; do
  [ -e "$src" ] || continue
  name=$(basename "$src")
  # симлинк diff-«равен» своей цели, но копией не является: честная синхронизация
  # заменяет его настоящей копией, а не оставляет жить сквозь diff
  if [ -L "$SKILLS_DST/$name" ]; then stale_skills+=("$name"); continue; fi
  "${DIFF[@]}" "${src%/}" "$SKILLS_DST/$name" >/dev/null 2>&1 || stale_skills+=("$name")
done
for src in "$IMPL/agents/"sdlc-*.md; do
  [ -e "$src" ] || continue
  name=$(basename "$src")
  if [ -L "$AGENTS_DST/$name" ]; then stale_agents+=("$name"); continue; fi
  diff -q "$src" "$AGENTS_DST/$name" >/dev/null 2>&1 || stale_agents+=("$name")
done
for src in "$IMPL/hooks/"sdlc-*.py; do
  [ -e "$src" ] || continue
  name=$(basename "$src")
  if [ -L "$HOOKS_DST/$name" ]; then stale_hooks+=("$name"); continue; fi
  diff -q "$src" "$HOOKS_DST/$name" >/dev/null 2>&1 || stale_hooks+=("$name")
done
for dst in "$HOOKS_DST/"sdlc-*.py; do
  [ -e "$dst" ] || continue
  name=$(basename "$dst")
  [ -f "$IMPL/hooks/$name" ] || orphan_hooks+=("$name")
done
for dst in "$SKILLS_DST/"sdlc-*; do   # без слэша: ловим и файлы-тёзки скиллов
  [ -e "$dst" ] || continue
  name=$(basename "$dst")
  if [ ! -d "$dst" ] || [ ! -d "$IMPL/skills/$name" ]; then
    orphan_skills+=("$name")          # файл-аномалия или сущность, удалённая из репо
  fi
done
for dst in "$AGENTS_DST/"sdlc-*.md; do
  [ -e "$dst" ] || continue
  name=$(basename "$dst")
  [ -f "$IMPL/agents/$name" ] || orphan_agents+=("$name")
done

total=$(( ${#stale_skills[@]} + ${#stale_agents[@]} + ${#orphan_skills[@]} + ${#orphan_agents[@]} + ${#stale_hooks[@]} + ${#orphan_hooks[@]} ))
orphans="${orphan_skills[*]:-}${orphan_skills[*]:+ }${orphan_agents[*]:-}${orphan_agents[*]:+ }${orphan_hooks[*]:-}"

# Не откатывай установленный proof_cycle.py C v2.2 комплектом без contractVersion 2.2.
PYBIN=python3
command -v python3 >/dev/null 2>&1 || PYBIN=python
"$PYBIN" - "$SKILLS_DST/sdlc-verify/tools/proof_cycle.py" "$IMPL/skills/sdlc-verify/tools/proof_cycle.py" <<'PY'
import sys
from pathlib import Path

def contract(path):
    file = Path(path)
    if not file.is_file():
        return None
    for line in file.read_text(encoding='utf-8', errors='replace').splitlines():
        if line.startswith('CURRENT_CONTRACT = '):
            return line.split('=', 1)[1].strip().strip('"').strip("'")
    return '2.0'

def version_key(version):
    if version is None:
        return None
    try:
        return tuple(int(part) for part in version.split('.'))
    except ValueError:
        return None

installed, incoming = contract(sys.argv[1]), contract(sys.argv[2])
if installed and (version_key(installed) is None or version_key(incoming) is None or version_key(incoming) < version_key(installed)):
    sys.stderr.write(
        'Установлен proof_cycle.py C v' + installed + ', а входящий комплект имеет версию '
        + (incoming or 'без номера') + '. Обновление остановлено, чтобы не понизить контракт.\n'
    )
    raise SystemExit(2)
PY

if [ "${1:-}" = "--check" ]; then
  if [ "$total" -eq 0 ]; then echo "глобальные sdlc-* совпадают с репозиторием"; exit 0; fi
  [ -z "$orphans" ] || echo "сироты (нет в репо): $orphans"
  echo "глобальные sdlc-* разошлись с репозиторием"
  exit 1
fi

if [ "$total" -eq 0 ]; then
  cleanup_junk
  echo "глобальные sdlc-* совпадают с репозиторием — установка не требуется"
  exit 0
fi

BK="$HOME/.claude/sdlc-backup-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$SKILLS_DST" "$AGENTS_DST" "$HOOKS_DST"
backed=0
# скиллы: бэкап расходящихся и сирот, затем удаление целиком (симлинки и файлы-тёзки — тоже)
for name in "${stale_skills[@]:-}" "${orphan_skills[@]:-}"; do
  [ -n "$name" ] && [ -e "$SKILLS_DST/$name" ] || continue
  mkdir -p "$BK/skills"; cp -R "$SKILLS_DST/$name" "$BK/skills/"; backed=1
  rm -rf "$SKILLS_DST/$name"
done
# агенты: симметрично — бэкап и удаление (rm перед cp: симлинк заменяется, не пишется сквозь)
for name in "${stale_agents[@]:-}" "${orphan_agents[@]:-}"; do
  [ -n "$name" ] && [ -e "$AGENTS_DST/$name" ] || continue
  mkdir -p "$BK/agents"; cp "$AGENTS_DST/$name" "$BK/agents/"; backed=1
  rm -f "$AGENTS_DST/$name"
done
# hooks: та же семантика, что у агентов
for name in "${stale_hooks[@]:-}" "${orphan_hooks[@]:-}"; do
  [ -n "$name" ] && [ -e "$HOOKS_DST/$name" ] || continue
  mkdir -p "$BK/hooks"; cp "$HOOKS_DST/$name" "$BK/hooks/"; backed=1
  rm -f "$HOOKS_DST/$name"
done
# установка точечно, с guard'ами от пустых глобов (репо без агентов не рвёт скрипт)
for src in "$IMPL/skills/"sdlc-*/; do
  [ -e "$src" ] || continue
  cp -R "${src%/}" "$SKILLS_DST/"
done
for src in "$IMPL/agents/"sdlc-*.md; do
  [ -e "$src" ] || continue
  cp "$src" "$AGENTS_DST/"
done
for src in "$IMPL/hooks/"sdlc-*.py; do
  [ -e "$src" ] || continue
  cp "$src" "$HOOKS_DST/"
done
cleanup_junk
echo "установлено: скиллы, агенты и hooks sdlc-* из $IMPL (hook подключается в settings.json — см. README реализации)"
[ -z "$orphans" ] || echo "удалены сироты: $orphans"
[ "$backed" -eq 1 ] && echo "бэкап прежних глобальных версий: $BK" || true
