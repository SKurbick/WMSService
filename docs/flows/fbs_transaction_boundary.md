# FBS Write-Off Transaction Boundary

Статус: `CURRENT`.

Дата актуализации: 2026-11-16.

## Приём СЗ

После сохранения raw shipment и валидации сохраняются items и выполняется
ordered INSERT в `wms.fbs_tasks` с ON CONFLICT(task_id) DO NOTHING. Привязки КИЗ
сохраняются после регистрации СЗ в той же транзакции. Реестр pending не содержит
подтверждения движения. В public.assembly_task обращений нет.

## Текущая граница product group

```text
BEGIN
  -> SELECT fbs_shipment_items ... FOR UPDATE
  -> зарегистрировать отсутствующие wms.fbs_tasks для legacy retry
  -> SELECT wms.fbs_tasks ... ORDER BY task_id FOR UPDATE
  -> validate unique assembly tasks
  -> create movement через переданный conn
  -> AFTER INSERT inventory trigger
  -> UPDATE wms.fbs_tasks SET is_shipped = TRUE,
       movement_id/movement_created_at/shipped_item_id/shipped_at ... RETURNING task_id
  -> проверить подтверждение всех ожидаемых новых task_id
  -> UPDATE всех связанных fbs_shipment_items в success с одним movement_id RETURNING item_id
  -> проверить, что обновлены все ожидаемые item_id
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

Основной handler и retry worker повторно пересчитывают `wms.fbs_shipments.status` после
групп для совместимости. Критический пересчёт конкретной product group уже выполнен до
её commit; повторный вызов идемпотентен.

## Основные точки кода

- registry receive/lock/confirm: `app/infrastructure/database/repositories/fbs_shipment_repository.py`;
- legacy validation: `app/handlers/write_off_fbs_handler.py`, `validate_assembly_tasks`;
- общая product group: `app/handlers/write_off_fbs_handler.py`, `_process_shipment_group`;
- atomic items update: `app/infrastructure/database/repositories/fbs_shipment_repository.py`, `mark_items_success_in_transaction`;
- primary flow: `handle_write_off_fbs`;
- retry flow: `app/retry_worker.py`, `process_pending_retries`;
- manual retry: `POST /api/fbs-shipments/items/{item_id}/retry`.
