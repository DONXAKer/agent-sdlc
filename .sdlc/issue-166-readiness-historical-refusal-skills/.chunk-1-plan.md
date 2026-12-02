<!-- sdlc-template: plan v6 -->
# План: issue-166-readiness-historical-refusal-skills

- **Требования (SHA-256):** `116679c96d686d93eae78296a0d6643ece1f2cd34c3e7ceee923f267ae41b580`
- **Задача:** `intent.md` (issue-166-readiness-historical-refusal-skills)
- **Вход:** отчёт разведки да · отчёт по вопросам — шага не было · полный контур
- **База:** `a58762f8931afc40cb9b91b57bd7128d37564854`
- **Вид базы:** git
- **Одобрение:** одобрен владельцем по прямому разрешению «баги методологии заводи задачами … и исправляй их» · 2026-12-02

## Подход

Считать готовность второго прогона предусловием подготовки плана. Сохранить результат первого прогона как историческую диагностику.
Добавить три регрессии и синхронизировать все установочные комплекты через штатный генератор.

## Шаги

### Шаг 1 — проверять последний readiness-прогон

- файл: `implementations/claude-code/skills/sdlc-verify/tools/sdlc_common.py` (существующий)
- символ: `preparation_checks`
- действие: требовать готовность только от прогона 2
- закрывает: claim-1, claim-2, claim-3
- проверка: `python -m unittest test.test_issue_regressions` из корня · все три сценария проходят
- контракт: отказ прогона 1 сохраняется, но не блокирует план после успешного прогона 2
- зависит от: нет
- факты человека: исходный контракт issue #166

### Шаг 2 — закрепить readiness-переходы регрессиями

- файл: `test/test_issue_regressions.py` (существующий)
- символ: `test_claim_1_claim_2_claim_3_preparation_keeps_early_readiness_refusal_but_requires_second_run`
- действие: покрыть ранний отказ, поздний отказ и отсутствие второго прогона
- закрывает: claim-1, claim-2, claim-3
- проверка: `python -m unittest test.test_issue_regressions` из корня · ранний отказ сохраняется, поздние случаи блокируют prepare
- контракт: тестовые объявления содержат claim-ID для механической сверки
- зависит от: 1
- факты человека: исходный приёмочный лист issue #166

### Шаг 3 — описать назначение двух прогонов

- файл: `SDLC.md` (существующий)
- символ: раздел «Готовность задачи»
- действие: описать ранний отказ и обязательную проверку перед планом
- закрывает: claim-1, claim-2, claim-3
- проверка: `python tools/check-consistency.py` из корня · документация согласована с проверкой
- контракт: ранний отказ остаётся в readiness.md без перезаписи
- зависит от: 1
- факты человека: исходное объяснение issue #166

### Шаг 4 — синхронизировать установочные комплекты и corpus

- файл: `implementations/claude-code/skills/sdlc-verify/references/SDLC.md` и производные комплекты
- символ: копии `sdlc_common.py`, инструкции readiness и manifest-хэши
- действие: выполнить `python tools/distribution.py sync`
- закрывает: claim-1
- проверка: `python tools/distribution.py check` из корня · копии совпадают с каноном
- контракт: все шесть комплектов содержат одинаковое правило
- зависит от: 1, 3
- факты человека: issue #166 требует синхронизации установочных комплектов

### Шаг 5 — проверить совместимость контракта

- файл: н/п — передача фактического diff агенту `sdlc-runner-sync`
- символ: правила readiness в контрактах
- действие: получить проверяемый исход `не влияет` либо ссылку на задачу Runner
- закрывает: claim-1
- проверка: сохранить результат агента в `handoff.md`; Agent-SDLC Runner не запускать
- контракт: изменение остаётся skills-only; несовместимость явно передаётся по инструкции AGENTS.md
- зависит от: 1, 3, 4
- факты человека: issue #166 требует согласовать Runner-контракт

## files_to_touch

| Путь | Что делаем |
|---|---|
| `SDLC.md` | Описать назначение readiness-прогонов |
| `implementations/claude-code/skills/sdlc-verify/references/SDLC.md` | Синхронизировать текст методологии |
| `implementations/claude-code/skills/sdlc-verify/tools/sdlc_common.py` | Изменить каноническую readiness-проверку |
| `implementations/codex/manifest.json` | Обновить контрольные суммы комплекта |
| `implementations/codex/skills/sdlc-run/references/SDLC.md` | Синхронизировать текст методологии |
| `implementations/codex/skills/sdlc-verify/tools/sdlc_common.py` | Синхронизировать инструмент |
| `implementations/cursor/manifest.json` | Обновить контрольные суммы комплекта |
| `implementations/cursor/skills/sdlc-run/references/SDLC.md` | Синхронизировать текст методологии |
| `implementations/cursor/skills/sdlc-verify/tools/sdlc_common.py` | Синхронизировать инструмент |
| `implementations/kimi-code/manifest.json` | Обновить контрольные суммы комплекта |
| `implementations/kimi-code/skills/sdlc-run/references/SDLC.md` | Синхронизировать текст методологии |
| `implementations/kimi-code/skills/sdlc-verify/tools/sdlc_common.py` | Синхронизировать инструмент |
| `implementations/opencode/manifest.json` | Обновить контрольные суммы комплекта |
| `implementations/opencode/skills/sdlc-run/references/SDLC.md` | Синхронизировать текст методологии |
| `implementations/opencode/skills/sdlc-verify/tools/sdlc_common.py` | Синхронизировать инструмент |
| `implementations/qwen-code/manifest.json` | Обновить контрольные суммы комплекта |
| `implementations/qwen-code/skills/sdlc-run/references/SDLC.md` | Синхронизировать текст методологии |
| `implementations/qwen-code/skills/sdlc-verify/tools/sdlc_common.py` | Синхронизировать инструмент |
| `test/flow-verdict-corpus/attempt-gap/expected.txt` | Обновить число readiness-проверок |
| `test/flow-verdict-corpus/axes-outcome-dangling/expected.txt` | Обновить число readiness-проверок |
| `test/flow-verdict-corpus/axes-quoted-reason/expected.txt` | Обновить число readiness-проверок |
| `test/flow-verdict-corpus/bugfix-missing-gates/expected.txt` | Обновить число readiness-проверок |
| `test/flow-verdict-corpus/chunk-oversize/expected.txt` | Обновить число readiness-проверок |
| `test/flow-verdict-corpus/example/expected.txt` | Обновить число readiness-проверок |
| `test/flow-verdict-corpus/gate-enabled-after-report/expected.txt` | Обновить число readiness-проверок |
| `test/flow-verdict-corpus/gate-receipts-missing/expected.txt` | Обновить число readiness-проверок |
| `test/flow-verdict-corpus/gates-placeholder/expected.txt` | Обновить число readiness-проверок |
| `test/flow-verdict-corpus/git-postcheck-missing/expected.txt` | Обновить число readiness-проверок |
| `test/flow-verdict-corpus/green/expected.txt` | Обновить число readiness-проверок |
| `test/flow-verdict-corpus/handoff-green/expected.txt` | Обновить число readiness-проверок |
| `test/flow-verdict-corpus/handoff-two-loops/expected.txt` | Обновить число readiness-проверок |
| `test/flow-verdict-corpus/passed-table-mismatch/expected.txt` | Обновить число readiness-проверок |
| `test/flow-verdict-corpus/plan-unapproved/expected.txt` | Обновить число readiness-проверок |
| `test/flow-verdict-corpus/review-md-ignored/expected.txt` | Обновить число readiness-проверок |
| `test/flow-verdict-corpus/sdlc-in-scope/expected.txt` | Обновить число readiness-проверок |
| `test/flow-verdict-corpus/skip-unexcused/expected.txt` | Обновить число readiness-проверок |
| `test/flow-verdict-corpus/snapshot-valid/expected.txt` | Обновить число readiness-проверок |
| `test/flow-verdict-corpus/verification-claims-mismatch/expected.txt` | Обновить число readiness-проверок |
| `test/test_issue_regressions.py` | Добавить регрессии трёх readiness-сценариев |

- **Добавлено сверх разведки:** нет
- **Из задачи исключено:** Runner runtime — прямой маршрут выполняется навыками; совместимость передаётся отдельному проверяющему.
- **Почему этот chunk больше ориентира:** штатная синхронизация одного правила обновляет шесть установочных комплектов и их manifest-хэши; частичная раздача оставляет разные версии инструмента.

## Затронутые вызовы/сигнатуры

| Символ (`путь:имя`) | Контракт: до → после | Один вызывающий (`путь:строка`) | Учтён в `files_to_touch`? |
|---|---|---|---|
| `preparation_checks` (`implementations/claude-code/skills/sdlc-verify/tools/sdlc_common.py`) | Требуются оба прогона → требуется готовый второй прогон | `attempt-evidence.py` и `flow-verdict.py` используют общую проверку | да |

## Чем закрывается каждый пункт приёмки

| Пункт | Чем закрывается |
|---|---|
| claim-1 | Исполняемая: первый отказ, второй успех → prepare проходит и текст обоих вердиктов сохранён |
| claim-2 | Исполняемая: второй отказ → prepare отклонён |
| claim-3 | Исполняемая: второй прогон отсутствует → prepare отклонён |

- **Уходит следующим chunk'ам:** нет — один атомарный переход
- **Почему этот chunk больше ориентира:** шесть установочных комплектов синхронизируются штатным генератором вместе с каноническим инструментом.

## Привязка обязательных сценариев

| Сценарий | Claim | Проверка (команда/тест или ручная процедура, каталог запуска) | Ожидаемый результат | Согласовано |
|---|---|---|---|---|
| sc-1 | claim-1 | `python -m unittest test.test_issue_regressions` из корня | Prepare допускается по прогону 2; оба вердикта остаются без изменений | issue #166, 2026-12-02 |
| sc-2 | claim-2 | `python -m unittest test.test_issue_regressions` из корня | Отказ второго прогона блокирует prepare | issue #166, 2026-12-02 |
| sc-3 | claim-3 | `python -m unittest test.test_issue_regressions` из корня | Отсутствие прогона 2 блокирует prepare | issue #166, 2026-12-02 |

## Полнота листа

- **Статус:** ✅ — сценарии и контракты покрыты.
- Новые публичные контракты плана: нет.

## Последствия шагов

| Ось | Затронута шагами | Что именно в шагах | Исход |
|---|---|---|---|
| Совместимость | да | шаги 1–4 сохраняют Runner-consumer contract и распространяют одинаковый Python API | claim-1, claim-2, claim-3 |
| Безопасность | нет | нет входов пользователя, прав доступа или секретов | не затронута |

- **Статус:** ⏭ — гейт разбора последствий выключен.

## Контекст-пакет

- Стек и команды: Python 3; `python check.py`; regression tests и flow corpus.
- Конвенции: канонический инструмент в `implementations/claude-code`; синхронизация через `tools/distribution.py`.
- Соседний пример: `implementations/claude-code/skills/sdlc-verify/tools/sdlc_common.py:preparation_checks` — функция уже содержит общую логику readiness.
- Использовать: `readiness_ok`, `readiness_verdict`, `preparation_checks`.

## Необратимые шаги

- Нет.
