# Decisions

## 2026-12-15 — проверка системного выпуска QR контейнера

- Добавлен read-only `GET /api/containers/qr-labels/check?qr_code=...` в разделе
  «Контейнеры», ответ HTTP 200: `qr_code`, `issued`. Непустой query до 100 символов;
  неизвестный/внешний код даёт `false`, ошибки подключения/SQL остаются ошибками.
- Проверяется точный ASCII-формат `C-[0-9]{8}` и наличие номера в диапазоне
  `wms.container_label_batches`. Проверка через счётчик неверна из-за пропусков
  и ранее зарегистрированных внешних номеров. Containers не доказывают выпуск.
- Зафиксированный резерв диапазона считается выпуском, даже если PDF ещё не
  сформирован; физическая печать не отслеживается. Один SELECT не требует
  блокировок и не изменяет данные. Новый DDL и миграция не нужны.
- Register сохраняет поддержку произвольных QR; проверка предназначена для
  frontend flow и сама по себе не вводит серверный запрет регистрации внешних QR.

## 2026-12-07 — частичная валидация входящих KIZ-привязок FBS

- Пользователь согласовал списание валидных СЗ при ошибках других СЗ того же
  сообщения. Пример: 15 СЗ, у двух общий КИЗ — 13 списываются, оба конфликтных ждут
  исправленного сообщения. Полный и сокращённый код сравниваются после существующей
  нормализации, независимо от позиции/товара в сообщении.
- Общий parser используется consumer, HTTP ingestion и повтором raw payload.
  Строгий публичный Pydantic-контракт и legacy mode сохранены. Структурные ошибки
  продолжают фиксироваться на header как validation_failed; raw неизменяем.
- Для ошибок входа используются existing task results/details вместо новой таблицы
  или колонок. Ошибки сохраняются вместе с items/registry до попытки списания и
  перечитываются под item locks во всех retry flows. Неизвестная привязка никогда
  не разрешает количественное списание без КИЗа. Canonical bindings создаются только
  для однозначных привязок; исправленное сообщение создаёт новые items.
- Ошибки проверки отдельных КИЗов остаются локальными результатами СЗ; проверки
  source stock и все physical effects сохраняют существующую product-group транзакцию.
  Новые статусы, endpoint и env flags не добавляются; миграция не нужна.
- Выкладка должна заменить все FBS writers одной версией. Старые бинарники не знают
  `details.input_validation_error`: смешанные версии и rollback на старый retry worker
  при незакрытых частичных items небезопасны. Перед rollback такие writers останавливаются.
- Добавлен read-only `scripts/audit_fbs_debt.py`: учитывает также raw messages без
  items, чтобы validation_failed headers не скрывали долг. Неидентифицируемые позиции
  перечисляются отдельно, без выдуманного числа единиц.

## 2026-12-02 — убрать произвольный предел 1000 КИЗов во внешней активации

- Пользователь согласовал снятие ограничения после проверки сообщений на 2920 и
  1954 КИЗа. Предел ранее был техническим выбором реализации без замеров.
- Убраны общий предел кодов сообщения, максимум quantity строки и max_length
  списков КИЗов товара/контейнера. Внутренний KizActivationRequest такого предела не имеет.
- Проверки количества, уникальности/нормализации, остатков и распределения сохраняются.
  Сообщение остаётся одной транзакцией; бюджеты времени и pending/retry не меняются.
- Отдельные пределы числа SKU-строк (1000) и контейнерных групп (100) не затрагиваются.
  Миграция БД не требуется, боевые сообщения не потребляются в рамках проверки.

## 2026-12-02 — поиск организации в сводке КИЗ

- По запросу пользователя существующий параметр organization в GET /api/kiz-reports/summary
  заменяет точное регистрозависимое сравнение поиском подстроки без учёта регистра.
- Используется параметризованный ILIKE; пользовательские %, _ и escape-символ
  экранируются, пробелы сохраняются. Исходный запрос возвращается в filters.organization.
- Группы сохраняют исходные названия; totals, total_groups и страница используют
  одинаковый фильтр в прежней read-only REPEATABLE READ транзакции.
- Изменение расширяет результаты существующего фильтра; клиенты, ожидающие точного
  совпадения организации, должны учитывать новую семантику. Миграция не нужна.
- Новый индекс не добавлен без замеров: поиск подстроки может потребовать сканирования
  большого реестра. Статус: active.

## 2026-12-01 — реализация вложенных контейнеров

- Текущее дерево остаётся в containers.parent_container_id без дублирующих root/path
  таблиц. Добавлена одна таблица истории container_structure_events;
  общий ledger/idempotency переиспользован. Структура не создаёт товарные movements.
- Stock writers берут shared topology lock и упорядоченные root locks; структура
  и статусы — exclusive topology lock. Это сохраняет параллельность разных корней
  и сериализует перестройку/статус с перемещением/наполнением дерева.
- Move использует прежний контролируемый протокол каждого фактического контейнера
  в одной транзакции. Корневой результат содержит снимок потомков;
  child result хранит root_operation_id и parent_container_id_at_operation.
- Смена статуса требует author/reason, открытие и разблокировка явные; новый POST
  поддерживает ключ повтора. PATCH проходит те же проверки и аудит.
- Проверены цепочка и широкое дерево по 50 узлов с товарами/КИЗами. Это не лимит.
  Бюджеты lock/statement/команда — 5/15/30 с с полным rollback. Stage/production
  нагрузка проверяется отдельно. Production migration не применялась.
- [Порядок обновления всех writers и прав](../flows/container_nesting_deployment.md).

## 2026-11-20 — исключение тестового товара из переноса истории СЗ

- Владелец подтвердил тестовый характер товара с product_id `testwild` и СЗ
  10001/10002, повторно списанных HTTP-отгрузками 39467/39468 от 2026-07-31.
- Backfill исключает точный product_id `testwild` из task-level/legacy physical
  candidates и регистрации полученных СЗ. Остальные проверки не ослабляются.
- Исторические movements/items/results и остатки не меняются. Новые runtime
  сообщения тестового товара не фильтруются; историческая защита от повторов
  для исключённых СЗ этим переносом не создаётся. Новая schema migration не нужна.

## 2026-11-16 — собственный реестр СЗ ФБС в WMS

- Статус: active. Все runtime обращения к public.assembly_task сняты; внешнюю
  таблицу не меняем и не удаляем. Основная очередь — wms.fbs.write_off;
  external_write_off больше не обслуживается, её adapter не удаляется этой задачей.
- `wms.fbs_tasks` с глобальным PK task_id регистрирует валидированные СЗ при
  сохранении items. Получение и подтверждение физического списания разделены.
- Ordered INSERT ON CONFLICT DO NOTHING + ordered FOR UPDATE сериализуют первое
  получение/повтор. Подтверждение с composite movement FK и shipped_item_id
  фиксируется в product transaction; task results остаются историей попыток.
- Legacy/task-level режимы, ошибки, retry и КИЗ-проверки сохраняются. Старый
  FBS_VALIDATE_ASSEMBLY_TASKS остаётся совместимым env-полем без bypass эффекта.
- Допущение пользователя: task_id никогда не приходит с другим product_id.
  Только отдельная проверка этого нарушения отложена; прочие конфликты сохранены.
- Миграция: 20261116_add_fbs_task_registry.sql. Последний этап переключения —
  20261116_backfill_fbs_task_registry.sql при остановленных writers, до запуска кода.
  Источник — подтверждённая история WMS, включая partial task-level effects;
  неоднозначность останавливает перенос. Live DB автоматически не изменяется.
- Endpoints не добавляются; существующие ingestion/retry используют новый реестр.

## 2026-11-06 — ключ отдельной порции КИЗ-списания FBS

- Причина: после частичного успеха и появления отсутствовавших СЗ retry правильно
  выбирал оставшиеся новые СЗ, но повторял INSERT операции с ключом всей пары
  shipment_id/product_id. Это вызывало uq_kiz_operations_external_identity.
- К existing prefix `fbs:{shipment_id}:{product_id}` добавляется существующий
  request_fingerprint физической порции (СЗ, КИЗ и источник). Fingerprint не меняется.
- Новые порции не конфликтуют со старыми порциями и историческими ключами.
  Исторические операции неизменяемы; старые movements и подтверждённые task effects
  продолжают использоваться классификатором. Возврат существующего operation_id
  с продолжением физических writes не добавляется: это могло бы повторить движение.
- Task/item locks, транзакция product group, lifecycle/stock guards и уникальное
  ограничение БД сохраняются. Миграция и новые env-параметры не нужны.
- Regression: частичный успех → появление СЗ → оставшаяся порция → повтор без эффекта;
  перестановка входных СЗ; PostgreSQL coexistence legacy/new keys и запрет того же ключа.

## 2026-10-22 — автоматическая регистрация КИЗ без обязательного receipt

- Заменено прежнее ограничение B2.1: наличие receipt и его количество больше не являются условиями регистрации.
- Включённый consumer сохраняет inbox и сразу вызывает атомарную регистрацию. ACK после applied/rejected; системная ошибка — NACK/requeue.
- GUID поставки информационен, исходный origin_reference не перезаписывается; один КИЗ может быть связан с сообщениями разных GUID.
- Registered остаётся без holder; регистрация не меняет movements, inventory и reservations. Product/organization conflicts сохранены.
- Диагностические receipt/physical поля допускают null; отсутствие receipt и превышение количества исключены из integrity.is_valid.
- Изменения схемы БД не требуются. Старые pending/rejected сообщения не обрабатываются автоматически, доступны через `/process`.

## 2026-10-21 — отдельная аналитика реестра КИЗ

- Добавлен read-only `GET /api/kiz-reports/summary`, без изменения контракта `/api/kiz`.
- Все фильтры и group_by необязательны; по умолчанию организация/товар и все статусы.
- Группировки выбираются из фиксированного whitelist; значения фильтров параметризованы.
- organization_missing трёхзначный: true=NULL, false=NOT NULL, отсутствие=все.
- totals, total_groups и страница читаются одной REPEATABLE READ read-only транзакцией.
- Отчёт считает identity, не пытается приписать организации неидентифицированную россыпь
  и не считает pending inbox зарегистрированным КИЗ. Holder location включает контейнерный адрес.
- Новой миграции и нового индекса без подтверждённой необходимости не добавлено:
  используются текущие таблицы и существующие индексы; большие выборки требуют агрегации.

Статус: `CURRENT`.

## 2026-10-21 — канонический КИЗ по первым 24 символам

- Идентичность КИЗ во всех входах определяется `code[:24]` без trim/case/Unicode normalization.
- Existing identities и FBS bindings сокращаются только ручной атомарной миграцией;
  при коллизиях операция останавливается без автоматического объединения.
- Миграция временно отключает только два identity guard под ACCESS EXCLUSIVE locks;
  holder/lifecycle, события, movements и связи по kiz_id не изменяются.
- Сохраняются raw inbox и исторические результаты/fingerprint. Legacy replay проверяет
  исходный hash с полными кодами из сохранённого результата; он не доверяет одному
  совпадению префикса и не создаёт повторных движений.
- PostgreSQL не поддерживает NUL и некорректный Unicode: такие значения отклоняются,
  а не очищаются. Остальные символы в канонической части сохраняются буквально.

Статус: `CURRENT`.

## 2026-10-20 — объединение KIZ registry/container и receipt/FBS линий

- За основу взята feature/kiz-fbs-integration; включены API, services, migrations и tests
  feature/kiz, включая controlled container operations и русскую документацию.
- Read-контракты расширены registered/receipt_import и событиями registered/activated;
  physical identified по-прежнему учитывает только active с holder.
- Оба import-пути KizConflictError ссылаются на один класс с diagnostics/error_code.
- FBS task-level, canonical bindings, multi-source movement_ref и прежняя семантика
  duplicate_only сохраняются; active physical guard и legacy retry остаются включены.
- В test template последовательно применяются migrations обеих линий. Production SQL
  автоматически не применяется; внешний журнал deployment остаётся источником apply history.
- Обнаруженные ранее существовавшие deadlock в assignment/explicit operations не
  исправляются скрыто при слиянии; они фиксируются как отдельный риск.

Статус: `CURRENT`.

## Формат записей

Каждая запись содержит дату и контекст/решение/последствия в основном тексте, а также
единый metadata-блок: статус решения, связанные endpoints, миграции и superseded status.
`active` означает действующее решение; `partially-superseded` — часть исходного контекста
устарела, но решение сохраняет историческую ценность.

## 2026-04-30 - Первичная документация текущего состояния

- Статус решения: `partially-superseded`
- Связанные endpoints: —
- Связанные миграции: —
- Superseded: Утверждение об отсутствии миграций устарело; принципы документирования остаются active.

Создана папка `docs/` и первичная карта проекта без изменения рабочего кода.

Основание:

- в репозитории отсутствовала контекстная документация;
- перед будущими изменениями AGENTS.md требует изучать и поддерживать `docs/`;
- проект содержит критичные операции с остатками, движениями и адресным хранением, где важно фиксировать текущие правила и неизвестные места.

Решения:

- Документировать только факты, найденные в коде, SQL-запросах, схемах и комментариях.
- Не выдумывать DDL, constraints, таблицы и endpoint'ы.
- Все неподтвержденные детали вынести в `open_questions.md`.
- Так как ORM-моделей и миграций нет, [`database/map.md`](../database/map.md) составлен по `queries`, `repositories` и Pydantic-схемам.

Код приложения не изменялся.


## 2026-05-21 - Recursive inventory summary по subtree локации

- Статус решения: `active`
- Связанные endpoints: `GET /api/inventory/location/{location_id}/recursive-summary`
- Связанные миграции: —
- Superseded: нет

Добавлен read-only endpoint `GET /api/inventory/location/{location_id}/recursive-summary`.

Решения:

- Возвращать список агрегированных остатков без метаданных исходной локации.
- Группировать только по `product_id`; `status`, `batch_number` и `container_code` не выделять отдельными строками.
- Включать остатки во всех статусах и в неактивных дочерних локациях.
- Не добавлять endpoint по `location_code`.
- Использовать `wms.locations.path <@ parent.path`, включая саму исходную локацию.
- Не добавлять миграцию: индекс `idx_locations_path USING gist(path)` уже описан в DDL-контексте.

## 2026-05-28 - Мягкие резервы товара по RabbitMQ

- Статус решения: `partially-superseded`
- Связанные endpoints: `GET /api/inventory/availability*`, reservations read API
- Связанные миграции: `scripts/migrations.sql`
- Superseded: Утверждение об отсутствии migration artifact устарело; доменная модель резервов остаётся active.

Добавлен MVP мягких резервов по `product_id + external_order_id`.

Решения:

- Не использовать `wms.inventory` и `wms.movements` для резервов, чтобы не смешивать обещанный внешний спрос с физическим складским остатком.
- Хранить текущее состояние в `wms.stock_reservation_orders`, а все входящие события и бизнес-ошибки - в `wms.stock_reservation_events`.
- Использовать UPSERT по `(source_type, product_id, external_order_id)` для идемпотентности повторных сообщений.
- Первичная реализация была разделена позднее: stock reservations обрабатываются отдельным consumer и отдельной очередью, чтобы не смешивать их с FBS write-off flow.
- Таблицы и view считаются внешне созданными объектами БД согласно ТЗ; миграция в проект не добавлялась, так как существующего механизма миграций в репозитории нет.

## 2026-05-28 - Отдельная RabbitMQ очередь для мягких резервов

- Статус решения: `active`
- Связанные endpoints: —
- Связанные миграции: `scripts/migrations.sql`
- Superseded: нет

Решено разделить RabbitMQ consumers для FBS списаний и мягких резервов.

Решения:

- FBS write-off consumer продолжает слушать `settings.RABBITMQ_QUEUE`.
- Stock reservation consumer слушает отдельную `settings.STOCK_RESERVATION_QUEUE`.
- Запуск reservation consumer управляется отдельным флагом `settings.RESERVATION_CONSUMER_ENABLED`.
- Ошибки БД при обработке резервов логируются и приводят к NACK/requeue, чтобы отсутствие таблиц или view резервов было видно в логах и не ACK-алось как успешная бизнес-ошибка.

## 2026-06-14 - Внешне обнаруженные FBS-отгрузки используют общий pipeline

- Статус решения: `active`
- Связанные endpoints: FBS shipment/retry API
- Связанные миграции: `20260614_add_fbs_shipment_source.sql`
- Superseded: нет

Решено принимать внешне обнаруженные отгрузки из отдельной RabbitMQ queue, но обрабатывать их существующим FBS pipeline. Источники разделяются через `wms.fbs_shipments.source`; отдельные shipment/item таблицы не создаются, чтобы сохранить общие retry, историю и movement flow.

В рамках решения атомарная граница product group расширена до `is_shipped + movement + inventory trigger + item success/movement_id`. Shipment status остается отдельным post-group пересчетом.

## 2026-06-16 - Тестовое отключение проверки assembly_task для FBS

- Статус решения: `active`
- Связанные endpoints: FBS shipment/retry API
- Связанные миграции: —
- Superseded: нет

Добавлен флаг `settings.FBS_VALIDATE_ASSEMBLY_TASKS` с дефолтом `True`.

Решения:

- По умолчанию сохранить прежнюю защиту: проверка существования assembly tasks, запрет уже отгруженных СЗ и атомарная отметка `public.assembly_task.is_shipped`.
- При `FBS_VALIDATE_ASSEMBLY_TASKS=False` не обращаться к `public.assembly_task` в общем FBS pipeline, включая standard, external-detected и retry/manual reprocessing flows.
- Не ослаблять Pydantic-контракт Rabbit payload: `assembly_tasks` остаются обязательными, `quantity` должен равняться их количеству.
- Миграция не нужна, потому что меняется только runtime-настройка Python-кода.

## 2026-07-01 - validate-integrity считает нетто-остаток по movements

- Статус решения: `active`
- Связанные endpoints: `POST /api/system/validate-integrity`
- Связанные миграции: —
- Superseded: нет

Исправлена логика сверки `POST /api/system/validate-integrity`: расчетная сторона должна строиться как ledger из `wms.movements`, где `to_location_id` дает `+quantity`, а `from_location_id` дает `-quantity`.

Решения:

- Сверять только `wms.inventory.status = 'available'` с нетто-остатком по ключу `(product_id, location_id, status, batch_number, container_code)`; `damaged` и `quarantine` не входят в movement-ledger сверку.
- Использовать `FULL OUTER JOIN`, чтобы видеть строки только в movements и строки только в inventory.
- Сравнивать nullable `batch_number` и `container_code` через `IS NOT DISTINCT FROM`.
- Не менять `POST /api/system/recalculate-inventory` в рамках этого исправления: текущий SQL пересчета использует старый `COALESCE(to_location_id, from_location_id)` подход и требует отдельной безопасной правки перед использованием как maintenance operation.

## 2026-07-01 - recalculate-inventory пересобирает только available по net ledger

- Статус решения: `active`
- Связанные endpoints: `POST /api/system/recalculate-inventory`
- Связанные миграции: —
- Superseded: нет

Исправлена логика `POST /api/system/recalculate-inventory`: maintenance-пересчет пересобирает только `status='available'` из `wms.movements` по той же ledger-модели, что и live trigger `wms.update_inventory_from_movement()`.

Решения:

- `from_date` временно запрещен, потому что частичный пересчет может удалить inventory шире, чем восстановить movements после даты.
- Перед удалением available inventory выполняется диагностика calculated net остатков; отрицательные значения останавливают транзакцию с диагностикой ключа остатка.
- Удаляются только строки `wms.inventory.status = 'available'`; `damaged` и `quarantine` не трогаются.
- Вставляются только calculated available rows с `quantity > 0.0001`; нулевые остатки не материализуются.
- Ключ пересчета: `(product_id, location_id, status, batch_number, container_code)` без нормализации nullable полей в пустую строку.

## 2026-07-07 - MVP операций комплектации и разукомплектации комплектов

- Статус решения: `active`
- Связанные endpoints: `/api/kit-operations*`
- Связанные миграции: `20260707_add_kit_operations.sql`
- Superseded: нет

Добавлен отдельный HTTP flow `POST /api/kit-operations` и read endpoints для журнала операций комплектов.

Решения:

- Не вызывать 1С и не использовать RabbitMQ: операция выполняется полностью внутри WMS service.
- Состав комплекта читать из `public.products.kit_components`; отдельную таблицу состава не вводить.
- Остатки менять только через `INSERT INTO wms.movements`, без прямых изменений `wms.inventory`.
- Добавить `wms.kit_operations` и `wms.kit_operation_items` для audit операции и связи строк с movements.
- Расширить `wms.movements` полями `source_type/source_id/source_item_id` и разрешить `kit_assembly/kit_disassembly` в check constraint.
- Для конкурентности использовать одну DB transaction, advisory lock по `kit_product_id + location_id`, и `SELECT ... FOR UPDATE` для расходной россыпи.
- FK от `kit_operation_items.movement_id` к `wms.movements` не добавлять, пока у parent `wms.movements` нет PK/unique constraint.

## 2026-07-07 - Разрешённые локации kit operations

- Статус решения: `active`
- Связанные endpoints: `/api/kit-operations/locations*`
- Связанные миграции: `20260707_add_kit_operations.sql`
- Superseded: нет

Рефакторинг kit operations перевел выбор места выполнения с произвольного `location_code` на явный allow-list `wms.operation_locations`.

Решения:

- `location_code` в `POST /api/kit-operations` сохранить, но требовать активную строку `wms.operation_locations` с `operation_code='kit_operations'`, `scope='direct'`, `is_active=true`.
- Убрать требование `locations.level=5`: разрешённой локацией может быть зона или адрес другого уровня.
- Для текущего MVP реализовать только `scope='direct'`: использовать `inventory.location_id = operation_locations.location_id`, без subtree дочерних адресов.
- В `wms.kit_operations` сохранять `operation_location_id`, `location_id`, `location_code` как audit-связь с разрешённой локацией.
- Добавить endpoints управления разрешёнными локациями под `/api/kit-operations/locations`.
- Зафиксировать unique index `uq_operation_locations_operation_location_scope` на `(operation_code, location_id, scope)`, чтобы одна и та же локация не дублировалась в рамках операции и scope.
- Не реализовывать subtree mode в MVP: direct scope читает только остатки выбранной `location_id`.

## 2026-07-15 - MVP пересортицы товара

- Статус решения: `active`
- Связанные endpoints: `/api/re-sorting-operations*`
- Связанные миграции: `20260715_add_re_sorting_operations.sql`
- Superseded: нет

Решено переидентифицировать одинаковое целое количество физического россыпного остатка
двумя movements типа `re_sorting` в одной direct-локации. Комплекты считаются обычными
SKU, состав не читается. Мягкие резервы, 1С и RabbitMQ не участвуют. Встречные A→B/B→A
сериализуются lock key по location и отсортированной паре SKU. Idempotency не вводится.
## 2026-07-22 — MVP дневной истории остатков

- Статус решения: `active`
- Связанные endpoints: `GET /api/inventory-history/daily-balances`
- Связанные миграции: —
- Superseded: нет

Дневная история физического available-остатка восстанавливается исключительно из
`wms.movements` по универсальной ledger-семантике сторон. Решение намеренно не ветвится
по `movement_type`, поэтому новые типы автоматически учитываются при корректно заданных
`from_location_id`/`to_location_id`.

Зафиксированы: timezone `Europe/Moscow`; агрегация партий, контейнеров и россыпного остатка до
товара; отсутствие status-разреза damaged/quarantine; opening из всей ledger-истории до
начала периода; заполнение пустых дней календарём; пагинация по товарам. Snapshots и
текущая проекция `wms.inventory` не используются. Согласованность count и страницы при
конкурентных inserts обеспечивается read-only `REPEATABLE READ` транзакцией.

Новые DB-объекты и индексы не вводятся до фактического EXPLAIN на рабочем объёме.
## 2026-07-22 — MVP единого списка бизнес-операций

- Статус решения: `active`
- Связанные endpoints: `GET /api/operations-history`
- Связанные миграции: —
- Superseded: нет

Для `GET /api/operations-history` выбран гибридный read model из четырёх adapters:
kit operations, re-sorting operations, FBS shipments и standalone movements. Business
headers receipt/tasks/container operations намеренно не включены из-за отсутствия
структурной связи с movements; их эффекты не скрываются по эвристикам.

Идентичность standalone movement задаётся парой movement id и UTC epoch microseconds
created_at, поскольку partitioned parent не имеет global PK/unique по movement_id.
FBS header является одной list operation независимо от числа items/product groups и
присутствует также при failed/validation_failed/no-items. Связанный FBS movement
поглощается только если один movement_id разрешается ровно в одну строку всей таблицы.

Общий synthetic status для movements не вводится. FBS location остаётся null и FBS branch
не участвует в location filter, поскольку relational location в FBS tables отсутствует.
Transfer movement с двумя сторонами возвращает null primary location, но location filter
проверяет обе стороны. Неизвестный строковый movement type не ломает read response.

## 2026-07-22 — Детальная карточка операции

- Статус решения: `active`
- Связанные endpoints: `GET /api/operations-history/{event_id}`
- Связанные миграции: —
- Superseded: нет

List и detail используют общий read-only codec event ID и mapping названий. Movement
identity включает `movement_id` и точные UTC epoch microseconds без binary float.
Prefix выбирает только статический adapter и никогда не становится SQL identifier.
Kit/re-sorting links проверяются по ID и timestamp, FBS links получают статус
`not_linked/resolved/missing/ambiguous`. Повреждённая ссылка не скрывает business header:
ответ остаётся 200 с warnings. Receipt detail, новые FK/индексы и write-изменения отложены.

## 2026-07-23 — Read-only история документа поступления

- Статус решения: `active`
- Связанные endpoints: `GET /api/receipts/{guid}/history`
- Связанные миграции: —
- Superseded: нет

Legacy `supply_to_sellers_warehouse` является источником immutable source rows истории,
а `wms.receipt_items` — только current WMS snapshot. Ревизии группируются исключительно
по точному source timestamp; округление и temporal proximity запрещены. Naive legacy
timestamps интерпретируются в `Europe/Moscow`. Current revision определяется legacy
`is_valid`, fallback rows без дат не склеиваются. Receipt-to-movement linking отсутствует.
Пагинация выполняется по revision headers, items страницы загружаются set-based.

## 2026-07-27 — List read model поступлений

- Статус решения: `active`
- Связанные endpoints: `GET /api/receipts/history`
- Связанные миграции: —
- Superseded: нет

Список строится UNION ALL двух нормализованных веток: одна строка на точную legacy
revision и одна строка на WMS-only GUID. WMS snapshot не дублирует legacy document.
Product filter определяет включение целой revision, а totals всегда считаются по всем
source rows. Глобальный row_id содержит unpadded base64url GUID; открывать detail по нему
нельзя — frontend использует исходный guid. Сортировка хронологическая, undated в конце.
Эвристическое связывание с movements и поля physical effect не вводятся.

## 2026-07-31 - HTTP FBS использует общий pipeline

- Статус решения: `active`
- Связанные endpoints: `POST /api/fbs-shipments`
- Связанные миграции: `20260614_add_fbs_shipment_source.sql`; ручное расширение constraint для `http_api`
- Superseded: нет

Решено принимать FBS-отгрузки через `POST /api/fbs-shipments` в том же контракте
`WriteOffAccordingToFBS`, что RabbitMQ consumers. HTTP является тонким адаптером:
shipment сохраняется до доменной валидации, получает отдельный `source='http_api'`, а
валидный payload передаётся в существующий `handle_write_off_fbs`.

Транзакционная граница product group, movement/inventory flow, статусы и retry не
изменяются. Отдельный idempotency key не добавляется; защита повторного физического
списания остаётся основанной на атомарном захвате assembly tasks. Ограничение
`chk_fbs_shipments_source` владелец БД изменяет вручную до выкладки приложения.

## 2026-08-07 - Current State остаётся снимком текущих возможностей

- Статус решения: `active`
- Связанные endpoints: —
- Связанные миграции: —
- Superseded: нет

Контекст: `current_state.md` одновременно содержал описание текущих возможностей и
датированные заголовки этапов внедрения, из-за чего документ мог восприниматься как
changelog.

Решение:

- использовать `current_state.md` только как сопровождаемый `CURRENT` snapshot;
- убрать из заголовков даты и временную маркировку MVP, сохранив подтверждённые текущие
  ограничения и возможности;
- не создавать отдельный changelog: датированная история важных изменений уже ведётся
  в `decisions.md`;
- при утрате актуальности обновлять или удалять описание возможности в
  `current_state.md`, а историческое решение сохранять в `decisions.md`.

Последствия: новый разработчик читает `current_state.md` как текущее состояние, а
`decisions.md` — как хронологию причин и изменений. Endpoint'ы, бизнес-логика и БД не
изменялись.

## 2026-08-07 - FBS physical write-off и journal link имеют одну транзакцию

Контекст: production orphan movement показал исторически возможный commit movement и
`assembly_task.is_shipped` до отдельного обновления `fbs_shipment_items`.

Решение: standard consumer, external consumer, HTTP ingestion, retry worker и manual
item retry используют `_process_shipment_group`. Внутри переданного `conn` блокируются
items и assembly tasks, создаётся movement, обновляются item links и parent shipment.
Location validation также использует этот `conn`. Ошибка на любом шаге откатывает всю
product group. Existing orphan movements автоматически не восстанавливаются.

## 2026-09-23 - KIZ import начинается с raw inbox

- Статус решения: `active`
- Связанные endpoints: `GET /api/kiz-import/messages`, `GET /api/kiz-import/messages/{message_id}`
- Связанные миграции: `20260923_kiz_import_inbox_preflight.sql`, `20260923_add_kiz_import_inbox.sql`
- Superseded: нет

Первый этап интеграции КИЗ отделён от складской бизнес-логики. Каждая доставка RabbitMQ
сохраняется как самостоятельная audit row вместе с неизменённым UTF-8 body либо
lossless base64 representation для non-UTF-8 body. ACK разрешён только после commit;
ошибка БД возвращает сообщение через NACK/requeue. Consumer пассивно использует
существующую очередь и выключен до ручного применения migration на stage.

`order_guid` извлекается диагностически. Временное чтение `supply_guid` не становится
стабильным producer contract: raw payload не переписывается, mismatch логируется.
Normalization КИЗ и любые физические складские изменения вынесены за scope R1.

## 2026-09-24 - KIZ receipt import применяет идентификацию без physical movement

- Статус решения: `superseded`
- Связанные endpoints: `POST /api/kiz-import/messages/{message_id}/process`, `GET /api/kiz-import/integrity`
- Связанные миграции: `20260924_kiz_import_b2_preflight.sql`, `20260924_add_kiz_import_b2.sql`
- Superseded: решением 2026-09-28 о registered receipt KIZ без physical reservation

B2 рассматривает receipt payload как идентификацию уже принятого товара. Поэтому KIZ
создаётся active в exact loose receipt location, но movements/inventory/receipt_items не
изменяются. Capacity ограничена одновременно receipt quantity и all-source active KIZ
точного loose scope.

Один message обрабатывается под row locks и savepoint. Business conflict откатывает все
KIZ changes, но сохраняет rejected state; DB/system error откатывает outer transaction.
Replay связывается через immutable message↔KIZ provenance. Consumer остаётся raw-only;
automatic apply отложен до отдельной фазы.

## 2026-09-28 - Receipt import регистрирует KIZ без physical reservation

- Статус решения: `active`
- Связанные endpoints: `POST /api/kiz-import/messages/{message_id}/process`, `GET /api/kiz-import/integrity`
- Связанные миграции: `20260928_kiz_receipt_b21_preflight.sql`, `20260928_kiz_receipt_b21_registered.sql`
- Superseded: нет

Receipt import создаёт `registered` KIZ без location/container holder. Такой KIZ
сохраняет product и receipt origin, но не входит в physical `identified/unidentified`
и не ограничивает legacy loose movements. Active KIZ с holder по-прежнему
защищается DB guard. Receipt limit учитывает current registered + active identities.

Переход `registered -> active`, holder assignment и автоматический apply из consumer
в решение не входят.

## 2026-10-01 - KIZ activation является явным scan confirmation без movement

- Статус решения: `active`
- Связанные endpoints: `POST /api/kiz/activate`
- Связанные миграции: `20261001_kiz_activation_preflight.sql`, `20261001_add_kiz_activation.sql`
- Superseded: нет

Оператор передаёт KIZ codes, loose location, user и idempotency key. Product и receipt
origin остаются свойствами KIZ. Atomic transaction блокирует KIZ/inventory,
сериализует capacity по `(location, product)`, создаёт operation authorization,
переводит holder-less registered KIZ в active и пишет `activated` без movement.

Activation не создаёт второй operation ledger: используется существующая модель
`source_system/external_operation_id/request_fingerprint/author/result_payload`, а
`kiz_operation_items.external_line_id` хранит KIZ code с `movement_ref=NULL`.

Registered остаётся known identity без physical holder; active означает физически
идентифицированную unit с holder. Container/automatic activation и новые transfer/shipment
flows в решение не входят.

## 2026-09-29 - Task-level обработка смешанных FBS payload

- Статус решения: `active` в feature branch, rollout через feature setting
- Связанные endpoints: `GET /api/fbs-shipments/{shipment_id}/task-results`
- Связанные миграции: `20260929_add_fbs_task_level_processing.sql`
- Superseded: нет

Контекст: текущая атомарная проверка всей product group отклоняет новые СЗ, если
вместе с ними пришло хотя бы одно ранее отгруженное СЗ. Это защищает от двойного
списания, но создает потенциальный пропуск физического списания новых СЗ.

Предложено классифицировать каждое СЗ внутри заблокированной product group:

- новое СЗ списывается текущим movement;
- подтвержденный дубль с существующим success item и movement пропускается;
- `is_shipped=true` без подтвержденного movement изолируется как `inconsistent`;
- отсутствующее СЗ фиксируется как `not_found`.

Дубли и аномалии не должны блокировать атомарное списание новых СЗ. Результат
каждого вхождения СЗ хранится в `wms.fbs_shipment_task_results`; физическим
источником истины остается `wms.movements`.

Обратная совместимость обеспечивается неизменным входным payload, additive
read-only endpoint и режимами `legacy`, `task_level`. Значение по умолчанию —
`legacy`; включение `task_level` требует предварительного применения миграции.
Для failed item legacy `movement_id` не заполняется, а связь частичного
физического эффекта публикуется через task results.

Подробности:

- `docs/proposals/fbs_task_results_read_model.md`;
- `docs/proposals/fbs_task_level_processing_spec.md`.

## 2026-09-29 - Нормализация assembly_tasks в FBS retry worker

- Статус решения: `active`
- Связанные endpoints: ручной retry FBS item использует тот же формат СЗ
- Связанные миграции: —
- Superseded: нет

`asyncpg` без пользовательского JSON codec может возвращать PostgreSQL `jsonb`
как JSON-строку, хотя первичный payload представлен Python-массивом. Retry worker
обязан нормализовать каждое сохранённое `assembly_tasks` до `list[str]` перед
`extend`; прямое объединение строки посимвольно запрещено.

Выбран локальный FBS-нормализатор, принимающий строку, list или tuple. Глобальный
JSON codec пула не меняется, чтобы не изменить типы данных во всех остальных
репозиториях сервиса. Решение одинаково действует в режимах `legacy` и
`task_level` и не требует миграции БД.
## 2026-10-02 — FBS KIZ Stage 1 использует СЗ как unit key

Решено не вводить внешний `event_id`, canonical message hash и
`fbs_shipment_product_groups`. Existing `assembly_task` + canonical
`fbs_kiz_bindings` обеспечивают binding conflicts и replay, а per-occurrence
`fbs_shipment_task_results.movement_ref` представляет multi-source shipment.
Один movement создаётся на один фактический source внутри product transaction.

## 2026-10-05 — Optional organization в receipt-import KIZ

- Статус решения: `active`
- Связанные endpoints: `/api/kiz-import/messages`, `/api/kiz-import/messages/{message_id}`, `/api/kiz-import/messages/{message_id}/process`
- Связанные миграции: `20261005_kiz_organization_preflight.sql`, `20261005_add_kiz_organization.sql`
- Superseded: нет

`supply.organization` хранится без enum как nullable text: отдельно в raw inbox и как
immutable identity attribute нового receipt-import KIZ. Отсутствие поля сохраняет
legacy flow. Existing KIZ с `NULL` не backfill-ится автоматически; разные непустые
organization для одного KIZ являются controlled conflict.

## 2026-09-06 — KIZ v1: остановка реализации на подтверждённом MVCC-конфликте

- Статус решения: `partially-superseded` (остановка снята согласованием поправки ниже).
- Связанные endpoints: новые KIZ endpoints ещё не реализованы.
- Связанные миграции: отсутствуют.
- Superseded: нет.

В реальной PostgreSQL 16 подтверждён обход предлагаемого inventory guard обычной
REPEATABLE READ транзакцией со старым snapshot. Сохранены исполняемый тест и
[предложение минимальной поправки](../proposals/kiz_v1_lock_protocol_review.md).
До уточнения протокола application code и DDL не меняются. SQL для рабочей БД
передаётся пользователю на проверку и применяется им вручную.

## 2026-09-06 — KIZ v1 и согласованный MVCC touch

- Статус решения: `active`.
- Связанные endpoints: KIZ API и отдельный system/kiz-integrity; existing write conflict mapping.
- Связанные миграции: 20260906_add_kiz_v1.sql.
- Superseded: первоначальная остановка реализации на MVCC-конфликте снята.

Пользователь явно разрешил служебный UPDATE уже заблокированной inventory row без
изменения physical quantity/key и без movement. KizService делает lock → touch → count;
вся операция, включая assigned event, атомарна. Реальные RR расход/assignment со старым
snapshot получают 40001. Event при assignment один, registered не вводится.

Inventory guard P7501 защищает physical projection всех writers. 40001/40P01 возвращают
409 и повторяются целиком; FBS использует bounded retry, KIZ shortage — failed без retry.
Recalculate сохраняет ledger semantics, но работает через locked validation/UPSERT/
obsolete DELETE/final integrity. Для стабильного ledger и concurrent assignment нужны
table locks; их maintenance-стоимость и потенциальные deadlocks задокументированы.

[Действующий контракт и ограничения](../flows/kiz_v1.md).
Текущая DB role superuser: [read-only проверка](../database/kiz_v1_runtime_check.md).
SQL только подготовлен на проверку; в рабочей БД пользователь применяет его вручную.


## 2026-09-08 — точечное устранение KIZ D1/D2

Для D1 выбран ранний запрет конфликтующих кодов при assignment (422), без изменения
статических маршрутов или добавления endpoint. Для D2 входная metadata проверяется
до транзакции; KIZ validation response экранирует Unicode, чтобы неподдерживаемый
символ в возвращаемом input ошибки тоже не приводил к 500. Lock/touch протокол,
SQL и миграция не меняются.

## 2026-09-10 — KIZ Stage 2A Phase 1: stable movement identity

- Статус решения: `active` после ручного применения migration владельцем БД.
- Связанные endpoints: публичные endpoints не изменены.
- Связанные migrations: `20260910_add_movement_registry.sql`.

Для partitioned ledger выбрана непартиционированная registry с identity bigint PK и
composite coordinate `(movement_id, movement_created_at)`. Parent movements получает
`UNIQUE (movement_id, created_at)`, registry — настоящий composite FK. Общая DB boundary
реализована parent `AFTER INSERT` trigger, поэтому все существующие writers получают
mapping атомарно без изменений их контрактов.

Историческая coverage заполняется отдельными resumable batches с SKIP LOCKED; migration
не держит одну транзакцию на весь backfill. Read-only integrity function проверяет 1:1.
Phase 2, KIZ links, новые lifecycle и endpoints в решение не входят.

## 2026-09-10 — KIZ Stage 2A Phase 2: immutable association

- Статус решения: `active`; migration подготовлена для ручного применения.
- Связанные endpoints: существующие KIZ read contracts расширены shipped/null location;
  write endpoints не добавлены.
- Связанные migrations: `20260910_add_kiz_movement_links.sql`.

Association хранит только `kiz_id + movement_ref`, защищена PK/FK и immutable trigger.
В event выбран composite FK на association: shipped event не может сослаться на чужой
или непривязанный movement. Legacy events оставляют movement_ref NULL.

Current state shipped имеет location NULL; event location остаётся source snapshot.
Identity guard намеренно не получает общий bypass. Будущий controlled transfer/ship
должен в отдельной фазе определить атомарную write operation и её узкую авторизацию.

## 2026-09-10 — KIZ Stage 2A Phase 3: transaction-owned idempotency

- Статус решения: `active`; migration подготовлена для ручного применения.
- Связанные endpoints: отсутствуют.
- Связанные migrations: `20260910_add_kiz_operations.sql`.

Выбран специализированный business key
`(source_system,operation_type,external_operation_id)`. INSERT ON CONFLICT и последующий
row lock классифицируют new/replay/conflict и сериализуют concurrent replay до любых
будущих stock/KIZ locks. Advisory locks и интеграция legacy flows не добавлены.

Status не хранится. NULL result существует только внутри owner transaction; deferred
constraint запрещает commit без result. Поэтому rollback physical flow удалит intent,
items и result, а повтор останется доступен. Result и item movement_ref заполняются
однократно. Один movement_ref принадлежит максимум одной operation item.

Fingerprint строится SHA-256 от UTF-8 canonical JSON всех полей normalized physical
intent. Object keys сортируются; Decimal записывается без лишних нулей; KIZ и items
сортируются; duplicates и float запрещены. Unicode identifiers сохраняются точно.

## 2026-09-10 — Controlled KIZ location update через transaction authorization

Для Phase 4 выбран SECURITY DEFINER protocol с узкой authorization row и deferred
проверкой полного operation→movement→link graph. Глобальный bypass не используется:
обычный UPDATE location остаётся запрещён. Authorization удаляется до commit и не
дублирует physical history. Provenance использует `source_type/source_id/source_item_id`.

## 2026-09-11 — Controlled explicit KIZ shipment

Phase 5 использует отдельную SECURITY DEFINER function и transaction-local authorization,
сохраняя Phase 4 guard без общего bypass. KIZ сначала перестаёт быть active в source
внутри transaction, затем outgoing movement уменьшает physical stock. Deferred trigger
требует до commit полный operation/result → item → movement/registry → link → shipped
state/event graph.

Один item создаёт один movement полного Q. Пустой список KIZ расходует только
неидентифицированный по КИЗ остаток. FBS и receipt не подключаются к этому endpoint.

## 2026-09-15 — KIZ Stage 3A: unified history без нового ledger

- Статус решения: `active`.
- Связанный endpoint: `GET /api/kiz-history?kiz_code=<KIZ>`.
- Связанные migrations: отсутствуют.

Выбран отдельный query namespace, чтобы не пересекаться с catch-all KIZ code route.
Read model собирается в одной read-only repeatable-read transaction: current KIZ row и
единая timeline из lifecycle events и immutable movement graph. Поиск physical history
по reason/metadata запрещён.

Ship movement и shipped event объединяются только по точному `movement_ref`; stable IDs
обоих источников сохраняются. Deterministic order использует timestamp, source rank и
`kiz_event_id`/`movement_ref`; materialization и schema changes не добавляются.

## 2026-09-15 — Container Stage 3B Phase B1 identity contract

- Статус: `active`; по входным данным B2.1 migration применена владельцем БД.
- Stable internal identity — `container_id`; external `qr_code` immutable и не reuse.
- Flat model и required direct location выбраны до отдельной nesting phase.
- Канонические statuses: `empty/open/sealed/blocked`; legacy `opened -> open`,
  `in_transit` исключён как неиспользуемый. Types: `pallet/box/cage/trolley`; legacy
  DB-only `unit` исключён после empty-production preflight.
- Warehouse не дублируется в container: определяется root ancestor location; future move
  обязан сравнивать source/destination roots.
- Dual `container_contents + inventory.container_code` сохранён до controlled protocols.
  Register остаётся receipt-like; B1 не меняет quantity и не создаёт movements.

## 2026-09-15 — Container Stage 3B Phase B2.1 fill ledger

- Статус: `active`; implementation/migration готовы, production apply не выполнялся.
- Выбрана пара transfer movements на line, потому что одна legacy movement имеет один
  `container_code` и не может одновременно выразить loose source и contained destination.
- Existing empty register переиспользуется; новый create-empty endpoint не добавлен.
- Container-specific idempotency отделена от `kiz_operations`; fingerprint включает
  container, stable lines, product, exact batch и Decimal quantity.
- Container lock и canonical inventory locks задают общий порядок с будущими B2.2/B3.
  Legacy unpack изменён только добавлением lock; quantitative extract не переработан.

## 2026-09-16 — Container Stage 3B Phase B2.2 controlled extract

- Статус: `active`; implementation, read-only preflight и migration готовы. Production
  apply и business extract агентом не выполнялись.
- Endpoint additive: `POST /api/container-operations/extract`; legacy unpack не меняется.
- Ledger зеркален fill: contained outgoing и loose incoming `transfer` movement на item.
- Full extract удаляет active current content row; отдельный contents history ledger не
  создаётся, история сохраняется operation graph и movements.
- Duplicate exact product/batch scopes в request запрещены. NULL batch сравнивается через
  `IS NOT DISTINCT FROM`; Decimal/float policy совпадает с fill.
- Existing container-operation idempotency обобщена по `operation_type`; extract result
  включает финальный `container_status`.
- Controlled DB function применяет contents mutation только после пары movement refs и
  проверяет one-shot delta. Container/inventory/content locks совместимы с fill order.
- B3/B4/B5 и Stage 3C остаются за границей решения.

## 2026-09-17 — Container Stage 3B Phase B3 move и unpack-all

- Move использует один exact transfer на contained scope; empty/same-location не создают
  fake items/movements. Warehouse выводится из root location ancestor.
- Structural operation `container_id` выбран для replayable itemless move.
- Legacy move trigger сохраняется; duplicate projection подавляется только проверенным
  transaction-local GUC текущей unfinished move operation.
- Unpack-all переиспользует B2.2 paired movement/content mutation protocol и формирует
  items из locked server snapshot. B4/B5/Stage 3C не включены.

## 2026-09-17 — Container Stage 3B B4 final writer closure

- Статус: `active`; production migration применяется владельцем БД вручную.
- Связанные endpoints: `POST /api/movements`, `/api/containers/register`,
  `/api/container-operations/*`, `/api/system/recalculate-inventory`,
  `GET /api/system/audit-summary`.
- Связанные миграции: `20260917_container_b4_final_preflight.sql`,
  `20260917_add_container_b4_final.sql`.
- Generic movements сохранены как loose-only contract; container-code batch rejected атомарно.
- Legacy container move/unpack удалены, register ограничен empty creation.
- Простой DB guard разрешает container-coded movement только с complete container-operation provenance.
- Recalculate не repair-ит contents и откатывается при container projection mismatch.
- Runtime non-superuser role и будущие container shipment/kit/re-sorting/receipt/nesting rules
  сознательно не входят в B4.

## 2026-09-18 — Container Stage 3C C1 KIZ holder

- Статус: `active`; production migration применяется вручную владельцем БД.
- Active holder выбран как exact XOR `location_id/container_id`; QR не хранится в KIZ.
- Physical quantity остаётся только в movement ledger; один item quantity связывается с N
  KIZ identities без synthetic per-KIZ movements.
- `kiz_codes=[]` означает расход unidentified units, а не автоматический выбор КИЗ.
- Pair legs fill/extract/unpack группируются в один history item; move сохраняет holder.
- Canonical lock order: container/projections до ordered KIZ locks.

## 2026-10-23 — Подтверждённая коррекция product_id конкретного КИЗа

- Пользователь подтвердил, что товар трёх FBS bindings правильный. Коррекция
  только для этих identities, без автоматического переименования всех SKU.
- Новый ledger `wms.kiz_product_corrections` хранит old/new products, origin message,
  FBS task, автора и причину. INSERT валидирует и меняет unmoved registered receipt
  KIZ одной транзакцией. Существующий guard расширяется узкой current-transaction
  ветвью; triggers не отключаются. Одна immutable коррекция на КИЗ.
- Исторический payload/events/links остаются исходными; physical quantity и
  receipt items не меняются. История показывает отдельный product_corrected.
- Новый импорт точного кода со старым продуктом использует подтверждённую
  коррекцию. Origin/organization conflicts по-прежнему отклоняются. Уже applied
  сообщения не переписываются, replay считает связи по исходной группе.
- Миграция обязательна до нового кода. Для учёта коррекций в доставках нужен
  обновлённый код на хосте. Публичный write endpoint и общий mapping не добавляются.

## 2026-10-23 — Частичная регистрация сообщений импорта КИЗ

- По запросу пользователя единица бизнес-отказа — входная группа wild_groups:
  неизвестный товар, конфликт владельца/организации или некорректная группа не
  блокируют независимые валидные группы. Внутри группы KIZ/events/links атомарны.
- Общие поля supply/JSON валидируются до записей. Дубли identity между группами
  отклоняют все затронутые группы; порядок групп не выбирает владельца КИЗа.
- Сохраняем существующие DB statuses: частичный результат — applied с additive
  is_partial/rejected_groups в business_result и HTTP response. При полном отказе
  rejected и причины в business_error_message; systemic/DB failure откатывает весь apply.
- Applied replay не переобрабатывает rejected_groups. Исправление приходит новым
  сообщением, без изменения исходного raw payload и без автоматического lower-case wild.
- Consumer и /process используют один сервис. Миграция не нужна, но для новых
  доставок требуется выкладка кода; старый consumer иначе сохранит атомарность message.
- Регистрация не меняет inventory, movements, assembly_task или FBS shipment statuses.
## 2026-10-26 — Дневные поступления и отгрузки всего WMS

- Пользователь подтвердил: поступления строго `receive`, отгрузки строго `ship`,
  область — весь WMS, соответствующий одному складу PUSHKINO.
- Добавлен отдельный `GET /api/inventory-history/daily-turnover`: группировка по
  `product_id + day`, дневной календарь и итог за период для каждого товара.
- Используется сумма quantity movements, без объединения с документами, shipment
  items или КИЗ, чтобы не умножать количество при связях один-ко-многим.
- Типы внутренних перемещений, корректировки и преобразования SKU не входят;
  эти показатели не используются как полная формула изменения физического остатка.
- По запросу пользователя daily-turnover возвращает все подходящие товары без
  limit/offset. Один SQL-запрос в read-only транзакции; total_products вычисляется
  по результату, отдельный count-запрос исключён. Объём ответа зависит от товаров × дней.
- Прежний контракт daily-balances сохранён. Изменения БД и миграция не требуются.
- По запросу пользователя добавлена group_by=day|month (default day). Для совместимости
  дневной массив остаётся days; месячный ответ использует months с датой первого числа.
  Ответ различается по discriminator group_by. Месячная агрегация и календарь выполняются
  в SQL; неполные крайние месяцы обрезаны точными датами запроса, totals сохраняются.

## 2026-10-27 — Сводка истории операций по периодам и авторам

- По запросу пользователя добавлен GET /api/operations-history/summary с group_by=day|month.
  Существующий список и детализация сохраняют контракты; summary зарегистрирован до /{event_id}.
- Сводка использует общий SQL _EVENTS_CTES: одинаковые фильтры, источники и структурная
  дедупликация. Агрегация в БД выполняется до пагинации, полный календарь дополняется в сервисе.
- Группа — период + источник + тип + автор + статус; итог — число событий, без суммирования
  несовместимых количеств комплектации, пересорта, FBS и движений.
- Пользователь согласовал сохранение авторов как есть: строки могут обозначать сервисы.
  FBS mixed/missing author остаётся null; author filter по любой позиции сохраняет поведение
  списка и не приписывает отгрузку выбранному автору. Персональную выработку не вычисляем.
- Статусы не переинтерпретируются, FBS failed/validation_failed входят в счётчик.
  Период — московский created_at события, для FBS received_at; максимум 366 дней.
- Проверка location и агрегация читаются одним read-only REPEATABLE READ snapshot.
  Новых таблиц, индексов, миграций и write flows нет. Swagger описывает контракт и ограничения.

## 2026-11-09 — Окружение production-хоста и Docker

- Секреты передаются через Compose env_file; .env не копируется в образ.
  Образ включает только app/, запускается от системного пользователя wms.
- Один uvicorn process и один экземпляр сервиса: несколько workers размножают
  consumers/retry worker без согласованного протокола конкурентного claim.
- Локальный .env.production.host содержит реальные значения, исключён из Git,
  доступен владельцу (0600). Рабочий .env не изменяется.
- AMQP port 5672 проверен подключением; 15672 отвечает HTTP-панелью.
- Целевой профиль после восстановления БД включает основной FBS, резервы и импорт
  КИЗ. External FBS оставлен выключенным, так как его очередь отсутствует.
- task_level и FBS_VALIDATE_ASSEMBLY_TASKS=false сохранены из текущего .env;
  изменения бизнес-проверок в задачу не входят.
- В Compose добавляется только env_file. Дополнительные restart/healthcheck/logging,
  init и stop_grace_period убраны по замечанию пользователя как выходящие за задачу.
  Миграции при старте контейнера автоматически не запускаются.

## 2026-11-19 — Источник импорта КИЗ adapter.wms

- Основной KIZ consumer переводится с orders.kiz.imported на adapter.wms.
  По требованию пользователя принимаются оба event_type — local и international;
  ожидается одинаковый payload. Поддерживается целочисленная schema_version=1.
- Исходный envelope сохраняется в существующий raw inbox; преобразование в
  supply/wild_groups выполняется только в памяти для прежнего business apply.
  payload.supply_guid используется существующим fallback как информационный
  order_guid; правила registration, product corrections, partial apply, locks,
  replay и физические остатки не меняются.
- Неизвестные типы/версии и неверный payload сохраняются как business rejected
  до обработки групп; ACK после commit, системная ошибка вызывает requeue.
- Старый формат оставлен для истории inbox и повторной обработки; отдельные
  consumer или таблицы для local/international не создаются. Source новых
  registration events берётся из routing_key, envelope остаётся доступен по inbox ID.
- Consumer по-прежнему открывает очередь пассивно, не создаёт bindings.
  KIZ_IMPORT_EXCHANGE/ROUTING_KEY — диагностика; events.* обозначает оба ключа.
  Существующие .env overrides нужно заменить явно. Реальные .env не редактировались.
- Миграция БД и новые endpoints не требуются. International проверен общими
  тестами по согласованному контракту; реального сообщения international пока нет.

## 2026-11-20 — Предварительная печать читаемых QR контейнеров

- Печать отделена от регистрации: новый `POST /api/containers/qr-labels` резервирует
  номера C-XXXXXXXX и выдаёт PDF 58 × 40 мм; существующий register принимает QR
  при использовании наклейки. Тип и адрес в QR не включаются.
- Выбран сохраняемый транзакционный счётчик и реестр выпусков с уникальным ключом.
  Выдача сериализуется row lock счётчика; короткий SHARE lock containers защищает
  проверку ранее использованных номеров от параллельной регистрации.
- PDF генерируется вне транзакции в thread pool, затем сохраняется в bytea.
  Ошибка генерации оставляет диапазон за тем же ключом. Повторы возвращают
  сохранённые байты; конфликт параметров даёт 409. Номера не переиспользуются.
- Выбран QR Model 2/Q с белым полем 4 модуля и полным номером крупным шрифтом.
  Одна страница равна одной этикетке; печать 100%. Лимит — 1000 этикеток.
- Требуется migration `20261120_add_container_labels.sql`; runtime роль получает
  SELECT/UPDATE на counter, SELECT/INSERT/UPDATE на batches, USAGE на её sequence
  и права для SHARE table lock на containers.
- Retention выпусков не вводится. Register принимает внешние коды без обязательной
  проверки выпуска. [Контракт](../flows/container_labels.md).

## 2026-11-23 — Макет этикетки контейнера с вертикальным номером

- По согласованному PDF-макету размер страницы остаётся 58 × 40 мм.
  Рисунок QR увеличен до 38 × 38 мм, отступы сверху/снизу/слева по 1 мм.
  Полный читаемый код справа повёрнут на 90° снизу вверх и увеличен примерно до 19 pt.
- Это заменяет первоначальный макет с подписью снизу и белой рамкой QR в 4 модуля.
  В новом макете QR генерируется без дополнительной рамки; читаемость требуется
  проверить на рабочем принтере и ТСД. Проверки PDF включают декодирование при 203/300 dpi.
- Контракт запроса, нумерация и ключи повтора не меняются. Сохранённые PDF остаются
  неизменными, новые рендеры используют новый макет. Миграция не требуется.

## 2026-11-24 — Внешняя активация и необязательная упаковка

- Приход остаётся отдельной операцией по явному уточнению пользователя. Новая
  обработка только активирует зарегистрированные КИЗы на existing stock и при
  наличии containers выполняет controlled fill; receive не создаётся.
- По уточнению пользователя контейнеры уже созданы: сообщение передаёт только QR
  и КИЗы, без container_type. Автоматическая регистрация/перемещение контейнера
  не выполняется. Нераспределённые КИЗы остаются россыпью.
- ActivationService и FillService получили caller-owned transaction methods,
  HTTP wrappers сохранены. Активация, все fills и applied result атомарны.
  Существующая DB authorization активации (namespace api) сохранена; внутренние
  ключи queue-activation:<request_id> не используются клиентами HTTP.
- Две новые таблицы разделяют audit каждой доставки и бизнес-идемпотентность
  source_system/external_operation_id. Сохранённый результат возвращается и после
  последующих перемещений без повторного изменения склада.
- Отсутствующие КИЗ/локация/остаток/контейнер дают durable pending с автоматическим
  повтором; постоянные конфликты дают rejected. ACK — после commit результата
  либо сохранённого pending/rejected. Системный сбой — requeue.
- Отдельный consumer и worker выключены по умолчанию; имена queue/exchange/routing
  оставлены пустыми. Старые consumers не перенастраиваются. Bindings создаёт владелец
  брокера, не приложение. Новые HTTP endpoints не добавляются.
- Требуется миграция 20261124_add_kiz_activation_inbox.sql; production apply не
  выполнялся. [Контракт и запуск](../flows/kiz_activation_queue.md).

## 2026-11-27 — Исправлен контракт внешней активации под согласованный items

- Восстановлена согласованная с пользователем структура items: product_id, quantity,
  kiz_codes. Замена на верхнеуровневый kiz_codes при первоначальной реализации была
  ошибкой. Containers остаётся необязательным и не содержит container_type.
- Quantity — положительное целое число, равное числу КИЗов строки. Product_id
  проверяется по заблокированным записям реестра до активации; неверный SKU отклоняет
  всю операцию. Эти поля не создают приход и не увеличивают физический остаток.
- Порядок items/кодов/контейнеров не влияет на fingerprint; глобальные дубли КИЗов
  запрещены после нормализации. Тесты включают фактический payload из acceptance.
- HTTP-контракты, настройки подключения и схема БД не изменены. Consumer не включался,
  production-сообщение не применялось. Дополнительная миграция не нужна.

## 2026-11-27 — Применение migration inbox активации на production

- По явному запросу пользователя применён существующий файл
  `20261124_add_kiz_activation_inbox.sql` к production `vector_db`.
- Созданы две таблицы, identity sequences, constraints и индекс pending. Отдельная
  read-only проверка подтвердила структуру, valid/ready индекс и права runtime-роли.
- Обе таблицы пусты на момент проверки. Consumer не включался, env и складские
  данные не изменялись. [Отчёт](../audit/kiz_activation_inbox_migration_20261127.md).

## 2026-11-30 — Явные env-настройки очередей FBS delivered и резервов

- Основная очередь списаний переименована в настройках в `FBS_DELIVERED_QUEUE`;
  `RABBITMQ_QUEUE` остаётся deprecated fallback. Новое имя имеет приоритет.
- По read-only проверке брокера используются `fbs2.orders.delivered.aggregated`
  и `fbs2.orders.stock.reservations`, exchange `fbs2.orders` (direct), routing keys
  равны именам очередей. Предыдущей delivered.fbs.first.aggregated очереди нет.
- Для каждого consumer доступны отдельные env-поля QUEUE/EXCHANGE/ROUTING_KEY.
  Exchange и routing key служат диагностике; consumers по-прежнему открывают
  очереди пассивно. Неиспользуемое общее поле `RABBITMQ_EXCHANGE` удалено.
- Изменены локальные `.env` и `.env.production.host`, пример конфигурации и тесты.
  Production-сервис не перезапускался, сообщения не извлекались, формат новой
  delivered очереди в рамках этой настройки не проверялся. Миграция БД не нужна.

## 2026-11-30 — Удалён неиспользуемый external FBS consumer

- По запросу пользователя удалены `EXTERNAL_FBS_QUEUE`,
  `EXTERNAL_FBS_CONSUMER_ENABLED`, функция подключения к очереди и управление её
  фоновой задачей в lifespan. Локальные env-файлы и пример очищены от этих настроек.
- Retry worker запускается при `CONSUMER_ENABLED=true`, как основной FBS consumer.
  Исторический source `external_detected`, фильтры журнала, данные и повторная
  обработка сохранённых отгрузок остаются доступными.
- HTTP endpoints, бизнес-логика списаний, таблицы и bindings брокера не меняются.
  Миграция не требуется; production-сервис не перезапускался.

## 2026-12-01 — Уточнение ТЗ вложенности контейнеров

- Пользователь согласовал хранение location_id у всех узлов как транзакционно
  поддерживаемой копии адреса корня. Дополнительные ограничения сочетаний типов
  не вводятся, если они не нужны для технической корректности общей модели.
- Подтверждён принцип разделения товарной выгрузки и снятия контейнеров. По коду
  проверены существующие extract/unpack-all; снятие поддеревьев ещё не реализовано.
- Матрица sealed/blocked, распаковка узла с детьми, атомарная смена родителя,
  просмотры и технические лимиты остаются открытыми. Фиксированный максимальный
  размер дерева без измерений не утверждён.
- Изменены только документы. Новые runtime-правила, endpoints, миграции и
  изменения production не выполнялись. [Актуальное ТЗ](../proposals/container_nesting_spec.md).

## 2026-12-01 — Согласованы статусы при вложенности контейнеров

- Sealed/blocked устанавливаются явным действием клиента; сервис не назначает их
  автоматически. Автоматические empty/open по наличию содержимого сохраняются.
- Sealed предок закрывает изменение вложенного состава. Sealed контейнер можно
  вложить/снять при открытом родителе без изменения его товарного содержимого.
- Blocked узел защищает свою ветвь; соседние ветви доступны. Любой blocked узел
  в перемещаемом поддереве запрещает перемещение всего поддерева.
- Открытие/разблокировка явные с автором и причиной; при разблокировке указывается
  целевой статус. Статусы потомков автоматически не меняются, ограничения предков
  не снимаются косвенно. Ошибки нового сценария — по-русски с причиной и QR/ID
  препятствующего контейнера, машинные коды ошибок стабильны.
- Закрыты Q-03/Q-05 в ТЗ. Это требования к будущей реализации: код, БД и HTTP
  контракты в этой задаче не менялись. [ТЗ](../proposals/container_nesting_spec.md).

## 2026-12-01 — Согласована товарная распаковка при вложенности

- Unpack-all выбранного контейнера выгружает только его прямой товар в россыпь.
  Дочерние контейнеры на всех уровнях и товары внутри них сохраняются.
- Узел с оставшимися детьми остаётся open; плоский контейнер после выгрузки
  становится empty. Реализация должна расширить response schema для нового
  сценария и сохранить прежнее поведение плоского контейнера.
- Снятие контейнера с родителя выполняется отдельно. Рекурсивная выгрузка товара
  всего дерева не добавляется. Нужность отдельной массовой команды снять всех
  непосредственных детей остаётся открытой частью Q-04.
- Изменены только документы. Код, API и БД не менялись.
  [ТЗ](../proposals/container_nesting_spec.md).

## 2026-12-01 — Массовое снятие и атомарная перестановка контейнеров

- Пользователь подтвердил отдельную команду снять всех непосредственных детей,
  сохранив их поддеревья и товар. Q-04 закрыт.
- Нужны самостоятельные вложение/снятие и дополнительная атомарная смена родителя
  по выбору клиента. Q-06 закрыт; контракт полей и URL остаётся проектом.
- Требуется понятное дерево по аналогии с адресами и минимум изменений БД:
  существующий parent_container_id — база, таблицы-дубликаты дерева/остатков не нужны.
- Для приёмки достаточно практической нагрузки; не требуется искать потолок.
  50 контейнеров обсуждались как ориентир, не как согласованный жёсткий лимит.
- Предложения по карточкам/children/сводкам/истории записаны в разделе 8.4 ТЗ
  для обсуждения. Изменены только документы; реализация и миграции не выполнялись.
  [ТЗ](../proposals/container_nesting_spec.md).

## 2026-12-01 — Согласованы просмотры и полнота GET для операций фронтенда

- Пользователь подтвердил карточку, дерево с children, прямой товар, общую сводку
  и историю. Дополнительное обязательное условие: GET обеспечивает предметные
  данные для каждого POST/PATCH, в том числе выбор родителей, ID, адреса, товары,
  КИЗы, количества и контекст доступности действий с русскими причинами.
- ТЗ дополнено матрицей GET→операция и требованиями к недостающим чтениям.
  Операционные ключи генерирует клиент; author/reason — контекст/ввод оператора.
  GET не резервирует состояние, запись повторяет проверки под блокировками.
- Q-07 закрыт на уровне требований. Точные контракты проектируются в реализации;
  code/API/БД в рамках этого уточнения не менялись.
  [ТЗ](../proposals/container_nesting_spec.md).

## 2026-12-08 — Идентификатор партии и отображение документа поступления

- Для развития учёта партий пользователь выбрал основной вариант: передавать
  стабильный GUID документа поступления в `batch_number`. Для человека выводится
  актуальный `document_number`, найденный по GUID. Переименование документа
  не должно менять идентификатор партии в остатках и движениях.
- Это основной сценарий, а не требование UUID-валидации или обязательного FK для
  всех существующих batch values. Допустимость иных значений и порядок получения
  реквизитов до прихода документа остаются открытыми.
- Запрошен endpoint вывода товаров по документу; дополнительно нужен список
  документов на зоне. URL, исходный состав/текущие остатки, статусы и subtree scope
  ещё не согласованы. Пользователь допускает расширение хранения поступлений.
- Обсуждение относится к развитию партий физического товара без КИЗ, включая
  контейнеры. Смешанные сценарии с КИЗ, FBS, преобразования SKU и старые остатки
  требуют решений из `../current/open_questions.md`.
- Изменены только документы. Код, endpoints и БД не менялись; миграция и тесты
  будущей реализации ещё не подготовлены.

## 2026-12-09 — Уточнены просмотры и расход партий

- Партия однозначно задаётся GUID документа поступления. Произвольные значения
  не нужны; корректировки и прежние остатки могут оставаться без партии.
  Это уточняет основной вариант и открытые вопросы записи 2026-12-08.
- Пользователь согласовал текущие остатки по документу с адресами/контейнерами;
  документы зоны — по положительным остаткам в зоне и дочерних адресах, включая
  контейнеры, с разделением статусов. Исторический состав остаётся в receipt history.
- Для FBS согласован расход любой доступной россыпи, включая несколько партий
  и остаток без партии. Фактические партии сохраняются в расходных движениях;
  существующие защиты active КИЗ не снимаются.
- Для комплектации и разукомплектации согласован расход партийного товара
  с результатом без партии независимо от одной/нескольких исходных партий.
  Уточнение пользователя: пересортица сохраняет исходную партию на целевом SKU,
  поскольку количество переносится между товарами. Прежняя общая формулировка
  о результате без партии для пересортицы отменена.
- Происхождение сохраняется в истории операции; поле партии необязательное.
  Семантика выбора уточнена следующей записью об обратной совместимости.
- Автоматическая привязка старых остатков и отдельное назначение им документа
  не требуются на первом этапе. Код, API и БД пока не менялись.

## 2026-12-09 — Обратная совместимость выбора партий

- Пользователь поручил выбрать совместимое правило и разрешил расширять
  существующие endpoint'ы вместо создания дублирующих write endpoints.
- Выбрано сохранение старой семантики по умолчанию: запрос без новых параметров
  расходует только россыпь без партии. Автоматический расход по партиям включается
  явно необязательным `stock_selection=auto`; default — `unbatched`.
- Указанный GUID источника ограничивает расход точной партией независимо от режима;
  при нехватке другой документ не подставляется. Для сборки выбор возможен отдельно
  для компонентов. Без GUID в auto допускаются несколько партий и null.
- Auto сначала использует допустимый остаток без партии, далее стабильный порядок
  `inventory.created_at, inventory_id`. Защита КИЗ, транзакции и полный rollback при
  нехватке сохраняются. FBS использует автоматический расход по согласованному правилу.
- Планируются расширения POST `/api/kit-operations`, POST
  `/api/re-sorting-operations` и существующих GET истории этих операций. Старые
  поля и общие количества сохраняются; фактическое распределение по партиям
  добавляется к деталям. Generic movements и container API не меняют null-семантику.
- Это решение для реализации: код, endpoint'ы и БД в этом уточнении не менялись.
  Потребуются миграции деталей операций и тесты legacy/default, auto, exact,
  нескольких партий, сохранения партии пересортицы и null-результата комплектации.

## 2026-12-09 — Реализация партий документов

- Создана ветка `feature/document-batches` от текущей
  `feature/kiz-fbs-integration`; в 1CRoutingAPI создана связанная одноимённая ветка
  от его текущей `new_sticker_service`. Предыдущие согласования сохранены.
- Общий `batch_stock.py` выполняет выбор и планирование exact/auto/unbatched
  россыпи под row locks и не расходует active identified units. Физические
  изменения по-прежнему только через movements в общей transaction операции.
- Kit/re-sorting расширены на существующих POST/GET; история содержит фактические
  строки партий. FBS распределяет task links по movements партий в legacy и
  task_level. KIZ bindings остаются в NULL scope; anonymous units могут брать партии.
  Прежняя классификация HTTP 409 при защите КИЗ сохранена.
- Новые read endpoints: GET `/api/receipts` для документов зоны/subtree и GET
  `/api/receipts/{guid}/stock` для текущих остатков партии. Наименование документа
  доступно также в inventory/movement/container/operation views и отчёте партий.
- Вместо дублирования документов создана view `wms.receipt_documents` над
  существующими реквизитами; rename отражается без переписывания ledger/stock.
  `receipt_items.stock_batch_number` — marker физического scope новых приходов
  для корректировок, а не новый идентификатор партии. Старые snapshots — NULL.
- Migration `20261209_add_document_batches.sql` добавляет batch к деталям операций,
  меняет unique пересортицы, создаёт view и исправляет NULL-safe сравнение trigger.
  Она не меняет исторические количества и не присваивает партии старым остаткам.
- В 1CRoutingAPI изменены `app/service/wms_integration_service.py`,
  `app/database/repositories/wms_receipt_repository.py` и тесты
  `tests/test_wms_receipt_metadata.py`. Новый receive несёт GUID; corrections
  используют marker snapshot и выбирают только соответствующую россыпь.
- Добавлены `tests/test_document_batches.py`, обновлены PostgreSQL fixtures,
  ожидания детализации контейнеров и FBS test doubles. Проверки включают rollback,
  конкурентный расход, renumber, mixed КИЗ/партии и соответствие СЗ движениям.
  Все DB writes разработки выполнялись только в одноразовых локальных kiz_test
  databases; production не использовался и миграция туда не применялась.
- Выкладка требует migration-first и обеих версий сервисов; порядок в
  `scripts/migrations/README.md`. Старый distributed receipt bridge (HTTP movement
  и отдельная запись snapshot) остаётся неатомарным; это прежний отдельный техдолг.
- Итоговая проверка: WMSService — 928 passed, 67 skipped (полный прогон с
  KIZ_TEST_DSN на одноразовой локальной PostgreSQL); 1CRoutingAPI receipt suite —
  22 passed. Black применён к изменённому Python-коду, git diff --check чистый
  в обоих репозиториях. Ruff в окружении отсутствует. Production не изменялся.

## Проверка совместимости истории после введения партий

- Дневная история остатков и day/month turnover оставлены в прежнем общем разрезе
  SKU. Добавлен PostgreSQL regression: одинаковые receive/ship/transfer с NULL
  batch и с несколькими партиями дают одинаковые opening/incoming/outgoing/closing,
  включая начало периода, нулевой день, exact location и subtree. JSON не расширялся.
- Найден пропуск единой истории: reader FBS полагался на одиночный item.movement_id,
  хотя одна отгрузка теперь может иметь несколько движений партий. Исправлен
  reader detail и исключение standalone в list/summary: используются точные пары
  ID/timestamp из fbs_tasks и task results. Legacy ambiguity без timestamp сохранена.
- В FBS detail добавлен необязательный массив movement_event_ids; прежнее одиночное
  поле сохранено. Один shipment остаётся одним событием, все его партии видны в
  movements с текущими номерами документов. При нескольких точных координатах
  fallback item.movement_id больше не подставляет произвольное первое движение.
- Добавлены тесты обоих FBS processing modes с несколькими партиями и коллизией
  movement_id в другой partition: связанное движение не теряется и не дублируется,
  чужое движение не подхватывается в карточку. Для запросов добавлены partial indexes
  в pending migration 20261209; источники ограничиваются периодом/shipment.
- Новые endpoint'ы и изменения physical write rules не добавлялись; текущий
  opt-in дневной разрез по партиям вынесен в open_questions.md как отдельное расширение.
- Результаты: 83 целевых теста истории/FBS прошли. Полный набор с PostgreSQL:
  930 passed, 67 skipped, 1 failed — прежний deadlock одновременных KIZ assignment
  и explicit transfer. Он воспроизведён на чистом исходном HEAD в `/tmp`: один
  успешный запуск, следующий с тем же DeadlockDetectedError. Изменений этих сервисов
  в diff нет. Риск оставлен явно в known_issues, не скрыт повторным зелёным прогоном.

## Отдельная проверка всех /reports endpoints на влияние партий

- Добавлен tests/test_report_batch_compatibility.py: HTTP-проверки всех пяти
  reports endpoints и связанных сводок stock/KIZ. До этой задачи не было отдельного
  сравнения всех формул на одинаковых бизнес-операциях с партиями и без них.
- Реальная FBS-отгрузка четырёх единиц из трёх партий даёт activity count=3 вместо
  1, но количество остаётся 4. Это меняет ABC-класс даже другого неизменного SKU.
  Нормализация TOP/ABC по логическим операциям оставлена бизнес-вопросом;
  сырой COUNT(*) не объявляется подходящим показателем бизнес-активности.
- Turnover использует текущий stock вместо исторического среднего: тест приходом
  вне периода меняет avg_inventory при неизменной отгрузке периода. Формулу
  усреднения не меняли без согласования. Суммы отгрузок, zones и batches не
  завышаются из-за партий в проверенных сценариях.
- Исправлены технические SQL ошибки date casts в ABC/turnover (HTTP 500), а также
  включение следующей полуночи в TOP/ABC/turnover. Старые поля и URL сохранены,
  отдельной миграции не требуется, production не затрагивался.
- Проверка: 76 passed в новом report batch suite и существующих KIZ report suites
  на одноразовой локальной PostgreSQL. Это включает тесты, воспроизводящие открытые
  проблемы метрик; успешный запуск не означает, что эти формулы уже исправлены.
  git diff --check чистый.

## Формулы аналитики вынесены в отдельный технический долг

- По запросу пользователя нормализация TOP/ABC и исторический средний остаток
  turnover не включаются в дальнейшие изменения текущей batch задачи. В
  known_issues.md заведены ANL-01 и ANL-02 с endpoint'ами и критериями приёмки;
  вопросы синхронизированы в open_questions.md. Проблемные формулы не исправлены.
- Проверка относится к влиянию партий на согласованные операции и read models:
  все пять /reports routes, stock/history/turnover, FBS history, inventory/KIZ
  summaries. Это не аудит всей бизнес-логики и всех production-интеграций.
- Перед выкладкой остаются проверка фактической схемы целевого окружения,
  применение pending migration и smoke обеих версий сервисов на stage.
  Прежние deadlock КИЗ и неатомарность receipt bridge остаются отдельным долгом.
  Дневной opt-in разрез по партиям также остаётся отдельным расширением;
  текущий общий SKU ответ не меняется.
- В этом уточнении изменена только документация; endpoint'ы, код, миграции и
  тесты не менялись, повторный запуск тестов не требовался.

## Проверка schema-first совместимости миграции партий со старой версией

- Старая версия WMS из чистого HEAD 5cf9614 проверена в отдельной временной копии
  на одноразовых БД уже с `20261209_add_document_batches.sql`. Прошли 28 тестов:
  старые receive/movements, kit, re-sorting, inventory/receipt history и контейнерный
  extract suite. Дополнительные поля остаются NULL, старые запросы продолжают работать.
- Отдельно воспроизведено поведение тёплого asyncpg pool: после добавления колонки
  cached SELECT ri.* внутри transaction один раз падает InvalidCachedStatementError,
  затем проходит с новым cache. Поэтому schema compatibility не означает полностью
  бесшовного ALTER TABLE на живых старых процессах; после DDL требуется пересоздать
  pools/перезапустить приложения, даже если версия кода пока сохраняется.
- Можно выполнить schema-first этап и оставить обе старые версии. Новый receipt
  writer нельзя включать при старом FBS writer: появившиеся GUID партии тот не
  умеет выбирать автоматически. Production и фактическая версия хоста в рамках
  этой локальной проверки не изменялись и не проверялись.
- Обновлена инструкция миграции; SQL и runtime-код в этом уточнении не менялись.

## 2026-12-09 — самостоятельная пустая тестовая БД WMS

- По запросу владельца создана структура в `test_db_vector` по `.test_env`.
  Подключение подтверждено к PostgreSQL 17.11, до загрузки пользовательских
  объектов не было. Рабочая БД и её конфигурация не изменялись.
- Добавлен `scripts/bootstrap_test_db.py`: runtime schema-only snapshots,
  необходимые внешние table contracts, `ltree` и явный manifest миграций по
  document batches включительно. Перед commit выполнен полный прогон с rollback.
  Bootstrap целиком атомарен и запрещает повторный запуск поверх существующих
  объектов. В тестовой БД сохранён manifest с SHA-256 каждого SQL-шага.
- Внешние product accounting triggers без функций в snapshot и неиспользуемая
  текущим WMS `public.assembly_task` исключены. Полная WMS схема, её функции,
  триггеры и ограничения сохранены. Это отдельный WMS-стенд, не копия всей
  инфраструктуры других сервисов. Производственные строки не переносились.
- Включены labels, activation inbox, prefix normalization, batch migration и
  ручной prerequisite FBS `source='http_api'`. Предусмотрены партиции движений
  текущего и двух следующих месяцев; дальнейшее продление остаётся обслуживанием.
- Проверка: 6 unit tests; на созданной БД успешно подготовлены 292 SQL-запроса
  приложения. HTTP smoke: 38 ответов 200, три ожидаемых 404 для отсутствующих
  сущностей, один 422 существующего перекрытого `locations/find-available`.
  Последняя проблема зафиксирована в known_issues, runtime routes не менялись.
- В отдельной транзакции проверены location triggers, receive/ship с партиями,
  movement registry, controlled container fill/replay, assignment КИЗ и сверка
  inventory с ledger и KIZ holders. Все синтетические строки откатились; gap в
  sequence после rollback допустим и не означает наличие бизнес-данных.
- Тестовые товары/локации/документы/остатки ещё не загружены. При запуске стенда
  нужно явно передать тестовые DB-настройки и выключить все четыре consumer flags.

## 2026-12-09 — наполнение тестовой БД справочниками и целыми поступлениями

- По запросу владельца в `test_db_vector` перенесены все 1919 строк
  `public.products`, 5338 адресов `wms.locations` и 6 строк `operation_locations`.
  Сохранены исходные ID, JSON attributes/kit components, даты и флаги активности.
  Других таблиц конфигурации типов/правил в WMS не найдено; они определены CHECK
  constraints и кодом. Внешние settings/integration credentials не переносились.
- Из последних проведённых поступлений 20 разных активных товаров выбрано
  8 целых документов. Загружены все 22 snapshot-строки (22 разных SKU) и все
  26 legacy-строк, включая редакции, по выбранным GUID. Количества current valid
  legacy-строк сверены со snapshot. Старые редакции не увеличивают новый stock.
- Остатки 30739 единиц созданы штатными receive movements в
  `PUSHKINO-ПРИЁМКА`, по GUID документа. Snapshot `stock_batch_number=guid`.
  Это переигрывание выбранных поступлений на стенде, не перенос текущих рабочих
  остатков и их последующих списаний. Даты документов исходные, даты новых
  movements — время наполнения стенда; author `test-seed` и metadata это отмечают.
- Источник читался только в REPEATABLE READ READ ONLY snapshot. Записи в тестовую
  БД атомарны, до commit выполнен полный прогон с rollback. Аудит выбора находится
  в `wms.test_data_seed`; повторное наполнение поверх данных запрещено.
- Для точного восстановления адресов на время импорта в заблокированной TEST
  таблице отключался только INSERT trigger генерации location_code. Иначе исходные
  ручные алиасы/переименования дали бы коллизии новых кодов. Триггер включён обратно
  в той же транзакции; path generation/FK/unique не отключались. Все скопированные
  строки сравнены целиком, включая исходные path и codes. Serial counters обновлены.
- Добавлены `scripts/seed_test_db.py`, 10 tests целостности документов и JSON,
  инструкция в migrations README. Вместе с 6 bootstrap tests: 16 passed.
  HTTP smoke заполненной БД прошёл: все 8 document stock/history, 22 строки,
  общий frontend stock 30739, сверка ledger без расхождений, основные read screens
  и пять reports без 500. Существующий find-available route conflict остаётся.
- Runtime endpoints и production migrations не менялись. Дополнительные примеры
  контейнеров, КИЗ и заявок не входят в этот перенос; рекомендуются для следующего
  расширения стенда, как и второй документ того же SKU для нескольких партий.

## 2026-12-09 — дополнительные примеры партий, контейнеров, КИЗ и заявок

- После согласия владельца применён `scripts/seed_test_examples.py` к
  `test_db_vector`. Сначала выполнен полный прогон с rollback, затем commit;
  повторное применение вернуло сохранённый результат без дополнительных строк.
  Аудит выбора и ID находятся в `wms.test_data_examples`.
- Из read-only источника целиком перенесён документ `СТЦБ-003960` для `wild2299`:
  1 snapshot-строка и 1 legacy-строка, 100 единиц. У SKU уже был документ
  `СТЦБ-003984` на 250 единиц. Добавлены 10 единиц без партии через adjust,
  поэтому общий SKU stock — 360, общий stock стенда — 30849. На стенде 9 документов.
- Через штатный MovementService перемещено по 10 единиц обеих партий в ФБС.
  Зарегистрированы пустой контейнер `TEST-WMS-EMPTY` (ID 4) и заполненный
  `TEST-WMS-BATCH` (ID 5). Controlled fill положил 4 единицы второй партии и
  2 единицы без партии с КИЗ, сохранив scope и общий физический остаток.
  Повтор fill проверен на том же idempotency key.
- KizService назначил 3 синтетических active КИЗ `TEST-WMS-KIZ-001`..`003`;
  первые два в заполненной коробке, третий в россыпи. Партийные строки остаются
  неидентифицированными. Товар без партии защищён штатными KIZ holder guards.
- Создан синтетический оператор `wms.test.operator` ID 2, без переноса чужих
  паролей/токенов. Это task identity, внешний login flow не настраивается.
  TaskService создал pending transfer ID 3 и putaway ID 4 по 2 единицы.
  Pool-based task writes используют то же соединение и вложенные savepoints;
  все примеры атомарны вместе с документом, movements, KIZ events и container ledger.
- Проверка: 16 существующих seed/bootstrap unit tests прошли, а также 33 HTTP
  проверки заполненного стенда (включая все 9 document stock/history). SKU total
  360, contained 6, loose 354; FBS 20. Ledger и KIZ integrity без расхождений,
  количества партий сходятся с целыми snapshot-документами.
- Изменены только test-utility script и документация. Runtime endpoints,
  production migrations и бизнес-правила не менялись; известный конфликт
  `locations/find-available` остаётся отдельной задачей.


## 2026-12-11 — поставщик в документах с остатками на зоне

- `GET /api/receipts` возвращает `supplier_name` и `supplier_code` в каждом item,
  чтобы frontend не запрашивал историю для каждой строки списка.
- Реквизиты берутся целиком из той же актуальной записи `wms.receipt_documents`,
  что и номер документа; отдельного fallback для отсутствующего кода нет.
  При отсутствии реквизитов возвращается `null`.
- Миграция `20261211_add_receipt_document_supplier_code.sql` добавляет код в конец
  существующего view, сохраняя выбор источника и grants. Применяется до приложения.
  Остатки, движения, группировка по GUID/статусу и пагинация не меняются.

- По явному запросу владельца миграция применена 11.12.2026 только в
  `test_db_vector` на `141.133.184.144:5433` (настройки `.test_env`). Имя БД
  проверено до DDL. Проверки перед commit: прежние 9 заголовков и grants
  сохранены, inventory и movements не изменились; обновлённый SQL списка
  выполнился для 9 групп приёмки с обоими supplier-полями.
  Рабочая `vector_db` не использовалась, приложение на хосте не обновлялось.
  SHA-256 SQL: `75de0ed56f7cbce863c3e76bf7ac9c570395b1a8fdd40910e1d03ceff929744c`.

## 2026-12-11 — подготовка перехода RabbitMQ на AMQPS

- В локальных `.env` и `.env.production.host` подготовлен адрес `amqps://rabbitmq.star-vector.ru:5671/`, vhost `/`, сервисный пользователь `wms`. Секреты остаются в игнорируемых env-файлах; `.env.example` содержит пустой пароль.
- Добавлены `RABBITMQ_USER` и `RABBITMQ_PASSWORD`: при задании они заменяют credentials в `RABBITMQ_URL` с корректным URL-кодированием. Старый формат полного URL поддерживается. Все четыре consumer продолжают использовать общий URL.
- Read-only AMQPS-проверка сервисной учёткой успешна с проверкой TLS-сертификата. Passive checks подтвердили очереди `fbs2.orders.delivered.aggregated`, `fbs2.orders.stock.reservations`, `adapter.wms` и обменники `fbs2.orders`, `adapter.events`. Сообщения не читались; bindings и доставка от отправителей не проверялись. Очередь activation не задана и не проверялась.
- Пользователь позднее подтвердил, что кластер уже перенесён; задача касается актуализации локального WMS. Сервис в рамках задачи не перезапускался. Passive checks не подтверждают bindings и полноту переноса сообщений старого брокера.
- Добавлены три теста: совместимость полного URL, credentials со спецсимволами из dotenv, явный пустой пароль. Все 8 тестов `tests/test_rabbitmq_settings.py` прошли. HTTP API, бизнес-правила и схема БД не менялись.
