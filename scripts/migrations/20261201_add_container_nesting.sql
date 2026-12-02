-- Container nesting. Apply after the current container/KIZ migrations.
BEGIN;
LOCK TABLE wms.containers, wms.container_operations, wms.container_operation_items
    IN SHARE ROW EXCLUSIVE MODE;
DO $$ BEGIN
  IF EXISTS(SELECT 1 FROM wms.containers WHERE parent_container_id IS NOT NULL) THEN
    RAISE EXCEPTION 'Preflight: existing nested containers require an explicit integrity audit';
  END IF;
END $$;

ALTER TABLE wms.containers DROP CONSTRAINT chk_container_flat;
ALTER TABLE wms.container_operations DROP CONSTRAINT chk_container_operations_type;
ALTER TABLE wms.container_operations ADD CONSTRAINT chk_container_operations_type
 CHECK(operation_type IN ('fill','extract','move','unpack_all','attach','detach','detach_all','reparent','status'));

-- Historical changes only; the current tree remains in containers.parent_container_id.
CREATE TABLE wms.container_structure_events (
 event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 operation_id bigint NOT NULL REFERENCES wms.container_operations(operation_id),
 container_id bigint NOT NULL REFERENCES wms.containers(container_id),
 transaction_id bigint NOT NULL DEFAULT txid_current(),
 old_parent_container_id bigint REFERENCES wms.containers(container_id),
 new_parent_container_id bigint REFERENCES wms.containers(container_id),
 old_status varchar(20) NOT NULL,
 new_status varchar(20) NOT NULL,
 location_id bigint NOT NULL REFERENCES wms.locations(location_id),
 snapshot jsonb NOT NULL,
 reason text,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(operation_id,container_id)
);
CREATE INDEX idx_container_structure_events_history
 ON wms.container_structure_events(container_id,operation_id);
CREATE INDEX idx_container_structure_events_old_parent
 ON wms.container_structure_events(old_parent_container_id,operation_id)
 WHERE old_parent_container_id IS NOT NULL;
CREATE INDEX idx_container_structure_events_new_parent
 ON wms.container_structure_events(new_parent_container_id,operation_id)
 WHERE new_parent_container_id IS NOT NULL;
CREATE INDEX idx_container_operations_container_history
 ON wms.container_operations(container_id,operation_id);

CREATE FUNCTION wms.guard_container_structure_event() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,wms AS $$
BEGIN
 IF TG_OP<>'INSERT' THEN
   RAISE EXCEPTION USING ERRCODE='23514',MESSAGE='История контейнеров неизменяема';
 END IF;
 IF NEW.transaction_id<>txid_current() OR NOT EXISTS (
   SELECT 1 FROM wms.container_operations o
   JOIN wms.containers c ON c.container_id=NEW.container_id
   WHERE o.operation_id=NEW.operation_id AND o.result_payload IS NULL
     AND o.operation_type IN ('attach','detach','detach_all','reparent','status')
     AND c.parent_container_id IS NOT DISTINCT FROM NEW.old_parent_container_id
     AND c.status=NEW.old_status AND c.location_id=NEW.location_id
     AND NEW.snapshot @> jsonb_build_object(
       'container_id',NEW.container_id,'qr_code',c.qr_code,
       'old_parent_container_id',NEW.old_parent_container_id,
       'new_parent_container_id',NEW.new_parent_container_id,
       'old_status',NEW.old_status,'new_status',NEW.new_status,'location_id',NEW.location_id)
     AND CASE o.operation_type
       WHEN 'attach' THEN NEW.container_id=o.container_id AND NEW.old_parent_container_id IS NULL AND NEW.new_parent_container_id IS NOT NULL
       WHEN 'detach' THEN NEW.container_id=o.container_id AND NEW.old_parent_container_id IS NOT NULL AND NEW.new_parent_container_id IS NULL
       WHEN 'reparent' THEN NEW.container_id=o.container_id AND NEW.old_parent_container_id IS NOT NULL AND NEW.new_parent_container_id IS NOT NULL
       WHEN 'status' THEN NEW.container_id=o.container_id
         AND NEW.old_parent_container_id IS NOT DISTINCT FROM NEW.new_parent_container_id
         AND length(btrim(NEW.reason))>0
       WHEN 'detach_all' THEN
         (NEW.old_parent_container_id=o.container_id AND NEW.new_parent_container_id IS NULL)
         OR (NEW.container_id=o.container_id
             AND NEW.old_parent_container_id IS NOT DISTINCT FROM NEW.new_parent_container_id
             AND NOT EXISTS(SELECT 1 FROM wms.containers ch WHERE ch.parent_container_id=o.container_id))
       ELSE false END
 ) THEN
   RAISE EXCEPTION USING ERRCODE='23514',MESSAGE='Изменение структуры требует незавершённой операции';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_guard_container_structure_event BEFORE INSERT OR UPDATE OR DELETE
 ON wms.container_structure_events FOR EACH ROW EXECUTE FUNCTION wms.guard_container_structure_event();

CREATE FUNCTION wms.guard_container_parent_change() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,wms AS $$
BEGIN
 IF (TG_OP='INSERT' AND NEW.parent_container_id IS NOT NULL)
    OR (TG_OP='UPDATE' AND NEW.parent_container_id IS DISTINCT FROM OLD.parent_container_id) THEN
   IF TG_OP='INSERT' OR NOT EXISTS (
     SELECT 1 FROM wms.container_structure_events e
     JOIN wms.container_operations o USING(operation_id)
     WHERE e.transaction_id=txid_current() AND e.container_id=NEW.container_id
       AND e.old_parent_container_id IS NOT DISTINCT FROM OLD.parent_container_id
       AND e.new_parent_container_id IS NOT DISTINCT FROM NEW.parent_container_id
       AND o.result_payload IS NULL
   ) THEN
     RAISE EXCEPTION USING ERRCODE='23514',MESSAGE='Изменение родителя требует структурной операции';
   END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_guard_container_parent_change BEFORE INSERT OR UPDATE OF parent_container_id
 ON wms.containers FOR EACH ROW EXECUTE FUNCTION wms.guard_container_parent_change();

CREATE FUNCTION wms.guard_container_controlled_location() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,wms AS $$
BEGIN
 IF NEW.location_id IS DISTINCT FROM OLD.location_id AND NOT EXISTS (
   SELECT 1 FROM wms.container_operations o
   WHERE o.operation_id=NULLIF(current_setting('wms.container_move_operation_id',true),'')::bigint
     AND o.operation_type='move' AND o.container_id=NEW.container_id AND o.result_payload IS NULL
 ) THEN
   RAISE EXCEPTION USING ERRCODE='23514',MESSAGE='Смена адреса требует контролируемого перемещения контейнера';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER trg_container_controlled_location BEFORE UPDATE OF location_id ON wms.containers
 FOR EACH ROW EXECUTE FUNCTION wms.guard_container_controlled_location();

CREATE FUNCTION wms.require_valid_container_tree() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,wms AS $$
DECLARE target bigint; bad boolean;
BEGIN
 target=NEW.container_id;
 WITH RECURSIVE chain AS (
   SELECT container_id,parent_container_id,location_id,ARRAY[container_id] path,false cycle
   FROM wms.containers WHERE container_id=target
   UNION ALL
   SELECT c.container_id,c.parent_container_id,c.location_id,ch.path||c.container_id,
          c.container_id=ANY(ch.path)
   FROM chain ch JOIN wms.containers c ON c.container_id=ch.parent_container_id
   WHERE NOT ch.cycle
 ) SELECT EXISTS(SELECT 1 FROM chain WHERE cycle) INTO bad;
 IF bad OR EXISTS (
   SELECT 1 FROM wms.containers c JOIN wms.containers p ON p.container_id=c.parent_container_id
   WHERE (c.container_id=target OR p.container_id=target) AND c.location_id<>p.location_id
 ) OR EXISTS (
   SELECT 1 FROM wms.containers c WHERE c.container_id=target AND c.status='empty'
   AND (EXISTS(SELECT 1 FROM wms.containers ch WHERE ch.parent_container_id=target)
        OR EXISTS(SELECT 1 FROM wms.container_contents cc WHERE cc.container_id=target AND cc.status='active'))
 ) THEN
   RAISE EXCEPTION USING ERRCODE='23514',MESSAGE='Нарушена целостность дерева контейнеров';
 END IF;
 RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_valid_container_tree AFTER INSERT OR UPDATE
 ON wms.containers DEFERRABLE INITIALLY DEFERRED
 FOR EACH ROW EXECUTE FUNCTION wms.require_valid_container_tree();

CREATE FUNCTION wms.require_complete_container_structure() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,wms AS $$
DECLARE o wms.container_operations;
BEGIN
 SELECT * INTO o FROM wms.container_operations WHERE operation_id=NEW.operation_id;
 IF o.operation_type NOT IN ('attach','detach','detach_all','reparent','status') THEN RETURN NULL; END IF;
 IF o.result_payload IS NULL
    OR (o.result_payload->>'operation_id')::bigint IS DISTINCT FROM o.operation_id
    OR (o.result_payload->>'container_id')::bigint IS DISTINCT FROM o.container_id
    OR NOT EXISTS(SELECT 1 FROM wms.container_structure_events e WHERE e.operation_id=o.operation_id)
    OR EXISTS(SELECT 1 FROM wms.container_operation_items i WHERE i.operation_id=o.operation_id)
    OR (o.operation_type='detach_all' AND EXISTS(
          SELECT 1 FROM wms.containers ch WHERE ch.parent_container_id=o.container_id))
    OR EXISTS (
      SELECT 1 FROM wms.container_structure_events e
      JOIN wms.containers c USING(container_id)
      WHERE e.operation_id=o.operation_id
        AND (c.parent_container_id IS DISTINCT FROM e.new_parent_container_id
             OR c.location_id IS DISTINCT FROM e.location_id
             OR (o.operation_type='status' AND c.status IS DISTINCT FROM e.new_status)
             OR NOT o.result_payload->'changes' @> jsonb_build_array(e.snapshot))
    )
 THEN
   RAISE EXCEPTION USING ERRCODE='23514',MESSAGE='Структурная операция не завершена';
 END IF;
 RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER trg_complete_container_structure AFTER INSERT OR UPDATE
 ON wms.container_operations DEFERRABLE INITIALLY DEFERRED
 FOR EACH ROW EXECUTE FUNCTION wms.require_complete_container_structure();

CREATE OR REPLACE FUNCTION wms.require_complete_container_operation() RETURNS trigger
LANGUAGE plpgsql
SET search_path=pg_catalog,wms
AS $$
DECLARE
    target_operation_id bigint;
BEGIN
    target_operation_id:=COALESCE(NEW.operation_id,OLD.operation_id);
    IF EXISTS (
        SELECT 1
        FROM wms.container_operations o
        JOIN wms.containers c ON c.container_id=o.container_id
        WHERE o.operation_id=target_operation_id
          AND o.operation_type IN ('fill','extract','move','unpack_all')
          AND (
              o.result_payload IS NULL
              OR (o.result_payload->>'operation_id')::bigint IS DISTINCT FROM o.operation_id
              OR (o.result_payload->>'container_id')::bigint IS DISTINCT FROM o.container_id
              OR EXISTS (
                  SELECT 1 FROM wms.container_operation_items oi
                  WHERE oi.operation_id=o.operation_id AND oi.container_id<>o.container_id
              )
              OR (o.operation_type IN ('fill','extract') AND NOT EXISTS (
                  SELECT 1 FROM wms.container_operation_items oi
                  WHERE oi.operation_id=o.operation_id
              ))
              OR EXISTS (
                  SELECT 1 FROM wms.container_operation_items oi
                  WHERE oi.operation_id=o.operation_id
                    AND (
                        (o.operation_type='move' AND (
                            oi.movement_ref IS NULL OR oi.outgoing_movement_ref IS NOT NULL
                            OR oi.incoming_movement_ref IS NOT NULL
                        ))
                        OR (o.operation_type<>'move' AND (
                            oi.movement_ref IS NOT NULL OR oi.outgoing_movement_ref IS NULL
                            OR oi.incoming_movement_ref IS NULL
                        ))
                    )
              )
              OR EXISTS (
                  SELECT 1
                  FROM wms.container_operation_items oi
                  LEFT JOIN wms.movement_registry single_registry
                    ON single_registry.movement_ref=oi.movement_ref
                  LEFT JOIN wms.movements single_movement
                    ON single_movement.movement_id=single_registry.movement_id
                   AND single_movement.created_at=single_registry.movement_created_at
                  LEFT JOIN wms.movement_registry outgoing_registry
                    ON outgoing_registry.movement_ref=oi.outgoing_movement_ref
                  LEFT JOIN wms.movements outgoing
                    ON outgoing.movement_id=outgoing_registry.movement_id
                   AND outgoing.created_at=outgoing_registry.movement_created_at
                  LEFT JOIN wms.movement_registry incoming_registry
                    ON incoming_registry.movement_ref=oi.incoming_movement_ref
                  LEFT JOIN wms.movements incoming
                    ON incoming.movement_id=incoming_registry.movement_id
                   AND incoming.created_at=incoming_registry.movement_created_at
                  WHERE oi.operation_id=o.operation_id
                    AND (
                        (o.operation_type='move' AND (
                            single_movement.movement_type IS DISTINCT FROM 'transfer'
                            OR single_movement.product_id IS DISTINCT FROM oi.product_id
                            OR single_movement.batch_number IS DISTINCT FROM oi.batch_number
                            OR single_movement.quantity IS DISTINCT FROM oi.quantity
                            OR single_movement.container_code IS DISTINCT FROM c.qr_code
                            OR single_movement.source_type IS DISTINCT FROM 'container_operation'
                            OR single_movement.source_id IS DISTINCT FROM oi.operation_id
                            OR single_movement.source_item_id IS DISTINCT FROM oi.operation_item_id
                            OR single_movement.from_location_id IS DISTINCT FROM (
                                SELECT location_id FROM wms.locations
                                WHERE location_code=o.result_payload->>'from_location_code'
                            )
                            OR single_movement.to_location_id IS DISTINCT FROM c.location_id
                        ))
                        OR (o.operation_type<>'move' AND (
                            outgoing.movement_type IS DISTINCT FROM 'transfer'
                            OR outgoing.product_id IS DISTINCT FROM oi.product_id
                            OR outgoing.batch_number IS DISTINCT FROM oi.batch_number
                            OR outgoing.quantity IS DISTINCT FROM oi.quantity
                            OR outgoing.source_type IS DISTINCT FROM 'container_operation'
                            OR outgoing.source_id IS DISTINCT FROM oi.operation_id
                            OR outgoing.source_item_id IS DISTINCT FROM oi.operation_item_id
                            OR incoming.movement_type IS DISTINCT FROM 'transfer'
                            OR incoming.product_id IS DISTINCT FROM oi.product_id
                            OR incoming.batch_number IS DISTINCT FROM oi.batch_number
                            OR incoming.quantity IS DISTINCT FROM oi.quantity
                            OR incoming.source_type IS DISTINCT FROM 'container_operation'
                            OR incoming.source_id IS DISTINCT FROM oi.operation_id
                            OR incoming.source_item_id IS DISTINCT FROM oi.operation_item_id
                            OR (o.operation_type='fill' AND (
                                outgoing.from_location_id IS DISTINCT FROM c.location_id
                                OR outgoing.to_location_id IS NOT NULL
                                OR outgoing.container_code IS NOT NULL
                                OR incoming.from_location_id IS NOT NULL
                                OR incoming.to_location_id IS DISTINCT FROM c.location_id
                                OR incoming.container_code IS DISTINCT FROM c.qr_code
                            ))
                            OR (o.operation_type IN ('extract','unpack_all') AND (
                                outgoing.from_location_id IS DISTINCT FROM c.location_id
                                OR outgoing.to_location_id IS NOT NULL
                                OR outgoing.container_code IS DISTINCT FROM c.qr_code
                                OR incoming.from_location_id IS NOT NULL
                                OR incoming.to_location_id IS DISTINCT FROM c.location_id
                                OR incoming.container_code IS NOT NULL
                            ))
                        ))
                    )
              )
              OR (o.operation_type='move' AND (
                  c.location_id IS DISTINCT FROM (
                      SELECT location_id FROM wms.locations
                      WHERE location_code=o.result_payload->>'to_location_code'
                  )
                  OR c.status IS DISTINCT FROM o.result_payload->>'container_status'
              ))
              OR (o.operation_type='unpack_all' AND (
                  c.status IS DISTINCT FROM o.result_payload->>'container_status'
                  OR c.status NOT IN ('empty','open')
                  OR EXISTS (SELECT 1 FROM wms.container_contents cc
                             WHERE cc.container_id=c.container_id AND cc.status='active')
                  OR EXISTS (SELECT 1 FROM wms.inventory i
                             WHERE i.container_code=c.qr_code)
              ))
          )
    ) THEN
        RAISE EXCEPTION USING ERRCODE='23514',
            MESSAGE='Container operation graph must be complete at commit';
    END IF;
    RETURN NULL;
END;
$$;

COMMIT;
