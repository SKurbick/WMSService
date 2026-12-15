"""Serialize number allocation; render and persist PDFs after allocation commits."""

from app.core.exceptions import ContainerLabelConflictError
from app.infrastructure.database.queries import container_labels as queries


class ContainerLabelRepository:
    def __init__(self, pool):
        self.pool = pool

    async def is_issued(self, number: int) -> bool:
        async with self.pool.acquire() as conn:
            return await conn.fetchval(queries.IS_ISSUED, number)

    @staticmethod
    def _check_request(batch, request):
        if batch["quantity"] != request.quantity or batch["label_size"] != request.label_size:
            raise ContainerLabelConflictError(
                "Ключ уже использован с другими параметрами печати",
                error_code="CONTAINER_LABEL_IDEMPOTENCY_CONFLICT",
            )
        return dict(batch)

    async def allocate(self, request):
        async with self.pool.acquire() as conn:
            batch = await conn.fetchrow(queries.GET_BATCH, request.idempotency_key)
            if batch:
                return self._check_request(batch, request)
            async with conn.transaction(isolation="read_committed"):
                await conn.execute("SET LOCAL lock_timeout = '10s'")
                last_number = await conn.fetchval(queries.LOCK_COUNTER)
                if last_number is None:
                    raise RuntimeError("Container label counter is not initialized")
                # Recheck after the global allocator lock: a concurrent identical
                # request may already have committed this key.
                batch = await conn.fetchrow(queries.GET_BATCH, request.idempotency_key)
                if batch:
                    return self._check_request(batch, request)
                # Short table lock also serializes with existing registration
                # writers, which accept arbitrary client-supplied QR strings.
                await conn.execute("LOCK TABLE wms.containers IN SHARE MODE")
                last_number = max(last_number, await conn.fetchval(queries.MAX_CONTAINER_NUMBER))
                end = last_number + request.quantity
                if end > 99_999_999:
                    raise ContainerLabelConflictError(
                        "Диапазон номеров C-XXXXXXXX исчерпан",
                        error_code="CONTAINER_LABEL_NUMBERS_EXHAUSTED",
                    )
                await conn.execute(queries.UPDATE_COUNTER, end)
                batch = await conn.fetchrow(
                    queries.CREATE_BATCH,
                    request.idempotency_key,
                    request.quantity,
                    request.label_size,
                    last_number + 1,
                    end,
                )
                return dict(batch)

    async def save_pdf(self, batch_id, pdf):
        async with self.pool.acquire() as conn:
            # Concurrent renders of the same batch all return the first saved PDF.
            return dict(await conn.fetchrow(queries.SAVE_PDF, batch_id, pdf))
