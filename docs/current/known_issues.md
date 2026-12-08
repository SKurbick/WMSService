# Known Issues

Источник: [`wms_schema.sql`](../archive/snapshots/wms_schema.sql), [`risk_map.md`](../archive/audits/risk_map.md), [`functions.md`](../database/functions.md), [`indexes_constraints.md`](../database/indexes_constraints.md), [`invariants.md`](invariants.md).

## 1. `unpack_from_container` конфликтует с constraints

- Triage: `confirmed-in-snapshot`, runtime verification required
- Verified: 2026-08-07 по `wms_schema.sql` function и checks

- Severity: high
- Affected tables/functions: `wms.unpack_from_container`, `wms.container_contents`, constraints `container_contents_quantity_check`, `chk_content_status`.
- Possible impact: полная распаковка товара из контейнера может падать check violation, потому что функция сначала делает `quantity = 0`, тогда как DDL требует `quantity > 0`; последующий перевод scope в `removed` уже не выполняется.
- Recommended next action: выбрать целевую модель распаковки: разрешить `quantity = 0/status = empty` миграцией или изменить функцию на существующие статусы `removed/replaced` без нулевого active content; после решения добавить regression test на полную и частичную распаковку.

## 2. Positive quantity constraint остаётся `NOT VALID`

- Triage: `confirmed-in-runtime`, cleanup and validation required
- Verified: 2026-08-08; runtime содержит constraint на parent/partitions и одну legacy violation

- Severity: high
- Affected tables/functions: `wms.movements`, partitions `wms.movements_2026_01` ... `wms.movements_2026_12`, `wms.update_inventory_from_movement`.
- Possible impact: constraint защищает новые и изменяемые строки, но `NOT VALID` не доказывает отсутствие legacy movements с `quantity <= 0`; runtime-аудит обнаружил одну legacy violation.
- Recommended next action: идентифицировать legacy violation на согласованном окружении и выполнить `VALIDATE CONSTRAINT` только после очистки или принятия исторических данных.

## 3. Movement side constraint остаётся `NOT VALID`

- Triage: `confirmed-in-runtime`, validation pending
- Verified: 2026-08-08; runtime содержит constraint на parent/partitions, legacy violations не найдены

- Severity: high
- Affected tables/functions: `wms.movements`, `wms.update_inventory_from_movement`.
- Possible impact: constraint защищает новые и изменяемые строки, но `NOT VALID` не доказывает отсутствие legacy movements без обеих сторон; runtime legacy violations не обнаружены.
- Recommended next action: после подтверждения владельцем БД выполнить `VALIDATE CONSTRAINT` после решения по историческим данным.

## 4. Parent `wms.movements` без PK

- Triage: `resolved-in-phase1`, production application and backfill pending
- Verified: 2026-09-10 на PostgreSQL 17 integration tests

- Severity: medium
- Affected tables/functions: `wms.movements`, all movement partitions, consumers of `movement_id`, `wms.fbs_shipment_items.movement_id`, `wms.tasks.related_movement_id`.
- Current resolution: Phase 1 добавляет DB-level unique точной пары `(movement_id, created_at)` и stable `movement_ref` через registry с composite FK.
- Recommended next action: применить migration и завершить coverage backfill; legacy consumers переводить на `movement_ref` только отдельными scoped изменениями.

## 5. `container_code` без FK на `containers.qr_code`

- Triage: `confirmed-in-snapshot`, open design decision DB-03
- Verified: 2026-08-07 по constraints snapshot

- Severity: medium
- Affected tables/functions: `wms.inventory.container_code`, `wms.movements.container_code`, `wms.containers.qr_code`, `wms.sync_container_to_inventory`, `wms.move_container_inventory`, `wms.unpack_from_container`.
- Possible impact: в остатках и движениях могут появиться orphan container codes; связь `containers`, `container_contents`, `inventory` и `movements` может разойтись.
- Recommended next action: решить, является ли `container_code` обязательной ссылкой на container или историческим текстовым снимком; если это ссылка, добавить FK или перейти на `container_id` с сохранением QR в audit metadata.

## 6. `find_available_location` не резервирует место

- Triage: `accepted-limitation`, open design decision LOC-06
- Verified: 2026-08-07 по PL/pgSQL snapshot и advisory-only API contract

- Severity: medium
- Affected tables/functions: `wms.find_available_location`, `wms.locations`, `wms.inventory`, `public.products`.
- Possible impact: параллельные операции могут выбрать одну и ту же ячейку; функция учитывает вес, но не резервирует capacity и не учитывает объем, `is_pickable` или блокировки адреса.
- Recommended next action: определить модель резервирования/блокировки адреса; для размещения использовать транзакционный сценарий с повторной проверкой capacity под lock или отдельную таблицу reservations/locks.

## 7. `generate_location_path` не обновляет потомков при смене parent

- Triage: `confirmed-in-snapshot`, open design decision LOC-04
- Verified: 2026-08-07 по trigger function snapshot

- Severity: medium
- Affected tables/functions: `wms.locations`, `wms.generate_location_path`, `trg_generate_location_path`, LTREE queries через `locations.path`.
- Possible impact: после смены `parent_location_id` у узла его потомки сохранят старые `path`; дерево через FK и дерево через LTREE начнут расходиться.
- Recommended next action: либо запретить смену parent для локаций с потомками, либо реализовать каскадное обновление `path` потомков в одной транзакции и покрыть тестами.

## 8. FBS `movement_id` без FK

- Triage: `partially-mitigated`, stable registry ready; legacy FBS link unchanged
- Verified: 2026-09-10 по Phase 1 migration и FBS PostgreSQL regression

- Severity: medium
- Affected tables/functions: `wms.fbs_shipment_items.movement_id`, `wms.movements`.
- Possible impact: FBS item может ссылаться на несуществующее или неверное движение; аудит списаний и retry-result reconciliation становятся ненадежными.
- Recommended next action: при отдельной FBS KIZ/link migration хранить `movement_ref` с FK на `movement_registry`; legacy `movement_id` массово не менять в Stage 2A Phase 1.

## 9. Read-then-write операции без `SELECT FOR UPDATE`/advisory locks

- Triage: `partially-mitigated`, runtime verification required
- Verified: 2026-08-07; kit/re-sorting используют locks, перечисленные legacy DB functions в snapshot — нет

- Severity: high
- Affected tables/functions: `wms.unpack_from_container`, `wms.block_empty_container`, `wms.find_available_location`, `wms.move_container_inventory`, `wms.container_contents`, `wms.containers`, `wms.inventory`, `wms.locations`.
- Possible impact: параллельные распаковки, блокировка контейнера одновременно с добавлением contents, выбор свободной ячейки и перемещение контейнера могут принимать решения на устаревших данных.
- Recommended next action: определить критические секции и порядок lock acquisition; добавить row-level locks или advisory locks для операций, где проверка и изменение должны быть атомарны.

## 10. `inventory_snapshots` без FK и unique

- Triage: `confirmed-in-snapshot`, open design decision DB-03
- Verified: 2026-08-07 по snapshot constraints

- Severity: low
- Affected tables/functions: `wms.inventory_snapshots`, `public.products`, `wms.locations`.
- Possible impact: snapshots могут содержать ссылки на несуществующие товары/локации или дубли одного и того же снимка, что искажает исторические отчеты.
- Recommended next action: решить, являются ли snapshots immutable audit data или derived cache; добавить FK/unique constraints либо documented cleanup/rebuild process.

## 11. `notifications.severity` без check constraint

- Triage: `confirmed-in-snapshot`, low priority
- Verified: 2026-08-07 по snapshot constraints

- Severity: low
- Affected tables/functions: `wms.notifications`.
- Possible impact: UI/API могут получить неизвестное значение severity, несмотря на комментарий `info`, `warning`, `critical`.
- Recommended next action: добавить check constraint или явно документировать, что severity свободный текст.

## 12. Дублирующие индексы на unique columns

- Triage: `confirmed-in-snapshot`, runtime plan verification required
- Verified: 2026-08-07 по snapshot indexes/constraints

- Severity: low
- Affected tables/functions: `wms.containers.qr_code`, `wms.locations.location_code`, indexes `idx_containers_qr`, `idx_locations_code`, unique constraints `containers_qr_code_key`, `locations_location_code_key`.
- Possible impact: лишняя стоимость insert/update и обслуживания индексов без очевидной пользы для чтения.
- Recommended next action: проверить query plans и удалить явные дублирующие индексы миграцией, если они не нужны для особых сценариев.

## External FBS MVP: оставшийся техдолг (2026-06-14)

- Triage: `confirmed-in-code`, runtime integration verification required
- Verified: 2026-08-07 по consumer/retry code и FBS transaction documentation

Исправлены гонка из-за игнорирования результата UPDATE `assembly_task.is_shipped` и разрыв между movement и item success/movement_id.

Остаются: ранний ACK; отсутствие message-level event_id/inbox/outbox; recovery зависших `processing/new`; retry worker без `FOR UPDATE SKIP LOCKED`; группировка только по product; `movement_id` без устойчивого FK и типа bigint; lookup location через отдельное соединение; отсутствие сверки product_id с assembly task; отсутствие integration-тестов транзакции с реальным PostgreSQL trigger.


## Kit operations MVP: ограничения (2026-07-08)

- Triage: `accepted-limitation`
- Verified: 2026-08-07 по schemas, service и SQL queries

- Severity: medium
- Affected endpoints/tables: `POST /api/kit-operations`, `wms.operation_locations`, `wms.kit_operations`, `wms.kit_operation_items`, `wms.movements`, `wms.inventory`.
- Subtree mode не реализован: `scope='direct'` использует только остатки на выбранной `location_id`, дочерние адреса не учитываются.
- Container stock для kit operations не поддерживается: расход возможен только из
  россыпного остатка с `container_code IS NULL`; при наличии остатка только в контейнере
  endpoint возвращает conflict.
- Batch stock для расхода kit operations не поддерживается: MVP расходует только строки с `batch_number IS NULL`.
- Retry/idempotency key для kit operations не реализован: повторный одинаковый HTTP-запрос не дедуплицируется.
- Внешняя синхронизация с 1С для kit operations не выполняется.
- Recommended next action: перед расширением MVP отдельно спроектировать subtree semantics, расход из контейнеров/партий, idempotency key и внешнюю интеграцию, чтобы не ломать event log `wms.movements`.

## Re-sorting verification limits

- Triage: `runtime-verification-required`
- Verified: 2026-08-07 по migration и unit/contract test boundary

Unit/SQL-contract тесты не заменяют integration verification на PostgreSQL с фактическими movement triggers и partitions. Перед production rollout требуется применить миграцию на stage и прогнать atomicity/concurrency scenarios на реальной БД.

## KIZ activation: container и последующие lifecycle operations вне scope

- Triage: `accepted-limitation`, open question KIZ-04
- Verified: 2026-10-01 по activation service/API scope

Явная loose activation `registered -> active` реализована. Activation напрямую в
container и automatic activation остаются вне scope. Карточка, список, история,
explicit transfer/ship и FBS KIZ Stage 1 доступны в объединённой версии.
## FBS KIZ Stage 1

- Active KIZ внутри container намеренно не поддерживается: возвращается `KIZ_CONTAINER_SHIPMENT_UNSUPPORTED`; container shipment относится к Stage 2.
- Для работы Stage 1 обязательны обе write-migrations от `20261002`; deploy кода раньше schema migration несовместим.
- Первоначальный `chk_fbs_task_result_written_off_source` запрещал старому коду писать legacy `written_off` rows после schema-first deploy. `20261005_fbs_stage1_backward_compat_hotfix.sql` разрешает только две согласованные формы: все source-поля `NULL` для legacy либо полностью заполненная Stage 1 identity.

## KIZ v1: эксплуатация и границы

- Runtime роль vector_admin является superuser/owner member и может отключать guards,
  выполнять TRUNCATE и произвольные KIZ SQL writes. [Read-only проверка и ужесточение](../database/kiz_v1_runtime_check.md).
- Recalculate берёт table locks на movements/inventory. Запускать как maintenance;
  возможны ожидание writers и deadlock с существующим обратным lock order.
  40001/40P01 дают 409; клиент повторяет операцию целиком.
- Неатомарность task orchestration остаётся техдолгом: guard откатывает запрещённый
  movement, но не превращает ранее раздельные task writes в единую transaction.
- FBS product-group atomicity сохранена; существующий retry-claim техдолг не устраняется.
  KIZ failures failed без retry; serialization failures имеют bounded retry.
  Worker теперь декодирует JSON-строку assembly_tasks, иначе retry asyncpg rows был невозможен.
- Raw KIZ INSERT вне сервисного lock/touch протокола не поддерживается; DB constraints
  сами по себе не заменяют assignment transaction. Нет защиты от умышленного superuser.
- Stage 2A Phase 1–4 применены владельцем БД. Phase 5 explicit shipment реализована,
  но её migration требует проверки production apply. Container holder, receipt import
  и FBS KIZ Stage 1 реализованы; batch и kit/re-sorting identity lifecycle остаются вне scope.

## Container Stage 3B: состояние после объединения B1–B4 и C1

- Register поддерживает создание пустого контейнера; содержимое добавляется controlled fill.
- Controlled extract, move и unpack-all реализованы; legacy move/unpack пути закрыты B4.
- Generic movement с container_code отклоняется; поддерживаемые container writers защищены B4.
- Stage 3C holder КИЗ внутри контейнера реализован. Nested containers и отдельная
  карточка истории container operation B5 остаются вне scope.
- Production runtime role superuser; минимизация grants требует отдельного rollout.

## После Container B3

После B4 generic movement writers не являются допустимым путём изменения контейнерного
остатка. B3 проверяет contents/inventory invariant и откатывается при несогласованности.

## Container B4 remaining infrastructure debt

- Runtime connection `vector_admin` остаётся superuser. Цель — отдельная non-owner runtime
  role с минимальными table/sequence/function grants и отдельной migration owner role.
- B4 service и DB trigger закрывают supported generic container writes, но superuser способен
  отключить triggers или выполнить произвольный SQL; credential cutover вынесен отдельно.
- `container_code` остаётся text reference без FK; B4 audit-summary обнаруживает orphan values.
- `sync_container_to_inventory()` остаётся compatibility trigger для controlled fill suppression;
  прямой active-content insert не является supported API и упадёт на B4 movement guard.

## Аудит учёта партий — 2026-12-04

Статус: анализ кода и SQL в репозитории; production runtime не проверялся.
Запрос: развить разделение физического товара без КИЗ по `batch_number`, включая
контейнеры. Источник значения партии намеренно не выбран; привязка к GUID документа
не является принятым решением. Это аудит, а не изменение бизнес-правил.

### Существующая основа

- `inventory` различает `(product_id, location_id, status, batch_number, container_code)`;
  `container_contents` — `(container_id, product_id, batch_number, status)`.
  Уникальность использует `NULLS NOT DISTINCT`: остаток без партии отдельный.
- `movements`, `task_items`, `container_operation_items` содержат `batch_number`.
  В базовой DDL физические поля партии имеют тип `varchar(50)`.
  Отдельного справочника партий и FK на партию в исследованной модели нет.
- Generic movements передают партию в SQL и работают только с россыпью.
  Контейнерные fill/extract/move/unpack-all сохраняют партию в movements и составе,
  используют транзакции, блокировки и idempotency keys. Вложенность не заменяет
  партию: товар учитывается в непосредственном контейнере.
- SQL контейнерных операций сравнивает партии через `IS NOT DISTINCT FROM`.
  Один контейнер может содержать несколько партий одного SKU.
- Task stock selection и movements передают точную партию; `null` означает
  остаток без партии, а не выбор любой партии. Suggestions сортируют остатки по
  `inventory.created_at` внутри запрошенного product/batch scope; это не выбор
  старейшей партии из всех партий и не FEFO.
- Детальные inventory/container views и movements возвращают партию;
  системная сверка и пересчёт группируют ledger по партии. Дневная история,
  turnover и мягкие резервы агрегируют SKU без разделения на партии.

### Ограничения и дефекты перед расширением

1. **Смешанный SKU: партии и активные КИЗ.**
   `ContainerFillService.fill_in_transaction` и `ContainerExtractService.extract`
   вычитают count всех active КИЗ SKU в holder из physical конкретной партии,
   хотя active КИЗ обеспечиваются только `batch_number IS NULL`.
   Пример: партия A = 5 единиц и отдельный остаток без партии с 2 active КИЗ;
   запрос упаковки/извлечения всех 5 единиц A отклоняется проверкой `5 - 2 < 5`.
   Это ложный дефицит, найденный по коду; DB-воспроизведение ещё требуется.
2. **Перемещение смешанного контейнера.**
   `ContainerMoveService._move_in_transaction` возвращает `KIZ_BATCH_NOT_SUPPORTED`,
   если есть content с non-null batch и active КИЗ того же SKU в контейнере,
   даже при наличии отдельного корректного content без партии для этих КИЗ.
   Проверка применяется также к контейнерам при перемещении дерева.
   Unpack-all группирует КИЗ только с content без партии; аналогичного blanket
   запрета в его коде нет. Нужен согласованный регрессионный сценарий.
3. **FBS не выбирает партии.** Обе ветки создания `MovementCreate` в
   `write_off_fbs_handler.py` оставляют batch/container `None`.
   KIZ shipment использует точный available loose scope без партии.
   Партийный остаток не является автоматическим источником этих списаний.
   Прямое списание из контейнера также не реализовано этим flow.
4. **Комплектация и пересортица.** `queries/kit_operations.py` и
   `queries/re_sorting_operations.py` расходуют только available loose stock
   с `batch_number IS NULL`; создаваемые результаты также без партии.
   Сохранение происхождения при преобразовании SKU требует отдельного правила.
5. **Пустая строка и NULL.** Container schema допускает `batch_number=''`,
   generic movement schema не задаёт max_length и единую нормализацию.
   В исходной runtime DDL `update_inventory_from_movement` расход сравнивает через
   `COALESCE(batch_number, '')`, тогда как уникальный ключ различает NULL и ''.
   Замена этой функции в последующих миграциях репозитория не найдена.
   При одновременном существовании NULL/'' возможен расход двух строк вместо одной;
   fill дополнительно объединяет эти значения в `_scope_key` через `or ''`.
   Перед внедрением нужны проверка фактической функции БД, аудит данных и единый
   контракт пустого значения; изменение DB function потребует миграции.
6. **Отчёт по партиям может завышать количество.** `GET_BATCHES_REPORT` в
   `queries/reports.py` соединяет inventory со всеми receive movements SKU/партии
   до `SUM(i.quantity)`. При двух receive movements один inventory row попадает
   в сумму дважды. Название FIFO/FEFO не означает наличия срока годности или
   автоматического выбора партии.
7. **Приход и история происхождения.** `receipt_items` — текущий snapshot с
   уникальностью `(guid, product_id)`, без batch dimension. Read API истории
   поступления не является writer партий. Произвольные партии нескольких строк
   одного SKU/документа не представлены этой моделью. Актуальный внешний writer
   поступлений и коррекций нужно проверить отдельно перед изменением интеграции.
8. **Заявки и резервы.** В представлении дочерних recount/discrepancy задач
   `TaskService.get_task_by_id` возвращает `batch_number=None` для metadata items.
   Мягкий резерв имеет размерность SKU/order, не batch; это не резерв партии.
   Неатомарность task orchestration остаётся существующим ограничением при
   конкурирующем расходе. Переназначение партии существующего остатка отдельной
   поддерживаемой операцией не найдено; прямой UPDATE inventory нарушает ledger.

### Проверки

Запущены существующие schema-тесты B2.1/B2.2/B3/C1, `test_system_integrity.py`
и integration suites fill/extract/move/unpack-all/C1: **64 passed, 79 skipped**.
PostgreSQL suites пропущены без `KIZ_TEST_DSN`; конкурентное поведение и найденные
смешанные сценарии этим запуском не подтверждены. Новые тесты и исправления в рамках
аудита не добавлялись. Открытые решения — в `open_questions.md`, раздел аудита партий.
