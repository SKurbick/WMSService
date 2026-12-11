# Миграции WMSService

Статус: `CURRENT` для файлов, находящихся в этом репозитории. Факт применения в конкретном окружении необходимо проверять в PostgreSQL.

Alembic и автоматический migration runner в проекте отсутствуют. SQL применяется внешним процессом или владельцем БД. Все изменения сначала проверяются на stage и выполняются до запуска версии приложения, которая от них зависит.

## Пустая самостоятельная тестовая БД

Для новой пустой тестовой БД использовать `scripts/bootstrap_test_db.py`.
Он читает только явно выбранный `.test_env`, сверяет имя БД с аргументом и
отказывается работать с непустой БД или адресом БД из `.env`. PostgreSQL >=15.
Пароль и другие значения подключения не выводятся. `.test_env` исключён из Git.

Из корня репозитория сначала выполнить проверку с откатом всей схемы:

```bash
.venv/bin/python scripts/bootstrap_test_db.py --expected-database test_db_vector
```

Для сохранения структуры повторить с `--apply`. Имя должно совпадать с `DB_NAME`
в `.test_env`; адрес и порт также берутся только из этого файла. Это bootstrap,
а не обновление существующей БД: повторный запуск после применения остановится
без изменений. Reset, DROP и перенос production-данных не выполняются.

Источники: schema-only runtime snapshots от 08.08.2026 и явный упорядоченный
manifest миграций по 09.12.2026. Базовый snapshot уже содержит kit/re-sorting,
receipt metadata и reservations; ранние миграции для них повторно не запускаются.
Все DDL и preflight assertions выполняются в одной внешней транзакции. Только
обёртки BEGIN/COMMIT/ROLLBACK и READ ONLY отдельных файлов адаптируются под неё.
При любой ошибке новая структура откатывается целиком. В `wms.test_schema_bootstrap`
сохраняются названия шагов и SHA-256 фактически применённого SQL.

Восстанавливаются все WMS functions/triggers/constraints, extension `ltree` в `wms`
и внешние контракты `public.products`, `users`, `user_permissions`,
`supply_to_sellers_warehouse`. Чужие product accounting triggers
`insert_default_current_balance` / `update_products_timestamp` отсутствуют в snapshot
вместе со своими функциями и в отдельном стенде исключаются. Неиспользуемая текущим
WMS таблица `public.assembly_task` с зависимостью от внешней `public.article`
также исключается. Это стенд WMS; полный сценарий других сервисов он не воспроизводит.

Включены container labels, activation inbox, KIZ prefix normalization, партии и
расширение FBS source до `http_api`. К snapshot-партициям 2026 года при необходимости
добавляются месяцы движений: текущий по времени БД и следующие два, с московскими
границами. Дальнейшее создание партиций остаётся задачей сопровождения стенда.
Товары, пользователи, документы и остатки bootstrap не загружает; единственная
служебная инициализация из миграций — счётчик контейнерных наклеек.

До запуска WMS задать тестовые `DB_*` и отключить consumers:
`CONSUMER_ENABLED=false`, `RESERVATION_CONSUMER_ENABLED=false`,
`KIZ_IMPORT_CONSUMER_ENABLED=false`, `KIZ_ACTIVATION_CONSUMER_ENABLED=false`.
Файл `.test_env` сам по себе приложением не подхватывается: его нужно явно передать
как env-file или перенести его настройки в окружение тестового процесса.

### Минимальные данные из действующей БД

`scripts/seed_test_db.py` переносит полностью `public.products`, `wms.locations`
и `wms.operation_locations`. Подключение-источник берётся из `.env`, целевое —
из `.test_env`; пути можно задать явными аргументами. Источник открыт только для
чтения в едином REPEATABLE READ snapshot. Пользователи, пароли/токены, настройки
интеграций, текущий production inventory, КИЗ и рабочие очереди не переносятся.
В самом WMS отдельных таблиц типов/правил конфигурации не найдено: допустимые
типы заданы в CHECK constraints и коде, разрешённые места операций — в
`operation_locations`. Внешняя `public.settings` другим сервисам не копируется.

Из последних проведённых поступлений выбираются 20 разных активных товаров
(`--product-count` допускает 15–20). После выбора GUID переносятся **все** строки
документов из `wms.receipt_items` и **все редакции** этих GUID из
`public.supply_to_sellers_warehouse`. Число товаров итогового набора может быть
больше лимита. До записи проверяется равенство количества по SKU текущей valid
legacy-редакции и WMS snapshot; неполный или несогласованный документ не загружается.

```bash
# Проверка с откатом целевого наполнения:
.venv/bin/python scripts/seed_test_db.py --expected-database test_db_vector

# Сохранение после проверки:
.venv/bin/python scripts/seed_test_db.py --expected-database test_db_vector --apply
```

Требуется созданная bootstrap-скриптом тестовая БД без бизнес-данных. Повторный запуск
после сохранения запрещён, удаления/перезаписи нет. Все записи данных атомарны.
Пароль и полное содержимое исходных строк в консоль/репозиторий не сохраняются.
Сохраняются исходные ID, реквизиты и JSON metadata; после загрузки поднимаются
счётчики скопированных serial ID. На время копирования исходных location codes
в тестовой транзакции отключается только `trg_generate_location_code`, затем
включается обратно. Иначе существующие алиасы/переименования дали бы новые коды
или конфликт уникальности. Path trigger, FK и unique остаются включёнными.
Проверяется полное совпадение всех перенесённых строк с источником.

Поступления переигрываются в тестовой `PUSHKINO-ПРИЁМКА` через receive movements
с автором `test-seed`, фактическим временем тестового запуска и `batch_number=guid`.
Исходные даты документов сохраняются в snapshots/legacy history. Это начальное
состояние тестового стенда по выбранным документам, не копия текущих рабочих
остатков или всей истории последующих расходов. Inventory заполняет штатный
триггер. Маркер snapshot `stock_batch_number` равен GUID, поэтому будущие корректировки
используют тот же scope. Проверяется равенство quantities, наличие movement registry
и document view. Аудит выбора сохраняется в `wms.test_data_seed`.
Dry-run/rollback могут расходовать sequence values, но не сохраняют бизнес-строки.

### Дополнительные примеры для фронта

После базового наполнения выполнить `scripts/seed_test_examples.py` с тем же
`--expected-database test_db_vector`; без `--apply` все примеры откатываются,
с `--apply` сохраняются одной транзакцией. Повторный запуск возвращает сохранённый
результат из `wms.test_data_examples` и не добавляет строки. Нужны существующие
`.env` для read-only источника и `.test_env` для тестовой БД.

Скрипт выбирает ещё один небольшой целый проведённый документ (до 10 строк) для
SKU, уже имеющего партийный остаток. Копирует все строки snapshot и все legacy
редакции; проверяет полноту и соответствие quantities, как базовый seed.
Затем через штатные movements/services создаёт:

- 10 единиц этого SKU без партии через `adjust`;
- по 10 россыпных единиц каждой из двух партий на `PUSHKINO-ФБС` через transfer;
- 3 active тестовых КИЗ: `TEST-WMS-KIZ-001` ... `003`, только без партии;
- пустую коробку `TEST-WMS-EMPTY` и открытую `TEST-WMS-BATCH` на приёмке;
- в заполненной коробке 4 единицы второй партии и 2 единицы без партии с КИЗ
  `001`/`002`; КИЗ `003` остаётся в россыпи;
- оператора `wms.test.operator` с синтетическими реквизитами, без переноса чужих
  паролей/refresh tokens. Его случайный пароль не выдаётся: это identity для
  авторства и выбора сотрудника в заявках, не настройка внешнего login flow;
- 2 pending заявки по 2 единицы: transfer партийной россыпи в ФБС и putaway
  товара без партии в существующую активную ячейку.

TaskService использует адаптер существующего соединения: его собственные
транзакции становятся savepoints внутри общей seed-транзакции. Inventory/KIZ
guards, container fill idempotency и события не обходятся. Перед commit
проверяются ledger integrity, KIZ holders, суммы всех документов и deferred
constraints. Частичное наполнение при ошибке не сохраняется.

Применённый 09.12.2026 пример: `wild2299`, документы `СТЦБ-003984` (250 шт.) и
`СТЦБ-003960` (100 шт.), ещё 10 шт. без документа. Общий stock SKU — 360, в том
числе контейнер 6, ФБС 20; общий stock стенда — 30849. На стенде 9 целых документов.
Оператор ID 2, pending tasks ID 3/4, контейнеры ID 4/5. Это исходные значения
после seed: при работе фронта они могут меняться, повторный запуск их не сбрасывает.

## Найденные файлы

### Партии документов — 09.12.2026

`20261209_add_document_batches.sql` применять после kit/re-sorting, receipt metadata
и полной цепочки KIZ/container. Скрипт транзакционный, без backfill физических
партий. Нужен PostgreSQL >=15 (`NULLS NOT DISTINCT`). Повторное применение не нужно.
Включены три partial indexes для точных FBS movement/item links: журнал ограничивает
поиск периодом, карточка — выбранной отгрузкой. Они не меняют физические остатки.

1. На stage проверить сохранённые значения batch, определения trigger и view.
   Пустые legacy batch не сливаются с NULL и не переписываются; новые API их запрещают.
   Скрипт остановится при неизвестном определении `update_inventory_from_movement`.
2. Остановить receipt/FBS writers на время переключения, применить миграцию, затем
   выложить WMSService и связанную ветку `feature/document-batches` 1CRoutingAPI.
   Старый код WMS после миграции работает с NULL batch; новую версию без миграции
   запускать нельзя. Не возвращать старый FBS writer после появления партийного stock.
   Если сейчас требуется только schema-first этап без обновления кода, после DDL
   перезапустить процессы/пересоздать connection pools той же старой версии.
   Это проверено на старом HEAD 5cf9614: cached `SELECT ri.*` внутри read transaction
   после ADD COLUMN даёт `asyncpg.InvalidCachedStatementError` на первом запросе.
   После обновления cache запрос проходит, но rolling restart нужен, чтобы клиенты
   не получали эту ошибку во время переключения. Добавление nullable колонок само
   по себе не требует новой версии старых INSERT/SELECT с явными полями.
   Пока WMS остаётся старым, новый receipt writer с GUID партиями не включать:
   старый FBS не умеет автоматически расходовать такой stock.
3. Новый receipt writer заполняет stock_batch_number только при создании snapshot;
   у прежних документов NULL сохраняется, в том числе при корректировке.
   Документы и номер продолжают синхронизироваться существующим receipt flow.
4. Проверить receive GUID, correction той же партии, rename документа,
   kit/re-sorting auto и exact, FBS task→movement links, container fill/extract/move.
   Production в рамках разработки не меняется. Межсервисная атомарность старого
   receipt bridge остаётся прежней и требует отдельного outbox/receipt flow решения.

Старые audit SELECT из migration пересортицы 20260715, ожидающие ровно две строки
и item.quantity=header.quantity, не подходят для новой batch детализации; проверять
равенство сумм по стороне и соответствие каждой пары по batch.

### Реестр СЗ ФБС WMS — 16.11.2026

После movement registry, FBS task-level и FBS KIZ Stage 1 migrations применить
`20261116_add_fbs_task_registry.sql`. Это additive schema, без изменения старых
данных и без доступа к public.assembly_task. До запуска нового кода:

1. Остановить все FBS writers: consumer, HTTP ingestion/manual retry и retry workers.
2. Применить schema migration на stage, затем целевом окружении.
3. Последним этапом выполнить `../maintenance/20261116_backfill_fbs_task_registry.sql`
   с `psql -v ON_ERROR_STOP=1`. Скрипт транзакционный и повторяемый, не меняет
   movements/inventory/старые items/results. Восстанавливает и partial physical effects.
   По подтверждению владельца исключён только тестовый `product_id = 'testwild'`:
   его движения не участвуют в проверках и его СЗ не регистрируются переносом.
   Исторические данные тестового товара не меняются. Проверки остальных товаров
   сохранены; новые сообщения testwild обрабатываются обычным runtime-кодом.
4. При ошибке не запускать writers: отсутствующие или неоднозначные движения
   требуют ручной проверки. Если соединение сохранено после ошибки — ROLLBACK.
5. Проверить counts переноса и полноту восстановленной истории WMS, развернуть
   новую версию на всех writers и возобновить обработку. Нельзя смешивать старых
   writers, использующих public.assembly_task/bypass, с новыми writers реестра.

`FBS_VALIDATE_ASSEMBLY_TASKS` теперь deprecated: false больше не отключает реестр.
Существующий `FBS_TASK_PROCESSING_MODE` продолжает выбирать legacy/task-level,
но ранее при false task-level принудительно обходился; теперь применяется заданный
режим. Проверить это значение при выкладке. External consumer остаётся выключенным.
Runtime role нужны SELECT/INSERT/UPDATE новой таблицы. Автоматического down нет:
при откате кода остановить writers, сохранить реестр и отдельно согласовать учёт
новых списаний в старом контуре. Просто вернуть старый код небезопасно.

### Коррекции товара КИЗа — 23.10.2026

После organization, FBS Stage 1 и prefix migrations применить
`20261023_add_kiz_product_corrections.sql`. Миграция создаёт immutable audit и
transaction-scoped узкое разрешение product update, сохраняя существующие guard
ветви. При несовпадении структуры identity guard — STOP, без отключения триггеров.
Существующие данные миграция не меняет. Старый код совместим со схемой, но повтор
старого товара исправленного КИЗа требует обновлённого import service на хосте.
Точечные подтверждённые изменения вынесены отдельно в
`../maintenance/20261023_correct_confirmed_kiz_products.sql`; их выполняют только
с разрешения владельца данных. FBS retry в этот скрипт не входит.

### КИЗ: первые 24 символа — 21.10.2026

1. Остановить все writers КИЗ/FBS/контейнерных операций, включая retry workers.
2. Сделать backup и выполнить read-only `20261021_kiz_code_prefix_preflight.sql`
   с `psql -v ON_ERROR_STOP=1`. При коллизиях/несогласованных bindings — STOP;
   решение принимается вручную, записи автоматически не объединяются.
3. Выполнить `20261021_normalize_kiz_code_prefix.sql` после предыдущей цепочки,
   включая organization и FBS backward-compat hotfix. Миграция сама повторяет
   проверки под ACCESS EXCLUSIVE locks и атомарно сокращает `wms.kiz.kiz_code`
   и `wms.fbs_kiz_bindings.kiz_code`. При ошибке транзакцию откатить.
4. Развернуть соответствующий код и только затем возобновить writers. Старый код
   нельзя оставлять писать длинные коды: новая DB CHECK допускает 1–24 символа.

`kiz_id`, task binding IDs, holders, lifecycle, physical stock и movements не
меняются. Unique constraints остаются включёнными; временно отключаются только
два identity guard, в конце транзакции они включаются обратно. Raw inbox, event
metadata и сохранённые operation results/fingerprint остаются историческими:
новый replay умеет проверить исходный fingerprint с кодами из старого результата.
Автоматического rollback к полным кодам нет: исходные значения восстанавливаются
из backup/исторических данных по отдельному плану. Не применять миграцию повторно.

После выкладки проверить import длинного кода, поиск с другим хвостом, activation,
FBS replay и запрет привязки того же префикса к другой СЗ. Live migration этим
изменением автоматически не запускается.

| Порядок | Файл | Назначение |
|---:|---|---|
| 1 | `../migrations.sql` | Таблицы и view мягких резервов |
| 2 | `20260614_add_fbs_shipment_source.sql` | `fbs_shipments.source` и индексы |
| 3 | `20260707_add_kit_operations.sql` | Source-поля movements, allow-list и kit operations |
| 4 | `20260715_add_re_sorting_operations.sql` | Re-sorting tables, constraints, indexes и audit views |
| 5 | `20260906_add_kiz_v1.sql` | KIZ v1 registry, audit и guards |
| 6 | `20260910_movement_registry_preflight.sql` | Read-only preflight movement identity |
| 7 | `20260910_add_movement_registry.sql` | Stable movement registry, trigger, backfill и integrity |
| 8 | `20260910_kiz_phase2_preflight.sql` | Read-only проверка KIZ v1 и Phase 1 prerequisites |
| 9 | `20260910_add_kiz_movement_links.sql` | Immutable KIZ links, shipped-ready lifecycle и events |
| 10 | `20260910_kiz_phase3_preflight.sql` | Read-only prerequisites KIZ operation infrastructure |
| 11 | `20260910_add_kiz_operations.sql` | Transaction-owned KIZ transfer/ship idempotency |
| 12 | `20260910_kiz_phase4_preflight.sql` | Read-only проверка prerequisites/integrity Phase 4 |
| 13 | `20260910_add_kiz_transfer.sql` | Controlled KIZ location transfer protocol |
| 14 | `20260911_kiz_phase5_preflight.sql` | Read-only проверка prerequisites/integrity Phase 5 |
| 15 | `20260911_add_kiz_ship.sql` | Controlled KIZ shipment lifecycle protocol |
| 16 | `20260915_container_b1_preflight.sql` | Read-only проверка совместимости container B1 |
| 17 | `20260915_add_container_b1_contract.sql` | Stable identity, flat model и единый container contract |
| 18 | `20260915_container_b21_fill_preflight.sql` | Read-only проверка prerequisites/invariants fill |
| 19 | `20260915_add_container_b21_fill.sql` | Idempotent loose-to-container fill protocol |
| 20 | `20260916_container_b22_extract_preflight.sql` | Read-only проверка prerequisites/invariants extract |
| 21 | `20260916_add_container_b22_extract.sql` | Controlled partial/full container extract |
| 22 | `20260916_container_b3_move_unpack_all_preflight.sql` | Read-only проверка prerequisites/invariants B3 |
| 23 | `20260916_add_container_b3_move_unpack_all.sql` | Controlled move и unpack-all |
| 24 | `20260917_container_b4_final_preflight.sql` | Read-only проверка consistency/provenance перед B4 |
| 25 | `20260917_add_container_b4_final.sql` | Generic container guard и удаление legacy DB writers |
| 26 | `20260918_container_c1_kiz_preflight.sql` | Read-only проверка prerequisites KIZ holder внутри контейнера |
| 27 | `20260918_add_container_c1_kiz.sql` | KIZ container holder, guards и единая история контейнерных операций |
| 28 | `20260923_kiz_import_inbox_preflight.sql` | Проверка отсутствия raw inbox импорта КИЗ |
| 29 | `20260923_add_kiz_import_inbox.sql` | Additive raw inbox сообщений импорта КИЗ |
| 30 | `20260924_kiz_import_b2_preflight.sql` | Read-only проверка C1/B1 объектов перед B2 |
| 31 | `20260924_add_kiz_import_b2.sql` | Processing state, receipt origin и immutable message↔KIZ provenance |
| 32 | `20260928_kiz_receipt_b21_preflight.sql` | Read-only проверка безопасности existing B2 receipt-import KIZ |
| 33 | `20260928_kiz_receipt_b21_registered.sql` | Lifecycle `registered` и backfill безопасных receipt-import KIZ |
| 34 | `20260929_add_fbs_task_level_processing.sql` | Детализация результата FBS по СЗ и агрегированный task-resolution status |
| 35 | `20261001_kiz_activation_preflight.sql` | Read-only проверка B2.1/C1 schema и loose holder integrity |
| 36 | `20261001_add_kiz_activation.sql` | Idempotent activation operations, event `activated` и authorized `registered -> active` |
| 37 | `20261002_fbs_kiz_stage1_preflight.sql` | Read-only проверка FBS task results, movement registry и KIZ-зависимостей |
| 38 | `20261002_add_fbs_kiz_stage1.sql` | Канонические СЗ↔КИЗ bindings и physical source/movement identity в task results |
| 39 | `20261002_extend_kiz_fbs_shipment.sql` | Controlled shipment для `registered` и loose `active` КИЗ |
| 40 | `20261005_kiz_organization_preflight.sql` | Read-only проверка optional `supply.organization` и конфликтов provenance |
| 41 | `20261005_add_kiz_organization.sql` | Nullable organization в KIZ inbox/KIZ, inbox backfill и immutable guard |
| 42 | `20261005_fbs_stage1_backward_compat_hotfix.sql` | Разрешает legacy written-off task results после раннего применения Stage 1 schema |

Порядок выше отражает хронологию и зависимости файлов репозитория, но не доказывает, что целевая БД начинает с состояния, совместимого с первым файлом. Перед применением нужно сравнить runtime schema с ожидаемыми объектами каждого SQL.

## Важные ограничения

- `docs/archive/snapshots/wms_schema.sql` — snapshot, который уже содержит часть объектов из ранних миграций, но не содержит re-sorting. Его нельзя затем безусловно дополнять всеми файлами как чистую новую БД.
- `scripts/migrations.sql` находится вне датированного каталога, хотя является миграцией stock reservations.
- Миграция FBS source от 2026-06-14 первоначально разрешает только `standard` и `external_detected`. Текущий код также пишет `http_api`; расширение constraint в репозитории отдельной датированной миграцией не найдено и описано как ручная операция владельца БД.
- Re-sorting migration содержит `CREATE TABLE` без `IF NOT EXISTS`; повторное применение не является гарантированно безопасным.
- KIZ import consumer должен оставаться выключенным до успешного применения preflight и migration KIZ inbox на stage.
- B2 migration применяется только после B1 и до выкладки кода с process endpoint.
- B2.1 preflight выполняется после B2; B2.1 migration не применяется, если preflight нашёл unsafe active receipt-import KIZ.
- B2.1 migration конвертирует только safe legacy B2 rows; её нужно применить до выкладки B2.1-кода.
- Activation preflight/migration выполняются после B2.1 и до выкладки `/api/kiz/activate`; migration расширяет существующий KIZ operation ledger типом `activate`, добавляет transaction authorization и не изменяет existing registered rows.
- FBS KIZ Stage 1 применяется после FBS task-level и KIZ activation migrations: сначала preflight, затем additive schema, затем lifecycle protocol. Код Stage 1 нельзя запускать до успешного применения обоих write-SQL.
- KIZ organization migration применяется после B2.1; сначала выполнить preflight. Она не backfill-ит existing `wms.kiz`, но извлекает валидное значение из уже сохранённого raw inbox.
- Если FBS Stage 1 schema применена до выкладки Stage 1-кода, сразу выполнить backward-compat hotfix: старая версия пишет новые source-поля как `NULL`.
- Rollback-скрипты в репозитории не найдены.
- Для `wms.movements` должна существовать партиция, охватывающая дату выполнения операций.

## Перед применением

1. Сделать backup и проверить восстановление.
2. Снять schema-only dump целевого окружения.
3. Проверить уже существующие tables, columns, constraints, indexes, views и functions.
4. Проверить активную партицию `wms.movements`.
5. Выполнить SQL транзакционно там, где это предусмотрено самим файлом.
6. Проверить constraints и smoke-сценарии приложения до переключения трафика.
7. Зафиксировать примененный файл, время, окружение и ответственного во внешнем журнале миграций.

## Не подтверждено репозиторием

- точный bootstrap новой WMS database;
- создание extension/type `ltree`;
- актуальная версия production/stage schema;
- применено ли ручное расширение `chk_fbs_shipments_source` для `http_api`;
- механизм блокировки от одновременного применения одной миграции;
- штатный rollback.

## 5. KIZ v1 — 20260906_add_kiz_v1.sql

Применяется вручную после проверки владельцем БД, до deployment кода KIZ.
Создаёт kiz/kiz_events, constraints/indexes и три guard functions/triggers.
Inventory/movement существующие функции не заменяет. Backfill отсутствует.
Скрипт BEGIN/COMMIT, lock_timeout=10s; повторное применение не поддерживается.

```bash
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f scripts/migrations/20260906_add_kiz_v1.sql
```

Сначала проверить stage, актуальную partition movements и права runtime-role
(включая SELECT новых таблиц для guard, identity sequence privileges и KIZ write privileges).
В рабочей БД скрипт не применялся агентом. [Проверка runtime](../../docs/database/kiz_v1_runtime_check.md).

Down runner в проекте отсутствует. Автоматического DROP KIZ/audit не предлагается.
При откате приложения сохранять данные и guard: старый destructive recalculate с active
KIZ несовместим. Для rollback deployment требуется отключить KIZ write endpoints и
maintenance вызовы старого пересчёта, затем отдельно согласовать дальнейшую стратегию.

## 6. KIZ Stage 2A Phase 1 — movement registry

`20260910_movement_registry_preflight.sql` — read-only duplicate/volume/partition check.
`20260910_add_movement_registry.sql` добавляет composite movement UNIQUE, stable registry,
FK, automatic registration, immutable mapping, batch backfill и integrity function.

Migration не выполняет исторический backfill внутри long transaction. После её применения
вызывать `SELECT wms.backfill_movement_registry(10000)` отдельными транзакциями до `0`,
затем требовать `is_complete=true` от `wms.check_movement_registry_integrity()`.
Точный runbook: [KIZ Stage 2A Phase 1](../../docs/flows/kiz_stage2a_phase1.md).

## 7. KIZ Stage 2A Phase 2 — association

`20260910_kiz_phase2_preflight.sql` выполняется read-only поверх применённых KIZ v1 и
Phase 1. Затем владелец БД вручную применяет `20260910_add_kiz_movement_links.sql`.
Migration транзакционна и fail-fast по lock timeout; historical backfill не нужен.
Она создаёт immutable links, расширяет lifecycle/events и делает current location
nullable только в согласованном shipped состоянии. Публичных write endpoints нет.
[Phase 2 runbook](../../docs/flows/kiz_stage2a_phase2.md).

## 8. KIZ Stage 2A Phase 3 — idempotent operation infrastructure

Сначала выполнить read-only `20260910_kiz_phase3_preflight.sql`, затем вручную
`20260910_add_kiz_operations.sql`. Migration только создаёт две operation tables,
constraints и guards. Она не меняет movements/inventory/KIZ/links и не требует backfill.
[Phase 3 runbook](../../docs/flows/kiz_stage2a_phase3.md).

## 9. KIZ Stage 2A Phase 4 — explicit transfer

Сначала выполнить read-only `20260910_kiz_phase4_preflight.sql`, затем вручную
`20260910_add_kiz_transfer.sql`. Migration добавляет только transaction-local
authorization и controlled DB function/guard; backfill не нужен. Если runtime role не
является владельцем функции, выдать ей только EXECUTE на `wms.transfer_kiz_location`.
[Phase 4 runbook](../../docs/flows/kiz_stage2a_phase4.md).

## 10. KIZ Stage 2A Phase 5 — explicit shipment

Сначала выполнить read-only `20260911_kiz_phase5_preflight.sql`, затем вручную
`20260911_add_kiz_ship.sql`. Migration добавляет transaction-local shipment
authorization, controlled function, guard branch и deferred completeness trigger.
Backfill не нужен. Runtime role выдаётся только EXECUTE на `wms.ship_kiz`.
[Phase 5 runbook](../../docs/flows/kiz_stage2a_phase5.md).

## 11. Container Stage 3B Phase B1

Сначала вручную выполняется read-only `20260915_container_b1_preflight.sql`, затем —
`20260915_add_container_b1_contract.sql`. Migration нормализует legacy `opened` в
`open`, согласует status/type allow-list, запрещает nesting/NULL location/QR rename и
hard delete, а content scope делает `UNIQUE NULLS NOT DISTINCT`.

Файл транзакционный, `lock_timeout=10s`. Он не меняет physical quantity, не создаёт
movements и не применялся агентом к production. Порядок и smoke-checks описаны в
[B1 runbook](../../docs/flows/container_stage3b_phase_b1.md).

## 12. Container Stage 3B Phase B2.1

После применённой B1 сначала выполнить read-only
`20260915_container_b21_fill_preflight.sql`, затем вручную —
`20260915_add_container_b21_fill.sql`. Migration создаёт container-specific operation
graph, controlled fill contents support и добавляет lock в legacy unpack compatibility
function. Она не выполняет business fill и не меняет существующий stock.

Production apply агентом не выполнялся. Полный порядок и smoke checks:
[B2.1 runbook](../../docs/flows/container_stage3b_phase_b21_fill.md).

## 13. Container Stage 3B Phase B2.2

После применённой B2.1 сначала вручную выполнить read-only
`20260916_container_b22_extract_preflight.sql`, затем —
`20260916_add_container_b22_extract.sql`. Migration расширяет operation type значением
`extract`, добавляет controlled partial/full current-content mutation и обновляет
commit-time graph validation для зеркальной пары movements. Она не выполняет business
extract и не меняет существующие physical quantities.

Production apply агентом не выполнялся. Полный порядок, rollback и smoke checks:
[B2.2 runbook](../../docs/flows/container_stage3b_phase_b22_extract.md).

## Поставщик в списке документов на зоне — 2026-12-11

После `20261209_add_document_batches.sql` и до обновления приложения применить
`20261211_add_receipt_document_supplier_code.sql`. Скрипт добавляет `supplier_code`
последней колонкой представления `wms.receipt_documents`, сохраняя порядок и типы
существующих колонок и правила выбора актуальной записи. `CREATE OR REPLACE VIEW`
сохраняет существующие grants. Таблицы, остатки и movements не изменяются.
Повторное выполнение допустимо. При откате приложения представление можно оставить.
Production apply агентом не выполнялся.

## 14. Container Stage 3B Phase B3

После применённой B2.2 сначала вручную выполнить read-only
`20260916_container_b3_move_unpack_all_preflight.sql`, затем —
`20260916_add_container_b3_move_unpack_all.sql`. Migration расширяет operation graph,
controlled move authorization/legacy trigger branch и unpack-all reuse B2.2 mutation.
Она не выполняет business move/unpack и не меняет physical quantities.

Production apply агентом не выполнялся. [B3 runbook](../../docs/flows/container_stage3b_phase_b3_move_unpack_all.md).

## 15. Container Stage 3B B4 Final

После применённой B3 вручную выполнить `20260917_container_b4_final_preflight.sql`,
затем `20260917_add_container_b4_final.sql`. Migration не меняет physical quantities:
она добавляет container movement provenance guard, удаляет legacy move/unpack DB writers
и делает register empty-only. Production apply агентом не выполнялся.
[Runbook](../../docs/flows/container_stage3b_phase_b4_final.md).

## 16. Container Stage 3C C1 — KIZ inside containers

После B4 вручную выполнить read-only `20260918_container_c1_kiz_preflight.sql`, затем
`20260918_add_container_c1_kiz.sql`. Migration добавляет container holder, controlled
holder authorization, deferred final integrity и container-aware KIZ inventory guard.
Она не создаёт movements и не изменяет business stock. Production apply выполняет владелец
БД. [C1 runbook](../../docs/flows/container_stage3c_phase_c1.md).

## Предварительная печать контейнерных наклеек — 2026-11-20

После container B4/C1 применить `20261120_add_container_labels.sql` до включения
`POST /api/containers/qr-labels`. Создаются `wms.container_label_counter` (одна строка)
и `wms.container_label_batches` (диапазоны, ключи повтора, сохранённые PDF).
Счётчик инициализируется максимумом существующих QR вида C-XXXXXXXX.
Старые коды/контейнеры/остатки не изменяются; скрипт выполняется один раз в транзакции.
На время инициализации берётся SHARE lock containers; lock timeout — 10 секунд.

Runtime роли нужны SELECT/UPDATE counter, SELECT/INSERT/UPDATE batches,
USAGE sequence `wms.container_label_batches_batch_id_seq` и права для SHARE lock
containers; необходимые привилегии проверяет владелец БД на runtime роли.
Имя production роли задаётся владельцем БД; GRANT на PUBLIC не добавляется.
Откат приложения возможен с сохранением таблиц; удаление счётчика/выпусков приведёт
к риску повторной выдачи уже напечатанных номеров и не является безопасным rollback.
Production apply агентом не выполнялся. [Контракт](../../docs/flows/container_labels.md).

## Внешняя активация с необязательной упаковкой — 2026-11-24

Применить `20261124_add_kiz_activation_inbox.sql` один раз после KIZ activation
(20261001) и container C1 (20260918), до включения нового consumer.
Миграция в транзакции создаёт `wms.kiz_activation_requests`,
`wms.kiz_activation_messages`, их identity sequences и индекс pending.
Она не меняет функции/триггеры, не создаёт контейнеры, КИЗы или приход.

Runtime роли предоставить SELECT/INSERT/UPDATE новых таблиц и USAGE их identity
sequences, плюс действующие разрешения activation/fill. Имя роли задаёт DB owner.
Проверка: применена миграция, заполнена реальная KIZ_ACTIVATION_QUEUE, проверен
контракт сообщения, затем включить KIZ_ACTIVATION_CONSUMER_ENABLED. Exchange/routing
настраиваются на брокере; consumer использует passive queue.
При откате приложения выключить consumer/worker и сохранить таблицы, чтобы не
потерять pending и ключи выполненных операций.
На production `vector_db` миграция применена 2026-11-27; структура, индекс и права
проверены. [Отчёт](../../docs/audit/kiz_activation_inbox_migration_20261127.md).
[Контракт](../../docs/flows/kiz_activation_queue.md).
