"""Репозиторий для работы с журналом отгрузок из ФБС зоны"""

import json
from datetime import datetime
from typing import List, Optional, Sequence

from asyncpg import Connection


CREATE_SHIPMENT = """
INSERT INTO wms.fbs_shipments (raw_message, total_items, status, source)
VALUES ($1::jsonb, $2, $3, $4)
RETURNING shipment_id
"""

CREATE_SHIPMENT_ITEM = """
INSERT INTO wms.fbs_shipment_items (
    shipment_id, product_id, quantity, author, supply_id, account,
    assembly_tasks, warehouse_id, delivery_type, wb_warehouse, shipment_date
)
VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, $8, $9, $10, $11)
RETURNING item_id
"""

UPDATE_ITEM_STATUS = """
UPDATE wms.fbs_shipment_items
SET
    status          = $2,
    error_message   = COALESCE($3, error_message),
    movement_id     = COALESCE($4, movement_id),
    retry_count     = COALESCE($5, retry_count),
    next_retry_at   = CASE
        WHEN $2::varchar IN ('success', 'failed', 'retry_exhausted') THEN NULL
        ELSE COALESCE($6, next_retry_at)
    END,
    updated_at      = now()
WHERE item_id = $1
"""

UPDATE_ITEM_TASK_RESULT = """
UPDATE wms.fbs_shipment_items
SET status = $2,
    task_resolution_status = $3,
    error_message = $4,
    movement_id = $5,
    retry_count = COALESCE($6, retry_count),
    next_retry_at = $7,
    updated_at = now()
WHERE item_id = $1
RETURNING item_id
"""


MARK_ITEMS_SUCCESS = """
UPDATE wms.fbs_shipment_items
SET status = 'success', movement_id = $1, error_message = NULL,
    next_retry_at = NULL, retry_count = COALESCE($3, retry_count), updated_at = now()
WHERE item_id = ANY($2::bigint[])
  AND status IN ('new', 'failed', 'pending_retry', 'retry_exhausted')
RETURNING item_id
"""

LOCK_ITEMS_FOR_PROCESSING = """
SELECT item_id, shipment_id, product_id, quantity, author, assembly_tasks,
       status, movement_id, retry_count, max_retries
FROM wms.fbs_shipment_items
WHERE item_id = ANY($1::bigint[])
FOR UPDATE
"""

REGISTER_ASSEMBLY_TASKS = """
INSERT INTO wms.fbs_tasks (task_id, product_id, first_item_id)
SELECT DISTINCT ON (task.task_id::bigint)
       task.task_id::bigint, item.product_id, item.item_id
FROM wms.fbs_shipment_items AS item
CROSS JOIN LATERAL jsonb_array_elements_text(item.assembly_tasks) AS task(task_id)
WHERE item.item_id = ANY($1::bigint[])
ORDER BY task.task_id::bigint, item.item_id
ON CONFLICT (task_id) DO NOTHING
"""

GET_SUCCESS_LINKED_ASSEMBLY_TASKS = """
SELECT task.task_id::text AS task_id
FROM wms.fbs_tasks AS task
JOIN wms.movements AS movement
  ON movement.movement_id = task.movement_id
 AND movement.created_at = task.movement_created_at
 AND movement.movement_type = 'ship'
WHERE task.task_id = ANY($1::bigint[]) AND task.is_shipped
"""

LOCK_ASSEMBLY_TASKS = """
SELECT task_id, is_shipped
FROM wms.fbs_tasks
WHERE task_id = ANY($1::bigint[])
ORDER BY task_id
FOR UPDATE
"""

GET_CONFIRMED_TASK_LINKS = """
SELECT task.task_id::text AS task_id,
       task.shipped_item_id AS existing_success_item_id,
       task.movement_id AS existing_movement_id,
       task.movement_created_at AS existing_movement_created_at,
       registry.movement_ref AS existing_movement_ref,
       COALESCE(result.source_kind, 'legacy_fbs') AS source_kind,
       movement.from_location_id AS source_location_id,
       NULL::bigint AS source_container_id
FROM wms.fbs_tasks AS task
JOIN wms.movements AS movement
  ON movement.movement_id = task.movement_id
 AND movement.created_at = task.movement_created_at
 AND movement.movement_type = 'ship'
JOIN wms.movement_registry AS registry
  ON registry.movement_id = task.movement_id
 AND registry.movement_created_at = task.movement_created_at
LEFT JOIN LATERAL (
    SELECT r.source_kind FROM wms.fbs_shipment_task_results AS r
    WHERE r.task_id = task.task_id AND r.outcome = 'written_off'
      AND r.movement_id = task.movement_id
      AND r.movement_created_at = task.movement_created_at
    ORDER BY r.result_id LIMIT 1
) AS result ON true
WHERE task.task_id = ANY($1::bigint[]) AND task.is_shipped
"""

GET_WRITTEN_TASK_OCCURRENCES = """
SELECT item_id, occurrence_index, task_id, movement_id, movement_created_at,
       movement_ref, kiz_binding_id, source_kind, source_location_id,
       source_container_id, is_shipped_before, reason
FROM wms.fbs_shipment_task_results
WHERE item_id = ANY($1::bigint[])
  AND outcome = 'written_off'
"""

UPSERT_TASK_RESULT = """
INSERT INTO wms.fbs_shipment_task_results (
    shipment_id, item_id, occurrence_index, task_id, product_id, outcome,
    effect_quantity, movement_id, movement_created_at,
    existing_success_item_id, existing_movement_id,
    existing_movement_created_at, is_shipped_before, reason, details,
    attempt_count, first_processed_at, last_processed_at, last_error,
    kiz_binding_id, movement_ref, source_kind, source_location_id, source_container_id
)
VALUES (
    $1, $2, $3, $4, $5, $6, $7, $8, $9,
    $10, $11, $12, $13, $14, $15::jsonb,
    1, now(), now(), $16, $17, $18, $19, $20, $21
)
ON CONFLICT (item_id, occurrence_index) DO UPDATE SET
    task_id = EXCLUDED.task_id,
    product_id = EXCLUDED.product_id,
    outcome = EXCLUDED.outcome,
    effect_quantity = EXCLUDED.effect_quantity,
    movement_id = EXCLUDED.movement_id,
    movement_created_at = EXCLUDED.movement_created_at,
    existing_success_item_id = EXCLUDED.existing_success_item_id,
    existing_movement_id = EXCLUDED.existing_movement_id,
    existing_movement_created_at = EXCLUDED.existing_movement_created_at,
    is_shipped_before = EXCLUDED.is_shipped_before,
    reason = EXCLUDED.reason,
    details = EXCLUDED.details,
    attempt_count = wms.fbs_shipment_task_results.attempt_count + 1,
    last_processed_at = now(),
    last_error = EXCLUDED.last_error,
    kiz_binding_id = EXCLUDED.kiz_binding_id,
    movement_ref = EXCLUDED.movement_ref,
    source_kind = EXCLUDED.source_kind,
    source_location_id = EXCLUDED.source_location_id,
    source_container_id = EXCLUDED.source_container_id,
    updated_at = now()
RETURNING result_id
"""

GET_TASK_RESULTS = """
SELECT result.result_id, result.shipment_id, result.item_id,
       result.occurrence_index, result.task_id, result.product_id,
       result.outcome, result.effect_quantity, result.movement_id,
       result.movement_created_at, result.existing_success_item_id,
       result.existing_movement_id, result.existing_movement_created_at,
       result.is_shipped_before, result.reason, result.attempt_count,
       result.first_processed_at, result.last_processed_at, result.last_error,
       result.kiz_binding_id, binding.kiz_code, result.movement_ref,
       result.source_kind, result.source_location_id,
       location.location_code AS source_location_code, result.source_container_id,
       result.created_at, result.updated_at
FROM wms.fbs_shipment_task_results AS result
LEFT JOIN wms.fbs_kiz_bindings AS binding
  ON binding.binding_id = result.kiz_binding_id
LEFT JOIN wms.locations AS location
  ON location.location_id = result.source_location_id
WHERE result.shipment_id = $1
  AND ($2::varchar IS NULL OR result.product_id = $2)
  AND ($3::varchar IS NULL OR result.outcome = $3)
  AND ($4::bigint IS NULL OR result.task_id = $4)
ORDER BY result.item_id, result.occurrence_index
LIMIT $5 OFFSET $6
"""

COUNT_TASK_RESULTS = """
SELECT count(*)::int
FROM wms.fbs_shipment_task_results
WHERE shipment_id = $1
  AND ($2::varchar IS NULL OR product_id = $2)
  AND ($3::varchar IS NULL OR outcome = $3)
  AND ($4::bigint IS NULL OR task_id = $4)
"""

GET_TASK_RESULTS_SUMMARY = """
SELECT count(*)::int AS total_tasks,
       count(*) FILTER (WHERE outcome = 'written_off')::int AS written_off,
       count(*) FILTER (WHERE outcome IN ('duplicate_skipped', 'duplicate_in_payload'))::int AS duplicate_skipped,
       count(*) FILTER (WHERE outcome = 'inconsistent')::int AS inconsistent,
       count(*) FILTER (WHERE outcome = 'not_found')::int AS not_found,
       count(*) FILTER (WHERE outcome = 'pending_retry')::int AS pending_retry,
       count(*) FILTER (WHERE outcome = 'failed')::int AS failed,
       COALESCE(sum(effect_quantity), 0)::int AS effect_quantity
FROM wms.fbs_shipment_task_results
WHERE shipment_id = $1
"""

GET_ITEM_BY_ID = """
SELECT item_id, shipment_id, product_id, quantity, author, supply_id, account,
       assembly_tasks, warehouse_id, delivery_type, wb_warehouse, shipment_date,
       status, task_resolution_status, error_message, retry_count, max_retries,
       next_retry_at, movement_id,
       created_at, updated_at
FROM wms.fbs_shipment_items WHERE item_id = $1
"""

GET_SHIPMENTS = """
SELECT shipment_id, received_at, total_items, status, source, error_message, completed_at
FROM wms.fbs_shipments
WHERE ($1::text IS NULL OR status = $1)
  AND ($2::timestamptz IS NULL OR received_at >= $2)
  AND ($3::timestamptz IS NULL OR received_at <= $3)
  AND ($4::text IS NULL OR source = $4)
ORDER BY received_at DESC
LIMIT $5 OFFSET $6
"""

COUNT_SHIPMENTS = """
SELECT count(*)::int
FROM wms.fbs_shipments
WHERE ($1::text IS NULL OR status = $1)
  AND ($2::timestamptz IS NULL OR received_at >= $2)
  AND ($3::timestamptz IS NULL OR received_at <= $3)
  AND ($4::text IS NULL OR source = $4)
"""

GET_SHIPMENT_BY_ID = """
SELECT shipment_id, received_at, raw_message, total_items, status, source, error_message, completed_at
FROM wms.fbs_shipments
WHERE shipment_id = $1
"""

GET_ITEMS_BY_SHIPMENT_ID = """
SELECT item_id, product_id, quantity, author, supply_id, account, assembly_tasks,
       status, task_resolution_status, error_message, retry_count, movement_id,
       created_at, updated_at
FROM wms.fbs_shipment_items
WHERE shipment_id = $1
ORDER BY item_id
"""

GET_SHIPMENTS_STATS = """
SELECT status, count(*)::int AS count
FROM wms.fbs_shipments
WHERE ($1::text IS NULL OR source = $1)
GROUP BY status
"""

GET_SHIPMENTS_BY_STATUS = """
SELECT shipment_id, raw_message
FROM wms.fbs_shipments
WHERE status = $1
ORDER BY shipment_id
"""

UPDATE_SHIPMENT_VALIDATION_FAILED = """
UPDATE wms.fbs_shipments
SET status = 'validation_failed', error_message = $2
WHERE shipment_id = $1
"""

UPDATE_SHIPMENT_ERROR = """
UPDATE wms.fbs_shipments
SET error_message = $2
WHERE shipment_id = $1
"""

UPDATE_SHIPMENT_STATUS = """
UPDATE wms.fbs_shipments
SET
    status       = CASE
        WHEN NOT EXISTS (
            SELECT 1 FROM wms.fbs_shipment_items
            WHERE shipment_id = $1 AND status NOT IN ('success')
        ) THEN 'completed'

        WHEN NOT EXISTS (
            SELECT 1 FROM wms.fbs_shipment_items
            WHERE shipment_id = $1 AND status NOT IN ('failed', 'retry_exhausted')
        ) THEN 'failed'

        WHEN EXISTS (
            SELECT 1 FROM wms.fbs_shipment_items
            WHERE shipment_id = $1 AND status = 'pending_retry'
        ) THEN 'processing'

        ELSE 'partially_completed'
    END,
    completed_at = CASE
        WHEN NOT EXISTS (
            SELECT 1 FROM wms.fbs_shipment_items
            WHERE shipment_id = $1 AND status NOT IN ('success')
        ) THEN now()
        WHEN NOT EXISTS (
            SELECT 1 FROM wms.fbs_shipment_items
            WHERE shipment_id = $1 AND status NOT IN ('failed', 'retry_exhausted')
        ) THEN now()
        WHEN NOT EXISTS (
            SELECT 1 FROM wms.fbs_shipment_items
            WHERE shipment_id = $1 AND status IN ('pending_retry', 'new', 'success')
        ) THEN now()
        ELSE NULL
    END
WHERE shipment_id = $1
"""


class FbsShipmentRepository:
    async def record_write_conflict(
        self, conn, item_ids, error_code, error_message, retry_count, next_retry_at
    ):
        """Record a rolled-back group failure without overwriting concurrent success."""
        await conn.execute(
            RECORD_WRITE_CONFLICT,
            list(item_ids),
            error_code,
            error_message,
            retry_count,
            next_retry_at,
        )

    """Репозиторий для журнала отгрузок ФБС.

    Все методы принимают conn (asyncpg Connection), а не pool —
    чтобы можно было использовать внутри внешней транзакции.
    """

    async def create_shipment(
        self,
        conn: Connection,
        raw_message: dict,
        total_items: int,
        status: str = "processing",
        source: str = "standard",
    ) -> int:
        """INSERT в fbs_shipments. Возвращает shipment_id."""
        row = await conn.fetchrow(
            CREATE_SHIPMENT,
            json.dumps(raw_message, ensure_ascii=False),
            total_items,
            status,
            source,
        )
        return row["shipment_id"]

    async def create_shipment_items(
        self,
        conn: Connection,
        shipment_id: int,
        items: List[dict],
    ) -> List[int]:
        """Batch INSERT в fbs_shipment_items. Возвращает список item_id."""
        item_ids = []
        for item in items:
            row = await conn.fetchrow(
                CREATE_SHIPMENT_ITEM,
                shipment_id,
                item["product_id"],
                item["quantity"],
                item["author"],
                item["supply_id"],
                item["account"],
                json.dumps(item["assembly_tasks"], ensure_ascii=False),
                item["warehouse_id"],
                item["delivery_type"],
                item.get("wb_warehouse"),
                item.get("shipment_date"),
            )
            item_ids.append(row["item_id"])
        await self.register_assembly_tasks(conn, item_ids=item_ids)
        return item_ids

    async def update_item_status(
        self,
        conn: Connection,
        item_id: int,
        status: str,
        error_message: Optional[str] = None,
        movement_id: Optional[int] = None,
        retry_count: Optional[int] = None,
        next_retry_at: Optional[datetime] = None,
    ) -> None:
        """UPDATE одной позиции — статус и связанные поля."""
        await conn.execute(
            UPDATE_ITEM_STATUS,
            item_id,
            status,
            error_message,
            movement_id,
            retry_count,
            next_retry_at,
        )

    async def update_item_task_result(
        self,
        conn: Connection,
        *,
        item_id: int,
        status: str,
        task_resolution_status: str,
        error_message: Optional[str],
        movement_id: Optional[int],
        retry_count: Optional[int] = None,
        next_retry_at: Optional[datetime] = None,
    ) -> bool:
        row = await conn.fetchrow(
            UPDATE_ITEM_TASK_RESULT,
            item_id,
            status,
            task_resolution_status,
            error_message,
            movement_id,
            retry_count,
            next_retry_at,
        )
        return row is not None

    async def mark_items_success_in_transaction(
        self,
        conn: Connection,
        *,
        item_ids: Sequence[int],
        movement_id: int,
        retry_count: Optional[int] = None,
    ) -> List[int]:
        rows = await conn.fetch(MARK_ITEMS_SUCCESS, movement_id, list(item_ids), retry_count)
        return [row["item_id"] for row in rows]

    async def lock_items_for_processing(self, conn: Connection, *, item_ids: Sequence[int]) -> list:
        """Блокирует FBS items до конца внешней product-group транзакции."""
        return await conn.fetch(LOCK_ITEMS_FOR_PROCESSING, list(item_ids))

    async def get_success_linked_assembly_tasks(
        self, conn: Connection, *, assembly_tasks: Sequence[str]
    ) -> set[str]:
        rows = await conn.fetch(
            GET_SUCCESS_LINKED_ASSEMBLY_TASKS, sorted({int(task) for task in assembly_tasks})
        )
        return {str(row["task_id"]) for row in rows}

    async def register_assembly_tasks(self, conn: Connection, *, item_ids: Sequence[int]) -> None:
        """Register tasks in canonical order inside the caller-owned transaction."""
        await conn.execute(REGISTER_ASSEMBLY_TASKS, list(item_ids))

    async def lock_assembly_tasks(
        self, conn: Connection, *, assembly_tasks: Sequence[str]
    ) -> dict[str, bool]:
        task_ids = sorted({int(task_id) for task_id in assembly_tasks})
        rows = await conn.fetch(LOCK_ASSEMBLY_TASKS, task_ids)
        return {str(row["task_id"]): row["is_shipped"] for row in rows}

    async def get_confirmed_task_links(
        self,
        conn: Connection,
        *,
        assembly_tasks: Sequence[str],
        product_id: str,
    ) -> dict[str, dict]:
        rows = await conn.fetch(
            GET_CONFIRMED_TASK_LINKS,
            sorted({int(task_id) for task_id in assembly_tasks}),
        )
        return {str(row["task_id"]): dict(row) for row in rows}

    async def get_written_task_occurrences(
        self, conn: Connection, *, item_ids: Sequence[int]
    ) -> dict[tuple[int, int], dict]:
        rows = await conn.fetch(GET_WRITTEN_TASK_OCCURRENCES, list(item_ids))
        return {(row["item_id"], row["occurrence_index"]): dict(row) for row in rows}

    async def mark_assembly_tasks_shipped(
        self, conn: Connection, *, results: Sequence[dict]
    ) -> set[str]:
        """Confirm locked tasks with exact movement identities in the same transaction."""
        rows = await conn.fetch(
            """
            UPDATE wms.fbs_tasks AS task
            SET is_shipped = TRUE, movement_id = effect.movement_id,
                movement_created_at = effect.movement_created_at,
                shipped_at = now(), shipped_item_id = effect.item_id
            FROM unnest($1::bigint[], $2::bigint[], $3::timestamptz[], $4::integer[])
                AS effect(task_id, movement_id, movement_created_at, item_id)
            WHERE task.task_id = effect.task_id AND NOT task.is_shipped
            RETURNING task.task_id
            """,
            [int(result["task_id"]) for result in results],
            [result["movement_id"] for result in results],
            [result["movement_created_at"] for result in results],
            [result["item_id"] for result in results],
        )
        return {str(row["task_id"]) for row in rows}

    async def upsert_task_results(self, conn: Connection, *, results: Sequence[dict]) -> None:
        for result in results:
            await conn.fetchrow(
                UPSERT_TASK_RESULT,
                result["shipment_id"],
                result["item_id"],
                result["occurrence_index"],
                int(result["task_id"]),
                result["product_id"],
                result["outcome"],
                result.get("effect_quantity", 0),
                result.get("movement_id"),
                result.get("movement_created_at"),
                result.get("existing_success_item_id"),
                result.get("existing_movement_id"),
                result.get("existing_movement_created_at"),
                result.get("is_shipped_before"),
                result.get("reason"),
                json.dumps(result.get("details", {}), ensure_ascii=False),
                result.get("last_error"),
                result.get("kiz_binding_id"),
                result.get("movement_ref"),
                result.get("source_kind"),
                result.get("source_location_id"),
                result.get("source_container_id"),
            )

    async def get_input_validation_errors(
        self, conn: Connection, *, item_ids: Sequence[int]
    ) -> dict[tuple[int, int], dict]:
        rows = await conn.fetch(
            """
            SELECT item_id, occurrence_index, details->'input_validation_error' AS error
            FROM wms.fbs_shipment_task_results
            WHERE item_id = ANY($1::bigint[])
              AND details ? 'input_validation_error'
            """,
            list(item_ids),
        )
        return {
            (row["item_id"], row["occurrence_index"]): (
                json.loads(row["error"]) if isinstance(row["error"], str) else row["error"]
            )
            for row in rows
        }

    async def has_kiz_bindings(self, conn: Connection, *, assembly_tasks: Sequence[str]) -> bool:
        return await conn.fetchval(
            """
            SELECT EXISTS (
                SELECT 1 FROM wms.fbs_kiz_bindings
                WHERE task_id = ANY($1::bigint[])
            )
            """,
            [int(task_id) for task_id in assembly_tasks],
        )

    async def get_movement_ref(
        self, conn: Connection, *, movement_id: int, movement_created_at: datetime
    ) -> Optional[int]:
        return await conn.fetchval(
            """
            SELECT movement_ref FROM wms.movement_registry
            WHERE movement_id = $1 AND movement_created_at = $2
            """,
            movement_id,
            movement_created_at,
        )

    async def get_item_by_id(self, conn: Connection, item_id: int):
        return await conn.fetchrow(GET_ITEM_BY_ID, item_id)

    async def update_shipment_status(
        self,
        conn: Connection,
        shipment_id: int,
    ) -> None:
        """Пересчитывает статус shipment на основе статусов всех items.

        - Все success              → completed   (completed_at = now())
        - Все failed/retry_exh.   → failed       (completed_at = now())
        - Есть pending_retry       → processing   (completed_at = NULL)
        - Микс success+failed/exh. → partially_completed (completed_at = now())
        """
        await conn.execute(UPDATE_SHIPMENT_STATUS, shipment_id)

    async def get_shipments(
        self,
        conn: Connection,
        status: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
        source: Optional[str] = None,
    ) -> tuple:
        """Список shipments с фильтрацией. Возвращает (записи, total_count)."""
        rows = await conn.fetch(GET_SHIPMENTS, status, date_from, date_to, source, limit, offset)
        total = await conn.fetchval(COUNT_SHIPMENTS, status, date_from, date_to, source)
        return rows, total

    async def get_shipment_by_id(self, conn: Connection, shipment_id: int):
        """Один shipment по ID."""
        return await conn.fetchrow(GET_SHIPMENT_BY_ID, shipment_id)

    async def get_items_by_shipment_id(self, conn: Connection, shipment_id: int) -> list:
        """Все items конкретного shipment."""
        return await conn.fetch(GET_ITEMS_BY_SHIPMENT_ID, shipment_id)

    async def get_task_results(
        self,
        conn: Connection,
        *,
        shipment_id: int,
        product_id: Optional[str] = None,
        outcome: Optional[str] = None,
        task_id: Optional[int] = None,
        limit: int = 200,
        offset: int = 0,
    ) -> tuple[list, int, object]:
        rows = await conn.fetch(
            GET_TASK_RESULTS,
            shipment_id,
            product_id,
            outcome,
            task_id,
            limit,
            offset,
        )
        total = await conn.fetchval(COUNT_TASK_RESULTS, shipment_id, product_id, outcome, task_id)
        summary = await conn.fetchrow(GET_TASK_RESULTS_SUMMARY, shipment_id)
        return rows, total, summary

    async def get_shipments_stats(self, conn: Connection, source: Optional[str] = None) -> list:
        """GROUP BY status — один запрос."""
        return await conn.fetch(GET_SHIPMENTS_STATS, source)

    async def get_shipments_by_status(self, conn: Connection, status: str) -> list:
        """Все shipments с указанным статусом (shipment_id + raw_message)."""
        return await conn.fetch(GET_SHIPMENTS_BY_STATUS, status)

    async def mark_validation_failed(
        self, conn: Connection, shipment_id: int, error_message: str
    ) -> None:
        await conn.execute(UPDATE_SHIPMENT_VALIDATION_FAILED, shipment_id, error_message)

    async def update_shipment_error(
        self,
        conn: Connection,
        shipment_id: int,
        error_message: str,
    ) -> None:
        """Обновляет error_message (статус не трогает — остаётся validation_failed)."""
        await conn.execute(UPDATE_SHIPMENT_ERROR, shipment_id, error_message)

    async def get_pending_retry_items(self, conn: Connection) -> list:
        """Возвращает все items со статусом pending_retry у которых next_retry_at <= now()."""
        return await conn.fetch(
            """
            SELECT item_id, shipment_id, product_id, quantity, author,
                   supply_id, account, assembly_tasks, warehouse_id,
                   delivery_type, wb_warehouse, shipment_date,
                   retry_count, max_retries
            FROM wms.fbs_shipment_items
            WHERE status = 'pending_retry'
              AND next_retry_at <= now()
            ORDER BY next_retry_at ASC
        """
        )


RECORD_WRITE_CONFLICT = """
UPDATE wms.fbs_shipment_items
SET status = CASE
        WHEN $2 = 'KIZ_CONFLICT' THEN 'failed'
        WHEN $4 >= max_retries THEN 'retry_exhausted'
        ELSE 'pending_retry' END,
    error_message = $2 || ': ' || $3,
    retry_count = $4,
    next_retry_at = CASE
        WHEN $2 = 'KIZ_CONFLICT' OR $4 >= max_retries THEN NULL
        ELSE $5::timestamptz END
WHERE item_id = ANY($1::bigint[]) AND status <> 'success'
"""
