# Open Questions

Статус: `CURRENT`. Последний triage: 2026-09-24.

Статусы: `open` — требуется решение или проверка; `answered` — ответ подтверждён
источником; `accepted-risk` — ограничение осознанно принято; `obsolete` — вопрос потерял
актуальность. Владелец указывается как ответственная роль, пока конкретный человек или
issue tracker не назначены.

| ID | Статус | Вопрос | Владелец | Основание / связь |
|---|---|---|---|---|
| DB-01 | answered | Runtime подтверждает `ltree` 1.3 в схеме `wms`; источник provisioning/migration её создания не установлен. | DB owner | Runtime audit; `wms_schema.sql` не содержит `CREATE EXTENSION` |
| DB-02 | answered | Stable identity реализована через `movement_registry.movement_ref` и composite `UNIQUE/FK (movement_id, created_at)`; legacy links пока сохраняются. | WMS + DB owner | `kiz_stage2a_phase1.md`; migration 20260910 |
| DB-03 | open | Нужны ли FK для container refs, snapshots и `tasks.related_movement_id`? | WMS + DB owner | `known_issues.md`, пункты 5, 8 и 10 |
| DB-04 | answered | Runtime constraint positive quantity применён как `NOT VALID`; найдена одна legacy violation. | DB owner | Runtime audit 2026-08-08 |
| DB-05 | answered | Runtime side constraint применён как `NOT VALID`; legacy violations не найдены. | DB owner | Runtime audit 2026-08-08 |
| DB-06 | open | Какая production runtime role должна получить EXECUTE на `wms.transfer_kiz_location` после Phase 4 migration? | DB owner | SECURITY DEFINER function намеренно отозвана у PUBLIC |
| DB-07 | open | Какая production runtime role должна получить EXECUTE на `wms.ship_kiz` после Phase 5 migration? | DB owner | SECURITY DEFINER function намеренно отозвана у PUBLIC |
| CON-01 | open | Достаточна ли защита от отрицательного inventory в trigger и нужен ли явный pre-check? | WMS + DB owner | `known_issues.md`, пункт 9; runtime concurrency test |
| CON-02 | open | Где нужны row/advisory locks и единый порядок их получения? | WMS owner | `known_issues.md`, пункт 9 |
| CON-03 | obsolete | Legacy `unpack_from_container` удаляется B4 migration; controlled extract/unpack-all имеют locks. | WMS + DB owner | Container B4 |
| CON-04 | open | Как сериализовать параллельные FBS retry одной позиции? | WMS owner | External FBS tech debt в `known_issues.md` |
| CON-05 | open | Нужны ли advisory locks по ключу физического остатка для критичных списаний? | WMS + DB owner | Runtime concurrency test |
| LOC-01 | open | Где enforce диапазон и смысл `locations.level`? | WMS owner | Код + runtime schema audit |
| LOC-02 | open | Запрещать ли дочернюю локацию под неактивным parent? | Product + WMS owner | Требуется бизнес-решение |
| LOC-03 | open | Запрещать ли размещение/движение в неактивную location? | Product + WMS owner | Требуется бизнес-решение |
| LOC-04 | open | Запретить reparent узла с потомками или каскадно обновлять LTREE path? | WMS + DB owner | `known_issues.md`, пункт 7 |
| LOC-05 | open | Нужно ли менять `location_code` при rename/reparent? | Product + WMS owner | Требуется бизнес-решение |
| LOC-06 | open | Каков полный контракт доступной ячейки и capacity reservation? | Product + WMS owner | `known_issues.md`, пункт 6 |
| CNT-01 | obsolete | Legacy unpack удалён; controlled extract удаляет current row, unpack-all использует тот же protocol. | Product + WMS + DB owner | Container B2.2/B3/B4 |
| CNT-02 | open | Какие статусы контейнера должны проверяться DB function/trigger? | Product + WMS owner | Runtime behavior audit |
| CNT-03 | open | Должно ли перемещение parent container каскадно перемещать children и inventory? | Product + WMS owner | Требуется бизнес-решение |
| CNT-04 | open | Должна ли `block_empty_container` блокировать container/contents при проверке? | WMS + DB owner | `known_issues.md`, пункт 9 |
| FBS-01 | open | Нужны ли DB constraints для положительного `task_items.quantity_planned` и непустой task? | WMS + DB owner | Application schema проверяет вход, DB snapshot — нет |
| FBS-02 | open | Какие task transitions требуют row lock? | WMS owner | Runtime concurrency test |
| FBS-03 | open | Как структурно связывать task movements с task/items? | WMS + DB owner | `known_issues.md`, пункты 4 и 8 |
| FBS-04 | open | Нужен ли retry claim через `FOR UPDATE SKIP LOCKED`? | WMS owner | External FBS tech debt в `known_issues.md` |
| FBS-05 | accepted-risk | FBS сейчас списывает агрегированный available остаток без batch/container dimensions. | Product + WMS owner | Текущий pipeline; расширение требует отдельного решения |
| FBS-06 | answered | Legacy `movement_id` у failed FBS item не заполняется; частичный movement публикуется через task results. | Product + WMS owner | Решение 2026-09-29; `proposals/fbs_task_level_processing_spec.md`, раздел 10 |
| FBS-07 | open | Какой retention нужен для `fbs_shipment_task_results` и требуется ли партиционирование таблицы при фактическом объеме СЗ? | Product + DB owner | `proposals/fbs_task_level_processing_spec.md`, разделы 17 и 18 |
| FBS-08 | accepted-risk | Один глобальный `task_id` всегда приходит с одним `product_id`; отдельная проверка несовпадения повторных отправок отложена. | Product + WMS owner | Явное решение пользователя 2026-11-16; остальные конфликты/проверки не откладываются |
| TEST-01 | answered | Production `vector_db` нельзя использовать; нужен отдельный development/stage клон и выделенные fixtures. | QA + DB owner | Подтверждение владельца 2026-08-08; `runtime_concurrency_plan.md` |
| TEST-02 | open | Добавить ли regression-тест полной/частичной распаковки после выбора модели CNT-01? | QA + WMS owner | Блокируется решением CNT-01 |
| KIZ-01 | open | Какое поле фактически и стабильно присылает producer: `supply.order_guid` или `supply.supply_guid`? | Integration owner | KIZ import R1 raw inbox; подтвердить по stage-сообщениям до следующих фаз |
| KIZ-02 | answered | Receipt import не ищет текущую physical unit: B2.1 создаёт `registered` KIZ без holder и резерва. | Product + WMS owner | Решение 2026-09-28; `wms_kiz_receipt_b21_registered_no_reservation.md` |
| KIZ-03 | answered | Явный `POST /api/kiz/activate` подтверждает scan, проверяет exact loose capacity и атомарно назначает active location holder без movement. | Product + WMS owner | Решение 2026-10-01; `wms_kiz_activation_registered_to_active.md` |
| KIZ-04 | open | Как должны выполняться activation непосредственно в container и последующие transfer/shipment active KIZ? | Product + WMS owner | Намеренно вне loose-only activation scope |
## FBS KIZ Stage 2

## Учёт партий — аудит 2026-12-04

- `open` (Product + WMS owner): согласовать TOP/ABC по числу логических операций,
  а не ledger rows, чтобы разбиение FBS/kit/re-sorting по партиям не меняло частоту
  и класс. Сохранять ли raw movements_count отдельным диагностическим полем?
  Текущие показатели не независимы от партий; есть HTTP regression-воспроизведение.
  Изменение отложено пользователем в техдолг ANL-01 (known_issues.md).
- `open` (Product + WMS owner): какую формулу исторического среднего остатка
  применять в /reports/turnover (например, среднее дневных closing balances)?
  Сейчас avg_inventory — текущий остаток, не средний за период. Это прежнее
  ограничение, подтверждённое тестом прихода вне запрошенного периода.
  Изменение отложено пользователем в техдолг ANL-02 (known_issues.md).

- `open` (Product + WMS owner): нужен ли отдельный opt-in разрез по партиям в
  daily-balances/daily-turnover? Текущая проверка сохраняет их общий SKU контракт;
  партии видны в движениях и деталях операций, но не отдельными дневными строками.

Контекст и найденные ограничения: [аудит в known_issues.md](known_issues.md#аудит-учёта-партий--2026-12-04).
Вопросы фиксируются для следующего проектирования; уточнения пользователя внесены
2026-12-08 и 2026-12-09. Реализация подготовлена в ветке `feature/document-batches`;
для целевого окружения нужны миграция и выкладка WMSService/1CRoutingAPI.

- `answered`, 2026-12-08: основной вариант `batch_number` — стабильный GUID
  документа поступления; отображаем актуальный `document_number` через связь по GUID.
  Изменение номера не меняет партию в остатках/движениях. Уточнение 2026-12-09:
  batch — только GUID документа; произвольные идентификаторы не требуются.
- `answered`, 2026-12-08: нужен endpoint товаров по документу; дополнительно
  запрошен список документов на зоне. Расширение хранения поступлений допустимо.
- `answered`, 2026-12-09: endpoint товаров по документу показывает текущие остатки
  партии с адресами и контейнерами; исходный состав доступен в истории поступления.
  Список документов зоны определяется положительным текущим остатком в зоне и
  дочерних адресах, включая контейнеры, с разделением статусов.
- `answered`, 2026-12-09: поступление всегда с документом; критически редкие
  исключения не расширяют scope. Корректировки допустимы с `batch_number=null`.
- `answered`, 2026-12-09: партии физических единиц без КИЗ работают в россыпи и
  контейнерах. Отдельный NULL batch scope с active КИЗ того же SKU не препятствует
  операциям партийного scope; проверки fill/extract/move исправлены и протестированы.
- `answered`, 2026-12-09: FBS расходует любую доступную россыпь своей зоны,
  допускает несколько партий и остаток без партии; каждый расход сохраняет
  фактическую партию в ledger. Контейнерное FBS-списание не добавляется.
- `answered`, 2026-12-09, уточнено пользователем: пересортица сохраняет партию
  исходного товара на целевом SKU. Комплектация/разукомплектация могут расходовать
  товар одной или нескольких партий, результат всегда без партии. Исходные партии
  сохраняются в расходных movements и строках истории; поле партии необязательное.
- `answered`, 2026-12-09, проектное решение по поручению пользователя выбрать
  совместимое правило: старые kit/re-sorting запросы работают только без партии;
  в существующие POST добавляется необязательный `stock_selection=auto` для расхода
  любой допустимой россыпи. Default `unbatched`. Указанный GUID источника выбирает
  точную партию без fallback; для компонентов партии задаются раздельно.
  История показывает фактические партии, действующие URL сохраняются.
  Контракт реализован в ветке; подробности — `business_rules.md`.
- `answered`, 2026-12-09: существующие остатки сохраняются без партии;
  автоматическая привязка и отдельная операция назначения партии пока не добавляются.
- `answered`, 2026-12-09: writer — 1CRoutingAPI WMSIntegrationService, связанная
  правка находится в одноимённой ветке. GUID документа — единственная партия
  его строк. Snapshot marker сохраняет исходный physical scope при corrections.
- `answered`, 2026-12-09: строка партии 1–50 символов без окружающих пробелов/NUL,
  exact string comparison, без требования UUID-формата. NULL-safe DB сравнение
  внесено миграцией; старые значения не нормализуются и не объединяются.
- `answered`, 2026-12-09: новые PostgreSQL regression tests покрывают смешанные
  партии/КИЗ, многопартийный расход, конкурентность, rollback, FBS task links и
  повтор, rename документа, report join multiplicity. Перед deployment остаётся
  проверка фактического trigger и применение миграции на stage/целевом окружении.

## Внешняя активация КИЗ — 2026-11-24

- `open` (Integration owner): перед включением consumer согласовать реальные
  KIZ_ACTIVATION_QUEUE/EXCHANGE/ROUTING_KEY и настройки bindings на брокере.
  По запросу пользователя оставлены пустыми, consumer выключен. До включения
  проверить реальное сообщение на [согласованный контракт](../flows/kiz_activation_queue.md).
- `answered`: приход не объединяется с активацией. Контейнеры создаются заранее;
  входное сообщение содержит items с product_id/quantity/kiz_codes и необязательный
  containers без container_type. Quantity — контроль числа кодов, не приход.

## Проверки после объединения веток — 2026-10-20

- Конкурентные assignment и explicit transfer/ship могут образовывать deadlock из-за
  порядка блокировок location/inventory и FK. Ошибка воспроизведена также на исходной
  feature/kiz; изменение протокола блокировок требует отдельной задачи.
- Перед production deployment необходимо read-only подтвердить фактическое применение
  migration цепочек KIZ/container и receipt/activation/FBS. Общая цепочка проверяется
  integration tests на локальной одноразовой БД, а не повторным применением в production.

- Требует отдельного решения physical source/provenance для shipment active container KIZ; Stage 1 этот сценарий не реализует и не ослабляет существующие container guards.


## KIZ-01 — протокол MVCC (answered, 2026-09-06)

Разрешить ли служебный UPDATE inventory при assignment без изменения quantity для
создания MVCC-версии? Альтернатива — DB-enforced READ COMMITTED write contract.
Владелец: WMS + DB owner. [Подтверждённый конфликт и минимальная поправка](../proposals/kiz_v1_lock_protocol_review.md).
Ответ пользователя: служебный UPDATE inventory после FOR UPDATE разрешён; quantity/scope неизменны.
Реализовано и проверено реальными concurrency-тестами; вопрос закрыт.

## Container warehouse roots перед B3

B1 определяет warehouse как корневой ancestor `locations.path`. Перед реализацией B3
нужно подтвердить, что каждый production root действительно обозначает один warehouse,
и определить поведение для legacy location с неконсистентными `parent_location_id/path`.
Владелец: WMS domain owner + DB owner. B1 migration от этого ответа не зависит.

## Container Stage 3C open business conditions

1. Нужно ли в будущем разрешать shipment непосредственно из контейнера?
2. Нужно ли kit assembly/disassembly внутри контейнера?
3. Нужно ли re-sorting внутри контейнера?
4. Нужен ли receipt directly into container?
5. **Answered, 2026-11-29:** вложенность нужна, глубина произвольная, прямой товар
   вместе с детьми разрешён. Уточнение 2026-12-01: модель общего адреса согласована,
   дополнительных запретов по сочетаниям типов не вводим без технической необходимости;
   товарную выгрузку и снятие контейнеров разделяем. Q-03/Q-05 закрыты 2026-12-01:
   sealed/blocked назначает клиент; ограничения предков наследуются, blocked
   потомок запрещает общий move, соседние ветви доступны; ошибки по-русски.
   Unpack-all согласован: выгружается только прямой товар, дети и их содержимое
   сохраняются; при оставшихся детях статус open. Массовое снятие детей и отдельные
   attach/detach плюс атомарный reparent согласованы. Просмотры согласованы с условием
   полноты GET для данных всех POST/PATCH; в ТЗ добавлена матрица подготовки операций.
   Реализованы schemas и GET-контекст, одна новая audit-таблица без дублирования
   дерева. Проверены цепочка и широкое дерево по 50 узлов с товаром и КИЗами;
   бюджеты lock/statement/команда — 5/15/30 секунд. Лимит 50 не вводится.
   Бизнес-вопросов для реализации нет; остаются stage-проверка и отдельное внедрение:
   [ТЗ и состояния Q-01…Q-08](../proposals/container_nesting_spec.md#13-открытые-вопросы).
6. Нужен ли generic movement endpoint как public API после миграции всех consumers?
7. Когда runtime приложение переводится с superuser на ограниченную DB role?
8. Нужны ли account/owner restrictions для container contents?
9. Какие правила KIZ действуют при будущем container shipment?

## Container Stage 3C after C1

Открыты отдельные будущие решения: shipment/FBS/kit/re-sorting/receipt непосредственно в
контейнере, direct assignment, arbitrary container-to-container KIZ transfer, nesting,
batch-aware KIZ, account/owner restrictions и KIZ-aware adjustment. C1 их не реализует.

## Production-хост после потери БД — 2026-11-09

- Подтвердить фактические host/port/credentials восстановленной БД и готовность
  public/WMS schema, данных, прав и локаций перед включением consumers.
- Вопрос external FBS закрыт 2026-11-30: пользователь подтвердил, что очередь
  не используется; consumer и настройки удалены.
- Исторический вопрос FBS_VALIDATE_ASSEMBLY_TASKS=false закрыт реализацией
  2026-11-16: параметр более не отключает учёт/идемпотентность `wms.fbs_tasks`.

## Переключение на реестр СЗ WMS — 2026-11-16

- Владелец БД должен подтвердить полноту восстановленной WMS history и выполнить
  backfill при остановленных FBS writers до запуска новой версии. Один внешний
  is_shipped без подтверждённого WMS movement не переносится как физическое списание.
- Неоднозначные historical movements для одного СЗ требуют отдельного разбора:
  скрипт останавливается, не исправляет inventory и не выбирает случайный movement.
- Длительность хранения реестра требует решения владельца: удаление shipped task
  снимает защиту от старых повторов. Реестр не должен удаляться вместе с историей.

## Контракт adapter.wms — 2026-11-19

- Для регистрации payload.supply_guid используется как информационный order_guid
  через существующий fallback, без изменения правил остатков/поступлений.
  Точная семантика GUID у производителя отдельно не подтверждалась.
- Пользователь подтвердил 2026-11-19: WMS нужны оба типа — `local` и
  `international`; фильтрация только local не соответствует требованию.
- Пользователь подтвердил ожидаемое совпадение payload local/international;
  реализован общий разбор для обоих типов с schema_version=1. Иные типы/версии
  сохраняются как rejected. Реальное сообщение international при аудите отсутствовало;
  проверить соответствие ожиданию при первой доставке.
- События 4 и 5 повторяют один набор из 834 КИЗ с разными event_id/временем:
  это ожидаемая повторная публикация или разные бизнес-события?

Владелец: интеграция Adapter + WMS domain owner.
Основание: [runtime-аудит очереди](../audit/adapter_wms_queue_20261119.md).

## Очередь FBS delivered — 2026-11-30

- Перед запуском обновлённого consumer подтвердить, что сообщения
  `fbs2.orders.delivered.aggregated` соответствуют существующему контракту
  `list[WriteOffAccordingToFBS]` и предназначены для того же сценария списания,
  что прежняя `fbs.orders.delivered.fbs.first.aggregated`.
  При проверке брокера подтверждены только metadata и bindings, payload не читался.


## Переезд RabbitMQ на новый кластер — 2026-12-11

- Пользователь подтвердил: кластер уже перенесён, требуется обновить локальную конфигурацию WMS. Подключение `wms` к AMQPS/5671 и существование трёх очередей/двух обменников подтверждены; локальный сервис в рамках задачи не перезапускался.
- Подтверждены ли bindings/routing keys и доставка всех событий на новом кластере? Passive checks подтверждают наличие объектов, но не маршрутизацию.
- Кто проверяет и обрабатывает сообщения, оставшиеся на старом брокере, чтобы события не потерялись при переключении?
- Для activation очередь по-прежнему не задана; её имя и топологию нужно подтвердить перед включением соответствующего consumer.
