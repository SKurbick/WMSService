"""SQL for persistent label batches. No containers are created here."""

GET_BATCH = """
SELECT * FROM wms.container_label_batches WHERE idempotency_key = $1
"""

IS_ISSUED = """
SELECT EXISTS (
    SELECT 1 FROM wms.container_label_batches
    WHERE $1::bigint BETWEEN first_number AND last_number
)
"""

LOCK_COUNTER = """
SELECT last_number FROM wms.container_label_counter WHERE singleton = true FOR UPDATE
"""

MAX_CONTAINER_NUMBER = """
SELECT COALESCE(max(substring(qr_code from 3)::bigint), 0)
FROM wms.containers WHERE qr_code ~ '^C-[0-9]{8}$'
"""

UPDATE_COUNTER = """
UPDATE wms.container_label_counter SET last_number = $1 WHERE singleton = true
"""

CREATE_BATCH = """
INSERT INTO wms.container_label_batches
    (idempotency_key, quantity, label_size, first_number, last_number)
VALUES ($1, $2, $3, $4, $5) RETURNING *
"""

SAVE_PDF = """
UPDATE wms.container_label_batches
SET pdf_data = COALESCE(pdf_data, $2)
WHERE batch_id = $1 RETURNING *
"""
