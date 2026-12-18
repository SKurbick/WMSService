CREATE OR REPLACE VIEW wms.v_product_availability AS
WITH physical AS (
    SELECT product_id, SUM(quantity) AS physical_qty
    FROM wms.inventory
    WHERE status = 'available'
    GROUP BY product_id
),
reserved AS (
    SELECT
        product_id,
        SUM(reserved_qty) FILTER (WHERE external_status <> 'new') AS reserved_qty,
        COUNT(*) FILTER (WHERE external_status = 'new') AS new_assembly_task
    FROM wms.stock_reservation_orders
    WHERE is_reserved = true
    GROUP BY product_id
)
SELECT
    COALESCE(p.product_id, r.product_id) AS product_id,
    COALESCE(p.physical_qty, 0) AS physical_qty,
    COALESCE(r.reserved_qty, 0) AS reserved_qty,
    COALESCE(p.physical_qty, 0) - COALESCE(r.reserved_qty, 0) AS free_qty,
    GREATEST(COALESCE(r.reserved_qty, 0) - COALESCE(p.physical_qty, 0), 0) AS shortage_qty,
    COALESCE(r.new_assembly_task, 0) AS new_assembly_task
FROM physical p
FULL JOIN reserved r ON r.product_id = p.product_id;

COMMENT ON VIEW wms.v_product_availability IS
'Доступный физический остаток за вычетом активных мягких резервов без статуса new. Активные СЗ в new считаются отдельно в new_assembly_task.';
