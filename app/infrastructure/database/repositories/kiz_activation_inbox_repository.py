"""SQL access for activation deliveries; all business writes use the caller connection."""

import json

from app.infrastructure.database.queries import kiz_activation_inbox as queries


class KizActivationInboxRepository:
    def __init__(self, pool):
        self.pool = pool

    async def ingest(self, body, metadata):
        async with self.pool.acquire() as conn:
            return await conn.fetchval(queries.INSERT_MESSAGE, body, json.dumps(metadata))

    async def lock_message(self, conn, message_id=None):
        if message_id is None:
            return await conn.fetchrow(queries.NEXT_MESSAGE)
        return await conn.fetchrow(queries.LOCK_MESSAGE, message_id)

    async def lock_request(self, conn, data, fingerprint, payload):
        await conn.execute(
            queries.CREATE_REQUEST,
            data.source_system,
            data.external_operation_id,
            fingerprint,
            json.dumps(payload),
        )
        return await conn.fetchrow(
            queries.LOCK_REQUEST, data.source_system, data.external_operation_id
        )

    async def save_request(self, conn, request_id, result):
        await conn.execute(queries.SAVE_REQUEST, request_id, json.dumps(result))

    async def save_message(
        self,
        conn,
        message_id,
        *,
        status,
        request_id=None,
        error_code=None,
        error_message=None,
        result=None,
        delay=60,
    ):
        await conn.execute(
            queries.SAVE_MESSAGE,
            message_id,
            status,
            request_id,
            error_code,
            error_message,
            json.dumps(result) if result is not None else None,
            delay,
        )

    async def lock_container(self, conn, qr):
        await conn.execute(queries.LOCK_CONTAINER_KEY, qr)
        return await conn.fetchrow(queries.CONTAINER_BY_QR, qr)
