-- Additive schema only. Backfill history before starting registry-based writers.
BEGIN;
SET LOCAL lock_timeout = '10s';

CREATE TABLE wms.fbs_tasks (
    task_id bigint PRIMARY KEY,
    product_id varchar NOT NULL,
    first_item_id integer REFERENCES wms.fbs_shipment_items(item_id) ON DELETE RESTRICT,
    received_at timestamptz NOT NULL DEFAULT now(),
    is_shipped boolean NOT NULL DEFAULT false,
    movement_id bigint,
    movement_created_at timestamptz,
    shipped_item_id integer REFERENCES wms.fbs_shipment_items(item_id) ON DELETE RESTRICT,
    shipped_at timestamptz,
    CONSTRAINT fk_fbs_tasks_movement FOREIGN KEY (movement_id, movement_created_at)
        REFERENCES wms.movement_registry(movement_id, movement_created_at)
        ON UPDATE RESTRICT ON DELETE RESTRICT,
    CONSTRAINT chk_fbs_tasks_shipment CHECK (
        (NOT is_shipped AND movement_id IS NULL
            AND movement_created_at IS NULL AND shipped_at IS NULL AND shipped_item_id IS NULL)
        OR (is_shipped AND movement_id IS NOT NULL
            AND movement_created_at IS NOT NULL AND shipped_at IS NOT NULL
            AND shipped_item_id IS NOT NULL)
    )
);

COMMENT ON TABLE wms.fbs_tasks IS
    'Global FBS task registry. Receiving a task does not confirm physical shipment.';

COMMIT;
