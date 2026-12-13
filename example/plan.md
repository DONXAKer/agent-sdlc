# План: TASK-001 — идемпотентность создания платежа

<!-- Первичный источник: шаги, files_to_touch, привязка проверок к claims, последствия и риски — этот файл; требования и ответы проецируются ссылками на intent.md и clarification-report.md. Каждый claim покрыт проверкой: непокрытый и не объявленный отложенным claim — потерянное требование, план на одобрение не отправляется. Правила: SDLC.md → «Первичные источники и сборка документов». -->

- **Задача:** [`intent.md`](intent.md) (TASK-001)
- **Вход:** exploration-report да · [clarification-report](clarification-report.md) да — разведка
  вскрыла развилки, человек ответил
- **База:** `9c41f2a` — HEAD `main` на момент одобрения
- **Одобрение:** Участник примера · 2026-07-16

## Подход

Переиспользуем `IdempotencyGuard` из `common/idempotency` — тот же механизм, что работает для
заказов, вместе с его таблицей ключей. Своей логики хранения, хеширования и разбора гонки не пишем;
границей транзакции владеет guard, поэтому `PaymentService.create` своей `@Transactional`
не получает. Миграция не нужна: новый endpoint отличается только значением колонки `endpoint`.

## Шаги

1. **Использовать** `IdempotencyGuard.execute` в `PaymentService.create` — обернуть существующее тело
   метода в `Supplier`, чтобы публикация `PaymentCreatedEvent` не повторялась при replay.
2. **Использовать** `RequestHasher` для `requestHash` — своего хеширования не писать.
3. **Использовать** `IdempotentResult.isReplay()` в `PaymentController.create`: `200` при replay,
   `201` иначе (claims 1, 4, 9).
4. **Использовать** существующий маппинг `IdempotencyConflictException` → `409`
   в `GlobalExceptionHandler` — своего обработчика не добавлять (claims 6, 7).
5. **Использовать** `AbstractIntegrationTest` как базовый класс `PaymentIdempotencyIT`:
   Testcontainers с реальным PostgreSQL, без него claims 8–10 бессмысленны.
6. Guard вызывать с пустым ключом, когда заголовка нет: тогда он выполняет `Supplier` внутри своей
   транзакции, но ключа не пишет — claim 5 и атомарность прямого пути.
7. Обновить вызов в `PaymentRetryScheduler` под новую сигнатуру — ключ не передаётся, поведение
   не меняется.
8. `PaymentIdempotencyIT`: 9 тестов на 11 claim'ов (claims 9 и 10 — ассерты внутри теста claim'а 8;
   claim 11 — отдельный тест с подписчиком-счётчиком событий).

## files_to_touch

| Путь | Что делаем |
|---|---|
| `src/main/java/com/acme/payments/service/PaymentService.java` | обёртка вокруг guard'а, снять `@Transactional` |
| `src/main/java/com/acme/payments/web/PaymentController.java` | заголовок + выбор кода ответа по `isReplay()` |
| `src/main/java/com/acme/payments/schedule/PaymentRetryScheduler.java` | обновить вызов под новую сигнатуру |
| `src/test/java/com/acme/payments/PaymentIdempotencyIT.java` | 9 интеграционных тестов |

- **Добавлено сверх разведки:** нет — список совпал с «Что придётся тронуть»
- **Из задачи исключено:** нет

## Чем закрывается каждый пункт приёмки

| Пункт | Чем закрывается |
|---|---|
| claim-1 | исполняемая: `PaymentIdempotencyIT.retryReturns200` → код ответа ровно `200` |
| claim-2 | исполняемая: `PaymentIdempotencyIT.retryReturnsSameId` → `paymentId` совпадает с первым ответом |
| claim-3 | исполняемая: `PaymentIdempotencyIT.retryCreatesNoRow` → `count(payments)` не меняется |
| claim-4 | исполняемая: `PaymentIdempotencyIT.noKeyReturns201` → код ответа ровно `201` |
| claim-5 | исполняемая: `PaymentIdempotencyIT.noKeyWritesNoKeyRow` → число строк ключей не меняется |
| claim-6 | исполняемая: `PaymentIdempotencyIT.sameKeyOtherBodyReturns409` → код ответа ровно `409` |
| claim-7 | исполняемая: `PaymentIdempotencyIT.sameKeyOtherBodyCreatesNoPayment` → `count(payments)` не меняется |
| claim-8 | исполняемая: `PaymentIdempotencyIT.concurrentCreatesOnePayment` → создан ровно один платёж |
| claim-9 | исполняемая: `PaymentIdempotencyIT.concurrentCreatesOnePayment` → проигравший получает `200` |
| claim-10 | исполняемая: `PaymentIdempotencyIT.concurrentCreatesOnePayment` → `paymentId` проигравшего равен `paymentId` победителя |
| claim-11 | исполняемая: `PaymentIdempotencyIT.concurrentPublishesEventOnce` → перехвачено ровно одно событие |

- **Уходит следующим chunk'ам:** нет — этот chunk закрывает все пункты

## Полнота листа

- **Статус:** ⏭ — гейт в долге (риск принят, см. «Долг» набора); полноту судили автор и рецензент
- Новые публичные контракты плана: заголовок `Idempotency-Key` и код `200` на повторе → claim-1,
  claim-4; `409` на конфликте → claim-6

## Последствия шагов

| Ось | Затронута шагами | Что именно в шагах | Исход |
|---|---|---|---|
| Безопасность | да | шаги 1, 3: `Idempotency-Key` приходит от клиента и становится частью первичного ключа таблицы; длину заголовка сервис не ограничивает | риск |
| Ресурсы и скорость | да | шаг 1: guard пишет строку ключа на каждый `POST /api/payments`, а `IdempotencyCleanupJob` про новый endpoint не знает — строки не удаляются никогда | следующий виток: открытый вопрос задачи о `IdempotencyCleanupJob` |
| Отказы зависимостей | нет | новых внешних зависимостей шаги не вводят: guard ходит в ту же БД и в той же транзакции, что и создание платежа | н/п — ветки «зависимость недоступна» не появляется, отказ БД обрабатывается как прежде |
| Настройки | нет | TTL ключа и размер таблицы заданы в `common/idempotency` и общие для заказов; своих настроек chunk не вводит | н/п — новых настроек нет |
| Совместимость и данные | да | шаги 3, 4: `POST /api/payments` начинает отвечать `200` на повторе и `409` на конфликте — контракт клиента меняется; схема БД не меняется, миграции нет | claim-1, claim-6 |
| Наблюдаемость | да | шаги 3, 4: replay и конфликт в логах неотличимы от обычного создания — по логу нельзя понять, что клиент повторяется | риск |

- **Статус:** ✅ — все шесть осей канона разобраны, у каждой исход с существующим адресатом

| Ось | Риск словами | Почему принимаем | Когда вернуться |
|---|---|---|---|
| Безопасность | клиент присылает ключ произвольной длины, и таблица ключей растёт непредсказуемо | длину заголовка режет шлюз (8 КБ на заголовок), проверка в сервисе дублировала бы её | появится вход мимо шлюза — внутренний вызов или второй ingress |
| Наблюдаемость | доля повторов и конфликтов в проде не видна: `isReplay()` наружу не выходит, метрики нет | инцидентов на идемпотентности заказов за год не было, метрика стоит отдельного витка | первый инцидент с повторами либо жалоба на двойное списание |

## Контекст-пакет

- Стек и команды: Java 21 / Spring Boot, `./gradlew build -x test`, `./gradlew test`,
  `./gradlew integrationTest` (Testcontainers + PostgreSQL)
- Конвенции: запись в БД только через репозиторный слой; исключения доменные, маппинг на HTTP —
  в `GlobalExceptionHandler`
- Соседний пример: `OrderService:create` — тот же guard идемпотентности вокруг `Supplier`
- Использовать: `common/idempotency/IdempotencyGuard:execute`, `GlobalExceptionHandler`
  (маппинг `IdempotencyConflictException` → `409`)

## Необратимые шаги

- н/п — миграций и других необратимых шагов в этом chunk'е нет: таблица ключей уже существует.
