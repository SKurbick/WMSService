"""One lock protocol and read model for container trees.

Shared lock (78231, 1) freezes topology for stock writers, followed by ordered
root advisory locks. Structure/status writers take it exclusively. Ordinary stock
writers retain their scope locks. No lock is held after commit.
"""

import asyncio
from functools import wraps

from app.core.exceptions import (
    ContainerNotFoundError,
    ContainerOperationConflictError,
    ContainerOperationTimeoutError,
)

OPERATION_TIMEOUT_SECONDS = 30


def bounded_container_operation(method):
    """Cancel the entire command, including its transaction, after 30 seconds."""

    @wraps(method)
    async def bounded(*args, **kwargs):
        try:
            async with asyncio.timeout(OPERATION_TIMEOUT_SECONDS):
                return await method(*args, **kwargs)
        except TimeoutError as exc:
            raise ContainerOperationTimeoutError(
                "Операция отменена по общему времени выполнения. Повторите запрос с тем же ключом"
            ) from exc

    return bounded


async def lock_hierarchy(conn, container_ids=(), *, exclusive=False):
    if not conn.is_in_transaction():
        raise RuntimeError("Container hierarchy requires a transaction")
    await conn.execute("SET LOCAL lock_timeout='5s'; SET LOCAL statement_timeout='15s'")
    if exclusive:
        await conn.execute("SELECT pg_advisory_xact_lock(78231,1)")
        return
    await conn.execute("SELECT pg_advisory_xact_lock_shared(78231,1)")
    roots = await conn.fetch(
        """
        WITH RECURSIVE chain AS (
            SELECT container_id,parent_container_id FROM wms.containers
            WHERE container_id=ANY($1::bigint[])
            UNION
            SELECT p.container_id,p.parent_container_id FROM chain ch
            JOIN wms.containers p ON p.container_id=ch.parent_container_id
        ) SELECT container_id FROM chain WHERE parent_container_id IS NULL ORDER BY container_id
    """,
        list(container_ids),
    )
    for row in roots:
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended('wms-container-root:' || $1::text,0))",
            str(row["container_id"]),
        )


async def ancestors(conn, container_id):
    return [
        dict(row)
        for row in await conn.fetch(
            """
        WITH RECURSIVE chain AS (
            SELECT c.*, 0 AS depth, ARRAY[c.container_id] AS visited
            FROM wms.containers c WHERE container_id=$1
            UNION ALL
            SELECT p.*, chain.depth+1, chain.visited || p.container_id
            FROM chain JOIN wms.containers p ON p.container_id=chain.parent_container_id
            WHERE NOT p.container_id=ANY(chain.visited)
        ) SELECT * FROM chain ORDER BY depth
    """,
            container_id,
        )
    ]


async def subtree(conn, container_id):
    return [
        dict(row)
        for row in await conn.fetch(
            """
        WITH RECURSIVE tree AS (
            SELECT c.*, 0 AS depth, ARRAY[c.container_id] AS visited
            FROM wms.containers c WHERE container_id=$1
            UNION ALL
            SELECT c.*, tree.depth+1, tree.visited || c.container_id
            FROM tree JOIN wms.containers c ON c.parent_container_id=tree.container_id
            WHERE NOT c.container_id=ANY(tree.visited)
        ) SELECT * FROM tree ORDER BY depth,container_id
    """,
            container_id,
        )
    ]


def conflict(message, *, selected, blocker=None, reason="structure"):
    error = ContainerOperationConflictError(message)
    error.diagnostics = {
        "container_id": selected["container_id"],
        "qr_code": selected["qr_code"],
        "reason": reason,
        "blocker": None
        if blocker is None
        else {
            "container_id": blocker["container_id"],
            "qr_code": blocker["qr_code"],
            "status": blocker["status"],
        },
    }
    return error


async def check_access(conn, container_id, *, action="contents", chain=None, nodes=None):
    chain = await ancestors(conn, container_id) if chain is None else chain
    if not chain:
        raise ContainerNotFoundError(f"Контейнер с ID {container_id} не найден")
    selected = chain[0]
    if action == "move" and selected["parent_container_id"] is not None:
        raise conflict(
            f"Контейнер {selected['qr_code']} вложен в {chain[1]['qr_code']}. "
            f"Сначала снимите его с родителя. Корень: {chain[-1]['qr_code']}",
            selected=selected,
            blocker=chain[1],
            reason="nested_move",
        )
    for index, node in enumerate(chain):
        # A sealed selected container may be moved or attached/detached unchanged.
        closed = node["status"] == "sealed" and (index > 0 or action == "contents")
        if node["status"] == "blocked" or closed:
            state = "заблокирован" if node["status"] == "blocked" else "закрыт"
            raise conflict(
                f"Операция с контейнером {selected['qr_code']} запрещена: "
                f"контейнер {node['qr_code']} {state}",
                selected=selected,
                blocker=node,
                reason="ancestor_status" if index else "own_status",
            )
    if action in {"move", "structure"}:
        for node in await subtree(conn, container_id) if nodes is None else nodes:
            if node["status"] == "blocked":
                raise conflict(
                    f"Операция с контейнером {selected['qr_code']} запрещена: "
                    f"вложенный контейнер {node['qr_code']} заблокирован",
                    selected=selected,
                    blocker=node,
                    reason="descendant_status",
                )
    return selected


async def sync_status(conn, container_id):
    return await conn.fetchval(
        """
        UPDATE wms.containers c SET status=CASE WHEN
          EXISTS(SELECT 1 FROM wms.container_contents cc
                 WHERE cc.container_id=c.container_id AND cc.status='active')
          OR EXISTS(SELECT 1 FROM wms.containers ch WHERE ch.parent_container_id=c.container_id)
          THEN 'open' ELSE 'empty' END, updated_at=now()
        WHERE c.container_id=$1 AND c.status IN ('empty','open') RETURNING status
    """,
        container_id,
    )
