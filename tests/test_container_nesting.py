"""Real PostgreSQL/API acceptance tests: tree changes and stock stay atomic."""

import asyncio
import json
from pathlib import Path
from time import perf_counter

import asyncpg
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.v1.dependencies import get_db_pool
from app.api.v1.router import api_router
from app.middleware.error_handler import add_exception_handlers


@pytest.fixture
async def setup(kiz_pool):
    app = FastAPI()
    app.include_router(api_router, prefix="/api")
    app.dependency_overrides[get_db_pool] = lambda: kiz_pool
    add_exception_handlers(app)
    async with kiz_pool.acquire() as conn:
        await conn.execute("INSERT INTO public.products(id,name) VALUES('tree-sku','Товар дерева')")
        warehouse = await conn.fetchval(
            "INSERT INTO wms.locations(name,level) VALUES('TREE-W',0) RETURNING location_id"
        )
        source = dict(
            await conn.fetchrow(
                "INSERT INTO wms.locations(name,parent_location_id,level) VALUES('TREE-S',$1,1) RETURNING location_id,location_code",
                warehouse,
            )
        )
        dest = dict(
            await conn.fetchrow(
                "INSERT INTO wms.locations(name,parent_location_id,level) VALUES('TREE-D',$1,1) RETURNING location_id,location_code",
                warehouse,
            )
        )
        await conn.execute(
            "INSERT INTO wms.inventory(product_id,location_id,quantity,status) VALUES('tree-sku',$1,200,'available')",
            source["location_id"],
        )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, kiz_pool, source, dest


def command(container_id, key, **extra):
    return {
        "container_id": container_id,
        "source_system": "nesting-tests",
        "external_operation_id": key,
        "author": "оператор",
        **extra,
    }


async def post(client, action, payload, expected=201):
    result = await client.post(f"/api/container-operations/{action}", json=payload)
    assert result.status_code == expected, result.text
    return result.json()


async def register(client, source, qr, kind="box"):
    result = await client.post(
        "/api/containers/register",
        json={
            "qr_code": qr,
            "container_type": kind,
            "location_code": source["location_code"],
            "contents": [],
        },
    )
    assert result.status_code == 201, result.text
    # Resolve IDs for subsequent writes through GET, as the scanner frontend does.
    card = await client.get(f"/api/containers/{qr}")
    assert card.status_code == 200, card.text
    return card.json()["container_id"]


async def read(client, container_id, view, **params):
    response = await client.get(f"/api/container-trees/{container_id}/{view}", params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def fill(client, container_id, key, qty="2", codes=None):
    return await post(
        client,
        "fill",
        command(
            container_id,
            key,
            items=[
                {
                    "external_line_id": "1",
                    "product_id": "tree-sku",
                    "quantity": qty,
                    "kiz_codes": codes or [],
                }
            ],
        ),
    )


async def test_nested_stock_kiz_move_unpack_and_detach_flow(setup):
    client, pool, source, dest = setup
    root = await register(client, source, "TREE-P", "pallet")
    child = await register(client, source, "TREE-B")
    grandchild = await register(client, source, "TREE-C", "trolley")
    result = await client.post(
        "/api/kiz/assign",
        json={
            "kiz_code": "TREE-KIZ",
            "product_id": "tree-sku",
            "location_code": source["location_code"],
            "author": "оператор",
            "metadata": {},
        },
    )
    assert result.status_code == 201, result.text
    await post(client, "attach", command(child, "attach-child", parent_container_id=root))
    await post(
        client, "attach", command(grandchild, "attach-grandchild", parent_container_id=child)
    )
    root_card = (await client.get("/api/containers/TREE-P")).json()
    loose = await client.get(f"/api/inventory/location/{root_card['location_id']}/loose")
    assert loose.status_code == 200, loose.text
    sku = loose.json()[0]["product_id"]
    await post(
        client,
        "fill",
        command(
            root_card["container_id"],
            "fill-root",
            items=[
                {"external_line_id": "1", "product_id": sku, "quantity": "3", "batch_number": None}
            ],
        ),
    )
    await fill(client, child, "fill-child", "4", ["TREE-KIZ"])
    await fill(client, grandchild, "fill-grandchild", "2")
    summary = await read(client, root, "summary")
    assert summary["totals"] == [
        {
            "product_id": "tree-sku",
            "batch_number": None,
            "document_number": None,
            "quantity": "9.00",
            "identified_quantity": 1,
        }
    ]
    assert (await read(client, child, "contents"))["items"][0]["kiz_codes"] == ["TREE-KIZ"]
    tree = await read(client, grandchild, "tree")
    assert tree["root_container_id"] == root and tree["tree"]["parent_container_id"] == child
    direct = (await read(client, grandchild, "contents"))["items"][0]
    await post(
        client,
        "extract",
        command(
            direct["container_id"],
            "extract-from-get",
            items=[
                {
                    "external_line_id": "1",
                    "product_id": direct["product_id"],
                    "batch_number": direct["batch_number"],
                    "quantity": "1",
                    "kiz_codes": [],
                }
            ],
        ),
    )
    await post(
        client, "move", command(child, "bad-move", to_location_code=dest["location_code"]), 409
    )
    move_payload = command(root, "move-tree", to_location_code=dest["location_code"])
    moved = await post(client, "move", move_payload)
    assert len(moved["moved_containers"]) == 2
    assert await post(client, "move", move_payload) == moved
    async with pool.acquire() as conn:
        assert (
            await conn.fetchval(
                "SELECT count(*) FROM wms.containers WHERE location_id=$1", dest["location_id"]
            )
            == 3
        )
        assert (
            await conn.fetchval(
                "SELECT sum(quantity) FROM wms.inventory WHERE container_code IS NOT NULL AND location_id=$1",
                dest["location_id"],
            )
            == 8
        )
        assert (
            await conn.fetchval("SELECT container_id FROM wms.kiz WHERE kiz_code='TREE-KIZ'")
            == child
        )
        assert await conn.fetchval("SELECT count(*) FROM wms.check_kiz_holder_integrity()") == 0
    unpack = await post(client, "unpack-all", command(root, "unpack-root"))
    assert unpack["container_status"] == "open" and unpack["items"][0]["quantity"] == "3.00"
    assert len((await read(client, root, "tree"))["tree"]["children"]) == 1
    assert (await read(client, child, "contents"))["items"][0]["quantity"] == "4.00"
    detached = await post(client, "detach-all", command(root, "detach-children"))
    assert detached["changes"][0]["container_id"] == child
    assert (await read(client, grandchild, "tree"))["root_container_id"] == child
    await post(client, "attach", command(child, "reattach", parent_container_id=root))
    assert await post(client, "detach-all", command(root, "detach-children")) == detached
    assert (await read(client, child, "tree"))["root_container_id"] == root


async def test_whole_command_timeout_rolls_back_move(setup, monkeypatch):
    client, pool, source, dest = setup
    node = await register(client, source, "TIMEOUT")
    await fill(client, node, "timeout-setup")
    from app.core.services import container_hierarchy
    from app.core.services.container_move_service import ContainerMoveService

    async def pause(self, name):
        if name == "after_location_update":
            await asyncio.sleep(10)

    monkeypatch.setattr(ContainerMoveService, "_checkpoint", pause)
    monkeypatch.setattr(container_hierarchy, "OPERATION_TIMEOUT_SECONDS", 1)
    rejected = await post(
        client, "move", command(node, "timeout", to_location_code=dest["location_code"]), 409
    )
    assert "времени" in rejected["detail"]
    async with pool.acquire() as conn:
        assert (
            await conn.fetchval(
                "SELECT location_id FROM wms.containers WHERE container_id=$1", node
            )
            == source["location_id"]
        )
        assert not await conn.fetchval(
            "SELECT EXISTS(SELECT 1 FROM wms.container_operations WHERE operation_type='move')"
        )


async def test_structure_replay_cycle_parents_history_and_reparent(setup):
    client, pool, source, dest = setup
    a, b, c = [await register(client, source, f"STRUCT-{key}") for key in "ABC"]
    candidates = await read(client, b, "parents", limit=1)
    assert candidates["items"][0]["container_id"] == a
    request = command(b, "attach", parent_container_id=candidates["items"][0]["container_id"])
    attached = await post(client, "attach", request)
    assert (await read(client, a, "tree"))["tree"]["status"] == "open"
    await post(client, "attach", command(a, "cycle", parent_container_id=b), 409)
    changed = await post(
        client,
        "reparent",
        command(b, "reparent", old_parent_container_id=a, new_parent_container_id=c),
    )
    assert changed["changes"][0]["old_parent_qr_code"] == "STRUCT-A"
    assert (await read(client, a, "tree"))["tree"]["status"] == "empty"
    assert await post(client, "attach", request) == attached
    await post(client, "detach", command(b, "stale-parent", parent_container_id=a), 409)
    await post(
        client,
        "reparent",
        command(b, "bad-new-parent", old_parent_container_id=c, new_parent_container_id=b),
        409,
    )
    assert (await read(client, b, "tree"))["tree"]["parent_container_id"] == c
    history = await read(client, b, "history", limit=1)
    assert history["items"][0]["changes"][0]["new_parent_qr_code"] == "STRUCT-A"
    assert history["next_after"] is not None
    second = await read(client, b, "history", after=history["next_after"])
    assert second["items"][0]["operation_type"] == "reparent"
    await post(client, "attach", {**request, "parent_container_id": c}, 409)


async def test_status_ancestor_branch_restrictions_and_explicit_unblock(setup):
    client, pool, source, dest = setup
    root, a, b = [await register(client, source, f"STATUS-{key}") for key in "PAB"]
    for node in (a, b):
        await post(client, "attach", command(node, f"attach-{node}", parent_container_id=root))
    await post(client, "status", command(a, "block-a", status="blocked", reason="Проверка товара"))
    refused = await post(client, "detach-all", command(root, "blocked-detach-all"), 409)
    assert refused["diagnostics"]["container_id"] == root
    assert refused["diagnostics"]["blocker"]["container_id"] == a
    await fill(client, b, "sibling-fill")
    error = await post(
        client, "move", command(root, "blocked-tree", to_location_code=dest["location_code"]), 409
    )
    assert error["diagnostics"]["blocker"]["container_id"] == a
    assert "заблокирован" in error["detail"]
    availability = await read(client, root, "availability")
    assert not availability["actions"]["move"]["allowed"]
    await post(client, "status", command(a, "unblock-a", status="empty", reason="Проверено"))
    await post(
        client, "status", command(root, "seal-root", status="sealed", reason="Готов к перемещению")
    )
    await post(
        client,
        "fill",
        command(
            b,
            "sealed-fill",
            items=[{"external_line_id": "1", "product_id": "tree-sku", "quantity": "1"}],
        ),
        409,
    )
    await post(
        client, "status", command(b, "ancestor-bypass", status="blocked", reason="Проверка"), 409
    )
    await post(client, "move", command(root, "sealed-move", to_location_code=dest["location_code"]))
    await post(client, "status", command(root, "open-root", status="open", reason="Начать разбор"))
    await post(
        client, "status", command(root, "invalid-empty", status="empty", reason="Ошибка"), 409
    )
    await post(
        client, "status", command(a, "seal-a", status="sealed", reason="Закрыть пустой короб")
    )
    await post(client, "detach", command(a, "detach-sealed", parent_container_id=root))
    invalid = await client.post("/api/container-operations/attach", json={"container_id": False})
    assert invalid.status_code == 422 and invalid.json()["detail"][0]["msg"] in {
        "Поле обязательно",
        "Некорректное значение поля",
    }


async def test_concurrent_opposite_attach_and_move_vs_fill(setup):
    client, pool, source, dest = setup
    a, b = [await register(client, source, f"RACE-{key}") for key in "AB"]
    responses = await asyncio.wait_for(
        asyncio.gather(
            client.post(
                "/api/container-operations/attach", json=command(a, "a-b", parent_container_id=b)
            ),
            client.post(
                "/api/container-operations/attach", json=command(b, "b-a", parent_container_id=a)
            ),
        ),
        timeout=10,
    )
    assert sorted(result.status_code for result in responses) == [201, 409]
    tree = await read(client, a, "tree")
    root = tree["root_container_id"]
    child = b if root == a else a
    responses = await asyncio.wait_for(
        asyncio.gather(
            client.post(
                "/api/container-operations/move",
                json=command(root, "move-race", to_location_code=dest["location_code"]),
            ),
            client.post(
                "/api/container-operations/fill",
                json=command(
                    child,
                    "fill-race",
                    items=[{"external_line_id": "1", "product_id": "tree-sku", "quantity": "1"}],
                ),
            ),
        ),
        timeout=10,
    )
    assert responses[0].status_code == 201, responses[0].text
    assert responses[1].status_code in {201, 409}, responses[1].text
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(DISTINCT location_id) FROM wms.containers") == 1
        assert (
            await conn.fetchval(
                "SELECT sum(quantity) FROM wms.inventory WHERE product_id='tree-sku'"
            )
            == 200
        )
        assert not await conn.fetchval(
            "SELECT EXISTS(SELECT 1 FROM wms.inventory i JOIN wms.containers c ON c.qr_code=i.container_code WHERE c.location_id<>i.location_id)"
        )


@pytest.mark.parametrize("topology", ["chain", "wide"])
async def test_database_guards_and_fifty_node_tree(setup, topology):
    client, pool, source, dest = setup
    nodes = [await register(client, source, f"LOAD-{index:02d}") for index in range(50)]
    async with pool.acquire() as conn:
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                "UPDATE wms.containers SET parent_container_id=$2 WHERE container_id=$1",
                nodes[1],
                nodes[0],
            )
        with pytest.raises(asyncpg.CheckViolationError):
            await conn.execute(
                "UPDATE wms.containers SET location_id=$2 WHERE container_id=$1",
                nodes[0],
                dest["location_id"],
            )
    for index, node in enumerate(nodes):
        codes = []
        if index % 5 == 0:
            codes = [f"LOAD-KIZ-{index}"]
            assigned = await client.post(
                "/api/kiz/assign",
                json={
                    "kiz_code": codes[0],
                    "product_id": "tree-sku",
                    "location_code": source["location_code"],
                    "author": "test",
                    "metadata": {},
                },
            )
            assert assigned.status_code == 201, assigned.text
        await fill(client, node, f"load-fill-{index}", "1", codes)
        if index:
            await post(
                client,
                "attach",
                command(
                    node,
                    f"load-attach-{index}",
                    parent_container_id=nodes[index - 1] if topology == "chain" else nodes[0],
                ),
            )
    start = perf_counter()
    tree = await read(client, nodes[0], "tree")
    summary = await read(client, nodes[0], "summary")
    moved = await post(
        client, "move", command(nodes[0], "load-move", to_location_code=dest["location_code"])
    )
    elapsed = perf_counter() - start
    assert tree["node_count"] == 50 and summary["totals"][0]["quantity"] == "50.00"
    if topology == "wide":
        page = await read(client, nodes[0], "children", limit=10)
        assert len(page["items"]) == 10 and page["next_after"] == nodes[10]
    assert len(moved["moved_containers"]) == 49
    assert summary["totals"][0]["identified_quantity"] == 10
    print(f"50 nodes ({topology}), 10 KIZ: tree+summary+atomic move {elapsed:.3f}s")
    async with pool.acquire() as conn:
        assert (
            await conn.fetchval(
                "SELECT count(*) FROM wms.containers WHERE location_id=$1", dest["location_id"]
            )
            == 50
        )
        assert (
            await conn.fetchval(
                "SELECT count(*) FROM wms.container_operation_items WHERE movement_ref IS NOT NULL"
            )
            == 50
        )
        assert (
            await conn.fetchval(
                "SELECT sum(quantity) FROM wms.inventory WHERE product_id='tree-sku'"
            )
            == 200
        )
        assert await conn.fetchval("SELECT count(*) FROM wms.check_kiz_holder_integrity()") == 0


async def test_failure_after_root_movement_rolls_back_every_node(setup, monkeypatch):
    client, pool, source, dest = setup
    root = await register(client, source, "ROLLBACK-P")
    child = await register(client, source, "ROLLBACK-B")
    await post(client, "attach", command(child, "attach", parent_container_id=root))
    await fill(client, root, "root-fill")
    await fill(client, child, "child-fill")
    from app.core.services.container_move_service import ContainerMoveService
    from app.core.exceptions import ContainerOperationConflictError

    original = ContainerMoveService._move_in_transaction

    async def fail_child(self, conn, data, **kwargs):
        if kwargs.get("nested"):
            raise ContainerOperationConflictError("Тестовый отказ вложенного перемещения")
        return await original(self, conn, data, **kwargs)

    monkeypatch.setattr(ContainerMoveService, "_move_in_transaction", fail_child)
    await post(
        client, "move", command(root, "rollback-tree", to_location_code=dest["location_code"]), 409
    )
    async with pool.acquire() as conn:
        assert (
            await conn.fetchval(
                "SELECT count(*) FROM wms.containers WHERE location_id=$1", source["location_id"]
            )
            == 2
        )
        assert (
            await conn.fetchval(
                "SELECT count(*) FROM wms.inventory WHERE location_id=$1", dest["location_id"]
            )
            == 0
        )
        assert not await conn.fetchval(
            "SELECT EXISTS(SELECT 1 FROM wms.container_operations WHERE operation_type='move')"
        )
        assert (
            await conn.fetchval(
                "SELECT sum(quantity) FROM wms.inventory WHERE product_id='tree-sku'"
            )
            == 200
        )


async def test_activation_queue_fills_nested_box_and_respects_ancestor(setup):
    client, pool, source, dest = setup
    from app.core.services.kiz_activation_inbox_service import KizActivationInboxService
    from app.infrastructure.database.repositories.kiz_activation_inbox_repository import (
        KizActivationInboxRepository,
    )
    import json

    async with pool.acquire() as conn:
        await conn.execute(
            (
                Path(__file__).parents[1]
                / "scripts/migrations/20261124_add_kiz_activation_inbox.sql"
            ).read_text()
        )
        await conn.execute(
            "INSERT INTO wms.kiz(kiz_code,product_id,lifecycle_status,origin_type,origin_reference,created_by) VALUES ('QUEUE-K1','tree-sku','registered','receipt_import','doc-tree','test'),('QUEUE-K2','tree-sku','registered','receipt_import','doc-tree','test')"
        )
    root = await register(client, source, "QUEUE-P")
    child = await register(client, source, "QUEUE-B")
    await post(client, "attach", command(child, "queue-attach", parent_container_id=root))
    service = KizActivationInboxService(KizActivationInboxRepository(pool))
    data = {
        "external_operation_id": "nested-activation",
        "location_code": source["location_code"],
        "author": "оператор",
        "items": [{"product_id": "tree-sku", "quantity": 1, "kiz_codes": ["QUEUE-K1"]}],
        "containers": [{"qr_code": "QUEUE-B", "kiz_codes": ["QUEUE-K1"]}],
    }
    message_id = await service.ingest(json.dumps(data).encode())
    result = await service.process_message(message_id)
    assert result["status"] == "applied", result
    assert (await read(client, child, "contents"))["items"][0]["kiz_codes"] == ["QUEUE-K1"]
    await post(client, "status", command(root, "queue-seal", status="sealed", reason="Пломба"))
    blocked = {
        **data,
        "external_operation_id": "nested-activation-blocked",
        "items": [{"product_id": "tree-sku", "quantity": 1, "kiz_codes": ["QUEUE-K2"]}],
        "containers": [{"qr_code": "QUEUE-B", "kiz_codes": ["QUEUE-K2"]}],
    }
    message_id = await service.ingest(json.dumps(blocked).encode())
    result = await service.process_message(message_id)
    assert result["status"] == "rejected", result
    async with pool.acquire() as conn:
        assert "закрыт" in await conn.fetchval(
            "SELECT error_message FROM wms.kiz_activation_messages WHERE message_id=$1", message_id
        )
        assert (
            await conn.fetchval("SELECT lifecycle_status FROM wms.kiz WHERE kiz_code='QUEUE-K2'")
            == "registered"
        )
        assert (
            await conn.fetchval(
                "SELECT sum(quantity) FROM wms.inventory WHERE product_id='tree-sku'"
            )
            == 200
        )
        assert await conn.fetchval("SELECT count(*) FROM wms.check_kiz_holder_integrity()") == 0


async def test_cross_tree_reparent_concurrency_and_status_patch(setup):
    client, pool, source, dest = setup
    a, b, c = [await register(client, source, f"REPARENT-{key}") for key in "ABC"]
    await post(client, "attach", command(c, "attach", parent_container_id=a))
    availability = await read(client, c, "availability", parent_id=b)
    assert availability["actions"]["reparent"]["allowed"]
    requests = [
        command(c, f"reparent-{key}", old_parent_container_id=a, new_parent_container_id=b)
        for key in (1, 2)
    ]
    results = await asyncio.wait_for(
        asyncio.gather(
            *[
                client.post("/api/container-operations/reparent", json=request)
                for request in requests
            ]
        ),
        timeout=10,
    )
    assert sorted(result.status_code for result in results) == [201, 409]
    patched = await client.patch(
        f"/api/containers/{b}/status",
        json={"status": "blocked", "author": "оператор", "reason": "Проверка"},
    )
    assert patched.status_code == 200, patched.text
    patched = await client.patch(
        f"/api/containers/{b}/status",
        json={"status": "open", "author": "оператор", "reason": "Проверено"},
    )
    assert patched.status_code == 200, patched.text
    history = await read(client, b, "history")
    assert sum(row["operation_type"] == "status" for row in history["items"]) == 2
    page = await client.get(
        f"/api/container-trees/location/{source['location_id']}",
        params={"roots_only": False, "limit": 2},
    )
    assert page.status_code == 200 and page.json()["next_after"] is not None
    roots = await client.get(f"/api/container-trees/location/{source['location_id']}")
    assert {row["container_id"] for row in roots.json()["items"]} == {a, b}


@pytest.mark.parametrize("mode", ["cycle", "missing_change"])
async def test_database_rejects_incomplete_or_cyclic_structure_at_commit(setup, mode):
    client, pool, source, _ = setup
    a = await register(client, source, "DB-A")
    b = await register(client, source, "DB-B")
    await fill(client, a, "db-fill-a")
    await fill(client, b, "db-fill-b")
    pairs = [(a, b, "DB-A", "DB-B")]
    if mode == "cycle":
        pairs.append((b, a, "DB-B", "DB-A"))
    async with pool.acquire() as conn:
        with pytest.raises(asyncpg.CheckViolationError):
            async with conn.transaction():
                for node, parent, qr, parent_qr in pairs:
                    operation_id = await conn.fetchval(
                        """
                        INSERT INTO wms.container_operations(operation_type,container_id,source_system,
                          external_operation_id,request_fingerprint,author)
                        VALUES('attach',$1,'db-guard',$2,repeat('0',64),'test') RETURNING operation_id
                    """,
                        node,
                        f"db-{node}",
                    )
                    snapshot = {
                        "container_id": node,
                        "qr_code": qr,
                        "old_parent_container_id": None,
                        "new_parent_container_id": parent,
                        "old_parent_qr_code": None,
                        "new_parent_qr_code": parent_qr,
                        "old_status": "open",
                        "new_status": "open",
                        "location_id": source["location_id"],
                    }
                    await conn.execute(
                        """
                        INSERT INTO wms.container_structure_events(operation_id,container_id,
                          old_parent_container_id,new_parent_container_id,old_status,new_status,location_id,snapshot)
                        VALUES($1,$2,NULL,$3,'open','open',$4,$5::jsonb)
                    """,
                        operation_id,
                        node,
                        parent,
                        source["location_id"],
                        json.dumps(snapshot),
                    )
                    if mode == "cycle":
                        await conn.execute(
                            "UPDATE wms.containers SET parent_container_id=$2 WHERE container_id=$1",
                            node,
                            parent,
                        )
                    await conn.execute(
                        "UPDATE wms.container_operations SET result_payload=$2::jsonb WHERE operation_id=$1",
                        operation_id,
                        json.dumps(
                            {
                                "operation_id": operation_id,
                                "container_id": node,
                                "changes": [snapshot],
                            }
                        ),
                    )
        assert (
            await conn.fetchval(
                "SELECT count(*) FROM wms.containers WHERE parent_container_id IS NOT NULL"
            )
            == 0
        )
        assert await conn.fetchval("SELECT count(*) FROM wms.container_structure_events") == 0
        assert (
            await conn.fetchval(
                "SELECT sum(quantity) FROM wms.inventory WHERE product_id='tree-sku'"
            )
            == 200
        )


async def test_container_error_does_not_expose_raw_database_text(setup, monkeypatch):
    client, _, source, _ = setup
    node = await register(client, source, "ERROR-RU")
    from app.core.kiz_errors import KizGuardError
    from app.core.services.container_fill_service import ContainerFillService

    async def rejected(self, data):
        raise KizGuardError("Internal holder validation failed")

    monkeypatch.setattr(ContainerFillService, "fill", rejected)
    error = await post(
        client,
        "fill",
        command(
            node,
            "db-error",
            items=[{"external_line_id": "1", "product_id": "tree-sku", "quantity": "1"}],
        ),
        409,
    )
    assert error["error_code"] == "KIZ_CONFLICT"
    assert "Internal" not in error["detail"] and "КИЗ" in error["detail"]
