# Agent-SDLC 2.0

Новые задачи выполняются по [маршруту C](SDLC.md). См. [контракт](implementation-contract.md) и [архив v1](archive/v1/INDEX.md).
Передай задачу обычным текстом и укажи корень проекта и имя витка. Сначала агент определит, как доказать результат.
Для продолжения укажи то же имя. Проверяй редакцию и доказательства до решения о применении.

## Проверка и продолжение

Для нового витка подготовь `next.json` по [образцу](templates/initial-v2.json).
В каталоге витка выполни `python <путь-к-proof_cycle.py> next.json --advance`.
Для следующего шага добавь `--previous state.json`.
После evidencePlan выполни `python <путь-к-proof_cycle.py> state.json --prevention-plan`.
Передай форму отдельному рецензенту. Включи его положительное заключение в `prevention` шага controls.
См. [разбор до реализации](implementation-contract.md#разбор-перед-реализацией-в-c-24).
При смене кандидата сохрани историю попыток. Удали прежние evidence, gates, review, decision и application.
Для проверки архива Runner распакуй ZIP и выполни `python <путь-к-proof_cycle.py> state.json --report`.
Сохрани файлы свидетельств рядом с записью. Инструмент проверяет хеши и связь с редакцией.
Для шага approved и applied запись содержит `decision.revision`, `decision.evidence` и `decision.authorization.source` с путём и SHA-256 файла решения владельца. Для applied нужны `application.base` и `application.passed`. Отсутствие или подмена источника решения отклоняются.
Команда `state_contract.py list-versions` разделяет схемы v1 и схемы `proof_cycle.py`.

## Быстрый старт

1. Выбери ZIP своего инструмента в локальном каталоге dist после сборки и открой каталог распакованного комплекта. Для установки из клона перейди в каталог комплекта по ссылке в таблице. Для Claude Code используй корень репозитория.
2. Выполни команду установки, заменив путь на корень своего проекта. Повтори команду с `--check`, чтобы сверить установленные файлы.
3. Открой новую сессию в проекте. Укажи команду запуска, корень проекта и ожидаемый результат. Замени `demo` на короткое имя витка и сохрани его для продолжения.


## Какие подходы применяются

В C цикл PDSA связывает гипотезу, проверку и следующую попытку. При отсутствии доказательства действует остановка (андон).
[Анализ серий](process-quality.md#стабильность-вердиктов-по-сериям) помогает оценить вариации результатов.
В [ретроспективе A3](templates/retro-a3.template.md) используй пять почему и передачу уроков (Ёкотэн).
[Прежняя методология](archive/v1/SDLC.md) описывает подходы SoPK, Кано, Fagan, Синго и ISO/IEC 25010.
Теория ограничений помогает найти операцию, которая сдерживает цикл.
Six Sigma и формальное соответствие ISO 9001/CMMI проект не заявляет.

## Реализации

| Комплект и инструкция | Установка | Первый вызов |
|---|---|---|
| [Codex](implementations/codex/README.md) | `python install-codex.py --project "/путь/к/проекту"` | `$sdlc-run demo` |
| [Claude Code](implementations/claude-code/README.md) | `bash install.sh` | `/sdlc-run demo` |
| [Cursor](implementations/cursor/README.md) | `python install-cursor.py "/путь/к/проекту"` | `/sdlc-run demo` |
| [Kimi Code](implementations/kimi-code/README.md) | `python install-kimi-code.py --project "/путь/к/проекту"` | `/skill:sdlc-run demo` |
| [OpenCode](implementations/opencode/README.md) | `python install-opencode.py "/путь/к/проекту"` | `/sdlc-run slug demo` |
| [Qwen Code](implementations/qwen-code/README.md) | `python install-qwen-code.py --project "/путь/к/проекту"` | `/sdlc-run demo` |

Claude Code устанавливается в `~/.claude/`. Для новой задачи вызови /sdlc-run. Для Codex, Kimi Code и Qwen Code также доступна установка с `--user` вместо `--project "…"`.

Для обновления повтори установку и проверку из свежего комплекта. Изменённые файлы сохраняются в `sdlc-backup-*`. Открой новую сессию и продолжи виток с прежним именем.

[Отчёт о проверке комплектов](implementations/parity-report.md) описывает различия и ограничения. Сервис Runner развивается отдельно. Здесь хранятся его [контракт и схемы](implementations/runner-contract/README.md).


## Проверка и сборка

Выполни python tools/distribution.py preview, затем sync, python check.py и python tools/distribution.py package.
Проверяй обновление на временном проекте. Сохраняй установленные версии для незавершённых витков.

Пока C v2.2 не влита в `main`, единый источник инструментов C v2.2 — ветка `sdlc/retro-four-integration`. `main` остаётся источником комплектов C v2.0. `python tools/distribution.py sync` и установщики комплектов не перезаписывают установленный `proof_cycle.py` с `CURRENT_CONTRACT = "2.2"` редакцией без `contractVersion` 2.2 и не продолжают обновление при незавершённом витке C v2.2 в проекте. Остановка сопровождается явным сообщением; файлы разных версий в одном каталоге навыков не смешиваются.


## Проверка состояния C

Запускай proof_cycle.py из каталога sdlc-verify/tools установленного комплекта. Ниже путь к исходнику в репозитории.
Задай путь своей задачи вместо каталога demo. Подготовь next.json по шаблону templates/initial-v2.json.
Замени пример задачи, требования и пути. Для следующих шагов используй полное состояние с результатами новой операции.

~~~sh
python implementations/runner-contract/tools/proof_cycle.py .sdlc/demo/next.json --advance
python implementations/runner-contract/tools/proof_cycle.py .sdlc/demo/next.json --previous .sdlc/demo/state.json --advance
python implementations/runner-contract/tools/proof_cycle.py .sdlc/demo/state.json --report
~~~

Проверяющий инструмент сверяет локальные записи и хеши. Достоверность источника и независимость рецензента обеспечивает среда исполнения.
Читай архив v1 отдельно. Для повторной работы создай новый виток C v2. Не обновляй его файлы по шаблонам v2.
