# Database Map

Статус: `CURRENT`; runtime-сверка выполнена 2026-08-08.

Источник: `docs/archive/snapshots/wms_schema.sql`, dump PostgreSQL 17.4. Описано только то, что следует из DDL; поведение Python/API не считается доказанным, если оно не выражено таблицами, constraints, функциями или триггерами.

## Схемы, типы, views

Дополнение 2026-12-09 (`20261209_add_document_batches.sql`):
`receipt_items.stock_batch_number varchar(50)` хранит исходный scope для корректировок
новых приходов, у старых NULL. `kit_operation_items.batch_number` и
`re_sorting_operation_items.batch_number` сохраняют фактическую партию строки;
unique пересортицы заменён на `(operation_id,role,batch_number) NULLS NOT DISTINCT`.
View `wms.receipt_documents` выбирает актуальные реквизиты GUID из существующих
snapshot/valid legacy rows по документному времени, затем приоритету snapshot и ID.
Это read model, не новый writer документа; номер не копируется в stock/ledger.
Movement trigger заменяет COALESCE-сравнение партии на `IS NOT DISTINCT FROM`.
Для единой истории добавлены partial indexes на координаты списанных FBS tasks,
их shipped_item_id и координаты written_off task results. История связывает
многопартийные движения по точным ID/timestamp, не по reason или номеру документа.

Дополнение 2026-11-24: `20261124_add_kiz_activation_inbox.sql` добавляет
`wms.kiz_activation_requests` (уникальные source_system/external_operation_id,
fingerprint, исходный нормализованный запрос и сохранённый результат) и
`wms.kiz_activation_messages` (raw bytes, transport metadata, pending/applied/rejected,
attempts, next_attempt_at, ошибки, результат, FK на request). Индекс pending нужен
для конкурентной обработки через SKIP LOCKED. Приход/контейнеры миграция не создаёт.

Дополнение 2026-11-20 (репозиторная миграция; production apply не проверялся):
`20261120_add_container_labels.sql` добавляет `wms.container_label_counter`
(`singleton`, `last_number`) и `wms.container_label_batches`
(`batch_id`, unique `idempotency_key`, `quantity`, `label_size`, `first_number`,
`last_number`, `created_at`, nullable `pdf_data bytea`). FK на containers отсутствует:
выпуск наклеек не создаёт контейнеры. Ограничения: количество 1–1000, размер 58x40,
диапазон 1–99999999 и согласованность длины диапазона с количеством.

- `wms` - схема WMS.
- `public` - внешние таблицы, на которые есть FK/joins: `products`, `users`, `user_permissions`.
- В сохранённом DDL нет `CREATE TYPE`, `CREATE DOMAIN`, `CREATE EXTENSION`.
- Runtime-аудит 2026-08-08 подтвердил extension `ltree` 1.3 и типы `wms.ltree`, `wms.lquery`, `wms.ltxtquery`; репозиторный источник создания не найден.
- Views: `v_product_stock`, `mv_product_stock`, `v_container_contents_current`, `v_container_details`, `v_tasks_with_users`.

## `wms.locations`

Назначение: иерархия склада и адресов хранения через `parent_location_id` и LTREE `path`.

Поля: `location_id`, `parent_location_id`, `location_code`, `path`, `name`, `zone_type`, `level`, `max_weight`, `max_volume`, `is_active`, `is_pickable`, `metadata`, `created_at`, `updated_at`.

Ограничения: PK `location_id`; unique `location_code`; FK `parent_location_id -> wms.locations(location_id) ON DELETE RESTRICT`; check `zone_type` in `receiving/storage/picking/packing/shipping/quarantine/NULL`. Defaults: `is_active=true`, `is_pickable=false`, timestamps `now()`, sequence for id.

Связи: referenced by `containers`, `inventory`, `movements`, `tasks`, `task_items`, `operation_locations`, `kit_operations`. `get_child_locations` использует `path <@ parent_path`.

## `wms.inventory`

Назначение: материализованное текущее состояние остатков, восстанавливаемое из `movements`.

Поля: `inventory_id`, `product_id`, `location_id`, `quantity`, `status`, `batch_number`, `container_code`, `created_at`, `updated_at`.

Ограничения: PK `inventory_id`; unique `UNIQUE NULLS NOT DISTINCT (product_id, location_id, status, batch_number, container_code)`; FK `product_id -> public.products(id)`, `location_id -> wms.locations(location_id)` with `ON DELETE RESTRICT`; check `quantity >= 0`; check `status` in `available/damaged/quarantine`. Defaults: `status='available'`, timestamps `now()`, sequence for id.

Связи: обновляется `trg_update_inventory_from_movement` после insert в `movements`; контейнерное хранение связывается строкой `container_code = containers.qr_code` без FK.

## `wms.movements`

Назначение: event log движений товаров и источник правды для пересчета inventory.

Поля: `movement_id`, `movement_type`, `product_id`, `from_location_id`, `to_location_id`, `quantity`, `batch_number`, `container_code`, `from_container_id`, `to_container_id`, `user_name`, `reason`, `metadata`, `source_type`, `source_id`, `source_item_id`, `created_at`.

Ограничения: partitioned by range `created_at`; FK `product_id -> public.products(id)`, `from_location_id/to_location_id -> locations(location_id)`; check `movement_type` in `receive/putaway/transfer/pick/ship/unpack/adjust/kit_assembly/kit_disassembly`; defaults `movement_id=nextval(...)`, `created_at=now()`. PK на parent table в DDL не задан. Runtime содержит checks положительного quantity и наличия стороны на parent и partitions, но оба остаются `NOT VALID`.

Для kit operations используются source-связи: `source_type='kit_operation'`, `source_id = wms.kit_operations.operation_id`, `source_item_id = wms.kit_operation_items.item_id`. FK на эти source-поля отсутствует.

Партиции: `movements_2026_01` ... `movements_2026_12` с месячными диапазонами UTC, соответствующими московской границе месяца (`21:00:00+00`).

## `wms.containers`

Назначение: QR-контейнеры с типом, статусом, вложенностью и текущей локацией.

Поля: `container_id`, `qr_code`, `container_type`, `parent_container_id`, `location_id`, `status`, `metadata`, `created_at`, `updated_at`.

Ограничения: PK `container_id`; unique `qr_code`; FK `location_id -> locations ON DELETE RESTRICT`; FK `parent_container_id -> containers ON DELETE RESTRICT`; check `container_type` in `pallet/box/cage/trolley`; check `status` in `empty/open/sealed/blocked`; `location_id` и `status` NOT NULL; `parent_container_id IS NULL`; QR непустой без краевых пробелов. Defaults: `status='sealed'`, timestamps `now()`, sequence for id.

Связи: `container_contents.container_id`; при изменении `location_id` trigger создает transfer movements для inventory rows с `container_code = NEW.qr_code`.

## `wms.container_contents`

Назначение: состав контейнеров по товарам/партиям.

Поля: `content_id`, `container_id`, `product_id`, `quantity`, `batch_number`, `is_scanned`, `status`, `created_at`, `updated_at`.

Ограничения: PK `content_id`; `UNIQUE NULLS NOT DISTINCT (container_id, product_id, batch_number, status)`; FK `container_id -> containers ON DELETE CASCADE`; FK `product_id -> public.products(id) ON DELETE RESTRICT`; check `quantity > 0`; check `status` in `active/replaced/removed`. Defaults: `is_scanned=false`, `status='active'`, timestamps `now()`, sequence for id.

Связи: after insert trigger создает receive movement только для `status='active'`. Полное извлечение остаётся отложенным дефектом: функция сначала пытается записать `quantity=0`, но DDL требует positive current row; `removed` достигается только после этого шага.

## `wms.tasks` и `wms.task_items`

`tasks` хранит складские заявки. Поля: `task_id`, `task_type`, `status`, `priority`, `from_location_id`, `to_location_id`, `assigned_to`, `assigned_at`, `due_date`, `started_at`, `completed_at`, `reason`, `notes`, `related_movement_id`, `parent_task_id`, `metadata`, `created_by`, timestamps.

Ограничения `tasks`: PK `task_id`; FK на `locations`, `public.users`, parent task; check `task_type` in `replenishment/transfer/picking/putaway/inventory/discrepancy_approval/recount`; check `status` in `pending/assigned/in_progress/pending_approval/pending_recount/completed/completed_with_discrepancy/cancelled`; defaults `status='pending'`, `priority=5`, timestamps.

`task_items` хранит позиции заявки. Поля: `item_id`, `task_id`, `product_id`, `quantity_planned`, `quantity_actual`, `from_location_id`, `batch_number`, `discrepancy_reason`, `created_at`. Ограничения: PK; FK `task_id -> tasks ON DELETE CASCADE`; FK product/location. В DDL нет check на положительное `quantity_planned`.

## Остальные таблицы

### `wms.notifications`

Уведомления пользователей: `notification_id`, `user_id`, `notification_type`, `title`, `message`, `severity`, `related_task_id`, `metadata`, `is_read`, `read_at`, `created_at`. PK; FK `user_id -> public.users ON DELETE CASCADE`; FK `related_task_id -> tasks ON DELETE CASCADE`; defaults `severity='info'`, `is_read=false`, `created_at=now()`. Check на `severity` отсутствует.

### `wms.inventory_snapshots`

Исторические снимки остатков: `snapshot_id`, `snapshot_date`, `product_id`, `location_id`, `container_code`, `quantity`, `status`, `created_at`. PK и default timestamp/id. FK и unique для снимка отсутствуют.

### `wms.fbs_shipments`

Входящие FBS-сообщения: `shipment_id`, `received_at`, `raw_message`, `total_items`, `status`, `error_message`, `completed_at`. PK; check `status` in `processing/completed/partially_completed/failed/validation_failed`; defaults `received_at=now()`, `status='processing'`.

### `wms.fbs_shipment_items`

Позиции FBS и retry: `item_id`, `shipment_id`, `product_id`, `quantity`, `author`, `supply_id`, `account`, `assembly_tasks`, `warehouse_id`, `delivery_type`, `wb_warehouse`, `shipment_date`, `status`, nullable `task_resolution_status`, `error_message`, `retry_count`, `max_retries`, `next_retry_at`, `movement_id`, timestamps. PK; FK `shipment_id -> fbs_shipments ON DELETE CASCADE`; check `status` in `new/success/failed/pending_retry/retry_exhausted`; defaults `status='new'`, `retry_count=0`, `max_retries=5`. FK `movement_id -> movements` отсутствует.

### `wms.fbs_tasks` — 2026-11-16

Реестр СЗ: глобальный PK `task_id bigint`, первоначальный `product_id`,
`first_item_id`, `received_at`, `is_shipped`, `movement_id`, `movement_created_at`,
`shipped_item_id`, `shipped_at`. Composite FK movement pair → movement_registry;
first/shipped item FK → fbs_shipment_items ON DELETE RESTRICT защищают provenance.
CHECK требует либо pending без всех shipment-полей, либо полное подтверждение.
Исходные СЗ принимаются из валидированных payload, public.assembly_task не используется.

### `wms.fbs_shipment_task_results`

Текущий итог обработки каждого вхождения СЗ в FBS item: outcome, физический
effect, составные ссылки на новое/существующее movement, диагностика и счётчик
попыток. PK `result_id`; unique `(item_id, occurrence_index)`; FK к shipment и
item с `ON DELETE CASCADE`. FK к `wms.movements` отсутствуют из-за partitioned
identity; ссылки хранятся парами `(movement_id, movement_created_at)`.

### `wms.receipt_items`

Snapshot поступлений из 1С: `receipt_item_id`, `guid`, `product_id`, `quantity`, `document_number`, `supplier_name`, `supplier_code`, timestamps. PK; unique `(guid, product_id)`; FK `product_id -> public.products(id) ON DELETE RESTRICT`; check `quantity >= 0`.

## `wms.operation_locations`

Назначение: список WMS-локаций, где разрешены конкретные доменные операции.

Поля: `operation_location_id`, `operation_code`, `location_id`, `location_code`, `scope`, `is_active`, `author`, `metadata`, `created_at`, `updated_at`.

Ограничения: PK `operation_location_id`; FK `location_id -> wms.locations(location_id)`; unique index `uq_operation_locations_operation_location_scope` on `(operation_code, location_id, scope)`; check `scope in ('direct')`.

Для комплектаций используется `operation_code='kit_operations'`, `scope='direct'`, `is_active=true`. Проверка `locations.level=5` не применяется; разрешенной может быть любая активная WMS location, если она явно добавлена в allow-list.

## `wms.kit_operations`

Назначение: журнал операций комплектации и разукомплектации комплектов.

Поля: `operation_id`, `operation_location_id`, `operation_type`, `kit_product_id`, `quantity`, `location_id`, `location_code`, `author`, `status`, `created_at`, `completed_at`.

Ограничения: PK `operation_id`; FK `operation_location_id -> wms.operation_locations(operation_location_id)`; FK `kit_product_id -> public.products(id)`; FK `location_id -> wms.locations(location_id)`; check `operation_type` in `assembly/disassembly`; check `status` in `processing/completed/failed`; check `quantity > 0`.

## `wms.kit_operation_items`

Назначение: строки операций комплектов и связь строк с созданными movements.

Поля: `item_id`, `operation_id`, `role`, `product_id`, `quantity_per_kit`, `total_quantity`, `movement_id`, `movement_created_at`, `created_at`.

Ограничения: PK `item_id`; FK `operation_id -> wms.kit_operations(operation_id) ON DELETE CASCADE`; FK `product_id -> public.products(id)`; check `role` in `component_consumption/kit_result/kit_consumption/component_result`; check `quantity_per_kit > 0`; check `total_quantity > 0`. FK на `movement_id` отсутствует из-за отсутствия PK/unique constraint на parent `wms.movements`.

Роли: `component_consumption` - списание компонента при `assembly`; `kit_result` - приход готового комплекта при `assembly`; `kit_consumption` - списание комплекта при `disassembly`; `component_result` - приход компонентов при `disassembly`.

## `wms.stock_reservation_orders`

Назначение: текущее состояние мягких резервов товара по `source_type + product_id + external_order_id`. DDL таблицы находится в `scripts/migrations.sql`; применение этого SQL в конкретном окружении не подтверждено.

Ожидаемые поля по ТЗ: `reservation_order_id`, `source_type`, `product_id`, `external_order_id`, `external_status`, `is_reserved`, `reserved_qty`, `external_created_at`, `last_event_at`, `raw_payload`, `created_at`, `updated_at`.

Ожидаемое ограничение: unique `(source_type, product_id, external_order_id)`, используемый для идемпотентного UPSERT.

## `wms.stock_reservation_events`

Назначение: audit всех входящих событий мягких резервов, включая бизнес-ошибки и невалидные payload. DDL таблицы находится в `scripts/migrations.sql`; применение этого SQL в конкретном окружении не подтверждено.

Ожидаемые поля по ТЗ: `reservation_event_id`, `source_type`, `product_id`, `external_order_id`, `external_status`, `reserved_qty`, `external_created_at`, `event_received_at`, `processing_result`, `error_message`, `raw_payload`.

## `wms.v_product_availability`

Назначение: read-only view доступности товара с учетом физического available остатка и активного мягкого резерва.

Поля по `scripts/migrations.sql`: `product_id`, `physical_qty`, `reserved_qty`, `free_qty`, `shortage_qty`. `free_qty` может быть отрицательным. Применение view в конкретном окружении не подтверждено.

## FBS source (2026-06-14)

`wms.fbs_shipments.source varchar(30) NOT NULL DEFAULT standard` различает standard, external-detected и HTTP API потоки. Constraint разрешает только `standard/external_detected/http_api`; добавлены индексы `(source, received_at DESC)` и `(source, status)`.

## Re-sorting tables

- `wms.re_sorting_operations`: header, source/target SKU, integer quantity, direct location snapshot, reason/author/status/metadata/timestamps.
- `wms.re_sorting_operation_items`: две role-строки и movement identity.
- `wms.operation_locations`: поддерживает `operation_code=re_sorting_operations`.
- `wms.movements`: поддерживает `movement_type=re_sorting`, source type `re_sorting_operation`.

## KIZ import B1/B2

`wms.kiz_import_messages` хранит raw body/payload, RabbitMQ metadata, диагностические
поля, включая nullable `organization`, и B2 state `pending/applied/rejected`, result
либо deterministic business error.

`wms.kiz_import_message_kiz` имеет PK `(message_id, kiz_id)`, FK на inbox/KIZ,
`was_created` и immutable trigger. Один KIZ может быть связан с несколькими duplicate
messages. `wms.kiz.origin_type` поддерживает `warehouse_assignment` и `receipt_import`;
partial index `idx_kiz_current_receipt_origin` ускоряет current receipt identity check.
`wms.kiz.organization` — nullable immutable значение `supply.organization`; старые
KIZ остаются с `NULL`. Непустые значения индексируются `idx_kiz_organization`.

## KIZ activation

Activation расширяет существующий KIZ operation ledger: `operation_type=activate`,
`source_system=api`, client key хранится как `external_operation_id`, canonical hash —
как `request_fingerprint`, operator — как `author`, replay response — в `result_payload`.
`wms.kiz_operation_items.external_line_id` хранит KIZ code, `movement_ref=NULL`.
`wms.kiz_activation_authorizations` связывает operation/KIZ/product/location с
`txid_current()` только для разрешённого перехода lifecycle.

`guard_kiz_identity()` разрешает `registered -> active` только при activation
operation/item и authorization той же transaction и target location. Existing
`idx_kiz_active_scope` покрывает capacity count; `uq_kiz_code` покрывает code lookup.
Event `activated` имеет `from_status=registered`, `to_status=active`, loose location и
`movement_ref=NULL`.
## `wms.fbs_kiz_bindings`

Канонический immutable registry СЗ↔КИЗ для FBS Stage 1. Содержит `binding_id`,
unique `task_id`, unique `kiz_code`, nullable unique `kiz_id`, `product_id`, pointers
на первый shipment/item, `state` и timestamps. Unknown KIZ сохраняется как durable
intent без автоматического создания `wms.kiz`.

`wms.fbs_shipment_task_results` дополнена nullable полями `kiz_binding_id`,
`movement_ref`, `source_kind`, `source_location_id`, `source_container_id`.
`movement_ref` является связью конкретной СЗ с physical movement; для Stage 1
`source_container_id` всегда `NULL`.

## wms.kiz / wms.kiz_events (KIZ v1 migration)

wms.kiz: identity bigint kiz_id, глобальный unique kiz_code, product/location FK RESTRICT,
lifecycle active/error/deactivated, origin warehouse_assignment/reference,
assigned/closed/created/updated timestamptz, created_by, object metadata jsonb.
Scope активных записей — доступный россыпной остаток без партии и контейнера. КИЗ не
добавляется в ключ inventory.

wms.kiz_events: identity bigint kiz_event_id, KIZ/product/location FK RESTRICT,
event_type/from_status/to_status, author/reason, object metadata, occurred_at.
Событие assigned одно на assignment; terminal reason обязателен. Это identity audit,
не physical ledger. [DDL](../../scripts/migrations/20260906_add_kiz_v1.sql).

## `wms.movement_registry` (Stage 2A Phase 1)

Непартиционированный stable identity registry для ledger. Поля: identity PK
`movement_ref`, `movement_id`, `movement_created_at`, `registered_at`. Exact coordinate
unique и имеет composite FK RESTRICT к partitioned `wms.movements`. Mapping immutable;
новые rows создаёт movement AFTER INSERT trigger, историю — resumable batch backfill.

## `wms.kiz_movement_links` (Stage 2A Phase 2)

Два поля: `kiz_id` и `movement_ref`. Composite PK запрещает повтор одной пары; FK
RESTRICT ведут в `wms.kiz` и `wms.movement_registry`. Таблица immutable.
`wms.kiz` допускает shipped/current location NULL. `wms.kiz_events` получает nullable
`movement_ref`; composite FK `(kiz_id,movement_ref)` гарантирует association того же KIZ.

## KIZ operation tables (Stage 2A Phase 3)

`wms.kiz_operations`: identity PK, operation_type, source_system,
external_operation_id, SHA-256 request_fingerprint, author, nullable-during-transaction
result_payload и timestamps. Business key уникален.

`wms.kiz_operation_items`: identity PK, operation FK, external_line_id, nullable
movement_ref и created_at. Строка уникальна по operation/external line; movement_ref
уникален и имеет FK на registry. Product/quantity/location здесь не хранятся.

### `wms.kiz_location_update_authorizations`

Transaction-bound таблица Phase 4. PK `(transaction_id,kiz_id)`, FK на operation item
и KIZ. Успешный deferred check удаляет строки; history остаётся в operations/movements/links.

### `wms.kiz_shipment_authorizations`

Transaction-bound таблица Phase 5: transaction/item/KIZ identity, expected product,
source и item quantity. PK `(transaction_id,kiz_id)`, FK на operation item и KIZ.
Она не хранит shipment history и пуста после успешного deferred commit check.

## Container B1 overlay

После `20260915_add_container_b1_contract.sql`: `containers.location_id/status` NOT NULL;
checks фиксируют flat parent, непустой QR без краевых пробелов, statuses
`empty/open/sealed/blocked`, types `pallet/box/cage/trolley`. Identity trigger запрещает
QR/container_id update и hard delete. `container_contents` использует
`UNIQUE NULLS NOT DISTINCT (container_id,product_id,batch_number,status)`.

## Container B2.1 operation graph

- `wms.container_operations` — idempotency key, request fingerprint и immutable result.
- `wms.container_operation_items` — exact fill lines с FK на container/product и двумя
  FK на `wms.movement_registry`.
- `wms.movements.source_type='container_operation'` связывает ledger pair через
  `source_id/source_item_id`.
- Quantitative state остаётся transitional dual projection:
  `wms.inventory.container_code + wms.container_contents`.

## Container B3 additions

`container_operations.container_id` — immutable target FK, в том числе для itemless empty
move. `container_operation_items.movement_ref` хранит single move transfer; существующие
outgoing/incoming refs используются fill/extract/unpack-all. Physical ledger остаётся
`movements`, stable identity — `movement_registry`.

## Container Stage 3C C1 additions

`wms.kiz.container_id` — direct container holder FK. Индекс
`idx_kiz_active_container_product` покрывает active contained product lookup.
`wms.kiz_events.container_id` хранит terminal diagnostic holder snapshot.
`wms.kiz_container_holder_authorizations` существует только внутри controlled transaction
и очищается deferred completeness trigger.
