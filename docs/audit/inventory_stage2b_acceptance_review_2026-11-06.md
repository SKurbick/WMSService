# Независимая техническая приёмка Inventory Stage 2B

**Фактическая дата проверки: 12.11.2026.** Имя файла с 06.11 сохранено по ТЗ.
Проверена `feature/inventory-stage2b`, HEAD
`418c65dcd0dea669974f28c98df6555aba1e6a36`, интегрированная основа `9f3202c`.
Начальное рабочее дерево чистое. Исходные flow и implementation report использованы
как заявления реализации, а не доказательство прохождения приёмки.

## 1. Вердикт

**Готов после исправлений для ограниченной сквозной приёмки; закрывать разработку
основного функционала как полностью завершённую пока не рекомендую.**

Подтверждены **P0: 0, P1: 0, P2: 2, P3: 1**. Два P2 — недостоверная предварительная
готовность применения: stationary данные допускаются до `ready_to_apply`, но application
закономерно откатывается действующими guards. Это не подтверждённое повреждение остатков.
P3 — preflight молча принимает пустой roster ролей.

В проверенных поддерживаемых сценариях реальный физический эффект, отсутствие двойного
учёта, registry-связи, атомарность и rollback подтверждены PostgreSQL tests. Для missing QR
и physically found terminal КИЗ полноценного ручного завершения через текущие API нет.
Эти функциональные границы перечислены отдельно и не маскируются успешным закрытием
без применения. Согласованная допустимость отказа для неоднозначных случаев сама по себе
не классифицируется как дефект физического writer.

Рекомендация: исправить B.1/B.2, выровнять preflight B.3, определить допустимые границы
ручного workflow, затем перейти к UI и сквозной приёмке. Начинать UI без physical apply
можно параллельно. Безусловной рекомендации «функционал полностью завершён» сейчас нет.

## 2. Подтверждённые дефекты

### B.1 — P2: preview разрешает quantity-adjust при contained stock того же SKU, который запрещён strict projection

**Источники:** снятие общего container blocker в
[inventory_application_service.py:94](../../app/core/services/inventory_application_service.py#L94),
расчёт delta и конфликтов в
[inventory_application_service.py:144](../../app/core/services/inventory_application_service.py#L144),
формирование `can_apply` из пустого blockers в
[inventory_application_service.py:195](../../app/core/services/inventory_application_service.py#L195).
Исполняемый запрет расходится с этим планом:
[20261030_add_inventory_physical_apply.sql:94](../../scripts/migrations/20261030_add_inventory_physical_apply.sql#L94).

**Воспроизведение через HTTP и PostgreSQL: тайминг/гонки не требуются.**

1. В адресе 10 единиц A, из них одна active КИЗ. Controlled fill переносит 2 единицы,
   включая этот КИЗ, в контейнер C. Получается loose A=8, contained A=2.
2. В Stage 2B containers-enabled документе QR C и его КИЗ просканированы правильно,
   содержимое C фактически 2; actual unidentified loose A=7.
3. Identity plan: conflicts=[], actions=[]. Application-preview:
   `can_apply=true`, blockers=[], expected=8, actual=7, adjustment=-1.
4. `freeze/ready` успешно. При apply strict helper обнаруживает contained A в том же
   адресе и возвращает HTTP 409 `INVENTORY_APPLY_CONFLICT`:
   `Inventory pilot cannot allocate batch/container components`.

**Нарушение:** положительная предварительная оценка не соответствует неизменному
контракту writer. Нормальная shortage россыпи не проходит, хотя сама маркированная
container-часть пересчитана без расхождений. Нет предупреждения на complete/preview.
Основной existing mixed test использует shortage другого SKU и этого случая не покрывает.

**Последствия:** сотрудник проходит согласование заведомо неприменимого документа;
возврат/повтор тех же правильных counts не устраняет причину. Физические данные не
повредились: сравнение stock/movements/KIZ/registry до и после совпало, application не создан.

**Минимальное безопасное исправление:** учитывать фактические ограничения strict writer
при формировании preview, включая планируемое post-operation расположение contained rows.
До появления доказанного узкого механизма корректировки возвращать понятный blocker до
ready. Для полноценной поддержки этого обычного mixed-сценария понадобится отдельно
проверенная inventory-only коррекция exact loose component; не ослаблять общий legacy
adjust или container guards ради HTTP 200.

**Проверка исправления:** exact stationary сценарий выше должен либо иметь явный blocker
в preview, либо атомарно дать loose=7, contained=2, прежний contained КИЗ и ровно один
quantity-adjust. Дополнительно проверить вариант planned move контейнера в другой адрес:
нельзя заменить корректный анализ post-state безусловным запретом всех контейнеров.

### B.2 — P2: complete/preview не обнаруживает container actual меньше числа фактически сканированных КИЗ

**Источники:** actual quantities и множества КИЗ формируются отдельно в
[inventory_identity_service.py:279](../../app/core/services/inventory_identity_service.py#L279)
и [inventory_identity_service.py:308](../../app/core/services/inventory_identity_service.py#L308).
Проверяется число перемещаемых codes относительно delta, но не нижняя граница actual
по сканам, [inventory_identity_service.py:336](../../app/core/services/inventory_identity_service.py#L336).
Реальный eligibility check существует лишь в controlled service:
[container_extract_service.py:135](../../app/core/services/container_extract_service.py#L135).

**Воспроизведение:** C содержит 2 единицы A, обе identified, loose A=8. Сотрудник сканирует
оба КИЗ с holder=C, но вводит total content A=1 и loose actual=9. Это внутренне противоречивые
наблюдения: в одной физической единице не могут находиться два учитываемых active КИЗ.

Результат `complete`: conflicts=[], proposal `extract(quantity=1,kiz_codes=[])`.
Preview `can_apply=true`; ready проходит. Apply возвращает HTTP 409
`INSUFFICIENT_UNIDENTIFIED_QUANTITY`: в C нет ни одной unidentified единицы для extraction.
Rollback проверен, физического эффекта/application нет.

**Нарушение:** доступных наблюдений уже достаточно, чтобы признать count ошибочным,
но документ обозначается готовым. Сотруднику предлагают невозможный controlled plan
вместо повторного пересчёта конкретного container/SKU.

**Минимальное безопасное исправление:** на complete/preview сравнивать actual total с
числом уникальных valid scanned active КИЗ по holder+SKU, проверять identified/unidentified
capacity proposed extract. Противоречие сохранять как explicit conflict с требованием
пересчёта. Действующие apply guards оставить как дополнительную защиту.

**Тест:** total=1 при двух уникальных contained КИЗ, а также total=0 с contained сканами;
ожидаются conflict и `can_apply=false`. Total=2 при двух КИЗ должен проходить. Проверить
порядок запросов и дубли нормализованного префикса: они не должны увеличивать cardinality.

### B.3 — P3: privilege preflight принимает пустой roster

**Источник:** [20261105_add_inventory_identity_counts.sql:220](../../scripts/migrations/20261105_add_inventory_identity_counts.sql#L220).
Проверяется отсутствие setting, затем выполняется цикл по JSON array; `[]` означает
ноль итераций и успешный возврат без единой проверки/grant.

**Подтверждено read-only тестом:** при `wms.inventory_runtime_roles='[]'` и grant mode off
`inventory_identity_runtime_privileges()` проходит. В той же сессии Stage 2A
`inventory_runtime_privileges('apply')` отвергает тот же roster с SQLSTATE P7605.

**Риск:** ложноположительный post-install preflight и возможность пропустить проверку
нужных runtime privileges. Сам по себе этот тест не доказывает отказ обычного receive
или повреждение остатков: новые таблицы/функции не проверены ни для одной реальной роли.

**Минимальное исправление:** до цикла требовать JSON array ненулевой длины, как в Stage 2A;
проверять entries существующим кодом. Не угадывать роли автоматически и не выдавать широкие grants.
**Тесты:** отсутствующий/пустой setting, `[]`, `{}`, некорректные role/profile и валидный
явный roster; отсутствие GRANT/DML в check-only режиме.

## 3. Что подтверждено по физической целостности

| Проверка | Подтверждение |
|---|---|
| Нормализация | Используется общий [KizCode:17](../../app/core/kiz_code.py#L17). Независимый test назначил long code и просканировал два разных suffix с одним 24-char prefix: получен duplicate conflict. |
| Initial snapshot | Hook внутри того же start command, [inventory_document_service.py:481](../../app/core/services/inventory_document_service.py#L481); общая transaction граница [там же:182](../../app/core/services/inventory_document_service.py#L182). Start — REPEATABLE READ, immutable snapshot guards в новой migration. |
| Registered без holder | Не считается физическим expected: [inventory_identities.py:15](../../app/infrastructure/database/queries/inventory_identities.py#L15), plan active-only [identity_service:203](../../app/core/services/inventory_identity_service.py#L203). При скане требуется explicit resolution; положительный activation/recount workflow отдельно пройден. |
| История и повтор | Новый count supersedes открытый, не удаляя сканы [identity_service:102](../../app/core/services/inventory_identity_service.py#L102). Завершённый count не редактируется; новый UUID duplicate сохраняется как конфликт. |
| Active loose КИЗ transfer | Existing `KizTransferService`, explicit code и quantity=len(codes), [identity_service:636](../../app/core/services/inventory_identity_service.py#L636). Реальные location/stock/registry effects и replay проверены. |
| QR move / fill / extract | Existing controlled services, [identity_service:657](../../app/core/services/inventory_identity_service.py#L657); post-effect [identity_service:706](../../app/core/services/inventory_identity_service.py#L706). Existing tests проверили contained stock, contents и holder integrity. |
| Whole application | Identity actions, затем quantity adjustments, recheck, applied/release одной transaction: [application_service:412](../../app/core/services/inventory_application_service.py#L412). Не последовательные HTTP calls. |
| Registry | FK links пишутся после штатных controlled results, [identity_service:690](../../app/core/services/inventory_identity_service.py#L690); deferred constraints [migration:168](../../scripts/migrations/20261105_add_inventory_identity_counts.sql#L168). |

Независимый **один mixed-документ**, без искусственной порчи production:

- A=10, один active loose КИЗ. КИЗ найден в другом выбранном адресе → transfer 1.
- B=5: container B=1/loose B=4, фактически container B=2/loose B=3 → fill 1.
- C=3 unidentified, actual=2 → strict inventory-source adjust -1.
- Итог: A=10 (source 9 + destination 1), B=5 (loose 3 + contained 2), C=2.
  Holder КИЗ соответствует destination, `check_kiz_holder_integrity()` пуст.
- Созданы четыре movements: один KIZ transfer, две fill legs и один adjust; три identity
  registry links и один quantity link. Два identity action results, один applied document.
  Тот же UUID вернул точно тот же result без новых movements.

Во втором независимом запуске этого сценария deferred trigger отклонил **последний
quantity movement** при outer commit. Сравнены inventory/movements/KIZ/registry плюс
14 таблиц containers/contents/controlled headers/items/application/components/links/
claims/fences/freezes: все вернулись к состоянию до apply. Успешного history action=apply
не осталось. Возможный отдельный audit отказа freeze не считается частично применённой
инвентаризацией; sequence gaps при rollback не являются ошибкой атомарности PostgreSQL.

## 4. Матрица ручных и поддерживаемых сценариев

Во всех внешних manual шагах нужно сначала вернуть pending документ в counting, явно
release freeze, выполнить допустимые операции, затем новый begin/confirm freeze и **все
новые final counts**. Внешние manual операции коммитятся отдельно, не становятся частью
последующего atomic apply автоматически. Свидетельства и стандартная история сохраняются;
структурированной inventory resolution-команды с FK на все manual операции нет.

| Ситуация / что видит сотрудник | Реальные действия / API | Можно ли завершить тот же документ | Проверка / ограничение |
|---|---|---|---|
| Missing active loose КИЗ | missing_kiz; при подтверждённой потере identity — explicit deactivate с причиной, затем recount unidentified и apply shortage | Да при подтверждённом domain-решении | Независимый HTTP test: physical 10 → 9 только последующим adjust, КИЗ deactivated. Deactivate сам quantity не списывает. [kiz_service:63](../../app/core/services/kiz_service.py#L63). |
| Unknown physically found КИЗ, unit уже учтена в loose | unknown_kiz → `/api/kiz/assign` с точным SKU/location после release | Да, после нового count | Пройдено: два active КИЗ, loose actual=8 при physical=10; final apply без movements. Assignment требует eligible whole unidentified unit [kiz_service:39](../../app/core/services/kiz_service.py#L39). |
| Registered без holder физически найден | lifecycle conflict → explicit `/api/kiz/activate` в подтверждённом адресе, не произвольное назначение локации по факту регистрации | Да при наличии capacity и правильном SKU | Независимый workflow пройден: quantity=10 неизменна, новый count актуален, final apply без movements. |
| Active КИЗ в неправильном selected loose address | proposed explicit transfer | Да, автоматически в application | Existing и mixed independent tests; source/destination входят в frozen scope. |
| Active КИЗ вне scope/не того SKU | kiz_outside_scope_or_sku | Ручной valid transfer из реального holder либо другой документ/область | Нельзя расширить immutable scope задним числом. Scope rejection подтверждён existing tests; полный external relocation отдельно не прогонялся. |
| Wrong holder при неизменном total контейнера | identity_exchange_requires_resolution | Да через фактически подтверждённые extract/fill и новый count | Пройден exact manual swap: extract одной unidentified unit, fill explicit КИЗ, total quantity=10; новый final apply без movements. Два внешних шага не атомарны с документом. |
| Found unknown QR; содержимое представлено eligible loose | container_unknown_or_outside_scope → register empty QR, controlled fill существующего stock, recount | Да | Независимый HTTP test пройден: physical total=10, нового товара не создано. Register не принимает произвольный non-empty initial contents. |
| Found QR + goods, которых вообще нет в учёте | unknown/outside conflict; fill не имеет source capacity | Не через показанный simple workflow | Нужен реальный подтверждённый приход/отдельное допустимое stock-решение. Нельзя считать register+fill созданием доказанного surplus либо придумывать источник товара. |
| Missing QR, даже пустой | missing_container | **Нет полноценного исправления потери через текущий container API** | Пройдено: release → status=blocked → новый freeze/count по-прежнему missing_container. В API нет lost/retire/delete операции; [containers.py:21](../../app/api/v1/endpoints/containers.py#L21), enum только empty/open/sealed/blocked [enums:75](../../app/core/enums.py#L75). |
| Blocked QR, даже без предлагаемой операции | blocked_container | Требует решения вне текущего workflow | Обычный status endpoint не разблокирует blocked, [containers query:75](../../app/infrastructure/database/queries/containers.py#L75); plan блокирует status безусловно [identity_service:261](../../app/core/services/inventory_identity_service.py#L261). Это объявленная защитная граница, а не функция исправления потери. |
| Physically found deactivated/error/shipped | lifecycle_requires_explicit_resolution | Нет штатного обратного lifecycle через assign/activate | Deactivated test: оба API возвращают 409. Shipped test: реальный ship, затем found scan отклонён без эффекта. [activation_service:74](../../app/core/services/kiz_activation_service.py#L74) допускает registered→active, не terminal→active. Нужен корректный внешний/domain return process. |
| Duplicate КИЗ/QR или ошибочный count | duplicate/count conflict | Да: новая attempt и реальные сканы | Старый scan нельзя стереть; replay того же UUID не добавляет scan. |
| Вложенность | DB chk_container_flat / nested conflicts | Нет physical nested support в текущей модели | Existing test доказал CHECK; [container B1:63](../../scripts/migrations/20260915_add_container_b1_contract.sql#L63). Не снимать CHECK в inventory migration без развития controlled contract. |
| Batch ambiguity, mixed loose active-SKU adjustment | blockers | Не автоматически | Заявленные границы Stage 2B; не предлагать случайное распределение или quantity adjust вместо identity. |

**Close_without_adjustment в этой таблице нигде не означает исправление.** Это только
окончательное прекращение документа с сохранением расхождения. Для missing QR нельзя
советовать фиктивно просканировать его, переместить потерянный объект в другой адрес либо
создать phantom stock, чтобы получить applied.

Следовательно, generic фраза `Resolve ... with existing controlled WMS operations` из
result не является готовой инструкцией для каждого конфликта. UI должен показывать
case-specific действия и честный unsupported/manual escalation там, где API пути нет.

## 5. Транзакции, concurrency и обратная совместимость

### Реальные гарантии

- `InventoryDocumentService.command` сериализует UUID, затем блокирует document и
  проверяет expected_version; cached exact replay возвращается до version check
  [command:186](../../app/core/services/inventory_document_service.py#L186).
- Final identity count связан с конкретным freeze token; current/end evidence проверяется
  перед preview/ready/apply [identity_service:532](../../app/core/services/inventory_identity_service.py#L532).
  Старый count после return не принимается [identity_service:515](../../app/core/services/inventory_identity_service.py#L515).
- Apply берёт существующие fences, metadata/location UPDATE NOWAIT, containers/contents,
  inventory и КИЗ NOWAIT [application_service:350](../../app/core/services/inventory_application_service.py#L350).
  Отдельный existing regression проверил конфликт с FBS-style location SHARE и безопасный retry.
- TransactionPool передаёт controlled services то же connection
  [identity_service:17](../../app/core/services/inventory_identity_service.py#L17).
  Nested transactions — savepoints; deferred constraints и сохранённый response/command
  реально откатываются при ошибке outer commit.
- Связанный FBS effect инвалидирует epoch с движением одной transaction. Новая identity
  ветка не освобождает любой ship от guards и не создаёт FBS credentials/context.

Доступные timestamps не доказывают физическое время. Freeze/SOP и отказ auto-apply
ФБС-зоны сохраняются. Поздняя физическая ФБС-отгрузка без достоверного внешнего события
не восстанавливается автоматически — это прежняя граница, не новая гарантия Stage 2B.

### Migration и writers

Migration SHA-256:
`d4a7cb3744c5db1f405d07eb481374ca6580308d46b9126269a436ee94ebf78d`.
Подтверждены шесть новых таблиц, PK/FK, immutable history, one-open-count и deferred guards.
Меняется только shared admission function; замена проверяет exact body md5 и атрибуты,
[migration:133](../../scripts/migrations/20261105_add_inventory_identity_counts.sql#L133).
Projection/lifecycle/controlled container functions, старые physical таблицы и movement
types этой migration не меняются. Необходима ручная установка после Stage 2A с явным roster.

| Существующий компонент | Влияние Stage 2B | Что подтверждено |
|---|---|---|
| Обычный receive/transfer/adjust/ship | Прежняя admission ветка без identity action context | Regression с установленной новой migration; frozen writer rejects и unfrozen operations сохранены |
| Stage 1 / Stage 2A quantity application | Config отсутствует — прежний protocol/strict helper | Existing tests passed; изменение helper не требуется для фиксации preview blocker B.1 |
| КИЗ lifecycle/transfer/ship | Existing services/guards; новый scoped допуск только в real application xid | Owner/non-owner tests passed; старые два deadlocks остаются, см. раздел 6 |
| Container move/fill/extract | Reuse, не direct SQL из inventory service | Positive tests под owner и non-owner, mixed effect и deferred rollback независимо подтверждены |
| Standard/external/multi-source/retry FBS | Существующий pipeline, new identity context не присваивается ФБС | Existing FBS tests и atomic invalidation passed; **реальный RabbitMQ/все развёрнутые workers не тестировались** |
| Maintenance/recalculate | Новый guard не делает maintenance identity action | Existing regression tests passed; крупное production восстановление/нагрузка не запускались |
| Runtime roles | Новые table/sequence/EXECUTE prerequisites | Disposable non-owner tests passed; actual production roster/default ACL не проверялись. B.3 должен быть устранён в preflight. |

Проверка использует schema fixtures с **актуальным набором migrations**, а не признание
архивного dump фактической production-схемой. Production в этом поручении не опрашивалась.

Дополнительный release gate: локальная `feature/kiz-fbs-integration` уже имеет не входящие
в 418c65d коммиты `8321a82` (hash ID retries) и `f79faf5` (compose). Это не исправлялось и
не включалось в предмет данного review; перед общим релизом нужна отдельная сверка
интеграции и всех FBS binaries. Git ref не доказывает фактически запущенный на хосте image.

## 6. Что реально запускалось

Только отдельная **PostgreSQL 17.4**, `wms-stage2b-acceptance-pg`, localhost:55458,
database kiz_test и disposable fixture databases. Production, её flags, RabbitMQ и
рабочие процессы не менялись. В test process defaults MODULE/FREEZE/APPLY=false;
fixtures включали нужные функции исключительно для isolated API/DB tests.

| Набор | Результат |
|---|---|
| Независимый повтор полного repository suite текущего 418c65d | **1048 passed, 2 failed**, 298.65 с, errors=0/skips=0 |
| Все repository Stage 2B cases | **35 passed**, входят в этот full run |
| Временные независимые cases вне рабочего дерева | **14 passed**, 14.10 с; включают три воспроизведения дефектов, а не заявление об их исправлении |
| Чистый baseline 9f3202c, ship/assignment deadlock | Повторён на третьем запуске |
| Чистый baseline 9f3202c, transfer/assignment deadlock | Повторён на втором запуске |

Два failed tests:
`test_concurrent_ship_and_assignment_preserve_touch_protocol` и
`test_concurrent_transfer_and_assignment_preserve_touch_protocol`.
Оба независимо воспроизведены на чистом git archive 9f3202c, без Stage 2B, с тем же
PostgreSQL. Они не названы новыми регрессиями и не исправлялись. Текущий полный suite
нельзя описывать как «1050 passed»: зелёный результат предыдущего отчёта не повторился.

Независимые cases проверяли реальные physical quantities, container contents/holders,
registry links, replay и rollback. Контрпримеры B.1/B.2 специально утверждают наблюдаемый
неправильный preview и последующий безопасный 409. Их pytest success означает
воспроизводимость замечаний, а не успешную приёмку этих бизнес-сценариев.

Локальные проверочные артефакты:

- `/tmp/wms-stage2b-acceptance-regression.xml` и `.log` — полный повтор.
- `/tmp/wms-stage2b-acceptance-review/independent.xml`, `independent.log`,
  `test_review_cases.py`, `review_fixtures.py` — 14 независимых сценариев.
- `/tmp/wms-stage2b-acceptance-review/baseline.log`, `baseline-9f3202c/` — исходные deadlocks.

Не запускались production schema/role diagnostics, реальный staging deployment,
worker restarts, нагрузка на полный склад, live RabbitMQ и внешние физические процессы.
Это review/приёмка нового модуля, не повтор общего аудита WMS и не production GO.

## 7. Условия завершения функционала

1. Исправить два P2: preview/ready должен отклонять уже известный невозможный plan;
   сделать определённой поддержку quantity shortage/surplus loose при contained stock
   того же SKU. Fail-safe SQL guards нельзя ослабить без regression proof.
2. Устранить B.3 и повторить owner/non-owner migration/preflight checks с явными ролями.
3. Для UI описать supported manual cases конкретными API/условиями и отдельно unsupported
   missing QR/terminal return. Если требуется реально завершать инвентаризацию с такими
   потерями/возвратами — нужен отдельный аудируемый domain contract; UI или произвольный
   quantity adjust этого не заменят. Не изображать потерянный контейнер перемещённым.
4. Добавить regression cases B.1/B.2 и согласованный manual matrix в постоянные tests.
   Temporary diagnostics из этого review не являются исправлением или готовыми migration.
5. После этих ограниченных доработок перейти к UI и сквозной приёмке scanner → count →
   preview → whole-document approval, с согласованным SOP и актуальным release artifact.
   Наращивать batches, ФБС auto-reconciliation и масштабирование для этого не требуется.

В рамках поручения создан только этот отчёт. Код, migrations и repository tests не
изменены; commits, deployment и production corrections не выполнялись.
