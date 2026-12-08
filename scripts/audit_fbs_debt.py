"""Read-only FBS 2.0 audit, including durable raw messages without items.

Run with PYTHONPATH=. .venv/bin/python scripts/audit_fbs_debt.py.
Report is a snapshot of WMS evidence, not proof of what a publisher sent.
"""
import asyncio
import json
from collections import Counter, defaultdict

import asyncpg

from app.shared.config import settings


def decode(value):
    return json.loads(value) if isinstance(value, str) else value


def task_ids(value):
    value = decode(value)
    if not isinstance(value, list):
        raise ValueError("assembly_tasks is not an array")
    result = []
    for task in value:
        # Do not silently round floats or interpret bools as task IDs.
        if isinstance(task, bool) or not isinstance(task, (str, int)):
            raise ValueError("invalid task identifier")
        number = int(task)
        if not -(2**63) <= number < 2**63:
            raise ValueError("task outside bigint range")
        result.append(number)
    return result


async def audit(connection):
    async with connection.transaction(isolation="repeatable_read", readonly=True):
        incoming = defaultdict(list)
        covered = set()
        unclassified = []
        items = await connection.fetch(
            """
            SELECT i.item_id,i.product_id,i.assembly_tasks,i.status,i.error_message,
                   s.shipment_id,s.received_at,
                   EXISTS(SELECT 1 FROM wms.fbs_shipment_task_results r
                          WHERE r.item_id=i.item_id) AS has_results,
                   EXISTS(SELECT 1 FROM wms.movements m
                          WHERE m.movement_id=i.movement_id
                            AND m.product_id=i.product_id AND m.movement_type='ship') AS real_ship
            FROM wms.fbs_shipment_items i
            JOIN wms.fbs_shipments s USING(shipment_id)
            WHERE i.author='FBS 2.0' AND s.source='standard'
        """
        )
        for row in items:
            evidence = dict(row)
            try:
                tasks = task_ids(row["assembly_tasks"])
            except (TypeError, ValueError):
                unclassified.append({"item_id": row["item_id"], "error": "Invalid assembly_tasks"})
                continue
            for task in tasks:
                key = (task, row["product_id"])
                incoming[key].append(evidence)
                if row["status"] == "success" and row["real_ship"] and not row["has_results"]:
                    covered.add(key)

        raw_only = await connection.fetch(
            """
            SELECT s.shipment_id,s.received_at,s.status,s.error_message,s.raw_message
            FROM wms.fbs_shipments s
            WHERE s.source='standard'
              AND NOT EXISTS(SELECT 1 FROM wms.fbs_shipment_items i
                             WHERE i.shipment_id=s.shipment_id)
        """
        )
        for row in raw_only:
            try:
                raw = decode(row["raw_message"])
                if not isinstance(raw, list) or not raw:
                    raise ValueError("Invalid message structure")
                for index, position in enumerate(raw):
                    if not isinstance(position, dict):
                        raise ValueError("Invalid position structure")
                    if position.get("author") != "FBS 2.0":
                        continue
                    product = position.get("product_id")
                    if not isinstance(product, str) or not product:
                        raise ValueError("Missing product_id")
                    tasks = task_ids(position.get("assembly_tasks"))
                    if not tasks:
                        raise ValueError("Empty assembly_tasks")
                    evidence = {
                        k: row[k] for k in ("shipment_id", "received_at", "status", "error_message")
                    }
                    evidence.update(item_id=None, position_index=index, raw_only=True)
                    for task in tasks:
                        incoming[(task, product)].append(evidence)
            except (TypeError, ValueError) as error:
                unclassified.append({"shipment_id": row["shipment_id"], "error": str(error)})

        valid = await connection.fetch(
            """
            SELECT DISTINCT r.task_id,r.product_id
            FROM wms.fbs_shipment_task_results r JOIN wms.movements m
              ON m.movement_id=CASE WHEN r.outcome='written_off' THEN r.movement_id ELSE r.existing_movement_id END
             AND m.created_at=CASE WHEN r.outcome='written_off' THEN r.movement_created_at ELSE r.existing_movement_created_at END
             AND m.product_id=r.product_id AND m.movement_type='ship'
            WHERE r.outcome='duplicate_skipped' OR (r.outcome='written_off' AND r.effect_quantity=1)
        """
        )
        covered.update((row["task_id"], row["product_id"]) for row in valid)
        missing = sorted(set(incoming) - covered)
        return {
            "checked_at": await connection.fetchval("SELECT now()"),
            "unwritten": len(missing),
            "by_product": dict(Counter(product for _, product in missing)),
            "tasks": [
                {"task_id": task, "product_id": product, "occurrences": incoming[(task, product)]}
                for task, product in missing
            ],
            "unclassified": unclassified,
        }


async def main():
    connection = await asyncpg.connect(
        host=settings.DB_HOST,
        port=settings.DB_PORT,
        user=settings.DB_USER,
        password=settings.DB_PASSWORD,
        database=settings.DB_NAME,
        server_settings={"default_transaction_read_only": "on"},
        command_timeout=180,
    )
    try:
        print(json.dumps(await audit(connection), default=str, ensure_ascii=False, indent=2))
    finally:
        await connection.close()


if __name__ == "__main__":
    asyncio.run(main())
