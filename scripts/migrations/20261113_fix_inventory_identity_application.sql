-- Forward upgrade AFTER 20261105 Stage 2B. Do not replay historical migrations.
BEGIN;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='30s';
-- Fixed reviewed definitions only. Keep all prior objects/data on unsupported drift.
DO $$ DECLARE target record; actual record;
BEGIN
 FOR target IN SELECT * FROM (VALUES
  ('wms.apply_strict_inventory_source_adjustment(wms.movements)','c1a3bb9aca83408abfefda390cfc0a79'),
  ('wms.inventory_identity_runtime_privileges()','af2fdec77d36700f6a658263a7fc9e8c')
 ) supported(signature,fingerprint) LOOP
  SELECT p.*,l.lanname INTO actual FROM pg_proc p JOIN pg_language l ON l.oid=p.prolang
    WHERE p.oid=target.signature::regprocedure;
  IF md5(actual.prosrc)<>target.fingerprint OR actual.lanname<>'plpgsql' OR actual.prosecdef
    OR actual.proconfig IS NOT NULL OR actual.prorettype<>'void'::regtype
    OR actual.provolatile<>'v' OR actual.proparallel<>'u' THEN
   RAISE EXCEPTION USING ERRCODE='P7604',MESSAGE='Unsupported Stage 2B function contract',DETAIL=target.signature;
  END IF;
 END LOOP;
END $$;

CREATE FUNCTION wms.inventory_identity_loose_effect(p_application bigint,p_product varchar,p_location bigint)
 RETURNS numeric LANGUAGE sql STABLE AS $$
 SELECT COALESCE(sum((CASE WHEN m.to_location_id=p_location THEN m.quantity ELSE 0 END)
                  -(CASE WHEN m.from_location_id=p_location THEN m.quantity ELSE 0 END)),0)
 FROM wms.inventory_identity_movement_links l
 JOIN wms.inventory_identity_actions x USING(application_id,action_no)
 JOIN wms.inventory_applications a USING(application_id)
 JOIN wms.movement_registry r USING(movement_ref)
 JOIN wms.movements m ON m.movement_id=r.movement_id AND m.created_at=r.movement_created_at
 WHERE a.application_id=p_application AND a.status='applying' AND a.transaction_id=pg_current_xact_id()
   AND x.result IS NOT NULL AND m.product_id=p_product AND m.batch_number IS NULL AND m.container_code IS NULL
   AND m.source_type=CASE WHEN x.intent->>'kind'='kiz_transfer' THEN 'kiz_operation' ELSE 'container_operation' END
   AND m.source_id=(x.result->>'operation_id')::bigint
 $$;

CREATE OR REPLACE FUNCTION wms.apply_strict_inventory_source_adjustment(m wms.movements) RETURNS void
 LANGUAGE plpgsql AS $$
DECLARE c record; physical record; actual numeric; previous numeric; rows_left bigint; identity_doc boolean=false; allow_containers boolean=false;
 controlled_effect numeric=0; active_quantity bigint=0; controlled_rows boolean=false;
BEGIN
 SELECT x.*,i.product_id,i.location_id,a.application_id,a.freeze_id,a.freeze_epoch,
        p.can_apply,p.document_id,p.submitted_revision,t.actual_quantity AS counted_unidentified
 INTO c FROM wms.inventory_application_components x
 JOIN wms.inventory_application_preparations p ON p.preparation_id=x.preparation_id
 JOIN wms.inventory_document_items i ON i.item_id=x.item_id AND i.document_id=x.document_id
 JOIN wms.inventory_applications a ON a.preparation_id=p.preparation_id AND a.document_id=p.document_id
 JOIN wms.inventory_freezes f ON f.freeze_id=a.freeze_id
 JOIN wms.inventory_documents d ON d.document_id=a.document_id
 JOIN wms.inventory_count_attempts t ON t.attempt_id=i.latest_attempt_id AND t.document_id=i.document_id
 WHERE x.component_id=m.source_item_id AND a.document_id=m.source_id
   AND a.status='applying' AND a.transaction_id=pg_current_xact_id()
   AND a.application_id=NULLIF(current_setting('wms.inventory_application_id',true),'')::bigint
   AND f.state='ready_to_apply' AND f.epoch=a.freeze_epoch
   AND p.freeze_id=f.freeze_id AND p.freeze_epoch=f.epoch AND p.can_apply
   AND a.approved_revision=p.submitted_revision AND d.current_revision=a.approved_revision
   AND d.submitted_revision=a.approved_revision AND d.status='pending_approval'
   AND t.status='completed' AND NOT i.needs_recount AND t.started_at>=f.confirmed_at
   AND t.evidence->'freeze'=jsonb_build_object('freeze_id',f.freeze_id,'epoch',f.epoch)
   AND x.component_number=1
   AND (SELECT count(*) FROM wms.inventory_application_components other
        WHERE other.preparation_id=x.preparation_id AND other.item_id=x.item_id)=1;
 IF NOT FOUND OR m.movement_type<>'adjust' OR m.batch_number IS NOT NULL OR m.container_code IS NOT NULL
    OR m.product_id IS DISTINCT FROM c.product_id OR m.quantity<=0
    OR m.quantity IS DISTINCT FROM abs(c.adjustment_quantity)
    OR (c.adjustment_quantity<0 AND (m.from_location_id IS DISTINCT FROM c.location_id OR m.to_location_id IS NOT NULL))
    OR (c.adjustment_quantity>0 AND (m.to_location_id IS DISTINCT FROM c.location_id OR m.from_location_id IS NOT NULL))
    OR c.adjustment_quantity IS NULL OR c.adjustment_quantity=0
    OR NOT wms.inventory_application_can_write(c.freeze_id) THEN
   RAISE EXCEPTION USING ERRCODE='P7603',MESSAGE='Invalid inventory source adjustment provenance';
 END IF;
 PERFORM 1 FROM wms.inventory_location_fences
   WHERE location_id=c.location_id AND freeze_id=c.freeze_id FOR UPDATE NOWAIT;
 IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE='P7603',MESSAGE='Inventory freeze is not held'; END IF;
 -- Only a current, fully counted Stage 2B application can use the exact-loose extension.
 SELECT true,cfg.containers INTO identity_doc,allow_containers
 FROM wms.inventory_identity_config cfg
 JOIN wms.inventory_application_preparations p ON p.document_id=cfg.document_id
 JOIN wms.inventory_identity_counts n ON n.count_id=(p.evidence->'identity'->>'count_id')::bigint AND n.document_id=p.document_id
 WHERE cfg.document_id=c.document_id AND p.preparation_id=c.preparation_id
   AND n.status='completed' AND n.result->'conflicts'='[]'::jsonb
   AND n.freeze_token=jsonb_build_object('freeze_id',c.freeze_id,'epoch',c.freeze_epoch)
   AND p.evidence->'identity'->'blockers'='[]'::jsonb
   AND n.count_id=(SELECT max(count_id) FROM wms.inventory_identity_counts WHERE document_id=c.document_id);
 identity_doc=COALESCE(identity_doc,false); allow_containers=COALESCE(allow_containers,false);
 IF EXISTS(SELECT 1 FROM wms.inventory_identity_config WHERE document_id=c.document_id) AND NOT identity_doc THEN
   RAISE EXCEPTION USING ERRCODE='P7603',MESSAGE='Current final identity count required';
 END IF;
 SELECT count(*) INTO active_quantity FROM wms.kiz WHERE product_id=c.product_id AND location_id=c.location_id
   AND container_id IS NULL AND lifecycle_status='active';
 IF c.target_quantity IS DISTINCT FROM c.counted_unidentified+(CASE WHEN identity_doc THEN active_quantity ELSE 0 END) THEN
   RAISE EXCEPTION USING ERRCODE='P7603',MESSAGE='Exact loose target differs from counted unidentified plus active KIZ';
 END IF;
 IF identity_doc THEN
   controlled_effect=wms.inventory_identity_loose_effect(c.application_id,c.product_id,c.location_id);
   SELECT EXISTS(SELECT 1 FROM wms.inventory_identity_movement_links l
    JOIN wms.movement_registry r USING(movement_ref)
    JOIN wms.movements ledger ON ledger.movement_id=r.movement_id AND ledger.created_at=r.movement_created_at
    WHERE l.application_id=c.application_id AND ledger.product_id=c.product_id AND ledger.batch_number IS NULL
      AND ledger.container_code IS NULL AND c.location_id IN (ledger.from_location_id,ledger.to_location_id)) INTO controlled_rows;
 END IF;
 IF EXISTS(SELECT 1 FROM wms.inventory WHERE product_id=c.product_id AND location_id=c.location_id
      AND status='available' AND coalesce(batch_number,'')='' AND coalesce(container_code,'')=''
      AND (batch_number IS NOT NULL OR container_code IS NOT NULL)) THEN
   RAISE EXCEPTION USING ERRCODE='P7603',MESSAGE='NULL/empty inventory key ambiguity';
 END IF;
 IF NOT identity_doc AND active_quantity>0 THEN
   RAISE EXCEPTION USING ERRCODE='P7603',MESSAGE='Active KIZ cannot be adjusted by inventory pilot';
 END IF;
 IF EXISTS(SELECT 1 FROM wms.inventory WHERE product_id=c.product_id AND location_id=c.location_id
     AND status='available' AND (batch_number IS NOT NULL OR (container_code IS NOT NULL AND NOT allow_containers))) THEN
   RAISE EXCEPTION USING ERRCODE='P7603',MESSAGE='Inventory pilot cannot allocate batch/container components';
 END IF;
 SELECT inventory_id,quantity INTO physical FROM wms.inventory
  WHERE product_id=c.product_id AND location_id=c.location_id AND status='available'
    AND batch_number IS NULL AND container_code IS NULL FOR UPDATE NOWAIT;
 previous=COALESCE(physical.quantity,0);
 IF previous IS DISTINCT FROM (c.stock_evidence->>'physical_quantity')::numeric+controlled_effect
    OR (NOT controlled_rows AND physical.inventory_id IS DISTINCT FROM (c.stock_evidence->>'inventory_id')::bigint)
    OR c.target_quantity IS DISTINCT FROM previous+c.adjustment_quantity THEN
   RAISE EXCEPTION USING ERRCODE='P7603',MESSAGE='Physical component changed since preparation';
 END IF;
 IF c.adjustment_quantity<0 THEN
   IF physical.inventory_id IS NULL OR previous-active_quantity<m.quantity THEN
     RAISE EXCEPTION USING ERRCODE='P7603',MESSAGE='Missing or insufficient physical stock';
   END IF;
   UPDATE wms.inventory SET quantity=quantity-m.quantity,updated_at=clock_timestamp()
     WHERE inventory_id=physical.inventory_id AND quantity>=m.quantity RETURNING quantity INTO actual;
   IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE='P7603',MESSAGE='Inventory outgoing adjustment had no effect'; END IF;
   IF actual=0 THEN DELETE FROM wms.inventory WHERE inventory_id=physical.inventory_id; END IF;
 ELSE
   INSERT INTO wms.inventory(product_id,location_id,status,batch_number,container_code,quantity)
    VALUES(c.product_id,c.location_id,'available',NULL,NULL,m.quantity)
   ON CONFLICT(product_id,location_id,status,batch_number,container_code)
    DO UPDATE SET quantity=wms.inventory.quantity+excluded.quantity,updated_at=clock_timestamp()
   RETURNING quantity INTO actual;
 END IF;
 IF actual IS DISTINCT FROM c.target_quantity THEN
   RAISE EXCEPTION USING ERRCODE='P7603',MESSAGE='Unexpected inventory projection effect';
 END IF;
 SELECT count(*),COALESCE(sum(quantity),0) INTO rows_left,actual FROM wms.inventory
  WHERE product_id=c.product_id AND location_id=c.location_id AND status='available'
    AND batch_number IS NULL AND container_code IS NULL;
 IF actual IS DISTINCT FROM c.target_quantity OR rows_left<>(CASE WHEN c.target_quantity=0 THEN 0 ELSE 1 END) THEN
   RAISE EXCEPTION USING ERRCODE='P7603',MESSAGE='Final inventory projection effect differs from target';
 END IF;
END $$;

CREATE OR REPLACE FUNCTION wms.inventory_identity_runtime_privileges() RETURNS void LANGUAGE plpgsql AS $$
DECLARE entry jsonb; role_name text; spec record; seq text; privilege text; signature text; roster jsonb;
BEGIN
 BEGIN
  roster=NULLIF(current_setting('wms.inventory_runtime_roles',true),'')::jsonb;
 EXCEPTION WHEN invalid_text_representation THEN
  RAISE EXCEPTION USING ERRCODE='P7605',MESSAGE='Runtime roster must be valid JSON';
 END;
 IF roster IS NULL OR jsonb_typeof(roster)<>'array' THEN
  RAISE EXCEPTION USING ERRCODE='P7605',MESSAGE='Explicit nonempty runtime role array required'; END IF;
 IF jsonb_array_length(roster)=0 THEN
  RAISE EXCEPTION USING ERRCODE='P7605',MESSAGE='Explicit nonempty runtime role array required'; END IF;
 FOR entry IN SELECT value FROM jsonb_array_elements(roster) LOOP
  role_name=entry->>'role';
  IF role_name IS NULL OR entry->>'profile' IS NULL OR entry->>'profile' NOT IN ('writer','inventory')
    OR NOT EXISTS(SELECT 1 FROM pg_roles WHERE rolname=role_name) THEN RAISE EXCEPTION USING ERRCODE='P7605',MESSAGE='Invalid runtime role/profile'; END IF;
  IF current_setting('wms.inventory_grant_runtime_privileges',true)='on' THEN
    EXECUTE format('GRANT EXECUTE ON FUNCTION wms.inventory_identity_can_write(bigint,bigint) TO %I',role_name);
  END IF;
  IF NOT has_function_privilege(role_name,'wms.inventory_identity_can_write(bigint,bigint)','EXECUTE') THEN
    RAISE EXCEPTION 'Missing identity admission helper EXECUTE for %',role_name; END IF;
  IF entry->>'profile'<>'inventory' THEN CONTINUE; END IF;
  -- Existing controlled-writer rights are prerequisites, never silently broadened.
  FOR spec IN SELECT * FROM (VALUES
   ('wms.kiz','SELECT'),('wms.kiz_events','SELECT'),
   ('wms.kiz_operations','SELECT,INSERT,UPDATE'),('wms.kiz_operation_items','SELECT,INSERT,UPDATE'),
   ('wms.kiz_movement_links','SELECT,INSERT'),('wms.containers','SELECT,UPDATE'),
   ('wms.container_contents','SELECT,INSERT,UPDATE'),
   ('wms.container_operations','SELECT,INSERT,UPDATE'),('wms.container_operation_items','SELECT,INSERT,UPDATE')
  ) t(obj,rights) LOOP
    FOREACH privilege IN ARRAY string_to_array(spec.rights,',') LOOP
     IF NOT has_table_privilege(role_name,spec.obj,privilege) THEN
      RAISE EXCEPTION 'Missing existing controlled-writer prerequisite: % % %',role_name,spec.obj,privilege; END IF;
    END LOOP;
    IF spec.rights LIKE '%INSERT%' THEN
     FOR seq IN SELECT pg_get_serial_sequence(spec.obj,a.attname) FROM pg_attribute a
       WHERE a.attrelid=spec.obj::regclass AND a.attnum>0 AND NOT a.attisdropped LOOP
      IF seq IS NOT NULL AND NOT has_sequence_privilege(role_name,seq,'USAGE') THEN
       RAISE EXCEPTION 'Missing existing controlled sequence USAGE: % %',role_name,seq; END IF;
     END LOOP;
    END IF;
  END LOOP;
  IF NOT has_any_column_privilege(role_name,'wms.kiz','UPDATE') THEN
    RAISE EXCEPTION 'Existing KIZ locking read requires UPDATE on at least one column: %',role_name; END IF;
  FOREACH signature IN ARRAY ARRAY[
    'wms.transfer_kiz_location(bigint,bigint,character varying,bigint,bigint)',
    'wms.transition_kiz_container_holder(bigint,bigint,character varying)',
    'wms.apply_container_extract_content(bigint)',
    'wms.check_kiz_holder_integrity()',
    'wms.inventory_identity_loose_effect(bigint,character varying,bigint)'] LOOP
    IF current_setting('wms.inventory_grant_runtime_privileges',true)='on' THEN
      EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO %I',signature,role_name); END IF;
    IF NOT has_function_privilege(role_name,signature,'EXECUTE') THEN
      RAISE EXCEPTION 'Missing controlled operation EXECUTE: % %',role_name,signature; END IF;
  END LOOP;
  FOR spec IN SELECT * FROM (VALUES
   ('inventory_identity_config','SELECT,INSERT'),('inventory_identity_snapshots','SELECT,INSERT'),
   ('inventory_identity_counts','SELECT,INSERT,UPDATE'),('inventory_identity_scans','SELECT,INSERT'),
   ('inventory_identity_actions','SELECT,INSERT,UPDATE'),('inventory_identity_movement_links','SELECT,INSERT')) t(obj,rights) LOOP
    IF current_setting('wms.inventory_grant_runtime_privileges',true)='on' THEN
      EXECUTE format('GRANT %s ON wms.%I TO %I',spec.rights,spec.obj,role_name);
    END IF;
    FOR seq IN SELECT pg_get_serial_sequence('wms.'||spec.obj,a.attname)
       FROM pg_attribute a WHERE a.attrelid=('wms.'||spec.obj)::regclass AND a.attidentity<>'' LOOP
      IF current_setting('wms.inventory_grant_runtime_privileges',true)='on' THEN
        EXECUTE format('GRANT USAGE ON SEQUENCE %s TO %I',seq,role_name); END IF;
      IF NOT has_sequence_privilege(role_name,seq,'USAGE') THEN RAISE EXCEPTION 'Missing identity sequence USAGE for %',role_name; END IF;
    END LOOP;
    FOREACH privilege IN ARRAY string_to_array(spec.rights,',') LOOP
     IF NOT has_table_privilege(role_name,'wms.'||spec.obj,privilege) THEN
      RAISE EXCEPTION 'Missing Stage 2B privilege: % % %',role_name,spec.obj,privilege; END IF;
    END LOOP;
  END LOOP;
 END LOOP;
END $$;

REVOKE ALL ON FUNCTION wms.inventory_identity_loose_effect(bigint,varchar,bigint) FROM PUBLIC;
SELECT wms.inventory_identity_runtime_privileges();
COMMIT;
