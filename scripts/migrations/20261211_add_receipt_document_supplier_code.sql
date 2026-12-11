-- Apply after 20261209_add_document_batches.sql, before deploying the supplier API.
-- Keep the existing columns/order and header selection; append supplier_code.
BEGIN;
SET LOCAL lock_timeout='10s';

CREATE OR REPLACE VIEW wms.receipt_documents AS
SELECT DISTINCT ON (guid) guid,document_number,supplier_name,supply_date,supplier_code
FROM (
    SELECT guid,document_number,supplier_name,supply_date,supplier_code,
           COALESCE(update_document_datetime,document_created_at,supply_date,updated_at) AS revision_at,
           2 AS source_rank,receipt_item_id AS row_id
    FROM wms.receipt_items
    UNION ALL
    SELECT guid,document_number,supplier_name,supply_date AT TIME ZONE 'Europe/Moscow',supplier_code,
           COALESCE(update_document_datetime,document_created_at,supply_date) AT TIME ZONE 'Europe/Moscow',
           1,id
    FROM public.supply_to_sellers_warehouse
    WHERE is_valid IS TRUE
) source
WHERE guid IS NOT NULL
ORDER BY guid,revision_at DESC NULLS LAST,source_rank DESC,row_id DESC;

COMMIT;
