"""Real PostgreSQL tests; use only the disposable kiz_pool fixture."""

import asyncio
from pathlib import Path

import pytest
import asyncpg
from pydantic import ValidationError

from app.core.enums import FbsShipmentSource
from app.core.exceptions import AssemblyTasksAlreadyProcessedError
from app.core.schemas.write_off_fbs import WriteOffAccordingToFBS
from app.handlers.write_off_fbs_handler import handle_write_off_fbs, _process_shipment_group
from app.infrastructure.database.repositories.fbs_shipment_repository import FbsShipmentRepository
from app.infrastructure.database.repositories.location_repository import LocationRepository
from app.infrastructure.database.repositories.movement_repository import MovementRepository
from app.core.services.movement_service import MovementService
from app.shared.config import settings


def item(tasks, **extra):
    return WriteOffAccordingToFBS(
        author="registry test",
        supply_id="test",
        product_id="registry-sku",
        warehouse_id=1,
        delivery_type="fbs",
        account="test",
        quantity=len(tasks),
        assembly_tasks=[str(task) for task in tasks],
        **extra,
    )


@pytest.mark.parametrize("task_id", ["abc", str(2**63), str(-(2**63) - 1)])
def test_task_ids_are_validated_before_database_registration(task_id):
    with pytest.raises(ValidationError, match="assembly_tasks"):
        item([task_id])


@pytest.fixture
async def registry_scope(kiz_pool, monkeypatch):
    async with kiz_pool.acquire() as conn:
        # Every real flow below must work with the external table absent.
        await conn.execute("ALTER TABLE public.assembly_task RENAME TO unused_external_tasks")
        await conn.execute(
            "INSERT INTO public.products(id,name) VALUES ('registry-sku','Registry')"
        )
        location = await conn.fetchrow(
            "INSERT INTO wms.locations(name,level) VALUES ('REGISTRY-FBS',0) "
            "RETURNING location_id,location_code"
        )
        await conn.execute(
            "INSERT INTO wms.movements(movement_type,product_id,to_location_id,quantity) "
            "VALUES ('receive','registry-sku',$1,10)",
            location["location_id"],
        )
    monkeypatch.setattr(settings, "FBS_LOCATION_CODE", location["location_code"])
    # An old deployment setting must never disable registry idempotency.
    monkeypatch.setattr(settings, "FBS_VALIDATE_ASSEMBLY_TASKS", False)
    return kiz_pool, location


async def quantity(conn, location):
    return await conn.fetchval(
        "SELECT COALESCE(sum(quantity),0) FROM wms.inventory "
        "WHERE product_id='registry-sku' AND location_id=$1",
        location["location_id"],
    )


@pytest.mark.parametrize("mode", ["legacy", "task_level"])
async def test_register_ship_and_cross_shipment_duplicate(registry_scope, monkeypatch, mode):
    pool, location = registry_scope
    monkeypatch.setattr(settings, "FBS_TASK_PROCESSING_MODE", mode)
    await handle_write_off_fbs([item([10, 11])], pool)
    await handle_write_off_fbs([item([10, 11])], pool)
    async with pool.acquire() as conn:
        assert await quantity(conn, location) == 8
        rows = await conn.fetch("SELECT * FROM wms.fbs_tasks ORDER BY task_id")
        assert len(rows) == 2
        assert all(row["is_shipped"] and row["movement_id"] for row in rows)
        assert (
            await conn.fetchval("SELECT count(*) FROM wms.movements WHERE movement_type='ship'")
            == 1
        )


async def test_task_level_mixed_duplicate_and_new(registry_scope, monkeypatch):
    pool, location = registry_scope
    monkeypatch.setattr(settings, "FBS_TASK_PROCESSING_MODE", "task_level")
    await handle_write_off_fbs([item([1])], pool)
    shipment_id = await handle_write_off_fbs([item([1, 2])], pool)
    async with pool.acquire() as conn:
        assert await quantity(conn, location) == 8
        results = await conn.fetch(
            "SELECT outcome,effect_quantity FROM wms.fbs_shipment_task_results "
            "WHERE shipment_id=$1 ORDER BY occurrence_index",
            shipment_id,
        )
        assert [r["outcome"] for r in results] == ["duplicate_skipped", "written_off"]
        assert sum(r["effect_quantity"] for r in results) == 1


@pytest.mark.parametrize("mode", ["legacy", "task_level"])
async def test_failed_stock_attempt_keeps_received_tasks_retryable(
    registry_scope, monkeypatch, mode
):
    pool, location = registry_scope
    monkeypatch.setattr(settings, "FBS_TASK_PROCESSING_MODE", mode)
    shipment_id = await handle_write_off_fbs([item(range(11))], pool)
    async with pool.acquire() as conn:
        assert await quantity(conn, location) == 10
        assert await conn.fetchval("SELECT count(*) FROM wms.fbs_tasks") == 11
        assert await conn.fetchval("SELECT count(*) FROM wms.fbs_tasks WHERE is_shipped") == 0
        # History migration must never turn a received/failed task into a shipment.
        await conn.execute("TRUNCATE wms.fbs_tasks")
        await conn.execute(BACKFILL)
        assert await conn.fetchval("SELECT count(*) FROM wms.fbs_tasks") == 11
        assert await conn.fetchval("SELECT count(*) FROM wms.fbs_tasks WHERE is_shipped") == 0
        row = await conn.fetchrow(
            "SELECT * FROM wms.fbs_shipment_items WHERE shipment_id=$1", shipment_id
        )
        assert row["status"] == "pending_retry"
        await conn.execute(
            "INSERT INTO wms.movements(movement_type,product_id,to_location_id,quantity) "
            "VALUES ('receive','registry-sku',$1,1)",
            location["location_id"],
        )
        async with conn.transaction():
            await _process_shipment_group(
                conn,
                "registry-sku",
                11,
                [str(t) for t in range(11)],
                "test",
                MovementService(MovementRepository(pool), LocationRepository(pool)),
                FbsShipmentRepository(),
                [row["item_id"]],
                expected_statuses={"pending_retry"},
            )
        assert await quantity(conn, location) == 0
        assert await conn.fetchval("SELECT count(*) FROM wms.fbs_tasks WHERE is_shipped") == 11


@pytest.mark.parametrize("mode", ["legacy", "task_level"])
async def test_two_connections_cannot_ship_same_task_twice(registry_scope, monkeypatch, mode):
    pool, location = registry_scope
    monkeypatch.setattr(settings, "FBS_TASK_PROCESSING_MODE", mode)
    repo = FbsShipmentRepository()
    ids = []
    for _ in range(2):
        async with pool.acquire() as conn, conn.transaction():
            shipment = await repo.create_shipment(
                conn, [], 1, source=FbsShipmentSource.STANDARD.value
            )
            ids.append(
                (await repo.create_shipment_items(conn, shipment, [item([77]).model_dump()]))[0]
            )
    first_locked = asyncio.Event()
    second_started = asyncio.Event()

    async def attempt(item_id, first):
        try:
            async with pool.acquire() as conn, conn.transaction():
                if first:
                    await repo.lock_assembly_tasks(conn, assembly_tasks=["77"])
                    first_locked.set()
                    await second_started.wait()
                else:
                    await first_locked.wait()
                    second_started.set()
                await _process_shipment_group(
                    conn,
                    "registry-sku",
                    1,
                    ["77"],
                    "test",
                    MovementService(MovementRepository(pool), LocationRepository(pool)),
                    repo,
                    [item_id],
                )
        except AssemblyTasksAlreadyProcessedError:
            assert mode == "legacy"

    await asyncio.wait_for(asyncio.gather(attempt(ids[0], True), attempt(ids[1], False)), 10)
    async with pool.acquire() as conn:
        assert await quantity(conn, location) == 9
        assert (
            await conn.fetchval("SELECT count(*) FROM wms.movements WHERE movement_type='ship'")
            == 1
        )


@pytest.mark.parametrize("mode", ["legacy", "task_level"])
async def test_late_failure_rolls_back_stock_registry_and_results(
    registry_scope, monkeypatch, mode
):
    pool, location = registry_scope
    monkeypatch.setattr(settings, "FBS_TASK_PROCESSING_MODE", mode)
    repo = FbsShipmentRepository()
    async with pool.acquire() as conn:
        async with conn.transaction():
            shipment = await repo.create_shipment(conn, [], 1, source="standard")
            ids = await repo.create_shipment_items(conn, shipment, [item([9]).model_dump()])
        with pytest.raises(RuntimeError, match="late failure"):
            async with conn.transaction():
                await _process_shipment_group(
                    conn,
                    "registry-sku",
                    1,
                    ["9"],
                    "test",
                    MovementService(MovementRepository(pool), LocationRepository(pool)),
                    repo,
                    ids,
                )
                raise RuntimeError("late failure")
        assert await quantity(conn, location) == 10
        assert not await conn.fetchval("SELECT is_shipped FROM wms.fbs_tasks WHERE task_id=9")
        assert (
            await conn.fetchval("SELECT count(*) FROM wms.movements WHERE movement_type='ship'")
            == 0
        )
        assert (
            await conn.fetchval(
                "SELECT status FROM wms.fbs_shipment_items WHERE item_id=$1", ids[0]
            )
            == "new"
        )
        assert await conn.fetchval("SELECT count(*) FROM wms.fbs_shipment_task_results") == 0


BACKFILL = (
    Path(__file__).resolve().parents[1]
    / "scripts/maintenance/20261116_backfill_fbs_task_registry.sql"
).read_text()


@pytest.mark.parametrize("mode", ["legacy", "task_level"])
async def test_backfill_restores_history_and_is_repeatable(registry_scope, monkeypatch, mode):
    pool, location = registry_scope
    monkeypatch.setattr(settings, "FBS_TASK_PROCESSING_MODE", mode)
    shipment_id = await handle_write_off_fbs([item([1, 2])], pool)
    async with pool.acquire() as conn:
        if mode == "task_level":
            # A failed aggregate item may still contain confirmed physical effects.
            await conn.execute(
                "UPDATE wms.fbs_shipment_items SET status='failed',movement_id=NULL "
                "WHERE shipment_id=$1",
                shipment_id,
            )
        await conn.execute("TRUNCATE wms.fbs_tasks")
        await conn.execute(BACKFILL)
        before = await conn.fetch("SELECT * FROM wms.fbs_tasks ORDER BY task_id")
        await conn.execute(BACKFILL)
        assert await conn.fetch("SELECT * FROM wms.fbs_tasks ORDER BY task_id") == before
        assert len(before) == 2 and all(row["is_shipped"] for row in before)
        assert await quantity(conn, location) == 8
    await handle_write_off_fbs([item([1, 2])], pool)
    async with pool.acquire() as conn:
        assert await quantity(conn, location) == 8


async def test_backfill_stops_on_ambiguous_physical_history(registry_scope, monkeypatch):
    pool, location = registry_scope
    monkeypatch.setattr(settings, "FBS_TASK_PROCESSING_MODE", "legacy")
    await handle_write_off_fbs([item([1])], pool)
    async with pool.acquire() as conn:
        await conn.execute("TRUNCATE wms.fbs_tasks")
    await handle_write_off_fbs([item([1])], pool)
    async with pool.acquire() as conn:
        await conn.execute("TRUNCATE wms.fbs_tasks")
        with pytest.raises(asyncpg.RaiseError, match="several physical movements"):
            await conn.execute(BACKFILL)
        await conn.execute("ROLLBACK")
        assert await conn.fetchval("SELECT count(*) FROM wms.fbs_tasks") == 0
        assert await quantity(conn, location) == 8


@pytest.mark.parametrize("mode", ["legacy", "task_level"])
async def test_backfill_skips_testwild_effects_and_pending_tasks(registry_scope, monkeypatch, mode):
    pool, location = registry_scope
    monkeypatch.setattr(settings, "FBS_TASK_PROCESSING_MODE", mode)
    async with pool.acquire() as conn:
        await conn.execute("INSERT INTO public.products(id,name) VALUES ('testwild','Тест вилд')")
        await conn.execute(
            "INSERT INTO wms.movements(movement_type,product_id,to_location_id,quantity) "
            "VALUES ('receive','testwild',$1,5)",
            location["location_id"],
        )
    test_item = item([10001, 10002]).model_copy(update={"product_id": "testwild"})
    for _ in range(2):
        await handle_write_off_fbs([test_item], pool)
        async with pool.acquire() as conn:
            # Reproduce confirmed historical duplicate physical effects.
            assert await conn.fetchval("SELECT count(*) FROM wms.fbs_tasks WHERE is_shipped") == 2
            await conn.execute("TRUNCATE wms.fbs_tasks")
    pending = item([10003, 10004]).model_copy(update={"product_id": "testwild"})
    await handle_write_off_fbs([pending], pool)
    await handle_write_off_fbs([item([1])], pool)
    async with pool.acquire() as conn:
        assert (
            await conn.fetchval(
                "SELECT count(*) FROM wms.fbs_tasks WHERE product_id='testwild' AND NOT is_shipped"
            )
            == 2
        )
        await conn.execute("TRUNCATE wms.fbs_tasks")
        movements_before = await conn.fetch(
            "SELECT * FROM wms.movements ORDER BY created_at,movement_id"
        )
        inventory_before = await conn.fetch("SELECT * FROM wms.inventory ORDER BY inventory_id")
        await conn.execute(BACKFILL)
        tasks = await conn.fetch("SELECT task_id,product_id,is_shipped FROM wms.fbs_tasks")
        assert [dict(row) for row in tasks] == [
            {"task_id": 1, "product_id": "registry-sku", "is_shipped": True}
        ]
        await conn.execute(BACKFILL)
        assert await conn.fetch("SELECT task_id,product_id,is_shipped FROM wms.fbs_tasks") == tasks
        assert (
            await conn.fetch("SELECT * FROM wms.movements ORDER BY created_at,movement_id")
            == movements_before
        )
        assert (
            await conn.fetch("SELECT * FROM wms.inventory ORDER BY inventory_id")
            == inventory_before
        )
