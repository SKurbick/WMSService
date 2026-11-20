-- Run LAST, with every FBS writer/retry worker stopped, before new code starts.
-- Uses confirmed WMS history only; never reads/writes public.assembly_task.
-- Ambiguous physical effects abort the whole transaction for manual review.
-- Confirmed test product testwild is excluded from both effects and registration.
BEGIN;
SET LOCAL lock_timeout = '10s';
LOCK TABLE wms.fbs_shipments, wms.fbs_shipment_items,
    wms.fbs_shipment_task_results, wms.fbs_tasks IN SHARE ROW EXCLUSIVE MODE;
LOCK TABLE wms.movements IN SHARE MODE;

CREATE TEMP TABLE fbs_backfill_effects ON COMMIT DROP AS
SELECT result.task_id, result.product_id, result.item_id,
       result.movement_id, result.movement_created_at
FROM wms.fbs_shipment_task_results AS result
WHERE result.outcome = 'written_off'
  AND result.product_id <> 'testwild'
UNION ALL
SELECT task.task_id::bigint, item.product_id, item.item_id,
       item.movement_id, movement.created_at
FROM wms.fbs_shipment_items AS item
CROSS JOIN LATERAL jsonb_array_elements_text(item.assembly_tasks) AS task(task_id)
LEFT JOIN wms.movements AS movement
  ON movement.movement_id = item.movement_id
 AND movement.product_id = item.product_id
 AND movement.movement_type = 'ship'
WHERE item.status = 'success'
  AND item.product_id <> 'testwild'
  AND NOT EXISTS (
      SELECT 1 FROM wms.fbs_shipment_task_results AS result
      WHERE result.item_id = item.item_id
  );

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM fbs_backfill_effects AS effect
        LEFT JOIN wms.movements AS movement
          ON movement.movement_id = effect.movement_id
         AND movement.created_at = effect.movement_created_at
         AND movement.product_id = effect.product_id
         AND movement.movement_type = 'ship'
        LEFT JOIN wms.movement_registry AS registry
          ON registry.movement_id = effect.movement_id
         AND registry.movement_created_at = effect.movement_created_at
        WHERE movement.movement_id IS NULL OR registry.movement_ref IS NULL
    ) THEN
        RAISE EXCEPTION 'FBS backfill: physical movement/registry missing; review WMS history';
    END IF;
    IF EXISTS (
        SELECT task_id FROM fbs_backfill_effects GROUP BY task_id
        HAVING count(DISTINCT (movement_id, movement_created_at)) > 1
    ) THEN
        RAISE EXCEPTION 'FBS backfill: several physical movements for one task; manual review required';
    END IF;
    IF EXISTS (
        SELECT 1 FROM fbs_backfill_effects AS effect
        JOIN wms.fbs_tasks AS task USING (task_id)
        WHERE task.is_shipped AND
            ROW(task.movement_id, task.movement_created_at) IS DISTINCT FROM
            ROW(effect.movement_id, effect.movement_created_at)
    ) THEN
        RAISE EXCEPTION 'FBS backfill: existing registry contradicts physical history';
    END IF;
END;
$$;

-- First receive every valid stored task, including failed/pending attempts.
INSERT INTO wms.fbs_tasks(task_id, product_id, first_item_id, received_at)
SELECT DISTINCT ON (task.task_id::bigint)
       task.task_id::bigint, item.product_id, item.item_id, item.created_at
FROM wms.fbs_shipment_items AS item
CROSS JOIN LATERAL jsonb_array_elements_text(item.assembly_tasks) AS task(task_id)
WHERE item.product_id <> 'testwild'
ORDER BY task.task_id::bigint, item.created_at, item.item_id
ON CONFLICT (task_id) DO NOTHING;

-- Task-level physical effects remain authoritative even for failed/partial items.
INSERT INTO wms.fbs_tasks(task_id, product_id, first_item_id)
SELECT DISTINCT ON (task_id) task_id, product_id, item_id
FROM fbs_backfill_effects ORDER BY task_id, item_id
ON CONFLICT (task_id) DO NOTHING;

UPDATE wms.fbs_tasks AS task
SET is_shipped = true,
    movement_id = effect.movement_id,
    movement_created_at = effect.movement_created_at,
    shipped_item_id = effect.item_id,
    shipped_at = effect.movement_created_at
FROM (
    SELECT DISTINCT ON (task_id) * FROM fbs_backfill_effects ORDER BY task_id, item_id
) AS effect
WHERE task.task_id = effect.task_id AND NOT task.is_shipped;

SELECT count(*) AS registered_tasks,
       count(*) FILTER (WHERE is_shipped) AS confirmed_shipped_tasks,
       count(*) FILTER (WHERE NOT is_shipped) AS received_without_shipment
FROM wms.fbs_tasks;
COMMIT;
