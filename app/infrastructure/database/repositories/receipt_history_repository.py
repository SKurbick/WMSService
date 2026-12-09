"""Read-only repository истории поступления."""

from asyncpg import Pool

from app.infrastructure.database.queries import receipt_history as queries


class ReceiptHistoryRepository:
    def __init__(self, pool: Pool):
        self.pool = pool

    async def get_document_stock(self, guid, location_code, status, limit, offset):
        async with self.pool.acquire() as c:
            async with c.transaction(isolation="repeatable_read", readonly=True):
                document = await c.fetchrow(
                    "SELECT * FROM wms.receipt_documents WHERE guid=$1", guid
                )
                exists = document is not None or await c.fetchval(
                    "SELECT EXISTS(SELECT 1 FROM wms.inventory WHERE batch_number=$1)", guid
                )
                if location_code is not None:
                    await self._require_location(c, location_code)
                args = (guid, location_code, status)
                total = await c.fetchval(
                    "SELECT count(*) FROM (" + queries.DOCUMENT_STOCK + ") s", *args
                )
                rows = await c.fetch(
                    queries.DOCUMENT_STOCK
                    + " ORDER BY i.product_id,l.location_code,i.inventory_id LIMIT $4 OFFSET $5",
                    *args,
                    limit,
                    offset,
                )
                return exists, document, total, rows

    @staticmethod
    async def _require_location(c, location_code):
        from app.core.exceptions import LocationNotFoundError

        if not await c.fetchval(
            "SELECT EXISTS(SELECT 1 FROM wms.locations WHERE location_code=$1)", location_code
        ):
            raise LocationNotFoundError(f"Локация '{location_code}' не найдена")

    async def get_zone_documents(self, location_code, status, limit, offset):
        async with self.pool.acquire() as c:
            async with c.transaction(isolation="repeatable_read", readonly=True):
                await self._require_location(c, location_code)
                total = await c.fetchval(
                    "SELECT count(*) FROM (" + queries.ZONE_DOCUMENTS + ") s", location_code, status
                )
                rows = await c.fetch(
                    queries.ZONE_DOCUMENTS + " ORDER BY guid,i.status LIMIT $3 OFFSET $4",
                    location_code,
                    status,
                    limit,
                    offset,
                )
                return total, rows

    async def get_history(self, guid: str, limit: int, offset: int):
        async with self.pool.acquire() as connection:
            async with connection.transaction(isolation="repeatable_read", readonly=True):
                snapshot = await connection.fetch(queries.GET_CURRENT_SNAPSHOT, guid)
                total = await connection.fetchval(queries.COUNT_REVISIONS, guid)
                headers = await connection.fetch(queries.GET_REVISION_HEADERS, guid, limit, offset)
                timestamp_keys = [
                    row["revision_key_at"] for row in headers if row["revision_key_at"] is not None
                ]
                fallback_ids = [
                    row["fallback_id"] for row in headers if row["fallback_id"] is not None
                ]
                items = (
                    await connection.fetch(
                        queries.GET_REVISION_ITEMS, guid, timestamp_keys, fallback_ids
                    )
                    if headers
                    else []
                )
                return snapshot, total, headers, items

    async def get_history_list(self, filters: tuple, limit: int, offset: int):
        async with self.pool.acquire() as connection:
            async with connection.transaction(isolation="repeatable_read", readonly=True):
                counts = await connection.fetchrow(queries.COUNT_RECEIPT_HISTORY_LIST, *filters)
                rows = await connection.fetch(
                    queries.GET_RECEIPT_HISTORY_LIST, *filters, limit, offset
                )
                return counts, rows
