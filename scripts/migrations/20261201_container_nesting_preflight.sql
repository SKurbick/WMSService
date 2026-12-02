-- Read-only preflight BEFORE the nesting migration. Run against the target DB.
BEGIN TRANSACTION READ ONLY;
SET LOCAL statement_timeout='30s';
DO $$ BEGIN
 IF to_regclass('wms.container_structure_events') IS NOT NULL THEN
   RAISE EXCEPTION 'Миграция вложенности уже применена полностью или частично';
 END IF;
 IF NOT EXISTS(SELECT 1 FROM pg_constraint WHERE conrelid='wms.containers'::regclass
                 AND conname='chk_container_flat' AND convalidated)
    OR EXISTS(SELECT 1 FROM wms.containers WHERE parent_container_id IS NOT NULL) THEN
   RAISE EXCEPTION 'Ожидалась действующая плоская модель контейнеров';
 END IF;
 IF to_regprocedure('wms.transition_kiz_container_holder(bigint,bigint,character varying)') IS NULL
    OR to_regprocedure('wms.check_kiz_holder_integrity()') IS NULL
    OR NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgrelid='wms.movements'::regclass
                      AND tgname='trg_guard_controlled_container_movement' AND tgenabled<>'D') THEN
   RAISE EXCEPTION 'Не найден действующий контролируемый протокол контейнеров и КИЗов';
 END IF;
 IF EXISTS(SELECT 1 FROM wms.containers WHERE location_id IS NULL)
    OR EXISTS(SELECT 1 FROM wms.container_operations WHERE result_payload IS NULL) THEN
   RAISE EXCEPTION 'Обнаружены незавершённые операции или контейнеры без адреса';
 END IF;
 IF EXISTS(
   SELECT 1 FROM wms.container_contents cc JOIN wms.containers c USING(container_id)
   LEFT JOIN wms.inventory i ON i.product_id=cc.product_id AND i.location_id=c.location_id
     AND i.status='available' AND i.batch_number IS NOT DISTINCT FROM cc.batch_number
     AND i.container_code=c.qr_code
   WHERE cc.status='active' AND (i.inventory_id IS NULL OR i.quantity IS DISTINCT FROM cc.quantity)
 ) OR EXISTS(
   SELECT 1 FROM wms.inventory i LEFT JOIN wms.containers c ON c.qr_code=i.container_code
   LEFT JOIN wms.container_contents cc ON cc.container_id=c.container_id
     AND cc.product_id=i.product_id AND cc.batch_number IS NOT DISTINCT FROM i.batch_number AND cc.status='active'
   WHERE i.container_code IS NOT NULL AND (c.container_id IS NULL OR i.status<>'available'
     OR i.location_id<>c.location_id OR cc.content_id IS NULL OR cc.quantity IS DISTINCT FROM i.quantity)
 ) THEN
   RAISE EXCEPTION 'Состав контейнеров расходится с остатками или адресами';
 END IF;
 IF EXISTS(SELECT 1 FROM wms.check_kiz_holder_integrity()) THEN
   RAISE EXCEPTION 'Обнаружены нарушения учёта КИЗов';
 END IF;
 IF EXISTS (
   SELECT 1 FROM unnest(ARRAY['wms.containers','wms.container_operations']) AS t(table_name)
   CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE']) AS p(permission)
   WHERE NOT has_table_privilege(current_user,t.table_name,p.permission)
 ) THEN
   RAISE EXCEPTION 'Недостаточно прав текущей роли на контейнерный протокол';
 END IF;
END $$;
COMMIT;
