# Business Rules

Статус: `CURRENT`.

## Проверка выпуска QR контейнера — 2026-12-15

- Системным выпуском считается точное попадание QR `C-[0-9]{8}` в сохранённый
  диапазон `wms.container_label_batches`, включая резерв до создания PDF.
- Счётчик номеров и наличие контейнера не являются доказательством выпуска.
- Проверка выпуска не подтверждает физическую печать, не регистрирует контейнер
  и не запрещает register принимать внешние QR. [Контракт](../flows/container_labels.md).

## Учёт партий — согласованные требования 2026-12-09

Реализовано в ветке `feature/document-batches`; вступает в силу после миграции
`20261209_add_document_batches.sql` и обновления обоих сервисов (WMSService и
receipt writer 1CRoutingAPI). Ранее описанные ограничения kit/re-sorting без партий
ниже относятся к прежнему MVP.

- `batch_number` — GUID документа поступления; отображается актуальный
  `document_number` через связь по GUID. Изменение номера не меняет партию.
- Поступление связано с документом. Корректировки и старые остатки могут иметь
  `batch_number=null`; массовая привязка старых остатков не добавляется.
- Просмотр товаров документа показывает текущие остатки с адресами и контейнерами.
  Документы зоны определяются положительным текущим остатком в её subtree,
  включая контейнеры; статусы учитываются раздельно.
- FBS может расходовать любую доступную россыпь своей зоны из нескольких партий
  и без партии; движения фиксируют фактические партии. Это не отменяет защиты КИЗ.
- Пересортица сохраняет партию: расход исходного SKU и приход целевого SKU имеют
  одинаковый `batch_number`, включая null. При расходе нескольких партий результат
  не объединяется в одну партию: сохраняется количество по каждой исходной партии.
- Комплектация и разукомплектация допускают расход товара из одной или нескольких
  партий; результат всегда получает `batch_number=null`. Это временное согласованное
  правило независимо от числа исходных партий. Исходные партии и количества
  сохраняются в расходных движениях и деталях истории операции.
- Для обратной совместимости kit/re-sorting запросы без новых параметров продолжают
  расходовать только остаток без партии. Отсутствие/null партии сами по себе не
  включают автоматический расход партий.
- Расширение существующих POST: необязательный `stock_selection`
  со значениями `unbatched` (default, прежнее поведение) и `auto` (любая доступная
  россыпь, включая несколько партий и остаток без партии). Указанный GUID источника
  ограничивает расход точной партией и имеет приоритет над автоматическим выбором;
  при нехватке этой партии fallback на другую не выполняется.
- В сборке точная партия при необходимости задаётся отдельно для каждого
  компонента через `source_batches: {product_id: guid}`; при разборке ключом является
  kit_product_id. Пересортица принимает `batch_number`. Единый GUID всей сборки
  не требуется. Без точного GUID действует
  выбранный `stock_selection`. При `auto` null/отсутствие GUID не ограничивает выбор.
- Автовыбор сначала расходует доступное количество без партии, затем партийную
  россыпь в стабильном порядке `inventory.created_at, inventory_id`; это технический
  порядок, а не гарантия FIFO по дате документа. Защищённые active КИЗ количества
  исключаются. Нехватка допустимого количества откатывает операцию целиком.
- URL и существующие поля POST/GET kit/re-sorting сохраняются; детали истории
  расширяются фактическими партиями и количествами. Новые write endpoints не нужны.
  Generic movements/container operations сохраняют точную семантику `batch_number`:
  null — без партии. Автоматический выбор вводится только в описанных flows.
- Документы и актуальные номера читаются через view `wms.receipt_documents` из
  существующих snapshot/legacy реквизитов; остатки не являются хранилищем номера.
  Новые receive из 1CRoutingAPI несут GUID. `receipt_items.stock_batch_number`
  помечает исходный physical scope только новых snapshot-строк. Коррекции документа
  используют этот же scope; у старых документов он остаётся null. Ручной adjust
  без партии по-прежнему допустим. Обновление документа не назначает партии старому
  остатку и не переносит его в новую партию.

## Размер сообщений активации из очереди — 2026-12-02

- Снят числовой предел 1000 КИЗов на сообщение, товарную строку и контейнерную группу.
  Quantity остаётся положительным целым числом и обязано совпадать с числом кодов строки.
- Уникальность после нормализации, принадлежность товару/распределению, физические
  остатки и статусы проверяются как прежде. Активация и все упаковки атомарны.
- Бюджеты времени/блокировок сохраняются; большие сообщения не делятся автоматически
  на отдельные транзакции. Число товарных строк ограничено 1000, контейнерных групп — 100.
- Изменение требует выкладки кода, миграция БД не нужна.

## Вложенные контейнеры — реализация 2026-12-01

Вступает в силу после миграции и обновления всех writers на окружении.
Контейнеры образуют ациклическое дерево произвольных типов; один непосредственный
родитель, единый адрес всех узлов. Товар и КИЗ-holder хранятся только в фактическом
прямом контейнере. Сводка предка вычисляется без копирования товара.

Attach/detach/reparent сохраняют поддерево и работают на одном адресе без движений
остатка. Detach-all снимает непосредственных детей. Unpack-all выгружает только
прямой товар в россыпь и сохраняет детей; при оставшихся детях узел остаётся open.
Empty означает отсутствие и прямого товара, и детей. Fill/extract во вложенный узел
разрешены при открытой цепочке. Перемещается только корень, атомарно со всеми узлами.

Sealed/blocked выставляются явно клиентом. Sealed предок защищает вложенный состав;
sealed узел можно снять/вложить без изменения его товара, если родители открыты.
Blocked потомок запрещает перенос затронутого поддерева, но не запись в соседнюю
доступную ветку. Открытие/разблокировка требуют автора, причины и явного целевого
статуса; статусы потомков не меняются. Товарные операции не ставят sealed/blocked.

Прежний items/необязательный containers контракт очереди активации сохраняется,
включая отсутствие container_type. Приход не объединяется с активацией.
[API и сценарии фронта](../flows/container_nesting_frontend_guide.md),
[внедрение и ограничения](../flows/container_nesting_deployment.md).

## Частичная входная валидация FBS — 2026-12-07

- В `task_level` идентифицируемая ошибка KIZ binding блокирует только соответствующие
  СЗ. Один нормализованный КИЗ у разных СЗ блокирует всех участников конфликта,
  включая разные позиции сообщения. Канонический владелец не выбирается.
- Исходные quantity, assembly_tasks и raw_message сохраняются. Ошибочная привязка
  не превращается в немаркированное списание: до физической попытки причина
  сохраняется по вхождению в `fbs_shipment_task_results.details.input_validation_error`.
  Item/worker retry восстанавливает эти ошибки; исправление приходит новым сообщением.
  Уже подтверждённые списания при повторе пропускаются.
- Неизвестный КИЗ, другой товар, недопустимый lifecycle/holder и binding conflict
  фиксируются по СЗ. Retryable отсутствие КИЗа даёт pending_retry с backoff, постоянная
  ошибка — failed. После max_retries локальный pending_retry также становится failed,
  а item — retry_exhausted. Item с written_off и постоянными ошибками: status=failed,
  task_resolution_status=partially_completed, movement_id=NULL. Links физических
  эффектов находятся в task results. Состав и enum полей API не меняются.
- Остаток проверяется только на прошедшие проверки новые СЗ. Locks, KIZ lifecycle,
  movements, registry, links, events и task confirmation остаются атомарными.
  Нехватка остатка любой source-группы откатывает всю физическую попытку;
  произвольные ошибки БД не обрабатываются как локальные ошибки СЗ.
- Неидентифицируемый task в bindings, нарушенный базовый контракт quantity/tasks
  или нечитаемая структура остаются ошибками сообщения (validation_failed без items).
  Legacy сохраняет строгую валидацию.
- Аудит долга учитывает также raw headers без items. Последующее подтверждённое
  списание исключает СЗ из текущего долга независимо от статуса исходного header.
- Ручной `adjust` со ссылкой на СЗ в reason не подтверждает FBS-отгрузку и не
  исключает СЗ из аудита автоматически. Перед повтором нужно сверить уже учтённый
  корректировкой расход, чтобы не уменьшить остаток повторно.

## Частичные КИЗ-отгрузки FBS — 2026-11-06

- Одна пара shipment_id/product_id может списываться несколькими порциями: ранее
  отсутствовавшие assembly_task обрабатываются после их появления, уже подтверждённые
  task effects сохраняются и не списываются повторно.
- Ключ новой КИЗ-операции: `fbs:{shipment_id}:{product_id}:{request_fingerprint}`.
  Fingerprint — существующий SHA-256 списка `[task_id, kiz_code, source_location_id]`,
  отсортированного по числовому task_id. Порядок входа и автор повтора ключ не меняют.
- Одинаковая порция имеет одинаковый ключ; другая порция той же отгрузки — другой.
  Повтор завершённой порции отсекается task-level классификацией до создания операции;
  уникальность в БД остаётся дополнительной защитой, а не разрешением повторного эффекта.
- Прежние операции `fbs:{shipment_id}:{product_id}`, movements и task results не
  переписываются. Схема БД, HTTP/payload-контракты и настройки окружения не меняются.
  Для повторов ранее частично списанных отгрузок нужна выкладка исправленного кода.

## Поступления и отгрузки всего WMS — 2026-10-26

- Подтверждено пользователем: весь WMS считается одним складом PUSHKINO.
- `GET /api/inventory-history/daily-turnover` считает поступление строго по `receive`,
  отгрузку строго по `ship`, суммируя quantity по товару и московскому календарному дню.
- Зоны, локации, партии и контейнеры не разделяют результат. Movement считается один раз,
  без join к shipment items, КИЗ или документам поступления.
- Transfer/putaway/pick/unpack/adjust, kit и re-sorting не входят в эти показатели.
  Это не формула изменения физического остатка.
- Для товаров с receive/ship за период возвращаются все дни либо месяцы и итоги за период;
  товары без таких движений не возвращаются. Данные за пределами периода не включаются.
- Период включительный, до 366 дней, timezone `Europe/Moscow`; все подходящие товары
  возвращаются без пагинации и лимита, total_products равен числу товаров в ответе.
- `group_by=day` сохраняет дневной ответ days/date; `group_by=month` возвращает months/month.
  Month — первый день московского месяца; крайние месяцы содержат только даты запроса.
  Пустые периоды включаются. Итоги товара одинаковы при обеих группировках.


## Сводка операций — 2026-10-27

- `GET /api/operations-history/summary` считает события существующего журнала, до
  пагинации: kit/re-sorting header, FBS header или самостоятельное движение.
- Группировка: day/month в Europe/Moscow, затем source_type, operation_type, author,
  status. Период до 366 дней; полный календарь, пустые периоды — ноль и пустые группы.
- Даты — created_at события (для FBS received_at), а не completed_at. Неполные месяцы
  ограничены датами запроса. Итоги — суммы количества событий; количество товара не суммируется.
- Сохраняются фильтры и дедупликация списка. FBS с mixed/missing author остаётся null,
  единый автор — только один и непустой во всех позициях. Фильтр author совпадает хотя
  бы с одной FBS позицией и не переопределяет автора header. Автор может быть сервисом.
- Standalone status=null; фильтр status исключает standalone. FBS failed/validation_failed
  headers учитываются. Подсчёт одного FBS header не размножается по авторам его позиций.
- Без фильтров summary.total_operations совпадает с total списка; это верно и при
  одинаковых фильтрах. Неизвестные historical types возвращаются безопасно как в журнале.

## Сводка КИЗ по организациям

- `/api/kiz-reports/summary` считает строки wms.kiz, а не inventory и не raw inbox.
- registered, active и terminal-состояния не смешиваются; active разбивается на
  loose/container. Registered не считается физическим размещением или резервом.
- organization — сохранённое происхождение identity; строки с NULL не теряются.
  organization_missing=true/false/отсутствует означает NULL/NOT NULL/все соответственно.
- Фильтр organization ищет подстроку без учёта регистра, например `старт` находит
  `ООО СТАРТ`. Пробелы и символы `%`, `_` воспринимаются буквально; опечатки не исправляются.
  organization вместе с organization_missing=true запрещён. Группировка сохраняет
  исходные названия организаций, не объединяя разные регистры или варианты написания.
- Все фильтры применяются до группировки. totals и total_groups не зависят от страницы.
- Адрес — прямой location holder либо текущий адрес контейнера; дочерние и исторические
  адреса не включаются. Закрытые identity не подтверждают физический остаток.
- Сводка не изменяет lifecycle, holder, movements, inventory или историю операций.

## Канонический код КИЗ (21.10.2026)

Для регистрации из очереди, FBS bindings и всех ручных КИЗ API идентификатором
являются буквально первые 24 Unicode-символа (не байта) входной строки. Короткая
строка сохраняется целиком. Не выполняются trim, удаление разделителей/пробелов,
смена регистра или Unicode normalization. Пустая строка запрещена; NUL и некорректный
Unicode внутри сохраняемой части отклоняются как неподдерживаемые PostgreSQL.
Дубликаты проверяются после сокращения. Два разных хвоста одного префикса не
создают две identity; привязка того же префикса к другой СЗ остаётся конфликтом.
Raw inbox, исходные сообщения и исторические результаты/события не переписываются.

Объединённая версия сохраняет оба способа появления КИЗ: ручной assignment создаёт
active на существующей россыпи, receipt import создаёт registered без holder и резерва.
Карточки и история поддерживают оба origin и события registered/activated. FBS replay
без новых СЗ сохраняет прежний task-level результат duplicate_only без нового движения.
При terminal item status success/failed/retry_exhausted поле next_retry_at очищается.

Этот файл разделяет правила, подтвержденные DDL `docs/archive/snapshots/wms_schema.sql`, и правила, которые должны обеспечиваться Python-кодом или внешними процессами.

## Подтверждено DDL

### Локации

- `location_code` уникален и генерируется `wms.generate_location_code()` при insert.
- `path` обязателен и генерируется `wms.generate_location_path()` при insert или смене `parent_location_id`.
- Иерархия хранится через `parent_location_id` и LTREE `path`.
- Parent location должен существовать; удаление parent с зависимостями ограничено FK.
- Допустимые `zone_type`: `receiving`, `storage`, `picking`, `packing`, `shipping`, `quarantine`, `NULL`.
- DDL не запрещает неактивного parent и не задает допустимый диапазон `level`.

### Остатки и движения

- `wms.movements` - event log; `wms.inventory` - materialized state.
- Insert в `movements` автоматически обновляет `inventory`.
- `to_location_id` увеличивает остаток; `from_location_id` уменьшает остаток.
- Inventory row удаляется при `quantity <= 0`.
- `inventory.quantity` не может быть отрицательным.
- Inventory уникален по `product_id/location_id/status/batch_number/container_code` с `NULLS NOT DISTINCT`.
- `movement_type` ограничен набором `receive`, `putaway`, `transfer`, `pick`, `ship`, `unpack`, `adjust`, `kit_assembly`, `kit_disassembly` после применения kit operations migration.
- DDL не требует положительного `movements.quantity` и не требует заполнения хотя бы одной стороны movement.

### Контейнеры

- `containers.qr_code` уникален.
- Допустимые типы: `pallet`, `box`, `cage`, `trolley`.
- Допустимые статусы: `empty`, `open`, `sealed`, `blocked`.
- Stage 3B B1 поддерживает только flat containers: `parent_container_id IS NULL`.
- Active содержимое контейнера при insert создает `receive` movement и через него inventory.
- Перемещение контейнера по `location_id` создает `transfer` movements для всех inventory rows с `container_code = qr_code`.
- `block_empty_container` блокирует контейнер только если нет active contents.

### Распаковка

- Legacy `unpack_from_container` удаляется B4 migration; partial extract выполняется B2.2, full server-snapshot unpack — B3.

### Заявки и FBS

- Допустимые `task_type` и `tasks.status` enforced check constraints.
- Task может иметь parent task; task items каскадно удаляются с task.
- FBS shipment/item statuses enforced check constraints.
- Retry state хранится в `retry_count`, `max_retries`, `next_retry_at`; для pending retry есть partial index.

## Зависит от Python-кода или внешнего процесса

- Запрет дочерней локации под неактивным parent.
- Запрет размещения в неактивную локацию.
- Batch movements all-or-nothing и лимит batch size.
- Создание task минимум с одной позицией и положительным `quantity_planned`.
- Жизненный цикл assign/start/complete/cancel/approve/recount и права пользователей.
- Уведомление approvers и логика `public.user_permissions`.
- FIFO/FEFO рекомендации.
- FBS consumer, RabbitMQ ACK/NACK, Pydantic validation, группировка по `product_id`, retry worker/backoff.
- При повторной обработке `assembly_tasks`, прочитанный из PostgreSQL `jsonb`,
  нормализуется из JSON-строки или готового массива до `list[str]` перед
  объединением товарной группы. Формат возврата драйвера не должен менять
  состав СЗ или переводить корректный `pending_retry` в `failed`.
- HTTP FBS adapter сохраняет синтаксически корректный JSON до доменной валидации с `source=http_api`; невалидная схема фиксируется как `validation_failed`.
- FBS product group атомарно блокирует items/СЗ, создаёт movement (и trigger inventory),
  отмечает СЗ отгруженными, связывает все items с movement и пересчитывает shipment status.
- При `FBS_TASK_PROCESSING_MODE=task_level` подтверждённые и внутривходные дубли
  не увеличивают movement quantity и не блокируют новые СЗ. `inconsistent` и
  исторический `not_found` не списываются автоматически, но также не блокируют новые СЗ группы.
  Новые задания теперь регистрируются из входящих данных в `wms.fbs_tasks`;
  отсутствие во внешней таблице больше не создаёт `not_found`.
- Task-level movement quantity равно числу уникальных новых СЗ. Результат каждого
  вхождения хранится в `wms.fbs_shipment_task_results`; физическим источником истины
  остаётся `wms.movements`.

## Мягкие резервы товаров

- Резерв является отдельной сущностью и не является физическим движением товара.
- Резерв нельзя записывать в `wms.inventory` и нельзя отражать через `wms.movements`.
- MVP резервируется только по `product_id + external_order_id`; location, container, batch/FIFO/FEFO не используются.
- Входящее RabbitMQ-поле `wild` трактуется как `product_id` и должно соответствовать `public.products.id`.
- Для MVP один `external_order_id` означает `reserved_qty = 1`.
- Статусы `new`, `processing`, `fictitious` делают резерв активным (`is_reserved=true`).
- Статусы `shipped`, `burned` снимают резерв (`is_reserved=false`).
- `shipped` только снимает мягкий резерв и не создает физическое списание. Физическое списание остается в существующем FBS `ship` movement flow.
- Неизвестный товар записывается в audit как `product_not_found` без изменения текущего состояния резервов.
- Неизвестный статус записывается в audit как `unknown_status` без изменения текущего состояния резервов.
- `free_qty` в доступности товара может быть отрицательным; это показывает нехватку под активные резервы.
- `older_than_hours` в списке резервов только фильтрует по `last_event_at`; автоснятие резерва по TTL не выполняется.

### Availability API

- JSON-поля `physical_qty`, `reserved_qty`, `free_qty`, `shortage_qty` в availability responses отдаются числами, а не строками Decimal.
- `GET /api/inventory/availability` читает `wms.v_product_availability` и не изменяет `wms.inventory`, `wms.movements` или резервы.
- `only_shortage=true` показывает только строки с `shortage_qty > 0`.
- `only_reserved=true` показывает только строки с `reserved_qty > 0`.
- `GET /api/inventory/availability/totals` считает `shortage_qty` как `SUM(shortage_qty)` по строкам availability, а не как `GREATEST(SUM(reserved_qty) - SUM(physical_qty), 0)`.
- `GET /api/inventory/location/{location_id}/availability` считает physical quantity внутри subtree локации через `wms.locations.path <@ parent.path`, а reserved quantity берет глобально по `product_id`.
- Для location availability: `free_qty = physical_qty_in_location_subtree - reserved_qty_global`, `shortage_qty = GREATEST(reserved_qty_global - physical_qty_in_location_subtree, 0)`.

## Учёт сборочных заданий ФБС — 2026-11-16

- Основной поток — `wms.fbs.write_off`; внешняя очередь больше не обслуживается.
  Её существующий adapter не удалён, но не входит в текущий deployment scope.
- `fbs_shipments.source` задается consumer-ом, а не определяется из payload.
- Глобальный ключ СЗ — числовой `task_id`, без разделения по кабинетам/источникам.
- До сохранения items проверяется числовой формат task_id и диапазон PostgreSQL bigint.
- Все СЗ валидированных позиций регистрируются в `wms.fbs_tasks` одной транзакцией
  с сохранением items; повтор не заменяет первоначальные product/first_item.
  Синтаксически корректные, но невалидные payload сохраняются только как raw shipment.
- В legacy режиме перед movement блокируются все СЗ группы, проверяется отсутствие
  списания. Дубли assembly tasks внутри группы запрещены. В task-level сохраняется
  прежний учёт повторов отдельных вхождений и списание только новых уникальных СЗ.
- `fbs_tasks.is_shipped`, точная пара movement identity, inventory trigger и
  success/movement_id items группы атомарны. Получение СЗ не означает списание.
- Повторное списание уже отгруженной assembly task запрещено.
- Подтверждённое списание проверяется по реестру и существующему `ship` movement
  с точными `(movement_id, movement_created_at)`. Неоднозначные состояния остаются
  ошибками; автоматического исправления истории нет.
- `public.assembly_task` больше не читается и не изменяется, включая КИЗ-проверки,
  HTTP ingestion и retry. Старый `FBS_VALIDATE_ASSEMBLY_TASKS` принимается для
  совместимости окружения, но не отключает реестр и защиту от дублей.
- Привязка нового КИЗ к уже списанному СЗ запрещена; остальные КИЗ-конфликты сохранены.
- Согласовано предположение: один `task_id` всегда приходит с одним `product_id`.
  Отдельной проверки product mismatch нет; только эта проверка отложена в техдолг.
- Перед запуском нового кода обязательны schema migration и перенос подтверждённых
  списаний из истории WMS. Перенос выполняется последним этапом при остановленных
  FBS writers; сам по себе не меняет inventory, movements или старые результаты.
- При переносе истории исключается подтверждённый тестовый `product_id = 'testwild'`
  из кандидатов списания и регистрации СЗ. Это точное исключение для maintenance,
  без фильтра по имени/подстроке и без изменения runtime-обработки новых сообщений.

## Kit operations MVP

- Комплектация и разукомплектация комплектов выполняются без вызовов 1С и без RabbitMQ.
- Внешняя синхронизация с 1С для kit operations не выполняется.
- Источник состава комплекта - `public.products.kit_components`; комплект должен быть `is_active=true`, `is_kit=true`, с непустым составом.
- Все компоненты из состава должны существовать в `public.products`, быть активными, а `quantity_per_kit` должен быть больше 0.
- `location_code` для `POST /api/kit-operations` обязателен, должен существовать в `wms.locations`, быть активным и иметь активную настройку в `wms.operation_locations` с `operation_code='kit_operations'` и `scope='direct'`.
- Разрешённых локаций комплектации может быть несколько; они управляются через `GET/POST/PATCH /api/kit-operations/locations`.
- Проверка `level=5` для kit operations не применяется: разрешённой может быть зона или адрес другого уровня.
- `scope='direct'` означает, что операция использует только остатки непосредственно на `operation_locations.location_id`; дочерние адреса/subtree не учитываются.
- MVP поддерживает только россыпь на выбранной локации: `wms.inventory.status='available'`, `batch_number IS NULL`, `container_code IS NULL`. Если расходный остаток есть только в контейнере, операция возвращает conflict.
- Write flow выполняется в одной DB transaction: validation, проверка `operation_locations`, advisory lock, `SELECT inventory ... FOR UPDATE`, создание operation/items/movements, completion.
- Остатки не меняются напрямую через `wms.inventory`; создаются только `wms.movements`.
- Assembly создает `kit_assembly` movements: компоненты с `from_location_id`, результат-комплект с `to_location_id`.
- Disassembly создает `kit_disassembly` movements: комплект с `from_location_id`, компоненты с `to_location_id`.
- Все movements kit operations имеют `source_type='kit_operation'`, `source_id=operation_id`, `source_item_id=item_id` и metadata с ролью строки.
- Роли строк: `component_consumption` - списание компонента при `assembly`; `kit_result` - приход готового комплекта при `assembly`; `kit_consumption` - списание комплекта при `disassembly`; `component_result` - приход компонентов при `disassembly`.
- Retry/idempotency key для kit operations не реализован; повторный одинаковый запрос не дедуплицируется на уровне API/БД.

## Пересортица

- From/to существуют, активны и различаются; kit обрабатывается как обычный SKU.
- Quantity — строго положительное целое; outgoing и incoming равны, направленный net delta равен нулю.
- Только точная active direct-location из allow-list `re_sorting_operations`; subtree не читается.
- Расходуется только доступный россыпной остаток без партии и контейнера; мягкие резервы
  не участвуют в этом расчёте.
- Операция атомарна, создаёт две item-строки и два movements; inventory напрямую не изменяется.
- Нет вызовов 1С/RabbitMQ и нет idempotency key.


## KIZ import R1

- `raw_body` и `raw_payload` являются source of truth; диагностические поля не заменяют исходное сообщение.
- Строки `mark_codes` не нормализуются, не сортируются и не дедуплицируются.
- Каждая RabbitMQ delivery создаёт отдельную inbox row; бизнес-дедупликации по GUID, номеру поставки или КИЗ нет.
- Валидный JSON без ожидаемых полей и malformed JSON должны сохраняться; после успешного commit сообщение ACK-ается.
- Ошибка записи в inbox приводит к NACK/requeue; ACK до commit запрещён.
- `supply.order_guid` является семантическим полем. Временный fallback из `supply.supply_guid` заполняет только диагностический `order_guid`, не изменяя raw payload, и логируется как mismatch.
- R1 не создаёт и не изменяет KIZ, KIZ events/links, movements, inventory, receipt items и container operations.

## KIZ receipt import B2.1

- Основной источник с 2026-11-19 — `adapter.wms`: event_type `local` и
  `international` обрабатываются одинаково при целочисленной schema_version=1.
  Реквизиты берутся из payload.supply_guid (fallback для order_guid),
  payload.supply_number/organization, группы — payload.wild_groups.
  Исходный envelope сохраняется целиком. Старый supply/wild_groups поддерживается.
- Неизвестный тип/версия или payload не object отклоняют всё сообщение до
  применения групп. Отказ сохраняется в inbox и ACK-ается после commit;
  системные ошибки по-прежнему вызывают NACK/requeue.
- event_id не заменяет проверку существующей identity КИЗ: разные события могут
  повторять тот же бизнес-набор. События регистрации новых КИЗ сохраняют source
  из фактического routing_key, например events.local/events.international.

- B2.1 регистрирует identity для receipt, но не назначает KIZ физической единице и не создаёт receipt/movement.
- Новый `receipt_import` KIZ имеет `lifecycle_status=registered`, `location_id=NULL`, `container_id=NULL`.
- Registered KIZ не участвует в `identified/unidentified` и physical guards; physical identity определяют только active KIZ с holder.
- Registration не требует receipt item, приёмочную локацию или physical stock. GUID поставки информационен; receipt может появиться позже.
- Количество receipt не ограничивает регистрацию. Отсутствие receipt и расхождение количества информационны, не влияют на integrity.is_valid.
- Один code во входном сообщении допустим только один раз; строки не нормализуются.
- Existing receipt-import KIZ того же product/organization является idempotent даже при другом GUID; исходный origin_reference сохраняется, terminal не реактивируется.
- Existing KIZ другого product/origin отклоняет соответствующую группу wild_groups.
- `supply.organization` optional; непустое значение сохраняется в inbox и новых KIZ, отсутствие сохраняет legacy `NULL`.
- Existing KIZ с другой непустой organization отклоняет соответствующую группу; legacy KIZ с `organization=NULL` не переписывается автоматически.
- После создания `wms.kiz.organization` неизменяема.
- Каждая входная группа wild_groups применяется в savepoint: business conflict откатывает только её КИЗ, события и provenance links. Системная/DB ошибка откатывает всю обработку сообщения.
- Частичный успех сохраняется как `applied` с `business_result.is_partial=true` и `rejected_groups` (group_index с 0, product_id, error_code, error_message). Новые статусы и миграция не нужны.
- Дубли кодов после сокращения до 24 символов между группами отклоняют все затронутые группы, независимо от их порядка. Ошибки общих полей supply/JSON отклоняют всё сообщение; отказ всех групп сохраняет `rejected`.
- Replay applied-сообщения сохраняет перечень отказов и не запускает их повторно. Для исправления отклонённых групп источник отправляет новое валидное сообщение. Регистр product_id автоматически не исправляется.
- `wms.kiz_import_message_kiz` хранит immutable provenance и допускает несколько messages на один KIZ.
- Replay applied message возвращает `new_kiz_count=0`, а linked current KIZ учитывает как existing.
- При KIZ_IMPORT_CONSUMER_ENABLED=true consumer сохраняет inbox и сразу регистрирует КИЗ. ACK после applied или persisted rejected; системные ошибки вызывают NACK/requeue. Старые pending/rejected строки повторяются через `/process`, фонового обхода нет.

## Подтверждённая коррекция товара зарегистрированного КИЗа

- После миграции `20261023_add_kiz_product_corrections.sql` INSERT в
  `wms.kiz_product_corrections` — контролируемая maintenance-операция: БД проверяет
  исходный документ и FBS-привязку, блокирует карточку и меняет только product_id.
- Разрешён только receipt-import registered КИЗ без holder, движений и событий
  кроме registered. Одна неизменяемая коррекция на kiz_id; общий mapping SKU запрещён.
- Коррекция, карточка и автор/причина фиксируются атомарно. Raw inbox, старые события,
  provenance links, receipt_items, inventory и movements не переписываются.
- Новый импорт старого товара для исправленного кода учитывает точную пару
  old_product_id → new_product_id. Остальные товары и КИЗы не затрагиваются;
  organization/origin checks сохраняются. Гонка коррекции с импортом даёт retryable conflict.
- История КИЗа добавляет product_corrected из таблицы коррекций. Replay исходного
  applied message сохраняет исторические группы и корректные current counts.
- Для новых повторов старого payload на хосте требуется обновлённый код импорта.

## KIZ activation

- С 2026-11-24 отдельный выключенный по умолчанию consumer принимает активацию
  с необязательным распределением КИЗов по заранее зарегистрированным контейнерам.
  Приход не создаётся; активация и fills выполняются в одной транзакции.
  Тип контейнера не передаётся: только QR и список КИЗов. Без containers — россыпь.
- Идемпотентность внешней операции: source_system + external_operation_id.
  Pending сохраняется и повторяется при отсутствии зависимостей/остатка;
  rejected автоматически не повторяется. [Контракт](../flows/kiz_activation_queue.md).
- Контракт подтверждён 2026-11-27: обязательный items с product_id/quantity/kiz_codes;
  quantity равно числу кодов строки, SKU сверяется с реестром. Containers необязателен
  и не содержит container_type. Приход по-прежнему отдельный процесс.

- Activation принимает existing KIZ codes, active `location_code`, `user_name` и client `idempotency_key`; product определяется из KIZ.
- Допустимый переход — holder-less `registered -> active` с loose `location_id`; container activation не поддерживается.
- Activation не создаёт movement и не меняет physical inventory; unit переходит из unidentified в identified.
- Для каждого product число new active KIZ не превышает exact available loose unidentified quantity без batch/container.
- Batch all-or-nothing; unknown, terminal, contained или active в другой location KIZ отклоняет всю операцию.
- Active KIZ в той же location является no-op; same idempotency intent возвращает saved result, different intent даёт conflict.
- Duplicate `kiz_codes` отклоняются validation error и не дедуплицируются.
## FBS shipment с КИЗ — Stage 1

- `assembly_tasks` сохраняет прежний контракт; `kiz_bindings` optional и additive.
- Одна СЗ может быть канонически связана максимум с одним КИЗ, один КИЗ — максимум с одной СЗ.
- Повтор same СЗ + same КИЗ не создаёт movement/event; смена КИЗ или СЗ является conflict.
- Unit без КИЗ и unit с `registered` КИЗ используют FBS zone как physical source.
- Loose `active` КИЗ использует фактический текущий holder как physical source.
- `registered` КИЗ не активируется автоматически; успешный FBS shipment переводит его сразу в `shipped`.
- Active container KIZ не списывается в Stage 1 и завершается controlled error без physical effect.
- Mixed-source product group атомарна: shortage/conflict любого source откатывает всю группу.

## KIZ v1

- Assignment нового глобально уникального case-sensitive кода разрешён при
  physical_quantity - COUNT(active KIZ) >= 1 в точной available/NULL/NULL строке.
- Код не нормализуется; пустой код и окружающие пробелы запрещены. Duplicate всегда
  conflict, в том числе после terminal. Inactive product/location сами по себе
  не запрещают assignment существующего physical stock.
- Physical 1.5 допускает один KIZ; terminal KIZ не участвует в active count.
- Assignment создаёт только KIZ и одно assigned event; movement не создаётся.
- Только active → error/deactivated, с author/reason и одним audit event.
  Повторный terminal, hard delete, изменение кода и повторное использование запрещены.
- Количественные расходы без явных КИЗ могут использовать только неидентифицированную
  по КИЗ часть; автоматического
  выбора KIZ нет. KIZ-конфликт — 409, FBS item failed без автоматического retry.
- 40001/40P01 — конкурентный conflict 409. FBS использует ограниченный max_retries.
- Пересчёт запрещён, если рассчитанный физический остаток меньше КИЗ-идентифицированного, в том числе при
  обнулении scope; операция полностью откатывается с diagnostics.


### KIZ v1: входная валидация D1/D2 (2026-09-08)

Assignment отклоняет с 422 код `stock-summary`, коды с окончанием `/events` и
сегменты пути `.`/`..` и перевод строки: они конфликтуют с маршрутизацией карточки или нормализацией URL.
Metadata assignment и terminal проверяется рекурсивно, включая ключи объектов:
NUL и некорректные Unicode surrogate-символы дают 422 до записи в БД.

## KIZ Stage 2A Phase 2

- `shipped` означает успешный физический выход конкретной единицы со склада и не
  заменяется состояниями `error` или `deactivated`.
- У active KIZ есть текущая location; у shipped текущей location нет.
- Связь KIZ с physical movement хранит только identities и не дублирует физические поля.
- Phase 2 не предоставляет способ переместить или отгрузить KIZ и не создаёт links при
  warehouse assignment.

## KIZ Stage 2A Phase 3

- Идемпотентность применяется только к explicit KIZ transfer/ship.
- Совпавшие key и fingerprint означают replay сохранённого результата; другой
  fingerprint при том же key означает idempotency conflict.
- Порядок KIZ и operation items не меняет fingerprint; duplicate KIZ и
  external_line_id отклоняются canonicalizer-ом.
- `result_payload` — response snapshot, не источник inventory/current state.

## Explicit KIZ transfer

Flow переносит только доступный россыпной остаток точной локации без партии и контейнера.
KIZ выбираются явно; сервис не выбирает их автоматически. Пустой список переносит
неидентифицированный по КИЗ остаток. Каждая
строка создаёт один movement независимо от числа KIZ. Request атомарна и идемпотентна
по `(source_system, transfer, external_operation_id)`.

## Explicit KIZ shipment

Flow списывает доступный россыпной остаток точной локации без партии и контейнера.
KIZ выбираются явно; пустой список расходует только неидентифицированный по КИЗ
остаток. Для `P/I/U/Q/N` обязательны `0 <= N <= Q` и `Q-N <= U`.
Каждая строка создаёт один ship movement полного Q. Selected KIZ атомарно переходят
`active/source → shipped/NULL`, получают link и shipped event. Idempotency key:
`(source_system, ship, external_operation_id)`.

## KIZ history

- Current state — только projection `wms.kiz`; исторические location берутся из events
  и movements.
- Physical timeline строится только по KIZ movement links и stable `movement_ref`, без
  reason/metadata heuristics.
- Assignment остаётся lifecycle event без movement; artificial receive запрещён.
- Shipped event и ship movement одного KIZ/`movement_ref` показываются одной записью
  `ship`; `quantity` относится ко всему movement, а GET не исправляет anomalies.

## Container Stage 3B B1

- Предварительная печать: `POST /api/containers/qr-labels` выдаёт 1–1000 номеров
  `C-XXXXXXXX` и PDF 58 × 40 мм без создания контейнеров и физических движений.
- Диапазоны выдаются единой транзакционной нумерацией; выпущенные номера не используются
  повторно. Ключ печати глобален: те же параметры возвращают тот же сохранённый PDF,
  другие параметры с тем же ключом дают 409. Ошибка рендера не освобождает диапазон.
- QR и читаемый текст содержат один полный номер; тип и адрес назначаются через
  существующую регистрацию при использовании наклейки. [Подробности](../flows/container_labels.md).
- Макет от 2026-11-23: на странице 58 × 40 мм сам QR занимает 38 × 38 мм
  с отступами 1 мм сверху/снизу/слева; номер справа вертикально снизу вверх.
  Уже сохранённые PDF при обновлении макета не пересоздаются.

- `container_id` и `qr_code` после создания неизменяемы; hard delete и QR reuse другой
  identity запрещены supported protocol.
- Контейнер flat, `parent_container_id IS NULL`, direct `location_id` обязателен.
- `empty` не имеет active contents; `open/sealed/blocked` могут иметь contents.
- `sealed` требует будущего controlled reopen перед изменением состава; `blocked`
  запрещает physical operations domain protocol.
- Один exact container/product/batch/status scope, включая NULL batch, существует не
  более одного раза. Current content quantity строго положительна.
- Register создаёт только empty container; товар поступает через loose receipt и controlled fill.
- Будущий move проверяет один warehouse через общий root location; B1 move не меняет.

## Container Stage 3B B2.1 fill

- Fill — conservation operation, не receipt: `loose - Q`, `contained + Q`, total unchanged.
- Источник: exact product/batch, `available`, direct container location,
  `container_code IS NULL`.
- Target container обязан быть flat, иметь direct location и status `empty` либо `open`.
- Успех переводит `empty -> open`; `sealed/blocked` возвращают business conflict.
- Один request атомарен; суммарный расход повторяющегося loose scope валидируется после locks.
- Decimal quantity соответствует `numeric(10,2)`; float и скрытое округление запрещены.
- Exact idempotent replay не создаёт повторных movements/contents increment.

## Container Stage 3B B2.2 extract

- Extract — conservation operation: `contained - Q`, `loose + Q`, total unchanged.
- Source и destination имеют один direct `container.location_id`, status `available`,
  exact product и NULL-safe exact batch; container обязан быть flat и `open`.
- Duplicate product/batch scope в одном request запрещён; все разные items применяются
  атомарно.
- Partial extract уменьшает active current content. Full extract удаляет active current
  row, не записывая запрещённое `quantity=0`.
- После всех items container остаётся `open`, пока существует любой active content;
  после удаления последнего active content становится `empty`.
- Legacy unpack не поддерживается после B4; используется exact B2.2 extract.

## Container B3 move и unpack-all

- Move разрешён для `empty/open/sealed`, запрещён для `blocked` и между root warehouses.
- Same-location move успешен как no-op; empty move не создаёт quantitative ledger.
- Move сохраняет status/contents и переносит каждый contained scope одним transfer.
- Unpack-all разрешён только для `open`; items задаёт locked server snapshot.
- Unpack-all удаляет все current active contents, переводит stock в loose и status в empty.
- Exact replay всегда возвращает сохранённый result до повторной state validation.

## Container Stage 3B B4 Final

- Generic movements являются только loose-stock contract: `container_code` всегда NULL.
- Container quantity/location меняют только fill, extract, move и unpack-all.
- Container создаётся только пустым; поступление выполняется `receipt → loose → fill`.
- Legacy move/unpack и register-with-contents больше не поддерживаются.
- Shipment, kit operations и re-sorting внутри container не поддерживаются: сначала extract.
- Task availability/suggestions/recount используют exact `available`, NULL-container, NULL-safe batch scope.
- Recalculate не исправляет container contents: любое расхождение ledger/contents/inventory/location
  останавливает и откатывает maintenance transaction.

## Container Stage 3C C1

- Active KIZ имеет exact XOR direct holder: location либо container.
- Empty `kiz_codes` расходует только unidentified quantity; selected identities не
  выбираются автоматически. `len(kiz_codes) <= quantity`.
- KIZ-aware container item поддерживает только `batch_number=NULL`.
- Fill переносит selected loose KIZ в container; extract возвращает выбранные identities
  в direct location контейнера; unpack-all возвращает все; move holder не меняет.
- mark-error/deactivate сохраняют последний holder snapshot без physical movement.
- Loose transfer/ship не принимают contained KIZ; сначала нужен extract/unpack-all.
