-- Advance label printing does not create containers or physical movements.
BEGIN;
SET LOCAL lock_timeout = '10s';

CREATE TABLE wms.container_label_counter (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    last_number bigint NOT NULL CHECK (last_number BETWEEN 0 AND 99999999)
);

CREATE TABLE wms.container_label_batches (
    batch_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    idempotency_key varchar(200) NOT NULL UNIQUE CHECK (length(btrim(idempotency_key)) > 0),
    quantity integer NOT NULL CHECK (quantity BETWEEN 1 AND 1000),
    label_size varchar(20) NOT NULL CHECK (label_size = '58x40'),
    first_number bigint NOT NULL CHECK (first_number > 0),
    last_number bigint NOT NULL CHECK (last_number <= 99999999),
    created_at timestamptz NOT NULL DEFAULT now(),
    pdf_data bytea,
    CHECK (last_number = first_number + quantity - 1)
);

-- Registration may already have used codes from the new human-readable format.
LOCK TABLE wms.containers IN SHARE MODE;
INSERT INTO wms.container_label_counter(singleton, last_number)
SELECT true, COALESCE(max(substring(qr_code from 3)::bigint), 0)
FROM wms.containers WHERE qr_code ~ '^C-[0-9]{8}$';

COMMENT ON TABLE wms.container_label_batches IS
    'Issued label ranges and cached PDFs; no container identity until explicit registration.';
COMMIT;
