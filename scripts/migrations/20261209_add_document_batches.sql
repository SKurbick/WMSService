-- Apply after kit/re-sorting, receipt metadata and all container/KIZ migrations.
-- Does not assign documents to historical stock or rewrite ledger quantities.
BEGIN;
SET LOCAL lock_timeout='10s';

-- Historical snapshots stay unbatched. The receipt writer marks only new receipts,
-- so a later correction of an old document does not consume unrelated new batches.
ALTER TABLE wms.receipt_items ADD COLUMN stock_batch_number varchar(50);

ALTER TABLE wms.kit_operation_items ADD COLUMN batch_number varchar(50);
ALTER TABLE wms.re_sorting_operation_items ADD COLUMN batch_number varchar(50);
ALTER TABLE wms.re_sorting_operation_items DROP CONSTRAINT uq_re_sorting_operation_item_role;
ALTER TABLE wms.re_sorting_operation_items ADD CONSTRAINT uq_re_sorting_operation_item_batch
    UNIQUE NULLS NOT DISTINCT(operation_id,role,batch_number);

-- Exact FBS history links: bound list queries by period, details by shipment items.
CREATE INDEX idx_fbs_tasks_shipped_movement ON wms.fbs_tasks(movement_id,movement_created_at)
    WHERE is_shipped;
CREATE INDEX idx_fbs_tasks_shipped_item ON wms.fbs_tasks(shipped_item_id)
    WHERE is_shipped;
CREATE INDEX idx_fbs_task_results_written_movement
    ON wms.fbs_shipment_task_results(movement_id,movement_created_at)
    WHERE outcome='written_off' AND effect_quantity>0;

-- Current document identity/name, independent of remaining physical quantity.
-- Read from the existing receipt writers: renumbering needs no stock rewrite.
CREATE VIEW wms.receipt_documents AS
SELECT DISTINCT ON (guid) guid,document_number,supplier_name,supply_date
FROM (
    SELECT guid,document_number,supplier_name,supply_date,
           COALESCE(update_document_datetime,document_created_at,supply_date,updated_at) AS revision_at,
           2 AS source_rank,receipt_item_id AS row_id
    FROM wms.receipt_items
    UNION ALL
    SELECT guid,document_number,supplier_name,supply_date AT TIME ZONE 'Europe/Moscow',
           COALESCE(update_document_datetime,document_created_at,supply_date) AT TIME ZONE 'Europe/Moscow',
           1,id
    FROM public.supply_to_sellers_warehouse
    WHERE is_valid IS TRUE
) source
WHERE guid IS NOT NULL
ORDER BY guid,revision_at DESC NULLS LAST,source_rank DESC,row_id DESC;

-- Preserve the existing function and grants; change only its NULL comparison.
-- Fail closed if deployed function differs from the audited implementation.
DO $$
DECLARE definition text;
BEGIN
    definition := pg_get_functiondef('wms.update_inventory_from_movement()'::regprocedure);
    IF position('COALESCE(batch_number, '''') = COALESCE(NEW.batch_number, '''')' IN definition)=0 THEN
        RAISE EXCEPTION 'Unexpected inventory trigger definition: inspect before applying document batches';
    END IF;
    definition := replace(definition,
        'COALESCE(batch_number, '''') = COALESCE(NEW.batch_number, '''')',
        'batch_number IS NOT DISTINCT FROM NEW.batch_number');
    EXECUTE definition;
END $$;

COMMENT ON COLUMN wms.kit_operation_items.batch_number IS
    'Source receipt GUID for consumption; kit/component results always NULL.';
COMMENT ON COLUMN wms.re_sorting_operation_items.batch_number IS
    'Receipt GUID preserved from source SKU to target SKU; NULL for unbatched.';
COMMENT ON TABLE wms.re_sorting_operation_items IS
    'One outgoing/incoming pair per actual source batch; quantities sum to operation quantity.';
COMMIT;
