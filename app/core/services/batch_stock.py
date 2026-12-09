"""Exact loose-stock allocation. Caller owns the transaction and ledger writes."""

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class StockAllocation:
    batch_number: str | None
    quantity: Decimal


class InsufficientBatchStock(ValueError):
    pass


def allocate_stock(rows, quantity, *, whole_units=False):
    remaining = Decimal(quantity)
    allocations = []
    for row in rows:
        available = max(Decimal(row["quantity"]) - Decimal(row.get("identified", 0)), Decimal(0))
        if whole_units:
            available = available // 1
        taken = min(available, remaining)
        if taken > 0:
            allocations.append(StockAllocation(row["batch_number"], taken))
            remaining -= taken
        if not remaining:
            return allocations
    raise InsufficientBatchStock(f"Недостаточно доступной россыпи: не хватает {remaining}")


async def lock_stock(conn, product_id, location_id, *, selection="unbatched", batch_number=None):
    """Lock physical rows before counting active KIZ (assignment uses the same rows).

    No SKIP LOCKED: a concurrent writer must not make sufficient stock appear absent.
    Locks survive until the caller commits or rolls back. New receipts after this
    selection are intentionally outside its read-committed allocation.
    """
    if not conn.is_in_transaction():
        raise RuntimeError("Stock allocation requires a transaction")
    rows = await conn.fetch(
        """SELECT inventory_id,batch_number,quantity
        FROM wms.inventory
        WHERE product_id=$1 AND location_id=$2 AND status='available'
          AND container_code IS NULL AND quantity>0
          AND (CASE WHEN $3::varchar IS NOT NULL THEN batch_number=$3
                    WHEN $4::text='auto' THEN true ELSE batch_number IS NULL END)
        ORDER BY (batch_number IS NOT NULL),created_at,inventory_id FOR UPDATE""",
        product_id,
        location_id,
        batch_number,
        selection,
    )
    identified = 0
    if any(row["batch_number"] is None for row in rows):
        identified = await conn.fetchval(
            """SELECT count(*) FROM wms.kiz WHERE product_id=$1 AND location_id=$2
            AND container_id IS NULL AND lifecycle_status='active'""",
            product_id,
            location_id,
        )
    return [dict(row, identified=identified if row["batch_number"] is None else 0) for row in rows]
