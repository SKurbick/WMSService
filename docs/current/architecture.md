# Architecture Notes

Статус: `CURRENT`.

## Общая архитектура

Сервис построен слоями:

- API endpoints принимают запросы и вызывают сервисы.
- Services содержат основную бизнес-логику.
- Repositories инкапсулируют SQL-вызовы через `asyncpg`.
- SQL хранится отдельно в `app/infrastructure/database/queries`.

DI находится в `app/api/v1/dependencies.py`.

## База данных

Проект не использует ORM. Все операции идут через `asyncpg.Pool`.

Важная часть бизнес-логики находится в БД:

- генерация `location_code` и LTREE `path`;
- обновление `inventory` из `movements`;
- регистрация контейнера;
- распаковка контейнера;
- поиск доступной ячейки;
- summary позиций заявки.

Без DDL/миграций невозможно полностью подтвердить constraints, индексы, foreign keys и блокировки.

## Event sourcing остатков

В описании FastAPI и системных endpoint'ах явно заявлен Event Sourcing через `movements`.

Фактическая модель:

- `wms.movements` - журнал событий;
- `wms.inventory` - текущая проекция;
- `validate-integrity` сверяет проекцию с журналом;
- `recalculate-inventory` пересоздает проекцию из журнала.

## Транзакции

Явно транзакционные места:

- `MovementService.create_movement` - весь batch movements в одной транзакции.
- `MovementService.create_movement_in_transaction` - вставка movements внутри внешней транзакции.
- `TaskRepository.create` - создание заявки и позиций в одной транзакции.
- `handle_write_off_fbs` - создание shipment_items в транзакции.
- ФБС-списание каждой группы product_id - validate assembly tasks и create movement в одной транзакции.
- Retry worker повторяет ту же транзакционную схему для ФБС.

Потенциально неатомарные сценарии:

- `TaskService.complete_task` обновляет позиции, создает дочернюю заявку, меняет статусы, создает уведомления и movements через несколько repository/service calls без общей транзакции на весь сценарий.
- `TaskService.approve_discrepancy` создает movements и меняет статусы через несколько отдельных операций.
- `ContainerService.update_container_location` полагается на update и триггер БД, но в Python нет отдельной транзакции вокруг проверки статуса и update.

## Фоновые процессы

При `settings.CONSUMER_ENABLED = True` lifespan запускает:

- RabbitMQ consumer;
- retry worker.

Consumer:

- читает `settings.FBS_DELIVERED_QUEUE`;
- сохраняет raw JSON в БД;
- ACK'ает сообщение после записи raw;
- валидирует и запускает ФБС-обработчик.

Retry worker:

- спит 5 минут между итерациями;
- выбирает `pending_retry` items с `next_retry_at <= now()`;
- группирует по shipment и product;
- повторяет списание;
- пересчитывает статус shipment.

## Ошибки

В проекте есть middleware обработки ошибок (`app/middleware/error_handler.py`) и доменные исключения (`app/core/exceptions.py`). В этой первичной карте детали middleware не описаны, так как задача была сфокусирована на домене WMS.

## Документационные ограничения

- Нет миграций и DDL.
- Нет тестов, по которым можно подтвердить expected behavior.
- Нет тел PostgreSQL-функций и триггеров.
- Некоторые критичные инварианты, вероятно, обеспечиваются БД, но это не проверяется из репозитория.

## RabbitMQ consumers

В lifespan запускаются независимые consumer-задачи:

- `start_consumer()` для FBS write-off, если `settings.CONSUMER_ENABLED = True`; очередь - `settings.FBS_DELIVERED_QUEUE`;
- `start_stock_reservation_consumer()` для мягких резервов, если `settings.RESERVATION_CONSUMER_ENABLED = True`; очередь - `settings.STOCK_RESERVATION_QUEUE`.

Reservation consumer использует `passive=True`, поэтому ожидает заранее созданную очередь и не пересоздает её. Если сообщений нет, цикл `async for message in queue` ждет новые сообщения и не обращается к БД.

## External FBS pipeline (2026-06-14)

Consumer `start_consumer` передаёт payload из `FBS_DELIVERED_QUEUE` в общий FBS
processing flow с источником `standard`. Неиспользуемый external FBS consumer
удалён 2026-11-30. Исторические shipment с источником `external_detected` сохраняются
и доступны через существующие history/retry flows. Retry worker запускается
при `CONSUMER_ENABLED=true`.

СЗ регистрируются в `wms.fbs_tasks` при сохранении items. Транзакция одной product
group включает блокировку реестра, movement, inventory trigger, подтверждение
`fbs_tasks.is_shipped` с точной movement identity и update результатов/items.
Критический пересчёт shipment выполняется внутри product-group транзакции;
после групп сохраняется совместимый повторный пересчёт.


## Kit operations pipeline (2026-07-07)

Kit operations реализованы как синхронный HTTP flow без RabbitMQ, без 1С и без внешней синхронизации. API слой вызывает `KitOperationService`, сервис работает через `KitOperationRepository` и SQL из `app/infrastructure/database/queries/kit_operations.py`.

Write path `POST /api/kit-operations` выполняется в одной DB transaction:

- проверка `location_code` и активной allow-list строки `wms.operation_locations` для `kit_operations/direct`;
- проверка комплекта и компонентов по `public.products.kit_components`;
- advisory lock по `kit_product_id + location_id`;
- `SELECT ... FOR UPDATE` по расходной loose inventory;
- insert в `wms.kit_operations`;
- insert строк `wms.kit_operation_items`;
- insert movements `kit_assembly` или `kit_disassembly`;
- completion операции.

`scope='direct'` намеренно не использует subtree: запросы остатков работают по точному `inventory.location_id = operation_locations.location_id`. Container stock и batch stock в MVP не расходуются; расход поддержан только для `status='available'`, `batch_number IS NULL`, `container_code IS NULL`.

Идемпотентный ключ и retry orchestration для kit operations отсутствуют. Повторный HTTP-запрос является новой операцией.

## Re-sorting operations

Модуль следует endpoint/schema/service/repository/query архитектуре kit operations. Write flow использует одну asyncpg connection и transaction. Allow-list блокируется `FOR SHARE`, каноническая пара SKU — transaction advisory lock, source loose inventory — `FOR UPDATE`. Inventory изменяется только movement trigger.


## KIZ import raw inbox

Отдельный `start_kiz_import_consumer()` пассивно подключается к существующей очереди
`adapter.wms` и не использует FBS/reservation processing. Очередь получает
`events.local` и `events.international` из `adapter.events`; оба типа используют
один контракт payload, schema_version=1. Адаптер передаёт bytes
и RabbitMQ metadata в `KizImportService`, repository записывает одну строку
`wms.kiz_import_messages` в отдельной транзакции. Consumer ACK-ает сообщение только после
регистрации КИЗ или сохранения бизнес-отказа; ошибка БД приводит к NACK/requeue.

R1 является только ingestion/audit слоем: raw body и parsed JSON сохраняются без
складских операций. Consumer выключен по умолчанию настройкой
`KIZ_IMPORT_CONSUMER_ENABLED=false` и запускается независимой lifespan task.
Перед business apply service преобразует envelope в памяти в существующий
контракт supply/wild_groups. Исходные envelope и RabbitMQ metadata сохраняются
без изменений. Неподдерживаемые типы/версии сохраняются как business rejected;
старые сообщения supply/wild_groups остаются доступны для replay.
Exchange/routing key settings диагностические; consumer не изменяет bindings.

## KIZ import controlled business apply

B2 запускается consumer сразу после inbox commit или явно через `POST /api/kiz-import/messages/{message_id}/process`.
Service блокирует inbox row, товары и существующие KIZ в детерминированном порядке.
Receipt и inventory читаются только для информационного снимка, без блокировок и ограничений регистрации. Business
apply выполняется во вложенном savepoint: любой конфликт откатывает KIZ/events/links
целиком, после чего outer transaction фиксирует `business_status=rejected`.

Успех создаёт `registered` rows в `wms.kiz`, registration events и immutable
provenance `wms.kiz_import_message_kiz`; movements, inventory и receipt_items не изменяются.
Registration не проверяет unidentified physical capacity и receipt quantity limit.
Диагностика receipt/stock читается одним SELECT без блокировок и не ограничивает регистрацию. Replay applied message
пересчитывает counters по immutable links и возвращает `new=0`.

## KIZ activation

Внешняя активация с упаковкой: [контракт](../flows/kiz_activation_queue.md).
Отдельные `app/activation_consumer.py` и retry worker используют durable inbox
`kiz_activation_messages` и реестр `kiz_activation_requests`. Общая операция
вызывает `activate_in_transaction` и `fill_in_transaction` на одном соединении.
HTTP методы сохраняют собственные transaction wrappers; stock receive не добавлен.
Consumer включается отдельным флагом; новая очередь не использует adapter.wms.

Activation использует endpoint/schema/service/repository/query boundary и одну asyncpg
transaction. Сначала сериализуется запись общего KIZ operation ledger, затем KIZ rows блокируются
по sorted codes. Для каждого `(location, product)` берутся advisory lock и exact loose
inventory row lock; capacity считается по active KIZ. Operation items с KIZ code и
отдельные `kiz_activation_authorizations` создаются до KIZ update; authorization
служит transaction-scoped разрешением для identity guard.

После `registered -> active` записывается immutable `activated` event без movement
link. Operation завершается saved response JSON в той же transaction. Rollback отменяет
весь batch. Existing movement DB guard продолжает защищать active KIZ.
## FBS KIZ Stage 1

Граница идемпотентности — `wms.fbs_tasks.task_id`, а не RabbitMQ message. Durable intent
СЗ↔КИЗ хранится в `wms.fbs_kiz_bindings`; повторные delivery создают новый
per-occurrence result, но не новый physical effect. Product transaction блокирует
СЗ, bindings, KIZ и source inventory в каноническом порядке. Источники группируются
по location, поэтому одна product group может атомарно создать несколько movements.
Каждый task result хранит свой `movement_ref`.

KIZ lifecycle меняется только через controlled operation protocol. Shipment
разрешает `registered -> shipped` из FBS zone и loose `active -> shipped` из текущего
holder. Container-held KIZ в этот protocol не входит.
