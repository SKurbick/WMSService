"""Idempotent topology/status changes; no inventory or movement writes."""

import json

from app.core.container_operation_idempotency import ContainerOperationDisposition
from app.core.schemas.container_structure import ContainerStructureResponse
from app.core.services.container_hierarchy import (
    ancestors,
    check_access,
    conflict,
    lock_hierarchy,
    subtree,
    sync_status,
    bounded_container_operation,
)


class ContainerStructureService:
    def __init__(self, repository, idempotency):
        self.repository = repository
        self.idempotency = idempotency

    @bounded_container_operation
    async def execute(self, action, data):
        async with self.repository.pool.acquire() as conn:
            async with conn.transaction():
                await lock_hierarchy(conn, exclusive=True)
                intent = data.model_dump(
                    exclude={"source_system", "external_operation_id", "author"}
                )
                intent["operation_type"] = action
                acquired = await self.idempotency.acquire(conn, data=data, intent=intent)
                if acquired.disposition is ContainerOperationDisposition.REPLAY:
                    return ContainerStructureResponse.model_validate(
                        acquired.operation["result_payload"]
                    )
                operation_id = acquired.operation["operation_id"]
                chain = await ancestors(conn, data.container_id)
                if not chain:
                    # Keep the same Russian 404 as other container services.
                    await check_access(conn, data.container_id)
                selected = chain[0]
                changes = []
                if action == "status":
                    # Explicit status changes may clear the selected blocker, never ancestors.
                    if len(chain) > 1:
                        await check_access(conn, chain[1]["container_id"])
                    occupied = await conn.fetchval(
                        """
                        SELECT EXISTS(SELECT 1 FROM wms.container_contents WHERE container_id=$1 AND status='active')
                        OR EXISTS(SELECT 1 FROM wms.containers WHERE parent_container_id=$1)
                    """,
                        data.container_id,
                    )
                    if data.status in {"empty", "open"} and (data.status == "open") != occupied:
                        raise conflict(
                            "Статус не соответствует содержимому: используйте open при наличии товара "
                            "или вложенных контейнеров, empty — при их отсутствии",
                            selected=selected,
                            reason="incompatible_status",
                        )
                    changes.append(
                        await self._event(
                            conn,
                            operation_id,
                            selected,
                            selected["parent_container_id"],
                            new_status=data.status,
                            reason=data.reason,
                        )
                    )
                    await conn.execute(
                        "UPDATE wms.containers SET status=$2,updated_at=now() WHERE container_id=$1",
                        data.container_id,
                        data.status,
                    )
                else:
                    if action == "detach_all":
                        await check_access(conn, data.container_id)
                        await check_access(conn, data.container_id, action="structure")
                        children = await conn.fetch(
                            "SELECT container_id FROM wms.containers WHERE parent_container_id=$1 ORDER BY container_id",
                            data.container_id,
                        )
                        # Save an explicit no-op event too: repeat must not detach future children.
                        if not children:
                            changes.append(
                                await self._event(
                                    conn, operation_id, selected, selected["parent_container_id"]
                                )
                            )
                        for child in children:
                            node = await check_access(
                                conn, child["container_id"], action="structure"
                            )
                            changes.append(
                                await self._change_parent(conn, operation_id, node, None)
                            )
                    else:
                        await check_access(conn, data.container_id, action="structure")
                        current = selected["parent_container_id"]
                        expected = (
                            None
                            if action == "attach"
                            else (
                                data.old_parent_container_id
                                if action == "reparent"
                                else data.parent_container_id
                            )
                        )
                        if current != expected:
                            raise conflict(
                                "Непосредственный родитель изменился. Обновите карточку контейнера",
                                selected=selected,
                                reason="parent_changed",
                            )
                        parent_id = (
                            (
                                data.new_parent_container_id
                                if action == "reparent"
                                else data.parent_container_id
                            )
                            if action != "detach"
                            else None
                        )
                        if parent_id is not None:
                            parent = await check_access(conn, parent_id)
                            descendants = {
                                row["container_id"]
                                for row in await subtree(conn, data.container_id)
                            }
                            if parent_id in descendants:
                                raise conflict(
                                    "Нельзя вложить контейнер в себя или своего потомка",
                                    selected=selected,
                                    blocker=parent,
                                    reason="cycle",
                                )
                            if parent["location_id"] != selected["location_id"]:
                                raise conflict(
                                    "Для вложения контейнеры должны находиться на одном адресе",
                                    selected=selected,
                                    blocker=parent,
                                    reason="different_location",
                                )
                        changes.append(
                            await self._change_parent(conn, operation_id, selected, parent_id)
                        )
                location_code = await conn.fetchval(
                    "SELECT location_code FROM wms.locations WHERE location_id=$1",
                    selected["location_id"],
                )
                response = ContainerStructureResponse(
                    operation_id=operation_id,
                    operation_type=action,
                    source_system=data.source_system,
                    external_operation_id=data.external_operation_id,
                    container_id=data.container_id,
                    container_qr_code=selected["qr_code"],
                    location_id=selected["location_id"],
                    location_code=location_code,
                    changes=changes,
                    updated_at=await conn.fetchval(
                        "SELECT updated_at FROM wms.containers WHERE container_id=$1",
                        data.container_id,
                    ),
                )
                await self.idempotency.store_result(
                    conn, operation_id=operation_id, payload=response.model_dump(mode="json")
                )
                return response

    async def _change_parent(self, conn, operation_id, node, parent_id):
        change = await self._event(conn, operation_id, node, parent_id)
        if parent_id is not None:
            # Empty parent becomes open before the child is attached.
            await conn.execute(
                "UPDATE wms.containers SET status='open',updated_at=now() WHERE container_id=$1 AND status='empty'",
                parent_id,
            )
        await conn.execute(
            "UPDATE wms.containers SET parent_container_id=$2,updated_at=now() WHERE container_id=$1",
            node["container_id"],
            parent_id,
        )
        if node["parent_container_id"] is not None:
            await sync_status(conn, node["parent_container_id"])
        return change

    async def _event(self, conn, operation_id, node, parent_id, *, new_status=None, reason=None):
        ids = [value for value in (node["parent_container_id"], parent_id) if value is not None]
        parents = {
            row["container_id"]: row["qr_code"]
            for row in await conn.fetch(
                "SELECT container_id,qr_code FROM wms.containers WHERE container_id=ANY($1::bigint[])",
                ids,
            )
        }
        snapshot = {
            "container_id": node["container_id"],
            "qr_code": node["qr_code"],
            "old_parent_container_id": node["parent_container_id"],
            "new_parent_container_id": parent_id,
            "old_parent_qr_code": parents.get(node["parent_container_id"]),
            "new_parent_qr_code": parents.get(parent_id),
            "old_status": node["status"],
            "new_status": new_status or node["status"],
            "location_id": node["location_id"],
        }
        await conn.execute(
            """
            INSERT INTO wms.container_structure_events(operation_id,container_id,old_parent_container_id,
              new_parent_container_id,old_status,new_status,location_id,snapshot,reason)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9)
        """,
            operation_id,
            node["container_id"],
            node["parent_container_id"],
            parent_id,
            node["status"],
            new_status or node["status"],
            node["location_id"],
            json.dumps(snapshot),
            reason,
        )
        return snapshot
