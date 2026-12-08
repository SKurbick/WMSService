"""Partial ingress must never reinterpret invalid marked units as unmarked stock."""
import copy
import json

import pytest
from pydantic import ValidationError

from app.api.v1.endpoints import fbs_shipments as endpoint
from app.core.schemas.write_off_fbs import WriteOffAccordingToFBS
from app.core.services.fbs_input_validation import parse_fbs_items
from app.core.services.fbs_kiz_shipment_service import FbsKizShipmentService
from app.handlers import write_off_fbs_handler as handler
from app.shared.config import settings
from test_fbs_kiz_stage1 import FakeConnection, FakeRepository, binding, result


def request(count=15):
    return [
        {
            "author": "FBS 2.0",
            "supply_id": "PARTIAL-SUPPLY",
            "product_id": "testwild",
            "warehouse_id": 1,
            "delivery_type": "ФБС",
            "account": "test",
            "quantity": count,
            "assembly_tasks": [str(t) for t in range(1, count + 1)],
            "kiz_bindings": [
                {"assembly_task": str(t), "kiz_code": f"PARTIAL-K{t:02d}"}
                for t in range(1, count + 1)
            ],
        }
    ]


def conflicting_request():
    raw = request()
    # Full/short forms collide only after literal prefix normalization.
    code = "0104631130925220215YkcN*o(bnVBd<Plc/mO"
    raw[0]["kiz_bindings"][-2]["kiz_code"] = code + "\x1d91EE12\x1d92crypto"
    raw[0]["kiz_bindings"][-1]["kiz_code"] = code
    return raw


def test_normalized_duplicate_blocks_both_tasks_but_keeps_original_payload():
    raw = conflicting_request()
    original = copy.deepcopy(raw)
    item = parse_fbs_items(raw, partial=True)[0]
    assert raw == original
    assert item.quantity == 15 and len(item.assembly_tasks) == 15
    assert set(item._task_input_errors) == {"14", "15"}
    assert len(item.kiz_bindings) == 13
    assert "_task_input_errors" not in item.model_dump()
    assert "_task_input_errors" not in WriteOffAccordingToFBS.model_json_schema()["properties"]
    with pytest.raises(ValidationError):
        parse_fbs_items(raw, partial=False)


def test_binding_conflicts_across_positions_are_symmetric_and_do_not_pick_an_owner():
    raw = request(2)
    second = copy.deepcopy(raw[0])
    second.update(
        quantity=1,
        assembly_tasks=["3"],
        kiz_bindings=[{"assembly_task": "3", "kiz_code": "PARTIAL-K01"}],
    )
    items = parse_fbs_items(raw + [second], partial=True)
    assert set(items[0]._task_input_errors) == {"1"}
    assert set(items[1]._task_input_errors) == {"3"}
    assert [b.assembly_task for b in items[0].kiz_bindings] == ["2"]
    assert items[1].kiz_bindings is None


def test_invalid_code_is_local_but_unidentifiable_structure_stays_fatal():
    raw = request(2)
    raw[0]["kiz_bindings"][0]["kiz_code"] = ""
    item = parse_fbs_items(raw, partial=True)[0]
    assert set(item._task_input_errors) == {"1"}
    assert [b.assembly_task for b in item.kiz_bindings] == ["2"]
    for bad in (None, {}, {"assembly_task": "3", "kiz_code": "K3"}):
        raw[0]["kiz_bindings"] = [bad]
        with pytest.raises(ValueError):
            parse_fbs_items(raw, partial=True)


def test_structural_quantity_and_numeric_alias_errors_stay_fatal():
    raw = request(2)
    raw[0]["quantity"] = 3
    with pytest.raises(ValidationError):
        parse_fbs_items(raw, partial=True)
    raw = request(2)
    raw[0]["assembly_tasks"] = ["1", "01"]
    with pytest.raises(ValueError):
        parse_fbs_items(raw, partial=True)
    for bad_identifier in (True, 1.5):
        raw = request(2)
        raw[0]["kiz_bindings"][0]["assembly_task"] = bad_identifier
        with pytest.raises(ValueError):
            parse_fbs_items(raw, partial=True)


@pytest.mark.asyncio
async def test_unit_error_does_not_block_good_kiz_or_unmarked_unit():
    repository = FakeRepository(
        {
            "1": binding("1", "K1", "registered"),
            "2": binding("2", "K2", "shipped"),
        }
    )
    results = [result("1"), result("2"), result("3")]
    movements = await FbsKizShipmentService(repository).process(
        FakeConnection(),
        shipment_id=1,
        product_id="p1",
        author="test",
        fbs_location_code="FBS",
        results=results,
        new_tasks=["1", "2", "3"],
    )
    assert [m["quantity"] for m in movements] == [2]
    assert [r["outcome"] for r in results] == ["written_off", "failed", "written_off"]
    assert results[1]["effect_quantity"] == 0
    assert [r["binding"]["kiz_code"] for r in repository.shipped] == ["K1"]


@pytest.mark.asyncio
async def test_unregistered_kiz_defers_only_its_task():
    unknown = binding("2", "K2", None) | {"kiz_id": None}
    repository = FakeRepository({"1": binding("1", "K1", "registered"), "2": unknown})
    results = [result("1"), result("2")]
    movements = await FbsKizShipmentService(repository).process(
        FakeConnection(),
        shipment_id=1,
        product_id="p1",
        author="test",
        fbs_location_code="FBS",
        results=results,
        new_tasks=["1", "2"],
    )
    assert [m["quantity"] for m in movements] == [1]
    assert [r["outcome"] for r in results] == ["written_off", "pending_retry"]
    assert results[1]["last_error"].startswith("KIZ_NOT_REGISTERED:")


def test_http_raw_retry_parser_uses_same_partial_rules(monkeypatch):
    monkeypatch.setattr(settings, "FBS_TASK_PROCESSING_MODE", "task_level")
    raw = conflicting_request()
    parsed, items = endpoint._parse_retry_items(json.dumps(raw))
    assert parsed == raw
    assert set(items[0]._task_input_errors) == {"14", "15"}
    monkeypatch.setattr(settings, "FBS_TASK_PROCESSING_MODE", "legacy")
    with pytest.raises(ValidationError):
        endpoint._parse_retry_items(raw)


@pytest.mark.asyncio
async def test_consumer_persists_raw_and_dispatches_partial_items(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app import consumer
    from app.core.enums import FbsShipmentSource
    from test_fbs_http_ingestion import FakePool

    raw = conflicting_request()
    message = SimpleNamespace(body=json.dumps(raw).encode(), ack=AsyncMock(), nack=AsyncMock())

    class Queue:
        async def __aiter__(self):
            yield message

    class Connection:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def channel(self):
            return SimpleNamespace(declare_queue=AsyncMock(return_value=Queue()))

    repo = SimpleNamespace(
        create_shipment=AsyncMock(return_value=901), mark_validation_failed=AsyncMock()
    )
    dispatch = AsyncMock()
    monkeypatch.setattr(settings, "FBS_TASK_PROCESSING_MODE", "task_level")
    monkeypatch.setattr(consumer.aio_pika, "connect_robust", AsyncMock(return_value=Connection()))
    monkeypatch.setattr(consumer, "get_db_pool", AsyncMock(return_value=FakePool()))
    monkeypatch.setattr(consumer, "fbs_shipment_repo", repo)
    monkeypatch.setattr(consumer, "handle_write_off_fbs", dispatch)
    await consumer.consume_fbs_queue(queue_name="test", source=FbsShipmentSource.STANDARD)
    assert repo.create_shipment.call_args.kwargs["raw_message"] == raw
    message.ack.assert_awaited_once()
    message.nack.assert_not_awaited()
    repo.mark_validation_failed.assert_not_awaited()
    item = dispatch.call_args.args[0][0]
    assert len(item.kiz_bindings) == 13
    assert set(item._task_input_errors) == {"14", "15"}


@pytest.fixture
async def partial_scope(kiz_pool, monkeypatch):
    from app.core.services.kiz_import_service import KizImportService
    from app.infrastructure.database.repositories.kiz_import_repository import KizImportRepository

    async with kiz_pool.acquire() as c:
        await c.execute(
            "INSERT INTO public.products(id,name) VALUES ('testwild','Partial FBS test')"
        )
        loc = await c.fetchrow(
            "INSERT INTO wms.locations(name,level) VALUES ('PARTIAL-FBS',0) RETURNING location_id,location_code"
        )
        await c.execute(
            "INSERT INTO wms.movements(movement_type,product_id,to_location_id,quantity) VALUES ('receive','testwild',$1,15)",
            loc["location_id"],
        )
        await c.execute(
            "INSERT INTO wms.receipt_items(guid,product_id,quantity) VALUES ('PARTIAL-DOC','testwild',15)"
        )
    monkeypatch.setattr(settings, "FBS_LOCATION_CODE", loc["location_code"])
    monkeypatch.setattr(settings, "FBS_TASK_PROCESSING_MODE", "task_level")
    service = KizImportService(KizImportRepository(kiz_pool))
    message = await service.ingest(
        json.dumps(
            {
                "supply": {"order_guid": "PARTIAL-DOC", "organization": "Вектор"},
                "wild_groups": [
                    {"wild": "testwild", "mark_codes": [f"PARTIAL-K{t:02d}" for t in range(1, 16)]}
                ],
            }
        ).encode(),
        exchange_name="test",
        routing_key="test",
        rabbit_message_id=None,
        correlation_id=None,
        headers={},
    )
    await service.process_message(message.message_id)
    return loc


async def ingest(pool, raw):
    return await handler.handle_write_off_fbs(
        parse_fbs_items(raw, partial=True), pool, raw_message=raw
    )


@pytest.mark.asyncio
async def test_postgres_13_plus_2_retry_then_corrected_message(kiz_pool, partial_scope):
    from scripts.audit_fbs_debt import audit

    raw = request()
    raw[0]["kiz_bindings"][-1]["kiz_code"] = "PARTIAL-K14"
    async with kiz_pool.acquire() as c:
        # A header rejected by the old version must be visible to the audit even
        # before a supported retry creates its first item.
        await c.execute(
            "INSERT INTO wms.fbs_shipments(raw_message,total_items,status,source) VALUES ($1::jsonb,1,'validation_failed','standard')",
            json.dumps(raw),
        )
        debt = await audit(c)
        assert debt["unwritten"] == 15
        assert all(t["occurrences"][0]["raw_only"] for t in debt["tasks"])
    shipment_id = await ingest(kiz_pool, raw)
    async with kiz_pool.acquire() as c:
        assert (await audit(c))["unwritten"] == 2
        assert (
            json.loads(
                await c.fetchval(
                    "SELECT raw_message FROM wms.fbs_shipments WHERE shipment_id=$1", shipment_id
                )
            )
            == raw
        )
        item = await c.fetchrow(
            "SELECT * FROM wms.fbs_shipment_items WHERE shipment_id=$1", shipment_id
        )
        assert (
            item["status"] == "failed" and item["task_resolution_status"] == "partially_completed"
        )
        assert item["movement_id"] is None
        assert (
            await c.fetchval("SELECT sum(quantity) FROM wms.movements WHERE movement_type='ship'")
            == 13
        )
        assert await c.fetchval("SELECT count(*) FROM wms.fbs_tasks WHERE is_shipped") == 13
        assert (
            await c.fetchval(
                "SELECT count(*) FROM wms.fbs_shipment_task_results WHERE outcome='failed' AND details ? 'input_validation_error'"
            )
            == 2
        )
        assert await c.fetchval("SELECT count(*) FROM wms.fbs_kiz_bindings") == 13
        written = await c.fetch(
            "SELECT task_id,movement_id,movement_created_at FROM wms.fbs_shipment_task_results WHERE outcome='written_off' ORDER BY task_id"
        )
    # Item retry without correcting the immutable input must keep 14/15 blocked.
    await endpoint.retry_shipment_item(item["item_id"], pool=kiz_pool)
    async with kiz_pool.acquire() as c:
        assert (await audit(c))["unwritten"] == 2
        assert (
            await c.fetchval("SELECT sum(quantity) FROM wms.movements WHERE movement_type='ship'")
            == 13
        )
        assert (
            await c.fetchval(
                "SELECT count(*) FROM wms.fbs_shipment_task_results WHERE outcome='failed' AND details ? 'input_validation_error'"
            )
            == 2
        )
    fixed = request()
    corrected = await ingest(kiz_pool, fixed)
    # Replay of the same corrected message cannot repeat any physical effect.
    await ingest(kiz_pool, fixed)
    async with kiz_pool.acquire() as c:
        assert (await audit(c))["unwritten"] == 0
        assert (
            await c.fetchval("SELECT sum(quantity) FROM wms.movements WHERE movement_type='ship'")
            == 15
        )
        assert await c.fetchval("SELECT count(*) FROM wms.fbs_tasks WHERE is_shipped") == 15
        assert (
            await c.fetchval("SELECT count(*) FROM wms.kiz WHERE lifecycle_status='shipped'") == 15
        )
        assert await c.fetchval("SELECT count(*) FROM wms.kiz_movement_links") == 15
        assert (
            await c.fetchval("SELECT count(*) FROM wms.kiz_events WHERE event_type='shipped'") == 15
        )
        assert (
            await c.fetchval(
                "SELECT status FROM wms.fbs_shipment_items WHERE shipment_id=$1", corrected
            )
            == "success"
        )
        assert written == await c.fetch(
            "SELECT task_id,movement_id,movement_created_at FROM wms.fbs_shipment_task_results WHERE item_id=$1 AND outcome='written_off' ORDER BY task_id",
            item["item_id"],
        )


@pytest.mark.asyncio
async def test_postgres_shortage_keeps_input_errors_and_does_not_ship_unmarked(
    kiz_pool, partial_scope
):
    async with kiz_pool.acquire() as c:
        await c.execute(
            "INSERT INTO wms.movements(movement_type,product_id,from_location_id,quantity) VALUES ('adjust','testwild',$1,3)",
            partial_scope["location_id"],
        )
    raw = request()
    raw[0]["kiz_bindings"][-1]["kiz_code"] = "PARTIAL-K14"
    shipment_id = await ingest(kiz_pool, raw)
    async with kiz_pool.acquire() as c:
        assert (
            await c.fetchval("SELECT count(*) FROM wms.movements WHERE movement_type='ship'") == 0
        )
        assert (
            await c.fetchval("SELECT count(*) FROM wms.kiz WHERE lifecycle_status='shipped'") == 0
        )
        assert (
            await c.fetchval(
                "SELECT count(*) FROM wms.fbs_shipment_task_results WHERE details ? 'input_validation_error'"
            )
            == 2
        )
        await c.execute(
            "INSERT INTO wms.movements(movement_type,product_id,to_location_id,quantity) VALUES ('adjust','testwild',$1,1)",
            partial_scope["location_id"],
        )
        item_id = await c.fetchval(
            "SELECT item_id FROM wms.fbs_shipment_items WHERE shipment_id=$1", shipment_id
        )
    await endpoint.retry_shipment_item(item_id, pool=kiz_pool)
    async with kiz_pool.acquire() as c:
        assert (
            await c.fetchval("SELECT sum(quantity) FROM wms.movements WHERE movement_type='ship'")
            == 13
        )
        assert await c.fetchval("SELECT count(*) FROM wms.fbs_tasks WHERE is_shipped") == 13


@pytest.mark.asyncio
async def test_postgres_unexpected_error_rolls_back_all_physical_effects(
    kiz_pool, partial_scope, monkeypatch
):
    from app.infrastructure.database.repositories.fbs_kiz_repository import FbsKizRepository

    original = FbsKizRepository.record_shipped_kiz

    async def fail_after_kiz_event(self, connection, **kwargs):
        await original(self, connection, **kwargs)
        raise RuntimeError("Injected failure after physical movement and KIZ event")

    monkeypatch.setattr(FbsKizRepository, "record_shipped_kiz", fail_after_kiz_event)
    raw = request()
    raw[0]["kiz_bindings"][-1]["kiz_code"] = "PARTIAL-K14"
    shipment_id = await ingest(kiz_pool, raw)
    async with kiz_pool.acquire() as c:
        assert (
            await c.fetchval("SELECT count(*) FROM wms.movements WHERE movement_type='ship'") == 0
        )
        assert await c.fetchval("SELECT count(*) FROM wms.kiz_operations") == 0
        assert await c.fetchval("SELECT count(*) FROM wms.kiz_movement_links") == 0
        assert (
            await c.fetchval("SELECT count(*) FROM wms.kiz_events WHERE event_type='shipped'") == 0
        )
        assert (
            await c.fetchval("SELECT count(*) FROM wms.kiz WHERE lifecycle_status='registered'")
            == 15
        )
        assert await c.fetchval("SELECT count(*) FROM wms.fbs_tasks WHERE is_shipped") == 0
        assert (
            await c.fetchval(
                "SELECT count(*) FROM wms.fbs_shipment_task_results WHERE details ? 'input_validation_error'"
            )
            == 2
        )
        item_id = await c.fetchval(
            "SELECT item_id FROM wms.fbs_shipment_items WHERE shipment_id=$1", shipment_id
        )
    monkeypatch.setattr(FbsKizRepository, "record_shipped_kiz", original)
    await endpoint.retry_shipment_item(item_id, pool=kiz_pool)
    async with kiz_pool.acquire() as c:
        assert (
            await c.fetchval("SELECT sum(quantity) FROM wms.movements WHERE movement_type='ship'")
            == 13
        )


@pytest.mark.asyncio
async def test_postgres_local_pending_retry_still_obeys_max_retries(kiz_pool, partial_scope):
    raw = request()
    raw[0]["kiz_bindings"][-1]["kiz_code"] = "NOT-REGISTERED-YET"
    shipment_id = await ingest(kiz_pool, raw)
    async with kiz_pool.acquire() as c:
        item = await c.fetchrow(
            "SELECT * FROM wms.fbs_shipment_items WHERE shipment_id=$1", shipment_id
        )
        assert item["status"] == "pending_retry"
        assert item["next_retry_at"] is not None
        assert (
            await c.fetchval("SELECT sum(quantity) FROM wms.movements WHERE movement_type='ship'")
            == 14
        )
    for _ in range(item["max_retries"]):
        await endpoint.retry_shipment_item(item["item_id"], pool=kiz_pool)
    async with kiz_pool.acquire() as c:
        final = await c.fetchrow(
            "SELECT * FROM wms.fbs_shipment_items WHERE item_id=$1", item["item_id"]
        )
        assert final["status"] == "retry_exhausted"
        assert final["retry_count"] == item["max_retries"]
        assert final["next_retry_at"] is None
        assert (
            await c.fetchval("SELECT outcome FROM wms.fbs_shipment_task_results WHERE task_id=15")
            == "failed"
        )
        assert (
            await c.fetchval("SELECT sum(quantity) FROM wms.movements WHERE movement_type='ship'")
            == 14
        )
