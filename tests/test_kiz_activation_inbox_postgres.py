import asyncio
import json
from pathlib import Path

import pytest

from app.core.services.kiz_activation_inbox_service import KizActivationInboxService
from app.infrastructure.database.repositories.kiz_activation_inbox_repository import (
    KizActivationInboxRepository,
)


@pytest.fixture
async def activation_scope(kiz_pool):
    async with kiz_pool.acquire() as conn:
        await conn.execute(
            (
                Path(__file__).parents[1]
                / "scripts/migrations/20261124_add_kiz_activation_inbox.sql"
            ).read_text()
        )
        await conn.execute(
            "INSERT INTO public.products(id,name) VALUES ('activation-sku','Activation SKU')"
        )
        location = await conn.fetchrow(
            "INSERT INTO wms.locations(name,level) VALUES ('ACTIVATION-INBOX',0) RETURNING location_id,location_code"
        )
        await conn.executemany(
            "INSERT INTO wms.kiz(kiz_code,product_id,lifecycle_status,origin_type,origin_reference,created_by) VALUES ($1,'activation-sku','registered','receipt_import','doc-1','test')",
            [("K1",), ("K2",), ("K3",)],
        )
    service = KizActivationInboxService(KizActivationInboxRepository(kiz_pool))
    return service, dict(location)


def payload(location, **updates):
    codes = updates.pop("kiz_codes", ["K1", "K2", "K3"])
    return {
        "external_operation_id": "confirm-1",
        "location_code": location["location_code"],
        "author": "operator",
        "items": [{"product_id": "activation-sku", "quantity": len(codes), "kiz_codes": codes}],
        **updates,
    }


async def receive(pool, location, quantity=3):
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO wms.movements(movement_type,product_id,to_location_id,quantity) VALUES ('receive','activation-sku',$1,$2)",
            location["location_id"],
            quantity,
        )


async def deliver(service, data):
    message_id = await service.ingest(json.dumps(data).encode())
    return await service.process_message(message_id)


async def create_container(pool, location, qr):
    async with pool.acquire() as conn:
        return await conn.fetchval(
            "INSERT INTO wms.containers(qr_code,container_type,location_id,status) VALUES ($1,'box',$2,'empty') RETURNING container_id",
            qr,
            location["location_id"],
        )


async def test_loose_activation_never_creates_physical_stock(activation_scope, kiz_pool):
    service, location = activation_scope
    await receive(kiz_pool, location)
    result = await deliver(service, payload(location))
    assert result["status"] == "applied"
    assert result["result"]["loose_kiz_codes"] == ["K1", "K2", "K3"]
    async with kiz_pool.acquire() as conn:
        rows = await conn.fetch("SELECT lifecycle_status,location_id,container_id FROM wms.kiz")
        assert all(
            row["lifecycle_status"] == "active"
            and row["location_id"] == location["location_id"]
            and row["container_id"] is None
            for row in rows
        )
        assert await conn.fetchval("SELECT count(*) FROM wms.movements") == 1
        assert await conn.fetchval("SELECT sum(quantity) FROM wms.inventory") == 3


@pytest.mark.parametrize("packing_failure", [False, True])
async def test_large_activation_and_packing_are_atomic_and_replayable(
    activation_scope, kiz_pool, monkeypatch, packing_failure
):
    service, location = activation_scope
    codes = [f"BULK-{index:08d}" for index in range(1201)]
    async with kiz_pool.acquire() as conn:
        await conn.executemany(
            "INSERT INTO wms.kiz(kiz_code,product_id,lifecycle_status,origin_type,origin_reference,created_by) "
            "VALUES ($1,'activation-sku','registered','receipt_import','bulk-doc','test')",
            [(code,) for code in codes],
        )
    await receive(kiz_pool, location, quantity=len(codes))
    container_id = await create_container(kiz_pool, location, "BOX-BULK")
    data = payload(
        location, kiz_codes=codes, containers=[{"qr_code": "BOX-BULK", "kiz_codes": codes}]
    )
    if packing_failure:
        from app.core.exceptions import ContainerOperationConflictError

        async def fail_after_packing(name):
            if name == "after_contents_update":
                raise ContainerOperationConflictError("Тестовый отказ после упаковки")

        monkeypatch.setattr(service.fill, "_checkpoint", fail_after_packing)
    result = await deliver(service, data)
    if packing_failure:
        assert result["status"] == "rejected", result
        async with kiz_pool.acquire() as conn:
            assert (
                await conn.fetchval("SELECT count(*) FROM wms.kiz WHERE lifecycle_status='active'")
                == 0
            )
            assert (
                await conn.fetchval(
                    "SELECT count(*) FROM wms.kiz_events WHERE event_type='activated'"
                )
                == 0
            )
            assert (
                await conn.fetchval(
                    "SELECT count(*) FROM wms.kiz_operations WHERE operation_type='activate'"
                )
                == 0
            )
            assert await conn.fetchval("SELECT count(*) FROM wms.container_operations") == 0
            assert (
                await conn.fetchval(
                    "SELECT status FROM wms.containers WHERE container_id=$1", container_id
                )
                == "empty"
            )
            assert await conn.fetchval(
                "SELECT sum(quantity) FROM wms.inventory WHERE container_code IS NULL"
            ) == len(codes)
            assert await conn.fetchval("SELECT count(*) FROM wms.movements") == 1
        return
    assert result["status"] == "applied", result
    assert result["result"]["activation"]["activated_count"] == len(codes)
    assert result["result"]["loose_kiz_codes"] == []
    replay = await deliver(service, data)
    assert replay["result"] == result["result"]
    async with kiz_pool.acquire() as conn:
        assert await conn.fetchval(
            "SELECT count(*) FROM wms.kiz WHERE lifecycle_status='active' AND container_id=$1",
            container_id,
        ) == len(codes)
        assert await conn.fetchval(
            "SELECT count(*) FROM wms.kiz_events WHERE event_type='activated'"
        ) == len(codes)
        assert await conn.fetchval("SELECT sum(quantity) FROM wms.inventory") == len(codes)
        assert await conn.fetchval(
            "SELECT quantity FROM wms.inventory WHERE container_code='BOX-BULK'"
        ) == len(codes)
        assert await conn.fetchval("SELECT count(*) FROM wms.movements") == 3
        assert await conn.fetchval("SELECT count(*) FROM wms.check_kiz_holder_integrity()") == 0


async def test_partial_packing_and_replay_preserve_stock(activation_scope, kiz_pool):
    service, location = activation_scope
    await receive(kiz_pool, location)
    await create_container(kiz_pool, location, "BOX-A")
    data = payload(
        location,
        containers=[{"qr_code": "BOX-A", "kiz_codes": ["K1", "K2"]}],
    )
    result = await deliver(service, data)
    assert result["status"] == "applied", result
    assert result["result"]["loose_kiz_codes"] == ["K3"]
    async with kiz_pool.acquire() as conn:
        container_id = await conn.fetchval(
            "SELECT container_id FROM wms.containers WHERE qr_code='BOX-A'"
        )
        assert (
            await conn.fetchval("SELECT count(*) FROM wms.kiz WHERE container_id=$1", container_id)
            == 2
        )
        assert await conn.fetchval("SELECT sum(quantity) FROM wms.inventory") == 3
        movement_count = await conn.fetchval("SELECT count(*) FROM wms.movements")
    replay = await deliver(
        service, {**data, "items": [{**data["items"][0], "kiz_codes": ["K3", "K2", "K1"]}]}
    )
    assert replay["result"] == result["result"]
    conflict = await deliver(service, {**data, "author": "other"})
    assert conflict["status"] == "rejected"
    assert conflict["error_code"] == "ACTIVATION_IDEMPOTENCY_CONFLICT"
    async with kiz_pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM wms.movements") == movement_count


async def test_missing_stock_pending_then_retry(activation_scope, kiz_pool):
    service, location = activation_scope
    await create_container(kiz_pool, location, "BOX-WAIT")
    result = await deliver(
        service,
        payload(
            location,
            containers=[{"qr_code": "BOX-WAIT", "kiz_codes": ["K1"]}],
        ),
    )
    assert result["status"] == "pending"
    async with kiz_pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM wms.containers") == 1
        assert (
            await conn.fetchval("SELECT count(*) FROM wms.kiz WHERE lifecycle_status='active'") == 0
        )
        assert await conn.fetchval("SELECT count(*) FROM wms.movements") == 0
    await receive(kiz_pool, location)
    async with kiz_pool.acquire() as conn:
        await conn.execute("UPDATE wms.kiz_activation_messages SET next_attempt_at=now()")
    retry = await service.process_message()
    assert retry["status"] == "applied", retry
    assert await service.process_message() is None


async def test_packing_failure_rolls_back_activation(activation_scope, kiz_pool, monkeypatch):
    service, location = activation_scope
    await receive(kiz_pool, location)
    await create_container(kiz_pool, location, "BOX-FAIL")
    from app.core.exceptions import ContainerOperationConflictError

    async def failed(*args):
        raise ContainerOperationConflictError("injected packing failure")

    monkeypatch.setattr(service.fill, "fill_in_transaction", failed)
    result = await deliver(
        service,
        payload(
            location,
            containers=[{"qr_code": "BOX-FAIL", "kiz_codes": ["K1"]}],
        ),
    )
    assert result["status"] == "rejected"
    async with kiz_pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM wms.containers") == 1
        assert (
            await conn.fetchval("SELECT status FROM wms.containers WHERE qr_code='BOX-FAIL'")
            == "empty"
        )
        assert (
            await conn.fetchval("SELECT count(*) FROM wms.kiz WHERE lifecycle_status='active'") == 0
        )
        assert (
            await conn.fetchval("SELECT count(*) FROM wms.kiz_events WHERE event_type='activated'")
            == 0
        )
        assert await conn.fetchval("SELECT count(*) FROM wms.movements") == 1


async def test_concurrent_duplicates_apply_once(activation_scope, kiz_pool):
    service, location = activation_scope
    await receive(kiz_pool, location)
    await create_container(kiz_pool, location, "BOX-ONCE")
    data = payload(location, containers=[{"qr_code": "BOX-ONCE", "kiz_codes": ["K1"]}])
    results = await asyncio.gather(*[deliver(service, data) for _ in range(6)])
    assert all(result["status"] == "applied" for result in results), results
    assert len({result["result"]["request_id"] for result in results}) == 1
    async with kiz_pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM wms.containers") == 1
        assert (
            await conn.fetchval("SELECT count(*) FROM wms.movements WHERE movement_type='receive'")
            == 1
        )
        assert await conn.fetchval("SELECT sum(quantity) FROM wms.inventory") == 3


async def test_invalid_bytes_are_saved_as_rejected(activation_scope, kiz_pool):
    service, _ = activation_scope
    message_id = await service.ingest(b"\xffnot-json")
    result = await service.process_message(message_id)
    assert result["status"] == "rejected"
    async with kiz_pool.acquire() as conn:
        assert (
            await conn.fetchval(
                "SELECT raw_body FROM wms.kiz_activation_messages WHERE message_id=$1", message_id
            )
            == b"\xffnot-json"
        )


async def test_missing_container_is_not_created_and_retries_after_registration(
    activation_scope, kiz_pool
):
    service, location = activation_scope
    await receive(kiz_pool, location)
    result = await deliver(
        service, payload(location, containers=[{"qr_code": "BOX-LATER", "kiz_codes": ["K1"]}])
    )
    assert result["status"] == "pending"
    assert result["error_code"] == "CONTAINER_NOT_FOUND"
    async with kiz_pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM wms.containers") == 0
        assert (
            await conn.fetchval("SELECT count(*) FROM wms.kiz WHERE lifecycle_status='active'") == 0
        )
    await create_container(kiz_pool, location, "BOX-LATER")
    assert (await service.process_message(result["message_id"]))["status"] == "applied"


async def test_second_fill_failure_rolls_back_first_fill_too(
    activation_scope, kiz_pool, monkeypatch
):
    service, location = activation_scope
    await receive(kiz_pool, location)
    await create_container(kiz_pool, location, "BOX-A")
    await create_container(kiz_pool, location, "BOX-B")
    original_fill = service.fill.fill_in_transaction
    calls = 0

    async def fail_second(conn, data):
        nonlocal calls
        calls += 1
        if calls == 2:
            from app.core.exceptions import ContainerOperationConflictError

            raise ContainerOperationConflictError("second fill failed")
        return await original_fill(conn, data)

    monkeypatch.setattr(service.fill, "fill_in_transaction", fail_second)
    result = await deliver(
        service,
        payload(
            location,
            containers=[
                {"qr_code": "BOX-A", "kiz_codes": ["K1"]},
                {"qr_code": "BOX-B", "kiz_codes": ["K2"]},
            ],
        ),
    )
    assert result["status"] == "rejected"
    async with kiz_pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM wms.container_contents") == 0
        assert (
            await conn.fetchval("SELECT count(*) FROM wms.kiz WHERE lifecycle_status='active'") == 0
        )
        assert await conn.fetchval("SELECT count(*) FROM wms.movements") == 1
        assert await conn.fetchval("SELECT count(*) FROM wms.container_operations") == 0


async def test_replay_after_container_move_returns_saved_result(activation_scope, kiz_pool):
    from app.core.schemas.container_operations import ContainerMoveRequest
    from app.core.services.container_move_service import ContainerMoveService

    service, location = activation_scope
    await receive(kiz_pool, location)
    container_id = await create_container(kiz_pool, location, "BOX-MOVE")
    data = payload(location, containers=[{"qr_code": "BOX-MOVE", "kiz_codes": ["K1", "K2", "K3"]}])
    applied = await deliver(service, data)
    async with kiz_pool.acquire() as conn:
        destination = await conn.fetchrow(
            "INSERT INTO wms.locations(name,level,parent_location_id) VALUES ('DESTINATION',1,$1) RETURNING location_code",
            location["location_id"],
        )
    move = ContainerMoveService(service.fill.repository, service.fill.idempotency)
    await move.move(
        ContainerMoveRequest(
            source_system="test",
            external_operation_id="move-1",
            author="operator",
            container_id=container_id,
            to_location_code=destination["location_code"],
        )
    )
    replay = await deliver(service, data)
    assert replay["result"] == applied["result"]
    async with kiz_pool.acquire() as conn:
        assert (
            await conn.fetchval("SELECT count(*) FROM wms.kiz_events WHERE event_type='activated'")
            == 3
        )


async def test_unknown_kiz_waits_and_other_location_is_rejected(activation_scope, kiz_pool):
    service, location = activation_scope
    await receive(kiz_pool, location)
    waiting = await deliver(service, payload(location, kiz_codes=["UNKNOWN"]))
    assert waiting["status"] == "pending"
    async with kiz_pool.acquire() as conn:
        other = await conn.fetchrow(
            "INSERT INTO wms.locations(name,level) VALUES ('OTHER',0) RETURNING location_id,location_code"
        )
    await create_container(kiz_pool, dict(other), "BOX-OTHER")
    rejected = await deliver(
        service,
        payload(
            location,
            external_operation_id="other-location",
            containers=[{"qr_code": "BOX-OTHER", "kiz_codes": ["K1"]}],
        ),
    )
    assert rejected["status"] == "rejected"
    assert rejected["error_code"] == "CONTAINER_LOCATION_MISMATCH"


async def test_product_mismatch_rejects_before_activation(activation_scope, kiz_pool):
    service, location = activation_scope
    await receive(kiz_pool, location)
    result = await deliver(
        service,
        payload(
            location,
            items=[
                {
                    "product_id": "wrong-sku",
                    "quantity": 3,
                    "kiz_codes": ["K1", "K2", "K3"],
                }
            ],
        ),
    )
    assert result["status"] == "rejected"
    assert result["error_code"] == "KIZ_PRODUCT_MISMATCH"
    async with kiz_pool.acquire() as conn:
        assert (
            await conn.fetchval("SELECT count(*) FROM wms.kiz WHERE lifecycle_status='active'") == 0
        )
        assert await conn.fetchval("SELECT count(*) FROM wms.movements") == 1


async def test_multiple_skus_activate_and_pack_using_declared_items(activation_scope, kiz_pool):
    service, location = activation_scope
    await receive(kiz_pool, location)
    await create_container(kiz_pool, location, "BOX-MIXED")
    async with kiz_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO public.products(id,name) VALUES ('second-sku','Second SKU')"
        )
        await conn.execute(
            "INSERT INTO wms.kiz(kiz_code,product_id,lifecycle_status,origin_type,origin_reference,created_by) VALUES ('K4','second-sku','registered','receipt_import','doc-1','test')"
        )
        await conn.execute(
            "INSERT INTO wms.movements(movement_type,product_id,to_location_id,quantity) VALUES ('receive','second-sku',$1,1)",
            location["location_id"],
        )
    data = payload(
        location,
        items=[
            {"product_id": "activation-sku", "quantity": 3, "kiz_codes": ["K1", "K2", "K3"]},
            {"product_id": "second-sku", "quantity": 1, "kiz_codes": ["K4"]},
        ],
        containers=[{"qr_code": "BOX-MIXED", "kiz_codes": ["K1", "K4"]}],
    )
    result = await deliver(service, data)
    assert result["status"] == "applied", result
    assert result["result"]["loose_kiz_codes"] == ["K2", "K3"]
    replay = await deliver(service, {**data, "items": list(reversed(data["items"]))})
    assert replay["result"] == result["result"]
    async with kiz_pool.acquire() as conn:
        assert await conn.fetchval("SELECT sum(quantity) FROM wms.inventory") == 4
        assert (
            await conn.fetchval("SELECT count(*) FROM wms.movements WHERE movement_type='receive'")
            == 2
        )
