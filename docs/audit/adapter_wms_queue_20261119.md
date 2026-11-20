# Проверка очереди adapter.wms — 2026-11-19

Статус: `AUDIT`. Проверены реальные metadata RabbitMQ и все 3 доступных сообщения.
Это снимок очереди на момент проверки, а не гарантия контракта будущих событий.

## Подключение

- Брокер: `141.133.184.144:5672`, протокол AMQP, vhost `/`.
- Использован `RABBITMQ_URL` из локального `.env.production.host`; `.env` указывает
  на тот же host/port/vhost. Пароли и полный URI в отчёт не включены.
- Подключение AMQP и пассивное открытие `adapter.wms` успешно с имеющимися credentials.
- Management API: порт `15672`, с теми же credentials; доступны metadata и bindings.
- Очередь `classic`, durable, auto_delete=false, exclusive=false, без policy.
- Обменник `adapter.events`: `topic`, durable; bindings очереди:
  `events.local` и `events.international`. Также есть стандартная привязка
  default exchange с routing key `adapter.wms`.
- Для чтения существующей очереди достаточно `aio_pika.connect_robust(RABBITMQ_URL)`
  и `channel.declare_queue("adapter.wms", passive=True)`. Создавать очередь или
  изменять bindings при подключении не требуется.
- Текущий KIZ consumer открывает очередь пассивно; параметры exchange/routing key
  использует только в логировании. Одной замены имени очереди недостаточно для
  совместимости с новым форматом.

## Сохранность сообщений

До проверки: 3 ready, 0 unacknowledged, 0 consumers. Все 3 доставки прочитаны
через AMQP `basic.get` с ручным подтверждением и удерживались до завершения выборки.
Затем выполнен общий `NACK(multiple=True, requeue=True)` и закрыт канал.
Повторная проверка Management API: 3 ready, 0 unacknowledged, 0 consumers.
ACK, purge, публикаций, изменения конфигурации и вызовов WMS business apply не было.
Чтение с requeue влияет на счётчики доставок и признак redelivered; все три сообщения
уже имели redelivered=true при получении. Порядок очереди не является гарантией аудита.

## Фактический формат

Схематический пример, без полного массива кодов:

```json
{
  "event_id": 4,
  "event_type": "local",
  "schema_version": 1,
  "occurred_at": "2026-11-17T13:25:37.071868+00:00",
  "payload": {
    "supply_guid": "5c32df22-e28a-11f1-8509-50ebf6b2ce7c",
    "wild_groups": [{"wild": "wild1976", "mark_codes": ["..."]}],
    "organization": "ВВТ ВЕКТОР ООО",
    "supply_number": "BBЦБ-003611"
  }
}
```

У всех сообщений content_type=`application/json`, exchange=`adapter.events`,
routing_key=`events.local`. AMQP message_id совпадает со строковым event_id;
headers.event_type и headers.schema_version соответствуют телу. В header версия —
строка `"1"`, в JSON — целое `1`.

| Event ID | occurred_at (UTC) | Поставка | Товары и количество КИЗ | Всего |
|---|---|---|---|---|
| 4 | 2026-11-17 13:25:37.071868 | BBЦБ-003611 | wild1976: 590; wild1981: 244 | 834 |
| 5 | 2026-11-17 18:12:28.751112 | BBЦБ-003611 | wild1981: 244; wild1976: 590 | 834 |
| 6 | 2026-11-18 12:56:40.971822 | BBЦБ-003301 | wild1971: 944 | 944 |

У событий 4/5 одинаковый supply_guid и одинаковые множества КИЗ с теми же товарами,
но отличаются event_id, время и порядок данных. Это повтор одного бизнес-набора
в разных событиях; дедупликация только по event_id его не устранит.
У события 6 supply_guid=`24766a9f-d6cc-11f1-8509-50ebf6b2ce7c`.
Всего 2612 вхождений, 1778 уникальных кодов. Все коды — строки длиной 24 символа.
Внутри сообщений дублей нет, сокращение до 24 символов коллизий не создаёт,
один код разным товарам в выборке не назначен. Организация у всех одинаковая.

## Сравнение с текущим импортом

Проверено исполнением `KizImportService._canonicalize` без repository и без БД.
Все 3 исходных события отклоняются с `INVALID_SUPPLY`: импорт ожидает объект
`supply` на верхнем уровне. Простое извлечение `payload` тоже не создаёт `supply`.

| adapter.wms | Текущий контракт импорта |
|---|---|
| payload.supply_guid | supply.supply_guid — поддерживаемый fallback для order_guid |
| payload.supply_number | supply.supply_number |
| payload.organization | supply.organization |
| payload.wild_groups | wild_groups |
| event_id/event_type/schema_version/occurred_at | Отдельные поля envelope; текущий importer их не интерпретирует |

Пробное преобразование в памяти: поля payload, кроме wild_groups, помещены в
`supply`, а wild_groups поднят на верхний уровень. Все 3 преобразованных сообщения
прошли существующую canonicalization, включая проверку дублей и нормализацию кодов.
Это подтверждает совместимость структуры после адаптации, но не доказывает
семантическую эквивалентность supply_guid и order_guid.

Текущий импорт допускает повторную связь с существующим receipt-import КИЗ
того же товара/организации; исходный origin_reference сохраняется. Фактическое
состояние товаров и КИЗ в production БД в этой задаче не проверялось.

## Ограничения и следующий шаг

- Все доступные события — local, schema_version=1. Формат international не проверен.
- Подтвердить смысл supply_guid: GUID поступления WMS/1С или иной сущности поставки.
- Пользователь подтвердил: WMS нужны и local, и international. Фильтрация только
  local недопустима. Требуют уточнения правила иных event_type/schema_version.
- При реализации адаптера сохранить исходный envelope и metadata для диагностики;
  не подавлять повторные КИЗ только на основании event_id или номера поставки.
- Runtime-настройки и код сервиса не менялись. Endpoint'ы и миграции не нужны для
  этого аудита; новые тесты не добавлялись. Проверка business apply не выполнялась.

Полные сообщения сохранены локально в `/tmp/wms_adapter_queue_sample.json` с
правами 0600, без credentials; временный файл не является постоянным архивом.
Документация проекта перенесена из отсутствующего `docs/context/` в `docs/current/`;
вопросы аудита добавлены в действующий `docs/current/open_questions.md`.

## Дополнительная проверка старого формата и international

По запросу пользователя проверены обе очереди и оба routing key.
`orders.kiz.imported` пуста и имеет активного consumer, поэтому её сообщения
проверялись по сохранённому inbox, без конкуренции с обработчиком.
Из production `wms.kiz_import_messages` прочитаны последние 30 записей по
старому routing key/exchange. Соединение использовало
`default_transaction_read_only=on`, SELECT выполнялся в read-only transaction.
У всех 30 root keys — `supply`, `wild_groups`; поля supply —
`supply_guid`, `organization`, `supply_number`. Все 30 проходят `_canonicalize`.
Последнее сообщение: inbox ID 79, received_at=2026-11-12 07:08:15.009676 UTC,
поставка BBЦБ-000531, wild1886, 150 КИЗ.

Старый фактический формат, значения сокращены:

```json
{
  "supply": {
    "supply_guid": "...",
    "organization": "...",
    "supply_number": "..."
  },
  "wild_groups": [{"wild": "...", "mark_codes": ["..."]}]
}
```

Новый фактический формат local:

```json
{
  "event_id": 4,
  "event_type": "local",
  "schema_version": 1,
  "occurred_at": "...",
  "payload": {
    "supply_guid": "...",
    "organization": "...",
    "supply_number": "...",
    "wild_groups": [{"wild": "...", "mark_codes": ["..."]}]
  }
}
```

Таким образом, имя `supply_guid` совпадает и в старых реальных сообщениях, и в
новых local. Отличаются пути полей и добавленный envelope; структура групп
`wild/mark_codes` совпадает. Старый код принимает supply_guid как alias для
order_guid, однако одинаковое имя поля само по себе не доказывает одинаковый
смысл GUID у разных производителей. Сравнение не подтверждает идентичность
бизнес-наборов старой и новой очередей: это разные поставки/даты выборки.

На брокере подтверждена отдельная `adapter.international`, привязанная к
`adapter.events` по `events.international`, но она также содержит 0 сообщений.
В той же БД по metadata не обнаружены таблицы adapter/acceptance/international,
которые могли бы дать сохранённый пример international. Чужие таблицы outbox
не читались. Поэтому **routing international проверен, payload international
по фактическому сообщению пока не проверен**; утверждать, что он совпадает с
local, оснований нет. Нужен пример или контракт производителя.

Старые raw payload сохранены локально в `/tmp/wms_old_kiz_payload_sample.json`
с правами 0600. Код, настройки, endpoint'ы и схема БД по-прежнему не менялись.

## Реализация переключения по следующему запросу пользователя

После аудита реализован общий разбор local/international, schema_version=1,
с сохранением старого формата inbox. Основная очередь по умолчанию — adapter.wms.
Реальные `.env`/`.env.production.host`, production consumer и очередь не изменялись.
Значения для переключения приведены в README и `.env.example`.

Изменённые в рамках переключения файлы:

- `app/core/services/kiz_import_service.py`: извлечение payload, проверка оболочки,
  диагностика inbox, фактический source событий и совместимость старого replay.
- `app/consumer.py`: supply_guid логируется как штатный источник GUID.
- `app/shared/config.py`, `.env.example`: новые значения очереди и диагностики.
- `app/core/schemas/kiz_import.py`, `app/api/v1/openapi_kiz_import.py`:
  описания и примеры обоих форматов без изменения HTTP-структуры ответов.
- `tests/test_kiz_import_ingestion.py`, `tests/test_kiz_import_b2_postgres.py`:
  оба типа, сохранность raw, нормализация КИЗ, envelope errors, registration,
  concurrent repeat, partial apply, replay, ACK после commit и provenance.
- `README.md`, `docs/current/architecture.md`, `docs/current/current_state.md`,
  `docs/current/business_rules.md`, `docs/current/kiz_api.md`,
  `docs/current/open_questions.md`, `docs/decisions/decisions.md` и этот отчёт.

Проверки: 68 unit/API тестов (ingestion, code prefix, activation API) и 40
PostgreSQL integration тестов импорта прошли. PostgreSQL запускалась отдельно,
локально и временно; production для тестов не использовалась. Все три сохранённых
реальных события local дополнительно прошли новый разбор без предварительного
преобразования (834, 834 и 944 кода).

HTTP routes не добавлялись; существующий `/process` принимает оба формата из inbox.
Миграция не нужна. Осталось проверить первое реальное international сообщение:
его контракт по указанию пользователя принят равным local и покрыт тестами.

## Однократная обработка реальных сообщений — 2026-11-19

По явному запросу пользователя выполнена локальная обработка текущего backlog
`adapter.wms` через новый `_process_kiz_import_message`, с подключением к
настроенной production БД `vector_db`. Прочитаны ровно 3 сообщения, наблюдавшиеся
при пассивном открытии очереди. Постоянный consumer не запускался, другие очереди
не читались, реальные .env не изменялись. Runtime-обёртка только записывала ID inbox
для последующей проверки, сохраняя штатные ingest/process/ACK/NACK.

Перед запуском: 3 ready, 0 unacknowledged, 0 consumers. Все три SKU найдены.
Из 1778 уникальных кодов уже существовали 591 registered и 353 shipped.

| Event ID | Inbox ID | Новые registered | Существующие registered/active | Существующие terminal | Результат |
|---|---|---|---|---|---|
| 4 | 80 | 834 | 0 | 0 | applied, без частичных отказов |
| 5 | 81 | 0 | 834 | 0 | applied, повтор без новых identities |
| 6 | 82 | 0 | 591 | 353 | applied, shipped не реактивированы |

Все доставки получили штатный ACK после фиксации результата. Первичная статистика
Management API отставала от ACK, поэтому выполнена отдельная финальная read-only
проверка: **messages=0, messages_ready=0, messages_unacknowledged=0, consumers=0**.

Проверка БД подтвердила applied inbox 80–82, отсутствие business_error_code и
834 новых событий registered только для inbox 80. Связей message↔КИЗ:
834, 834 и 944 соответственно. Всего уникальных связанных КИЗ — 1778:
1425 registered и 353 shipped. Повтор события 5 не создал ни новой identity,
ни повторного события регистрации. Физические операции этим обработчиком
не выполняются; штатная регистрация создаёт КИЗ без holder.

В этой партии были только local; проверка первого реального international остаётся
открытой. Машинный отчёт без credentials сохранён локально в
`/tmp/wms_adapter_apply_20261119.json` с правами 0600. Изменён только этот отчёт;
код, HTTP endpoints и схема БД в ходе запуска не менялись, миграции и новые тесты
для однократной операции не требуются.
