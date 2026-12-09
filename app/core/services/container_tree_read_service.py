"""Read models built in a repeatable-read snapshot, without per-node queries."""

import json

from app.core.exceptions import ContainerNotFoundError, ContainerOperationConflictError
from app.core.services.container_hierarchy import (
    ancestors,
    check_access,
    subtree,
    bounded_container_operation,
)


class ContainerTreeReadService:
    def __init__(self, pool):
        self.pool = pool

    @bounded_container_operation
    async def read(self, container_id, view, *, parent_id=None, after=0, limit=100):
        async with self.pool.acquire() as conn:
            async with conn.transaction(isolation="repeatable_read", readonly=True):
                await conn.execute("SET LOCAL statement_timeout='15s'")
                chain = await ancestors(conn, container_id)
                if not chain:
                    raise ContainerNotFoundError(f"Контейнер с ID {container_id} не найден")
                selected = chain[0]
                if view == "children":
                    rows = await conn.fetch(
                        """
                        SELECT container_id,qr_code,container_type,status,location_id,parent_container_id
                        FROM wms.containers WHERE parent_container_id=$1 AND container_id>$2
                        ORDER BY container_id LIMIT $3
                    """,
                        container_id,
                        after,
                        limit + 1,
                    )
                    values = [dict(row) for row in rows[:limit]]
                    return {
                        "items": values,
                        "next_after": values[-1]["container_id"] if len(rows) > limit else None,
                    }
                if view == "history":
                    rows = await conn.fetch(
                        """
                        WITH matching_operations AS (
                          SELECT operation_id FROM wms.container_operations WHERE container_id=$1 AND operation_id>$2
                          UNION SELECT operation_id FROM wms.container_structure_events
                            WHERE operation_id>$2 AND (container_id=$1 OR old_parent_container_id=$1 OR new_parent_container_id=$1)
                        ) SELECT o.operation_id,o.operation_type,o.author,o.source_system,
                               o.external_operation_id,o.created_at,o.result_payload,
                               COALESCE((SELECT jsonb_agg(e.snapshot || jsonb_build_object('reason',e.reason)
                                                         ORDER BY e.event_id)
                                 FROM wms.container_structure_events e WHERE e.operation_id=o.operation_id
                                   AND (e.container_id=$1 OR e.old_parent_container_id=$1 OR e.new_parent_container_id=$1)),
                                 '[]'::jsonb) changes
                        FROM wms.container_operations o JOIN matching_operations m USING(operation_id)
                        ORDER BY o.operation_id LIMIT $3
                    """,
                        container_id,
                        after,
                        limit + 1,
                    )
                    values = [dict(row) for row in rows[:limit]]
                    for row in values:
                        for field in ("result_payload", "changes"):
                            if isinstance(row[field], str):
                                row[field] = json.loads(row[field])
                    return {
                        "items": values,
                        "next_after": values[-1]["operation_id"] if len(rows) > limit else None,
                    }
                if view == "parents":
                    # Ancestor exclusions and status checks happen in SQL, before pagination.
                    rows = await conn.fetch(
                        """
                        WITH RECURSIVE descendants AS (
                          SELECT container_id FROM wms.containers WHERE container_id=$1
                          UNION SELECT c.container_id FROM wms.containers c
                            JOIN descendants d ON c.parent_container_id=d.container_id
                        ), forbidden AS (
                          SELECT container_id FROM wms.containers WHERE status IN ('sealed','blocked') AND location_id=$2
                          UNION SELECT c.container_id FROM wms.containers c
                            JOIN forbidden f ON c.parent_container_id=f.container_id
                        ) SELECT c.container_id,c.qr_code,c.container_type,c.status,c.location_id,c.parent_container_id
                          FROM wms.containers c WHERE c.location_id=$2 AND c.container_id>$3
                          AND c.container_id NOT IN (SELECT container_id FROM descendants)
                          AND c.container_id NOT IN (SELECT container_id FROM forbidden)
                          ORDER BY c.container_id LIMIT $4
                    """,
                        container_id,
                        selected["location_id"],
                        after,
                        limit + 1,
                    )
                    values = [dict(row) for row in rows[:limit]]
                    return {
                        "items": values,
                        "next_after": values[-1]["container_id"] if len(rows) > limit else None,
                    }
                nodes = await subtree(conn, container_id)
                if view == "availability":
                    actions = {}
                    for operation, mode in (
                        ("fill", "contents"),
                        ("extract", "contents"),
                        ("unpack_all", "contents"),
                        ("move", "move"),
                        ("detach", "structure"),
                        ("attach", "structure"),
                        ("reparent", "structure"),
                        ("detach_all", "contents"),
                    ):
                        try:
                            await check_access(
                                conn, container_id, action=mode, chain=chain, nodes=nodes
                            )
                            if (
                                operation in {"extract", "unpack_all"}
                                and selected["status"] != "open"
                            ):
                                raise ContainerOperationConflictError(
                                    "Операция доступна только для открытого контейнера"
                                )
                            if (
                                operation == "attach"
                                and selected["parent_container_id"] is not None
                            ):
                                raise ContainerOperationConflictError(
                                    "Для вложения сначала снимите контейнер с родителя"
                                )
                            if (
                                operation in {"detach", "reparent"}
                                and selected["parent_container_id"] is None
                            ):
                                raise ContainerOperationConflictError("Контейнер не имеет родителя")
                            if operation == "detach_all":
                                await check_access(
                                    conn, container_id, action="structure", chain=chain, nodes=nodes
                                )
                            if parent_id is not None and operation in {"attach", "reparent"}:
                                parent = await check_access(conn, parent_id)
                                if parent_id in {node["container_id"] for node in nodes}:
                                    raise ContainerOperationConflictError(
                                        "Нельзя вложить контейнер в себя или потомка"
                                    )
                                if parent["location_id"] != selected["location_id"]:
                                    raise ContainerOperationConflictError(
                                        "Контейнеры находятся на разных адресах"
                                    )
                            actions[operation] = {"allowed": True}
                        except ContainerOperationConflictError as exc:
                            actions[operation] = {
                                "allowed": False,
                                "detail": str(exc),
                                "diagnostics": getattr(exc, "diagnostics", None),
                            }
                    status_transitions = []
                    occupied = await conn.fetchval(
                        """
                        SELECT EXISTS(SELECT 1 FROM wms.container_contents WHERE container_id=$1 AND status='active')
                        OR EXISTS(SELECT 1 FROM wms.containers WHERE parent_container_id=$1)
                    """,
                        container_id,
                    )
                    for target in ("empty", "open", "sealed", "blocked"):
                        try:
                            if len(chain) > 1:
                                await check_access(conn, chain[1]["container_id"])
                            if target in {"empty", "open"} and (target == "open") != occupied:
                                raise ContainerOperationConflictError(
                                    "Статус не соответствует содержимому контейнера"
                                )
                            status_transitions.append({"status": target, "allowed": True})
                        except ContainerOperationConflictError as exc:
                            status_transitions.append(
                                {
                                    "status": target,
                                    "allowed": False,
                                    "detail": str(exc),
                                    "diagnostics": getattr(exc, "diagnostics", None),
                                }
                            )
                    return {
                        "container_id": container_id,
                        "parent_container_id": selected["parent_container_id"],
                        "root_container_id": chain[-1]["container_id"],
                        "target_parent_id": parent_id,
                        "actions": actions,
                        "status_transitions": status_transitions,
                        "notice": "Доступность не резервирует операцию; POST повторяет проверки",
                    }
                ids = (
                    [row["container_id"] for row in nodes] if view == "summary" else [container_id]
                )
                if view in {"contents", "summary"}:
                    rows = await conn.fetch(
                        """
                        SELECT cc.content_id,cc.container_id,c.qr_code,cc.product_id,p.name AS product_name,
                               cc.batch_number,cc.quantity,
                               (SELECT d.document_number FROM wms.receipt_documents d WHERE d.guid=cc.batch_number) AS document_number,
                               COALESCE(k.codes,ARRAY[]::varchar[]) AS kiz_codes
                        FROM wms.container_contents cc JOIN wms.containers c USING(container_id)
                        LEFT JOIN public.products p ON p.id=cc.product_id
                        LEFT JOIN LATERAL (SELECT array_agg(kiz_code ORDER BY kiz_code) codes
                          FROM wms.kiz WHERE container_id=cc.container_id AND product_id=cc.product_id
                          AND lifecycle_status='active' AND cc.batch_number IS NULL) k ON true
                        WHERE cc.container_id=ANY($1::bigint[]) AND cc.status='active'
                        ORDER BY cc.container_id,cc.product_id,cc.batch_number NULLS FIRST
                    """,
                        ids,
                    )
                    values = [dict(row) for row in rows]
                    totals = {}
                    for row in values:
                        key = (row["product_id"], row["batch_number"])
                        total = totals.setdefault(
                            key,
                            {
                                "product_id": row["product_id"],
                                "batch_number": row["batch_number"],
                                "document_number": row["document_number"],
                                "quantity": 0,
                                "identified_quantity": 0,
                            },
                        )
                        total["quantity"] += row["quantity"]
                        total["identified_quantity"] += len(row["kiz_codes"])
                    for row in values:
                        row["identified_quantity"] = len(row["kiz_codes"])
                        row["unidentified_quantity"] = str(
                            row["quantity"] - row["identified_quantity"]
                        )
                        row["quantity"] = str(row["quantity"])
                    for row in totals.values():
                        row["quantity"] = str(row["quantity"])
                    return {
                        "container_id": container_id,
                        "include_descendants": view == "summary",
                        "items": values,
                        "totals": list(totals.values()),
                    }
                # Tree nodes have the same parent/children vocabulary as addresses.
                by_id = {}
                for row in nodes:
                    by_id[row["container_id"]] = {
                        key: row[key]
                        for key in (
                            "container_id",
                            "qr_code",
                            "container_type",
                            "status",
                            "location_id",
                            "parent_container_id",
                        )
                    }
                    by_id[row["container_id"]]["children"] = []
                for row in nodes[1:]:
                    by_id[row["parent_container_id"]]["children"].append(by_id[row["container_id"]])
                return {
                    "root_container_id": chain[-1]["container_id"],
                    "root_qr_code": chain[-1]["qr_code"],
                    "ancestors": [
                        {
                            "container_id": row["container_id"],
                            "qr_code": row["qr_code"],
                            "status": row["status"],
                        }
                        for row in chain[1:]
                    ],
                    "node_count": len(nodes),
                    "tree": by_id[container_id],
                }

    @bounded_container_operation
    async def browse(self, location_id, *, roots_only=True, after=0, limit=100):
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT container_id,qr_code,container_type,status,location_id,parent_container_id
                FROM wms.containers WHERE location_id=$1 AND container_id>$2
                AND (NOT $3::boolean OR parent_container_id IS NULL)
                ORDER BY container_id LIMIT $4
            """,
                location_id,
                after,
                roots_only,
                limit + 1,
            )
        values = [dict(row) for row in rows[:limit]]
        return {
            "items": values,
            "next_after": values[-1]["container_id"] if len(rows) > limit else None,
        }
