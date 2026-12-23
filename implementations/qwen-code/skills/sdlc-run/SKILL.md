---
name: sdlc-run
description: Запусти или продолжи маршрут C по задаче и имени витка.
---

# Маршрут C

## Общий контракт Qwen Code

Для запуска используй /sdlc-run с корнем проекта, именем витка и задачей.
Для продолжения укажи тот же корень и имя. Не переноси решения между разными витками.

Прочитай ../sdlc-run/references/SDLC.md и ../sdlc-run/references/implementation-contract.md относительно этого навыка.
Используй ../sdlc-verify/tools/proof_cycle.py. Открой его для сверки полей перед первой записью.
Если каталог витка существует, прочитай версию до записи. Для v1 используй ../sdlc-run/references/archive/v1/SDLC.md.
Для прежнего витка без state.json установи исходную версию по документам. При неопределённости остановись.
Для продолжения v1 открой references/archive/v1/run.md.
Семь этапных команд разрешены только для продолжения v1.

Для нового витка выбери свободный slug. Создай .sdlc/<slug>/next.json по образцу ../sdlc-verify/tools/state_contract/schemas/initial-v2.json.
Замени пример фактами задачи. Создавай записи шагов contract → evidencePlan → controls → baseline → candidate → checks → review → verified → approved → applied.
Проверяй следующую запись командой python proof_cycle.py next.json --previous state.json --advance из каталога витка с полным путём к инструменту.
Для первой записи опусти --previous. Инструмент сохраняет историю перед заменой. Для отчёта выполни python proof_cycle.py state.json --report. При ошибке не переходи дальше.
При каждом `--advance` инструмент дописывает состояние и встроенные свидетельства в единый файл истории `.sdlc/<slug>/history.json` (`agent-sdlc/history/v1`, хеш-цепочка записей). Не редактируй `history.json` вручную.
Проверяй целостность перед передачей командой `python proof_cycle.py state.json --check-history` из каталога витка с полным путём к инструменту `../sdlc-verify/tools/proof_cycle.py`.
Для загрузки в Agent Runner собери пакет командой `python proof_cycle.py state.json --export history-export.zip` из каталога витка с полным путём к инструменту. Если загрузчик принимает один файл, передавай сам `.sdlc/<slug>/history.json`. Обновляй `history.json` и пакет при каждой паузе владельца и остановке.
Ссылки на свидетельства содержат path относительно витка, sha256, revision и passed. Формируй их по фактическим результатам.
Храни попытки с inputs, hypothesis и revision. Перед проверкой фиксируй SHA-256 снимка, включая имена и содержимое файлов.
Не генерируй решения владельца и рецензента за них. Если независимый исполнитель недоступен, сохрани причину остановки.
Покажи матрицу требований, diff, первичные свидетельства и итог. Для применения дождись явного решения владельца.

Навыки вызываются как /sdlc-<этап> или инструментом skill по имени sdlc-*.
Роли вызываются инструментом agent с subagent_type sdlc-claims, sdlc-locator, sdlc-reviewer или sdlc-methodologist.
