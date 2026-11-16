# Миграции WMSService

Статус: `CURRENT` для файлов, находящихся в этом репозитории. Факт применения в конкретном окружении необходимо проверять в PostgreSQL.

Alembic и автоматический migration runner в проекте отсутствуют. SQL применяется внешним процессом или владельцем БД. Все изменения сначала проверяются на stage и выполняются до запуска версии приложения, которая от них зависит.

Текущий controlled Inventory pilot и порядок отключения описаны в
[Stage 2A runbook](../../docs/flows/inventory_stage2a_physical_apply.md).
Разделы 22/29 октября ниже сохраняют условия соответствующих предыдущих этапов.

## Инвентаризация — этап 1, 22.10.2026

`20261022_add_inventory_documents.sql` применяется вручную после текущей КИЗ/registry
цепочки. Только новые document/scope/claim/snapshot/attempt/revision/history/command
таблицы, индексы, constraints и module-only guards. Не изменяет существующие inventory,
movements, КИЗ/контейнерные functions/triggers и не backfill-ит данные.

Сначала stage PostgreSQL 17 и isolated integration tests. Затем backup и ручное
применение владельцем БД с ON_ERROR_STOP. Код можно выложить до миграции при
`INVENTORY_MODULE_ENABLED=false`; после миграции включить только module flag.
`INVENTORY_APPLY_ENABLED` должен оставаться false. В подготовительной версии Stage 2A
он больше не выключает Stage 1; physical apply всё равно недоступен при любом значении.
Runtime-роли нужны SELECT physical evidence, права на новые tables/sequences; старое
приложение новые объекты не использует. Rollback — выключить module, additive audit
schema оставить. Повторный запуск SQL не поддерживается. Production apply агентом
не выполнялся. [Подробный runbook](../../docs/flows/inventory_stage1.md).

## Инвентаризация — подготовка Stage 2A, 29.10.2026

`20261029_add_inventory_application_preparations.sql` применяется вручную строго после
`20261022_add_inventory_documents.sql`. Создаёт две отдельные таблицы
`inventory_application_preparations` и `inventory_application_components`, constraints,
индексы и guards только новых объектов. Не изменяет старые functions/triggers/таблицы,
не создаёт movements, не разрешает applied state и не backfill-ит данные.

DB-first deployment; старый backend новых таблиц не использует. Повторный запуск не
поддерживается, SQL обёрнут в транзакцию с ограниченными statement/lock timeouts.
Запуск с ON_ERROR_STOP, сначала только isolated PostgreSQL 17/staging. Production
агентом не применяется. Для rollback backend оставить additive audit-данные на месте.
Оставить apply=false; этот флаг не способен включить отсутствующий physical writer.
[Ограничения и последовательность дальнейшей разработки](../../docs/flows/inventory_stage2a_preparation.md).

## Найденные файлы

### Inventory Stage 2B — 05.11.2026

После актуальных КИЗ/registry/controlled containers и четырёх Inventory Stage 1/2A migrations:
`20261105_add_inventory_identity_counts.sql`. Старые файлы Stage 2A не изменены.
Создаются шесть новых identity tables, immutable/deferred guards; shared admission меняется
только для server-derived identity action текущей application transaction. Projection не меняется.

Перед запуском — явный `wms.inventory_runtime_roles` roster. Default — check-only privileges;
владелец может явно разрешить `wms.inventory_grant_runtime_privileges=on` для точечных grants
в авторизованной deployment-сессии. Migration целиком откатывается при неподдержанном body/
attributes admission или нехватке прав. Никаких автоматических production grants/миграций.

После установки: `20261105_inventory_identity_privileges_preflight.sql` с тем же roster,
READ ONLY и grant mode off. Для старой установленной версии этой migration нужен forward
upgrade; повторный запуск исторического файла не допускается. Полный перечень прав,
порядок flags/release/rollback — [Stage 2B](../../docs/flows/inventory_stage2b.md).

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

### Inventory Stage 2A — persistent freeze и physical pilot, 30.10.2026

После migrations 20261022/20261029 применяются в строгом порядке:

1. `20261030_add_inventory_location_freeze.sql`: fences/состояния/история, guards всех
   адресных writers, FBS context/deferred proof, task admission и отменённые attempts.
2. `20261030_add_inventory_physical_apply.sql`: расширение preparations/components,
   actual application/registry links, applied lifecycle и source-specific adjust branch.

Вторая миграция получает installed pg_get_functiondef; legacy projection body остаётся
без изменения. Изменение shared function требует staging regression, миграции сами
production не выполняют. Повторный запуск не поддерживается. Не восстанавливать архивную
функцию поверх runtime. [Условия совместимости, включения и rollback](../../docs/flows/inventory_stage2a_physical_apply.md).

Defaults MODULE/FREEZE/APPLY=false. До любого active freeze обновить все FBS writers и
retry workers. Для rollback сначала отключить apply/new freeze, новой версией выполнить
explicit release оставшихся freezes; только затем откатывать приложение. Historical
movements/registry/application data не удалять. Applied — реальный physical commit.

### Stage 2A review fixes — 02.11.2026

Изменены **неприменённые** migrations 20261030. Не перезапускать их на уже установленной
старой Stage 2A schema: сначала нужен отдельный forward upgrade review.

Перед physical migration выполнить read-only `20261102_inventory_projection_preflight.sql`.
Поддержаны только MD5 trimmed prosrc `59757ad997db9dd81274bd13dadc9e4f` и
`e20d6d1d99ebfea866825b07f0644009` при проверенной trigger/plpgsql/SECURITY INVOKER сигнатуре.
Неподдержанное тело/attributes — P7604 и полный rollback, без поиска текстового BEGIN.

Для freeze/physical migrations обязателен session `wms.inventory_runtime_roles` — полный
JSON roster фактических roles с профилями writer/inventory. Default — check-only, нехватка
права даёт P7605 **до установки guards / замены projection**. Только явный session
`wms.inventory_grant_runtime_privileges=on` разрешает владельцу scoped GRANT на перечисленные
новые tables/identity sequences/nested helpers в той же транзакции. Роли не создаются и
не ALTER-ятся; superuser runtime не нужен, SECURITY DEFINER не добавляется. Старые WMS
права остаются обязательными; для apply учитываются column-level metadata locking grants.

После миграции reset grant mode off и выполнить read-only
`20261102_inventory_runtime_privileges_preflight.sql`. Он проверяет каждое право отдельно
(не ANY из comma-separated privileges), sequence USAGE и nested helper EXECUTE.
При ошибке — ROLLBACK, не продолжать файл с середины. Никакого автоматического production
grant/deployment. [Точная матрица прав, psql-последовательность и ограничения](../../docs/flows/inventory_stage2a_physical_apply.md#исправления-review-b1b2--02112026).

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

## Stage 2B acceptance forward upgrade — 13.11.2026

После `20261105_add_inventory_identity_counts.sql` применить отдельно
`20261113_fix_inventory_identity_application.sql`. Не повторять ранее установленные SQL
и не изменять ledger вручную. Владелец сначала проверяет поддержанные определения и
утверждает полный roster writer/inventory; отпечатки и условия —
[контракт Stage 2B](../../docs/flows/inventory_stage2b.md#закрытие-замечаний-приёмки--13112026).

Порядок: backup/DDL preflight → проверка fingerprint/атрибутов → явный roster → scoped
privileges → forward upgrade → READ ONLY identity privilege preflight с grant mode off →
новый API → staging rehearsal. Неизвестное определение требует отдельного upgrade,
универсального переписывания функции нет. На время DDL учитывать короткие object locks;
не увеличивать timeout ради установки. Production автоматически не изменяется.

Forward SQL по умолчанию только проверяет права. Если согласован scoped grant mode,
владелец явно устанавливает `wms.inventory_grant_runtime_privileges=on` и roster в своей
deployment-сессии. Дополнительное право inventory profile: EXECUTE ON FUNCTION
`wms.inventory_identity_loose_effect(bigint,varchar,bigint)`; schema-wide grants не нужны.
После установки выполнить `20261105_inventory_identity_privileges_preflight.sql` в READ ONLY
с тем же roster и grants off. Неверный/пустой roster или недостаток прав откатывает весь
forward upgrade. До включения apply проверить non-owner workflow и все совместимые FBS
workers. Схема и flags production в рамках разработки не изменяются.
