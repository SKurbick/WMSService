# Inventory Stage 2B — закрытие замечаний приёмки, 13.11.2026

## Область и версия

Исходный HEAD `418c65dcd0dea669974f28c98df6555aba1e6a36`, ветка
`feature/inventory-stage2b`. Отчёт описывает незакоммиченные изменения поверх этого HEAD,
не immutable release. Основание: [независимая приёмка](inventory_stage2b_acceptance_review_2026-11-06.md).
Существующий untracked отчёт приёмки сохранён без изменения. Merge, reset, переключений,
commit, production DB/RabbitMQ/flags и deployment не выполнялось.

## Исправления

| Замечание | Исправление | Доказательство |
|---|---|---|
| B.1: ложное разрешение quantity adjust при contained stock того же SKU | Поддержана exact unidentified loose correction: target physical = actual unidentified + остающиеся active loose КИЗ; до adjust проверяется исходное physical evidence плюс зарегистрированные controlled effects | Новые stable/move-in/move-out/fill/extract/new-row/active-loose PostgreSQL tests, реальный inventory и registry |
| B.2: container total меньше просканированных КИЗ | Complete и повторный plan при preview/ready/apply сравнивают total по SKU с уникальными корректными active нормализованными сканами, проверяют holder/location и unidentified capacity | Quantity 0/1/2, normalized duplicates, разные SKU, неверный holder, историческая completed попытка |
| B.3: пустой privilege roster | Missing/empty/nonarray/malformed JSON/invalid role/profile → P7605; default check-only, grants только явно разрешённые scoped | PostgreSQL owner/non-owner, read-only preflight, ACL и полный rollback forward migration |

### Exact loose component

Изменяются только available, NULL batch, NULL container physical row через существующий
`adjust` и source `inventory_document`. Содержимое контейнера и holder КИЗ не корректируются
quantity movement. Контролируемые identity/container операции выполняются прежними services
в одной outer application transaction; затем строгий source helper проверяет их реальные
registry-linked effects текущей applying application/xid. Проверяются точное количество
до/после, существование и eligible capacity при расходе. Предварительный план дополнительно
проверяет промежуточную capacity в порядке действий, не только конечную сумму.

Поддержан обязательный пример: loose A=8, contained A=2, actual unidentified loose A=7 →
loose=7, contained=2, неизменные КИЗ, один outgoing adjust=1. Поддержаны container move
в другой адрес, move в исходный адрес, fill/extract перед quantity correction и создание
новой loose row после зарегистрированного extract. Decimal, surplus и полное списание
eligible unidentified также покрыты. Активные идентичности не списываются этим adjust.

Конфликт NULL/empty, batch ambiguity, holder/lifecycle ambiguity и projection drift остаются
запретом. Для non-identity Stage 2A остаётся прежняя ограниченная строгая ветка. Обычный
legacy adjust и `update_inventory_from_movement()` не менялись. Нет прямого physical DML
из сервиса инвентаризации.

### История и оператор

Исторический completed count не редактируется; preview повторно строит plan по текущему
evidence и сохранённым сканам, сохраняя старые конфликты. Новый additive `identity_plan`
в preparation response и `operator_guidance` в identity results дают явные состояния
`manual_resolution_available`, `recount_required`, `manual_escalation_required`.
Новых endpoints нет. [Полная операторская матрица](../flows/inventory_stage2b_operator_resolution.md).

Реально разрешимы при выполнении prerequisites: assignment неизвестного КИЗ в имеющуюся
eligible единицу; activation зарегистрированного КИЗ по подтверждённому source; transfer
active КИЗ; controlled move/fill/extract QR; новая попытка вместо ошибочных сканов.
Для подтверждённой потери active loose КИЗ допустима отдельная deactivation с причиной,
которая сама не списывает quantity, затем новый inventory count/approval.

Missing QR, missing contained КИЗ без доказанного holder-решения, blocked QR и terminal КИЗ
без штатного domain-процесса требуют эскалации. Нет удаления потерянного контейнера,
фиктивного movement или обратной активации shipped. Release/close-without-adjustment
сохраняют неразрешённые результаты и историю; это не успешное physical исправление.

## Forward upgrade и права

Новая миграция: [20261113_fix_inventory_identity_application.sql](../../scripts/migrations/20261113_fix_inventory_identity_application.sql).
SHA256 `0d2ffeb44802193eae7a250ec20649bc3f4b06ed0e20ec914a5d15dcf48d8c89`.
Применяется один раз после исходной 20261105 Stage 2B, без повторного применения старых SQL
и без ручного изменения ledger. Старые SQL-файлы не изменены.

Поддержаны только исходные prosrc fingerprints strict helper
`c1a3bb9aca83408abfefda390cfc0a79` и privilege helper
`af2fdec77d36700f6a658263a7fc9e8c` с проверенными атрибутами. Drift → P7604 и полный rollback.
Добавлен invoker helper `inventory_identity_loose_effect(bigint,varchar,bigint)`, PUBLIC
EXECUTE отозван; inventory profile требует его точечный EXECUTE. Нет SECURITY DEFINER,
schema-wide GRANT или изменения production roles. Полный явный roster и ранее установленные
права Stage 2A/2B обязательны; после установки — прежний read-only identity preflight.
До forward upgrade ненулевая identity quantity correction блокируется уже preview.

Порядок rehearsal: [migration runbook](../../scripts/migrations/README.md) и
[контракт Stage 2B](../flows/inventory_stage2b.md). Применение production migration остаётся
отдельной операцией владельца после проверки реального DDL, ролей и совместимых FBS workers.
Данная работа не подтверждает deployment актуального production backend.

## Проверки

Использована отдельная disposable PostgreSQL 17.4, локальный контейнер
`wms-stage2b-fixes-pg`. Production DSN и RabbitMQ не использовались. Исходные flags false;
только изолированные fixtures включают нужные тестовые возможности. Шаблоны/клоны строились
с актуальными migrations и КИЗ/container guards, без повторного применения установленных SQL.

- Добавлено 48 постоянных regression cases в
  [test_inventory_identity_acceptance_fixes_postgres.py](../../tests/test_inventory_identity_acceptance_fixes_postgres.py).
- Все inventory tests: **297 passed**, 219.89s. После этого PUBLIC EXECUTE нового helper
  явно отозван и добавлено ACL-утверждение; итоговая версия дополнительно проверяется полным suite.
- Полный regression suite итоговой версии: **1097 passed, 1 failed**, 411.77s.
  Все **297 inventory cases**, включая **48 новых**, прошли и в этом прогоне; PUBLIC ACL
  assertion, non-owner операции и forward upgrade проверены на итоговой версии SQL.
- Единственный сбой: `test_concurrent_transfer_and_assignment_preserve_touch_protocol`,
  `asyncpg.exceptions.DeadlockDetectedError`, взаимное ожидание transaction ShareLock.
  КИЗ services/repositories и сам конкурентный тест этим исправлением не изменялись.
  Независимо выполнен `git archive HEAD` в `/tmp`, без изменения рабочей ветки. На чистом
  **418c65d**, с исходными Stage 2B guards и той же disposable PostgreSQL, тот же deadlock
  воспроизведён **во второй попытке**. Без inventory guards пять отдельных запусков прошли;
  это не опровергает недетерминированный сбой. Дефект не является регрессией этих исправлений.
  Лог сравнения: `/tmp/wms-stage2b-fixes-baseline-with-guards.log`.
- Black/Ruff восьми изменённых Python-файлов и `git diff --check`: прошли после последнего
  ACL assertion. Предупреждения Pydantic class-based Config остаются существующими.
- После добавления отчёта/матрицы отдельно проверены документационные ссылки: **2 passed**.
- Covered: owner/non-owner physical effect, registry, replay UUID, mixed loose/КИЗ/container,
  last movement failure, ошибочный AFTER projection, deferred commit failure, полный rollback
  physical/operation/application objects, migration rejection/rollback и check-only grants.

Артефакты текущего прогона: `/tmp/wms-stage2b-fixes-inventory.xml`,
`/tmp/wms-stage2b-fixes-regression.xml` и одноимённые `.log`; это локальные временные
артефакты, не файлы релиза. Полный suite запускался с KIZ_TEST_INVENTORY_SCHEMA,
KIZ_TEST_IDENTITY_SCHEMA и KIZ_TEST_IDENTITY_FIXES_SCHEMA=1, всеми тестовыми DSN,
направленными только на disposable PostgreSQL, `pytest -q -p no:cacheprovider`.

## Изменённые файлы

- `app/core/services/inventory_identity_service.py`: контроль capacity, повторный plan,
  сведения об операторском разрешении и projected controlled effects.
- `app/core/services/inventory_application_service.py`: точный physical target и ранний
  blocker при отсутствии forward upgrade.
- `app/core/services/inventory_document_service.py`,
  `app/core/schemas/inventory_documents.py`: additive `identity_plan` в preparation response.
- Новый `app/core/inventory_resolution.py`: конкретные инструкции, состояния эскалации.
- Новая `scripts/migrations/20261113_fix_inventory_identity_application.sql`,
  обновлён `scripts/migrations/README.md`. Старые миграции сохранены.
- Новый `tests/test_inventory_identity_acceptance_fixes_postgres.py`, обновлены только
  schema fixtures `tests/conftest.py` и `tests/test_inventory_identities_postgres.py`.
- `docs/flows/inventory_stage2b.md`, новая операторская матрица,
  `docs/current/business_rules.md`, `docs/current/open_questions.md`,
  `docs/decisions/decisions.md` и этот отчёт.

## Границы завершения

Batch allocation, FBS-zone auto-correction, масштабирование, nested physical containers и
неоднозначный identity exchange не расширялись. ФБС сохраняет существующее исключение и
atomic invalidation; shipped timestamps не объявляются временем физического изъятия.
Известные legacy deadlocks не исправлялись.

Замечания B.1–B.3 закрыты для описанного controlled scope; можно переходить к UI и сквозной
приёмке с явным учётом оставшегося конкурентного КИЗ-дефекта. Полный suite не зелёный.
Unsupported случаи должны оставаться видимыми и не получать
успешный apply. Для production pilot отдельно обязательны forward migration rehearsal,
реальные runtime grants, совместимость всех workers и операционный SOP final count.
