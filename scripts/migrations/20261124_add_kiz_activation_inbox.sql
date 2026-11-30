-- Activation and optional packing only. No receive or stock adjustment.
BEGIN;
SET LOCAL lock_timeout = '10s';

CREATE TABLE wms.kiz_activation_requests (
    request_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_system varchar(100) NOT NULL,
    external_operation_id varchar(200) NOT NULL,
    request_fingerprint varchar(64) NOT NULL CHECK (request_fingerprint ~ '^[0-9a-f]{64}$'),
    request_payload jsonb NOT NULL CHECK (jsonb_typeof(request_payload) = 'object'),
    result_payload jsonb CHECK (jsonb_typeof(result_payload) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now(),
    applied_at timestamptz,
    UNIQUE (source_system, external_operation_id),
    CHECK ((result_payload IS NULL) = (applied_at IS NULL))
);

CREATE TABLE wms.kiz_activation_messages (
    message_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    raw_body bytea NOT NULL,
    transport_metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    status varchar(16) NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'applied', 'rejected')),
    request_id bigint REFERENCES wms.kiz_activation_requests(request_id),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_attempt_at timestamptz NOT NULL DEFAULT now(),
    error_code varchar(100),
    error_message text,
    result_payload jsonb,
    received_at timestamptz NOT NULL DEFAULT now(),
    processed_at timestamptz
);

CREATE INDEX idx_kiz_activation_messages_pending
ON wms.kiz_activation_messages(next_attempt_at, message_id) WHERE status = 'pending';

COMMENT ON TABLE wms.kiz_activation_requests IS
    'Idempotent external activation and optional packing of already received stock.';
COMMIT;
