"""Durable delivery inbox and business idempotency for activation messages."""

INSERT_MESSAGE = """
INSERT INTO wms.kiz_activation_messages(raw_body, transport_metadata)
VALUES ($1, $2::jsonb) RETURNING message_id
"""
LOCK_MESSAGE = "SELECT * FROM wms.kiz_activation_messages WHERE message_id=$1 FOR UPDATE"
NEXT_MESSAGE = """
SELECT * FROM wms.kiz_activation_messages
WHERE status='pending' AND next_attempt_at<=now()
ORDER BY next_attempt_at,message_id FOR UPDATE SKIP LOCKED LIMIT 1
"""
CREATE_REQUEST = """
INSERT INTO wms.kiz_activation_requests
(source_system, external_operation_id, request_fingerprint, request_payload)
VALUES ($1,$2,$3,$4::jsonb) ON CONFLICT DO NOTHING
"""
LOCK_REQUEST = """
SELECT * FROM wms.kiz_activation_requests
WHERE source_system=$1 AND external_operation_id=$2 FOR UPDATE
"""
SAVE_REQUEST = """
UPDATE wms.kiz_activation_requests SET result_payload=$2::jsonb,applied_at=now()
WHERE request_id=$1 AND result_payload IS NULL
"""
SAVE_MESSAGE = """
UPDATE wms.kiz_activation_messages
SET status=$2::varchar, request_id=$3, attempts=attempts+1,
    error_code=$4, error_message=$5, result_payload=$6::jsonb,
    next_attempt_at=now()+make_interval(secs=>$7),
    processed_at=CASE WHEN $2::varchar='pending' THEN NULL ELSE now() END
WHERE message_id=$1
"""
LOCK_CONTAINER_KEY = "SELECT pg_advisory_xact_lock(hashtextextended('activation-container:' || $1,0))"
CONTAINER_BY_QR = "SELECT * FROM wms.containers WHERE qr_code=$1 FOR UPDATE"
