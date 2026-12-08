# FBS Write-Off Transaction Boundary

Статус: `CURRENT`.

Дата актуализации: 2026-12-08.

## Приём СЗ

После сохранения raw shipment проверяется базовая структура позиции. В task-level
ошибки идентифицируемых KIZ bindings выделяются отдельно, не отклоняя остальные СЗ.
После этого сохраняются items и выполняется
ordered INSERT в `wms.fbs_tasks` с ON CONFLICT(task_id) DO NOTHING. Привязки КИЗ
сохраняются после регистрации СЗ в той же транзакции. Конфликтные bindings не
создаются; причины фиксируются по вхождениям в task results
(`details.input_validation_error`) до commit этой транзакции. Реестр pending не содержит
подтверждения движения. В public.assembly_task обращений нет.

## Текущая граница product group

```text
BEGIN
  -> SELECT fbs_shipment_items ... FOR UPDATE
  -> зарегистрировать отсутствующие wms.fbs_tasks для legacy retry
  -> SELECT wms.fbs_tasks ... ORDER BY task_id FOR UPDATE
  -> validate unique assembly tasks, восстановить input errors по вхождениям
  -> исключить заблокированные СЗ; проверить каждый новый КИЗ отдельно
  -> create movement через переданный conn
  -> AFTER INSERT inventory trigger
  -> UPDATE wms.fbs_tasks SET is_shipped = TRUE,
       movement_id/movement_created_at/shipped_item_id/shipped_at ... RETURNING task_id
  -> проверить подтверждение всех ожидаемых новых task_id
  -> сохранить task results с точными ссылками на движения (task-level)
  -> сохранить агрегированные статусы связанных items:
       legacy success с одним movement_id;
       task-level success / failed / pending_retry / retry_exhausted по результатам СЗ
  -> пересчитать статус родительского fbs_shipment
COMMIT
```

Любая ошибка movement, inventory trigger или неполного item update откатывает
подтверждение реестра, movement, inventory и item success. Полученные СЗ, сохранённые
до попытки, остаются pending. Основной handler, retry worker и manual item retry
используют `_process_shipment_group`. В task-level дополнительно сохраняются
per-occurrence results и могут создаваться несколько КИЗ movements по источникам.

Проверка location внутри `MovementService.create_movement_in_transaction` использует тот же `conn`; отдельного connection/commit между шагами нет.

Если СЗ уже списано, подтверждение проверяется по реестру и точной паре существующего
ship movement. Legacy сохраняет отказ для дубля всей группы; task-level пропускает
подтверждённые дубли и списывает только новые СЗ. Неконсистентность не исправляется
автоматически. FBS_VALIDATE_ASSEMBLY_TASKS не отключает этот протокол.

## После commit

В task-level input errors восстанавливаются также при сохранении неуспешной
попытки после rollback. Это не позволяет item retry или worker списать конфликтное
СЗ как немаркированное. СЗ с уже подтверждённым эффектом всегда пропускаются;
исправленное повторное сообщение должно содержать корректные привязки.

Legacy статусы и HTTP paths не расширяются. При частичном результате движения
связаны через task results, item.movement_id остаётся NULL. Сервис не выбирает
произвольную часть валидных СЗ при нехватке остатка: вся физическая попытка
product group откатывается, ошибки входа остаются сохранёнными.

### Read-only аудит долга

`PYTHONPATH=. .venv/bin/python scripts/audit_fbs_debt.py` проверяет FBS 2.0/source=standard
в read-only REPEATABLE READ snapshot. В отчёт входят items и raw messages без items,
включая validation_failed, с вычетом подтверждённых движениями списаний из любых
последующих сообщений. Тестовые задания автоматически не исключаются.
Неидентифицируемые позиции перечисляются в unclassified: их нельзя считать нулевым
долгом. Отчёт не доказывает отправку/неотправку со стороны брокера или издателя.

### Выкладка

Миграция и новые env flags не требуются; частичная валидация включена существующим
FBS_TASK_PROCESSING_MODE=task_level. Consumer, HTTP API и retry worker должны работать одной
версией. Старый worker не знает input errors в details, поэтому смешанный rollout
или rollback с незакрытыми частичными items требует остановки старых writers.

Основной handler и retry worker повторно пересчитывают `wms.fbs_shipments.status` после
групп для совместимости. Критический пересчёт конкретной product group уже выполнен до
её commit; повторный вызов идемпотентен.

### Ручная корректировка вместо отгрузки

Отдельный `POST /api/movements` с типом `adjust` уменьшает физический остаток,
но не закрывает СЗ в `wms.fbs_tasks`, не создаёт FBS task result и не переводит КИЗ
в shipped. СЗ, перечисленные только в reason корректировки, останутся в отчёте
`scripts/audit_fbs_debt.py`: скрипт не интерпретирует комментарий как ship movement.
Комментарий также не является автоматической защитой от повторного списания.
Перед повтором таких СЗ нужно сверить корректировку и отдельно согласовать
учёт уже выполненного расхода; штатный retry сам этого не сделает.

Операционный пример 07.12.2026: у wild802 из исходного shipment 208305 отдельно
списаны 13 валидных СЗ (shipment 208603, item 552923, ship movement 257379).
СЗ 6438277636 и 6438540661 с одинаковым нормализованным КИЗом учтены по явному
согласованию корректировкой -2 (adjust movement 257380,
reason tag `FBS2-MANUAL-ADJUST-208305-20261207`). Они не закрыты как shipped;
исходный header остаётся validation_failed. Повторять его целиком без сверки
этих двух СЗ нельзя, даже после исправления привязок.

## Основные точки кода

- registry receive/lock/confirm: `app/infrastructure/database/repositories/fbs_shipment_repository.py`;
- legacy validation: `app/handlers/write_off_fbs_handler.py`, `validate_assembly_tasks`;
- общая product group: `app/handlers/write_off_fbs_handler.py`, `_process_shipment_group`;
- atomic items update: `app/infrastructure/database/repositories/fbs_shipment_repository.py`, `mark_items_success_in_transaction`;
- primary flow: `handle_write_off_fbs`;
- retry flow: `app/retry_worker.py`, `process_pending_retries`;
- manual retry: `POST /api/fbs-shipments/items/{item_id}/retry`.
