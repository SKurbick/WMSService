# API Map

Русское руководство по КИЗ: [назначение, остатки, карточка, события, перемещение, отгрузка и история](kiz_api.md). Параметры, схемы ответов и примеры опубликованы в Swagger в разделе «КИЗ».

Статус: `CURRENT`.

Базовый префикс API: `settings.API_V1_PREFIX`, по умолчанию `/api`.

### Аналитика КИЗ

- `GET /api/kiz-reports/summary` — отдельная read-only сводка; прежний `GET /api/kiz` не меняется.
- Все параметры необязательны. `group_by=organization,product_id` по умолчанию;
  также доступны lifecycle_status, location_code, container_id, container_qr_code, origin_type.
- `organization_missing=true` — только NULL organization; false — только заполненные;
  отсутствие параметра — все. Сочетание true с organization даёт 422.
- Полный контракт фильтров, счётчиков и пагинации: [API КИЗ](kiz_api.md#аналитическая-сводка).

Также есть системные endpoints без этого префикса:

- `GET /` - информация о сервисе.
- `GET /health` - health check.

## Locations

Префикс: `/api/locations`.

- `POST /api/locations` - создать локацию.
- `GET /api/locations/zones` - список активных зон (`level = 1`).
- `GET /api/locations/zones/tree` - дерево локаций с ограничением `max_level`.
- `GET /api/locations/{location_id}` - локация по ID.
- `GET /api/locations/by-code/{location_code}` - локация по коду.
- `GET /api/locations/{location_id}/children` - дочерние локации, рекурсивно или только прямые.
- `PUT /api/locations/{location_id}` - обновить параметры локации.
- `PATCH /api/locations/{location_id}/deactivate` - деактивировать локацию.
- `GET /api/locations/find-available` - найти доступную ячейку через `wms.find_available_location`.
- `GET /api/locations/{zone_id}/qr-codes` - ZIP с PDF QR-ярлыками для зоны.
- `GET /api/locations/{location_id}/qr-code` - ZIP с QR-ярлыком одной локации.

## Inventory

Префикс: `/api/inventory`.

- `GET /api/inventory/product/{product_id}` - остатки товара по локациям.
- `GET /api/inventory/location/{location_id}` - остатки в локации.
- `GET /api/inventory/location/{location_id}/recursive-summary` - агрегированные остатки по локации и всем дочерним локациям.
- `GET /api/inventory/location/by-code/{location_code}` - остатки в локации по коду.
- `GET /api/inventory/summary` - агрегированные остатки через `wms.v_product_stock`.
- `GET /api/inventory/container/{qr_code}` - остатки в контейнере.
- `GET /api/inventory/location/{location_id}/loose` - россыпь в локации.
- `GET /api/inventory/search` - поиск по товару, названию, партии или контейнеру.
- `GET /api/inventory/availability` - список доступности товаров с фильтрами `product_id`, `only_shortage`, `only_reserved`, `limit` до 5000, `offset`.
- `GET /api/inventory/availability/totals` - агрегаты доступности по всем товарам.
- `GET /api/inventory/product/{product_id}/availability` - доступность товара: физический остаток, активный мягкий резерв, свободный остаток и нехватка.
- `GET /api/inventory/location/{location_id}/availability` - доступность товаров по subtree локации с глобальным мягким резервом.
- `GET /api/inventory/reservations` - read-only список текущих мягких резервов с фильтрами.
- `GET /api/inventory/reservation-events` - read-only audit входящих событий резервов с фильтрами.

## Movements

Префикс: `/api/movements`.

- `POST /api/movements` - создать атомарный batch loose-only movements, 1-500 элементов. `container_code` должен быть `null`/omitted; container stock меняют только `/api/container-operations/*`.
- `GET /api/movements` - история движений с фильтрами.
- `GET /api/movements/product/{product_id}` - история движений товара.

## Kit Operations

Префикс: `/api/kit-operations`.

- `GET /api/kit-operations/locations` - список разрешённых локаций комплектации с фильтрами `is_active`, `limit`, `offset`.
- `POST /api/kit-operations/locations` - добавить или реактивировать разрешённую direct-локацию для комплектаций.
- `PATCH /api/kit-operations/locations/{operation_location_id}/deactivate` - деактивировать разрешённую локацию.
- `POST /api/kit-operations` - выполнить комплектацию (`operation_type=assembly`) или разукомплектацию (`operation_type=disassembly`) комплекта. Принимает `location_code`, но это не произвольный адрес: код должен быть разрешен в `wms.operation_locations` для `operation_code='kit_operations'`, `scope='direct'`, `is_active=true`.
- `GET /api/kit-operations` - список операций с фильтрами `operation_type`, `kit_product_id`, `status`, `location_code`, `date_from`, `date_to`, `limit`, `offset`.
- `GET /api/kit-operations/{operation_id}` - детальная карточка операции, строки `wms.kit_operation_items` с ролями и созданные movement-связи.

Роли строк: `component_consumption`, `kit_result`, `kit_consumption`, `component_result`. `scope='direct'` означает работу только с остатками на выбранной `location_id`; subtree дочерних адресов не используется.

## Containers

Префикс: `/api/containers`.

- `POST /api/containers/qr-labels` - выпустить 1–1000 наклеек C-XXXXXXXX, PDF 58 × 40 мм; контейнеры не создаются. Повтор с тем же ключом возвращает тот же PDF. [Контракт](../flows/container_labels.md).
- `GET /api/containers/qr-labels/check?qr_code=C-00000001` - проверить выпуск точного QR по сохранённым диапазонам; HTTP 200 с `qr_code` и `issued`. Неизвестный/внешний код даёт `false`; физическая печать и регистрация не проверяются. Длина query-параметра 1–100, иначе 422.
- `POST /api/containers/register` - создать пустой контейнер; `contents` обязан быть пустым.
- `GET /api/containers/{qr_code}` - получить контейнер по QR.
- `PATCH /api/containers/{container_id}/status` - изменить статус контейнера, кроме уже заблокированного.
- `GET /api/containers/{qr_code}/history` - история движений контейнера.
- `GET /api/containers/location/{location_id}` - контейнеры в локации.

## Tasks

Префикс: `/api/tasks`.

- `GET /api/tasks` - список заявок с фильтрами.
- `GET /api/tasks/my` - активные заявки сотрудника.
- `GET /api/tasks/available` - свободные pending-заявки.
- `GET /api/tasks/{task_id}` - детальная карточка заявки.
- `POST /api/tasks` - создать заявку с позициями.
- `PUT /api/tasks/{task_id}` - обновить pending/assigned заявку.
- `DELETE /api/tasks/{task_id}` - отменить pending/assigned заявку.
- `PUT /api/tasks/{task_id}/assign` - взять заявку в работу.
- `PUT /api/tasks/{task_id}/start` - начать выполнение заявки.
- `PUT /api/tasks/{task_id}/complete` - завершить заявку с фактическими данными.
- `GET /api/tasks/{task_id}/suggestions` - FIFO-подсказки по ячейкам.
- `PUT /api/tasks/{task_id}/approve-discrepancy` - подтвердить расхождение.
- `PUT /api/tasks/{task_id}/reject-discrepancy` - отклонить расхождение.
- `PUT /api/tasks/{task_id}/recount` - отправить на пересчет.
- `PUT /api/tasks/{task_id}/complete-recount` - завершить пересчет.

## Reports

Префикс: `/api/reports`.

- `GET /api/reports/zones` - отчет по зонам.
- `GET /api/reports/top-products` - топ товаров по движениям.
- `GET /api/reports/abc-analysis` - ABC-анализ.
- `GET /api/reports/turnover` - оборачиваемость.
- `GET /api/reports/batches` - отчет по партиям FIFO/FEFO.

Проверка влияния партий: все пять /reports routes покрыты отдельными HTTP tests.
TOP/ABC пока считают ledger rows: частота и ABC-класс могут измениться при разбиении
одной бизнес-операции на партии. Turnover shipped_quantity суммируется корректно,
но avg_inventory — текущий stock, не исторический средний. Эти ограничения остаются
открытыми в known_issues/open_questions. В ABC/turnover исправлены date casts;
TOP/ABC/turnover используют полуоткрытый период [from_date, to_date + 1 day),
чтобы не включать начало следующего дня. Timezone сессии этих отчётов не менялась.

## System

Префикс: `/api/system`.

- `GET /api/system/audit-summary` - read-only count-проверки известных рисков качества данных.
- `POST /api/system/validate-integrity` - сверить `inventory` с расчетом из `movements`.
- `POST /api/system/recalculate-inventory` - пересчитать available через UPSERT/obsolete DELETE с KIZ validation и container projection pre/post guard.
- `POST /api/system/create-snapshot` - создать снимок остатков.
- `POST /api/system/refresh-materialized-views` - обновить `wms.mv_product_stock`.

## Notifications

Префикс: `/api/notifications`.

- `GET /api/notifications/unread` - непрочитанные уведомления пользователя.
- `PUT /api/notifications/{notification_id}/read` - пометить уведомление прочитанным.

## FBS Shipments

Префикс: `/api/fbs-shipments`.

- `POST /api/fbs-shipments` - принять непустой массив FBS-позиций по HTTP, сохранить с `source=http_api` и синхронно передать в общий pipeline списания.
- `GET /api/fbs-shipments/stats` - статистика по статусам.
- `GET /api/fbs-shipments` - список записей журнала.
- `GET /api/fbs-shipments/{shipment_id}` - детали записи с raw message и items.
- `GET /api/fbs-shipments/{shipment_id}/task-results` - read-only результаты
  task-level обработки по каждому вхождению СЗ, с фильтрами и агрегатами.
- `POST /api/fbs-shipments/retry` - массовая переобработка validation_failed.
- `POST /api/fbs-shipments/{shipment_id}/retry` - переобработка одной записи.

В `task_level` POST и raw retry используют частичную валидацию KIZ-привязок:
все СЗ с конфликтующим нормализованным КИЗом блокируются, остальные проходят
обычный flow. Ошибки структуры/quantity/tasks по-прежнему дают `validation_failed`.
После HTTP 201 проверяйте items и task results: при частичном списании с постоянными
ошибками item имеет `status=failed`, `task_resolution_status=partially_completed`,
`movement_id=null`. Фактический расход отражается в task results:
`outcome=written_off`, `effect_quantity=1` и точной паре movement ID/времени.
`duplicate_skipped` с подтверждённым движением означает ранее учтённый расход.
Item retry сохраняет входные ошибки; для исправленных привязок нужно новое сообщение.
Маршруты и поля ответов не добавляются; legacy сохраняет строгую валидацию.
[Подробности и порядок выкладки](../flows/fbs_transaction_boundary.md).

## FBS source и item retry (2026-06-14)

- `GET /api/fbs-shipments?source=standard|external_detected|http_api` - фильтр истории по источнику.
- `GET /api/fbs-shipments/stats?source=standard|external_detected|http_api` - статистика по источнику.
- `GET /api/fbs-shipments/{shipment_id}` - возвращает `source`.
- `POST /api/fbs-shipments/items/{item_id}/retry` - ручной retry `failed/pending_retry/retry_exhausted` позиции.

## Re-sorting operations

- `GET /api/re-sorting-operations/locations` — allow-list пересортицы.
- `POST /api/re-sorting-operations/locations` — добавить/реактивировать direct-location.
- `PATCH /api/re-sorting-operations/locations/{operation_location_id}/deactivate` — деактивировать только re-sorting permission.
- `POST /api/re-sorting-operations` — атомарно выполнить пересортицу.
- `GET /api/re-sorting-operations` — журнал с фильтрами и pagination.
- `GET /api/re-sorting-operations/{operation_id}` — header и пары item-строк по фактически использованным партиям.
# Дневная история остатков

`GET /api/inventory-history/daily-balances` — read-only восстановление дневного
`available`-остатка исключительно по `wms.movements`.

Обязательные query parameters: `date_from`, `date_to` (включительно, календарные даты
`Europe/Moscow`). Необязательные: `product_id`, `location_id`, `include_subtree=false`,
`limit=100` (1..500), `offset=0`. Максимальный период — 366 дней. Subtree допустим
только вместе с location; отсутствующая location возвращает 404.

Response содержит метаданные фильтра и пагинации, `total_products`, а также товары с
`product_id`, nullable `product_name` и полным календарным массивом `days`. День содержит
`opening_quantity`, `incoming_quantity`, `outgoing_quantity`, `closing_quantity`.
Пагинация и сортировка применяются к товарам (`product_id ASC`), внутри товара дни идут
по возрастанию. Пустая выборка возвращает 200 и `items=[]`.

Проверка совместимости document batches: дневная история сохраняет общий итог SKU
по всем партиям и прежний JSON-контракт. Отдельная группировка/фильтр batch в этом
endpoint пока отсутствует. `daily-turnover` также агрегирует партии; разбиение одного
списания на несколько movements не меняет суммарное количество.
# Поступления и отгрузки всего WMS по дням

`GET /api/inventory-history/daily-turnover` — read-only оборот всего WMS
(единственный склад PUSHKINO). Источник — `wms.movements`:
`received_quantity = sum(quantity) WHERE movement_type = 'receive'`,
`shipped_quantity = sum(quantity) WHERE movement_type = 'ship'`.
Локации, зоны, партии и контейнеры агрегируются до товара и выбранного периода.
Другие типы движений не входят, каждая запись movement учитывается один раз.

Обязательные параметры: `date_from`, `date_to` (включительно, `Europe/Moscow`, до 366 дней).
Необязательные: `product_id` (точный ID), `group_by=day|month` (по умолчанию `day`).
Пагинации и лимита товаров нет. Группировка выполняется в PostgreSQL.
Фильтра локации нет. Возвращаются только товары с receive/ship за период;
Все календарные дни либо месяцы таких товаров присутствуют, включая периоды с нулями.
Сортировка `product_id ASC`, затем дата периода; все товары возвращаются одним ответом.

Ответ: `date_from`, `date_to`, `timezone`, `group_by`, `total_products`, `items`.
Товар содержит `product_id`, nullable `product_name`, `totals` и `days` (group_by=day)
либо `months` (group_by=month). В `totals`: `received_quantity`, `shipped_quantity`;
в каждом периоде — те же количества и `date` для дня либо `month` для месяца.
`month` — дата первого числа месяца. Крайние месяцы суммируют только movements внутри
точного запрошенного диапазона; даты не расширяются до начала/конца месяца.
Календарный год возвращает 12 месяцев; скользящий диапазон до 366 дней может затронуть 13.
Итоги относятся к конкретному товару за весь период.
Остатки не вычисляются: receive/ship не отражают корректировки, комплектацию и пересорт.

Пример: `/api/inventory-history/daily-turnover?date_from=2026-01-01&date_to=2026-12-31&group_by=month`.
Пустая выборка — HTTP 200 с `items=[]`, неверный период — 400,
невалидные query parameters — 422. Данные читаются одним SQL-запросом в read-only
транзакции; total_products вычисляется по возвращённым товарам. Миграция не требуется.
Объём ответа растёт как число товаров × число периодов; время на production не измерено.
Локальный синтетический замер 2026-10-26 (PostgreSQL 17, простые таблицы без production
triggers/партиций, 1000 товаров, 100000 movements, ASGI-запрос с JSON-сериализацией,
без сетевой передачи): 30 дней — 0.48–0.50 с / 2.07 MB JSON;
90 дней — 1.23–1.27 с / 5.97 MB JSON. Это не прогноз production latency.
Годовой замер с day/month, 1000 товаров и до 1000000 movements:
[условия и результаты](../tools/inventory_turnover_benchmark.md).
Swagger `/docs` содержит описания всех полей, примеры запросов и выбор HTTP 200 примеров:
дневной, годовой месячный, неполные месяцы и пустые результаты обоих форматов.
Для ошибок доступны примеры 400 (порядок дат, длительность) и 422 (group_by, обязательная дата).

# Единый список бизнес-операций

`GET /api/operations-history` — read-only список, нормализованный через `UNION ALL`
четырёх источников: `wms.kit_operations`, `wms.re_sorting_operations`,
`wms.fbs_shipments` и самостоятельных `wms.movements`.

Обязательные параметры: `date_from`, `date_to` — включительные календарные даты
`Europe/Moscow`, максимум 366 дней. Необязательные фильтры: `source_type`,
`operation_type`, `product_id`, точный `location_id`, точный `author`, `status`,
`limit=100` (1..200), `offset=0`. Сортировка стабильна: `created_at DESC, event_id DESC`;
пагинация выполняется после UNION.

Source discriminators: `kit_operation`, `re_sorting_operation`, `fbs_shipment`,
`movement`. Event IDs: `kit_operation:<id>`, `re_sorting:<id>`,
`fbs_shipment:<id>`, `movement:<movement_id>:<created_at_epoch_us>`.

Kit/re-sorting movements исключаются из самостоятельной ветки по структурному
`source_type`. FBS movement исключается по точной паре `(movement_id, created_at)`
из реестра списанных СЗ/task results, включая многопартийный расход. Для legacy
item links без timestamp сохраняется правило: только при ровно одном совпадении
`movement_id` во всей partitioned `wms.movements`. Reason, время, author, document number,
container code и regex для группировки не используются. Failed/validation_failed FBS
headers и headers без items остаются в выдаче.

Receipt, task и container business headers в MVP не включены; их не поглощённые
физические effects видны как самостоятельные movements.

`GET /api/operations-history/{event_id}` открывает typed detail для тех же четырёх
источников. Форматы: `kit_operation:<id>`, `re_sorting:<id>`, `fbs_shipment:<id>` и
`movement:<movement_id>:<created_at_epoch_us>`. Некорректный ID возвращает 400,
отсутствующий объект — 404. Business detail сохраняет header/items даже при потерянной
или неоднозначной movement-ссылке и сообщает проблему в `warnings`.

FBS detail собирает все движения из точных связей СЗ. `items[].movement_event_ids`
содержит все их event IDs; прежнее `movement_event_id` остаётся одиночным/null.
`movement_link_status=resolved` означает разрешённые точные связи, в том числе
несколько движений разных партий. Общий массив `movements` содержит batch_number
и актуальный document_number; одна отгрузка остаётся одним событием списка/summary.

# Сводка операций по периодам и авторам

`GET /api/operations-history/summary` — read-only агрегация **того же набора событий**,
что `GET /api/operations-history`, до пагинации. Количества единиц товара не суммируются.
Источник SQL — общий `_EVENTS_CTES`; правила структурной дедупликации сохранены.

Обязательны `date_from`, `date_to` (включительно, `Europe/Moscow`, максимум 366 дней).
Необязательные: `group_by=day|month` (default `day`) и все фильтры списка:
`source_type`, `operation_type`, `product_id`, `location_id`, `author`, `status`.
Пагинации нет. Период события определяется по `created_at`, для FBS — `received_at`.

Ответ: `date_from`, `date_to`, `timezone`, `group_by`, `total_operations`, `periods`.
Каждый период содержит `period_start` (день либо первое число месяца), `total_operations`
и `groups`. Группа содержит `source_type`, `operation_type`, `operation_name`, `author`,
`status`, `operations_count`. Итоги периодов равны сумме групп, общий итог — сумме периодов.
Пустые периоды возвращаются с нулём и `groups=[]`; месяцы по краям ограничены датами
запроса. Периоды отсортированы по дате, группы — по источнику, типу, автору, статусу;
null в сортировке последним. Неизвестные historical types сохраняются как в журнале.

Автор — строка из существующего источника, в том числе имя сервиса. FBS автор общий,
только если все позиции имеют один непустой author; иначе null. Фильтр author у FBS
выбирает header при совпадении хотя бы одной позиции, но не подменяет автора группы.
Standalone movement status=null; фильтр status исключает его. FBS headers остаются
типом `fbs_shipment`, standalone `ship` — типом `ship`. Фильтр product_id выбирает событие
целиком; location — точная, без subtree, FBS при location исключается.

Пример: `/api/operations-history/summary?date_from=2026-01-01&date_to=2026-12-31&group_by=month`.
Для drill-down используются даты периода и фильтры существующего списка.
Отдельного фильтра «только null author/status» у списка нет.
Ошибки: 400 — период/source_type/operation_type; 404 — location; 422 — формат или group_by.
Read-only `REPEATABLE READ` охватывает проверку location и SQL агрегации.
Новые таблицы, индексы и миграция не требуются. Swagger содержит примеры и описания полей.

# История документа поступления

GET /api/receipts/history — периодический список для frontend-таблицы. Одна строка
представляет legacy_revision либо wms_snapshot_only; один GUID может повторяться.
Период относится к revision/snapshot time в Europe/Moscow, undated legacy доступны
через include_undated=true. Фильтры и пагинация применяются после группировки.
Для открытия detail frontend передаёт item.guid в /api/receipts/{guid}/history;
row_id служит только глобальным ключом строки.

`GET /api/receipts/{guid}/history?limit=50&offset=0` — read-only история документа.

- `GET /api/receipts?location_code=...&status=available&limit=50&offset=0` — документы
  с положительным текущим остатком в поддереве зоны, включая контейнеры. Одна строка —
  GUID/статус; status необязателен. total — число групп до пагинации.
- `GET /api/receipts/{guid}/stock?location_code=...&status=available&limit=50&offset=0` —
  текущие остатки партии по адресам/контейнерам; location_code и status необязательны.
  Известный документ без остатка — 200 с пустым items, неизвестный — 404.
  Оба endpoint возвращают актуальный document_number из wms.receipt_documents.
Legacy revisions читаются из `public.supply_to_sellers_warehouse`, current snapshot —
из `wms.receipt_items`. Пагинация применяется к revisions. GUID сравнивается как строка,
без UUID parsing. Документ, отсутствующий в обоих источниках, возвращает 404.


# KIZ import raw inbox

- `GET /api/kiz-import/messages?limit=100&offset=0` — список диагностических полей без raw payload, сортировка `message_id DESC`.
- `GET /api/kiz-import/messages/{message_id}` — detail с raw body, parsed payload, parse error и RabbitMQ metadata.
- `POST /api/kiz-import/messages/{message_id}/process` — регистрирует receipt KIZ атомарно по входной группе wild_groups, без physical holder, movements и inventory writes. Частичный успех: applied, is_partial=true, rejected_groups с индексом группы и причиной; replay не переобрабатывает отказы, исправление приходит новым сообщением.
- `GET /api/kiz-import/integrity` — read-only проверка registered holder/origin и message↔KIZ links; отсутствие receipt и превышение его количества информационны, не влияют на is_valid.

Карточка, список и полная история доступны через API КИЗ ниже. Process endpoint не назначает
физическое место хранения и не подставляет приёмочную локацию как текущую.
List/detail и результат process additive содержат nullable `organization`, извлечённую
из `supply.organization`.

# KIZ operations

Read-only история КИЗа дополнительно возвращает `product_corrected` из
`wms.kiz_product_corrections`; импорт учитывает подтверждённые per-KIZ соответствия.
Новых HTTP маршрутов коррекции нет.

- `POST /api/kiz/activate` — атомарно активирует registered KIZ в active loose location; request содержит `kiz_codes`, `location_code`, `user_name`, `idempotency_key`.

Endpoint не создаёт movements, не поддерживает container activation и возвращает
saved result при replay того же idempotency intent.
## FBS KIZ Stage 1

FBS ingestion payload поддерживает optional:

```json
"kiz_bindings": [
  {"assembly_task": "10001", "kiz_code": "KIZ-001"}
]
```

`GET /api/fbs-shipments/{shipment_id}/task-results` additive возвращает
`kiz_binding_id`, `kiz_code`, `movement_ref`, `source_kind`,
`source_location_id`, `source_location_code`, `source_container_id`. Legacy rows и
payload без КИЗ сохраняют прежний контракт; новые поля nullable.

## KIZ v1

- GET /api/kiz — список с product_id/location_code/lifecycle_status, limit/offset.
- POST /api/kiz/assign — назначить новый КИЗ единице доступного россыпного остатка.
- GET /api/kiz/stock-summary — exact product_id/location_code summary.
- GET /api/kiz/{kiz_code} — current state.
- GET /api/kiz/{kiz_code}/events — paginated immutable audit.
- POST /api/kiz/{kiz_code}/mark-error — active → error, author/reason.
- POST /api/kiz/{kiz_code}/deactivate — active → deactivated, author/reason.
- GET /api/system/kiz-integrity — read-only нарушения: КИЗ-идентифицированный остаток превышает физический.
- POST /api/kiz-operations/transfer — атомарное идемпотентное перемещение доступного россыпного остатка и выбранных active КИЗ.

[Полные контракты и JSON-примеры](../flows/kiz_v1.md). KIZ guard и concurrency
конфликты существующих write endpoints возвращают HTTP 409; FBS журнал сохраняется.


## Стартовая страница

`GET /` возвращает HTML со ссылками на Swagger, ReDoc и health для браузера
(`Accept: text/html`). Для API-клиентов без этого Accept сохранён прежний JSON.
`GET /health` не изменён. Миграция для стартовой страницы не требуется.


## Описания Swagger (2026-09-07)

В `/docs` добавлены русские заголовки всех операций, справка по форматам и ошибкам,
описания разделов и поиск по операциям. Для KIZ описаны все поля и параметры,
добавлены примеры назначения, закрытия, карточки, списка, аудита и сводки остатков.
Движения и пересчёт содержат примеры успешных ответов и конфликтов KIZ/concurrency.
Типы полей, ограничения валидации и бизнес-логика не изменены; новых маршрутов и
миграций нет. Примеры проверяются тестами `tests/test_swagger_documentation.py`.

Проверка: 190 тестов прошли, 63 PostgreSQL-теста пропущены без тестовой БД.
Прежний локальный контейнер wms-kiz-v1-test на момент проверки отсутствовал.
В рамках улучшения Swagger изменены app/main.py, app/api/v1/openapi_kiz.py,
app/api/v1/endpoints/{kiz,movements,system,fbs_shipments}.py,
app/core/schemas/{kiz,inventory,movement,system}.py, tests/test_swagger_documentation.py
и этот документ. Стандартные кнопки Swagger (Try it out, Execute, Schema) остаются
английскими; русифицированы описания API, заголовки операций и новые примеры.

## KIZ Stage 2A Phase 5

- `POST /api/kiz-operations/ship` — atomic idempotent physical shipment выбранных
  active KIZ и/или неидентифицированного по КИЗ остатка.
- Request повторяет transfer envelope, но item не содержит destination.
- `quantity` — строго положительное целое JSON-число; `external_line_id` стабилен
  для одной строки внешней команды.
- Existing KIZ reads показывают shipped с NULL location и shipped event/movement_ref.
- Старые movement, FBS и KIZ v1 contracts не изменены.

## KIZ Stage 3A history

`GET /api/kiz-history?kiz_code=<KIZ>` читает current projection из `wms.kiz`, lifecycle
из `wms.kiz_events`, physical transfer/ship только через
`kiz_movement_links → movement_registry → movements`. Совпавшие по `movement_ref`
ship movement и shipped event объединяются в одну запись `ship`. Assignment не получает
искусственного receive. `quantity` в timeline относится ко всему movement, не к одному
linked КИЗ. [Полный контракт](../flows/kiz_stage3a_history.md).

## Container Stage 3B B1 contract normalization

Новых container endpoints нет. Все существующие `/api/containers` URLs сохранены.
Request/response enum совпадает с DB: status `empty/open/sealed/blocked`, type
`pallet/box/cage/trolley`. После B4 `register` создаёт только empty container,
а QR create input требует непустую identity без краевых пробелов.

## Container Stage 3B B2.1

- `POST /api/container-operations/fill` — additive idempotent loose-to-container fill.
- `201` используется и для new, и для exact replay с сохранённым response.
- `404`: container/product отсутствует; `409`: state/stock/invariant/idempotency conflict;
  `422`: request schema, duplicate line, invalid decimal/Unicode.
- После B4 `POST /api/containers/register` принимает только empty contents; receipt-to-container
  выполняется пока как receipt в loose stock с последующим controlled fill.

## Container Stage 3B B2.2

- `POST /api/container-operations/extract` — additive idempotent partial/full
  container-to-loose extract для открытого контейнера, включая вложенный.
- Request использует stable `container_id`, exact product/batch и Decimal quantity;
  destination всегда равен direct `container.location_id`.
- `201` используется для new и exact replay; response содержит итоговый
  `container_status` и два `movement_ref` на item.
- `404`: container/product отсутствует; `409`: status/stock/invariant/idempotency
  conflict; `422`: malformed request, duplicate line/scope, invalid Decimal/Unicode.
- B4 удаляет legacy unpack route; partial/full extraction выполняют B2.2/B3 endpoints.

## Container Stage 3B B3

- `POST /api/container-operations/move` — idempotent same-warehouse move; response
  фиксирует source/destination/status и один movement ref на фактически перемещённый scope.
- `POST /api/container-operations/unpack-all` — idempotent full open-container unpack;
  items формируются сервером и содержат два movement refs на scope.
- `201`: new/exact replay; `404`: container/destination отсутствует; `409`: status,
  warehouse, projection, concurrency или idempotency conflict; `422`: malformed request.
- Перемещение работает для корня целого дерева; товарная распаковка сохраняет детей.

## Container Stage 3B B4 Final

- Generic `POST /api/movements` остаётся loose-only; non-NULL `container_code` возвращает
  `400 GENERIC_CONTAINER_MOVEMENT_NOT_ALLOWED`, весь batch откатывается.
- Legacy container move/unpack routes удалены из runtime/OpenAPI.
- Empty register сохранён; non-empty contents возвращает `400 CONTAINER_CONTENTS_NOT_ALLOWED`.
- Tasks читают exact `available` loose product/batch scope.
- Recalculate проверяет ledger/contents/inventory/location container projection до и после rewrite.
- `GET /api/system/audit-summary` включает container mismatch, state и provenance counters.

## Container Stage 3C C1

- `fill`/`extract`: item additive принимает `kiz_codes`, default `[]`; response сохраняет
  canonical identity list. KIZ set входит в idempotency intent, порядок кодов — нет.
- `move`/`unpack-all`: request не изменён; response item additive возвращает server-derived
  `kiz_codes`.
- `GET /api/kiz` поддерживает `container_id`/`container_qr_code`; `location_code` остаётся
  direct loose-holder filter.
- `GET /api/kiz/stock-summary` требует ровно один loose/container holder scope.
- `GET /api/kiz-history` группирует paired legs container operation в logical item.
- `GET /api/system/kiz-integrity` проверяет loose и contained holder/quantity scopes.


## Вложенные контейнеры — 2026-12-01

- `POST /api/container-operations/attach` — вложить самостоятельный контейнер.
- `POST /api/container-operations/detach` — снять с ожидаемого родителя.
- `POST /api/container-operations/detach-all` — снять непосредственных детей.
- `POST /api/container-operations/reparent` — атомарно сменить родителя.
- `POST /api/container-operations/status` — явная смена статуса с автором,
  причиной и ключом повтора, включая открытие/разблокировку.
- `GET /api/container-trees/location/{location_id}` — корни или все контейнеры
  на адресе; roots_only, after, limit (1–500).
- `GET /api/container-trees/{container_id}/{view}` — view принимает tree,
  children, contents, summary, parents, availability, history. Для children/parents/history:
  after/limit; для availability: необязательный parent_id для проверки пары.
- Карточка QR дополнена location_id, root_container_id/root_qr_code, children.
- PATCH статуса требует author/reason и проходит тот же аудит; для устойчивых
  повторов предпочтителен POST статуса с external_operation_id.
- Fill/extract/распаковка проверяют всех предков. Move доступен только корню,
  атомарно переносит всё поддерево и возвращает moved_containers (потомки),
  root_operation_id, parent_container_id_at_operation. Поле items по-прежнему
  содержит только прямой товар выбранного узла.
- Контракт очереди items/containers сохраняется; упаковка во вложенный узел разрешена.
- [Руководство фронту по дереву и запросам](../flows/container_nesting_frontend_guide.md).
