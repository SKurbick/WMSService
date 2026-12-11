"""Receipt batch contracts and real PostgreSQL ledger/concurrency regression tests."""

import asyncio
from decimal import Decimal

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.v1.router import api_router
from app.infrastructure.database.connection import get_db_pool
from app.middleware.error_handler import add_exception_handlers
from app.core.services.batch_stock import allocate_stock, InsufficientBatchStock


def test_allocation_never_spends_identified_units_and_is_all_or_nothing():
    rows = [
        dict(batch_number=None, quantity=Decimal("4"), identified=3),
        dict(batch_number="A", quantity=Decimal("2.5"), identified=0),
    ]
    assert [(a.batch_number, a.quantity) for a in allocate_stock(rows, 3)] == [(None, 1), ("A", 2)]
    with pytest.raises(InsufficientBatchStock):
        allocate_stock(rows, 4)
    with pytest.raises(InsufficientBatchStock):
        allocate_stock(rows, Decimal("3.5"), whole_units=True)


@pytest.fixture
async def batch_env(kiz_pool):
    async with kiz_pool.acquire() as c:
        await c.execute(
            """INSERT INTO public.products(id,name,is_active,is_kit,kit_components) VALUES
            ('part','Component',true,false,NULL),('other','Other',true,false,NULL),
            ('kit','Kit',true,true,'{"part":2}'::jsonb)"""
        )
        root = dict(
            await c.fetchrow("INSERT INTO wms.locations(name,level) VALUES('BATCH',0) RETURNING *")
        )
        zone = dict(
            await c.fetchrow(
                "INSERT INTO wms.locations(name,level,parent_location_id) VALUES('ZONE',1,$1) RETURNING *",
                root["location_id"],
            )
        )
        child = dict(
            await c.fetchrow(
                "INSERT INTO wms.locations(name,level,parent_location_id) VALUES('CELL',2,$1) RETURNING *",
                zone["location_id"],
            )
        )
        destination = dict(
            await c.fetchrow(
                "INSERT INTO wms.locations(name,level,parent_location_id) VALUES('DEST',1,$1) RETURNING *",
                root["location_id"],
            )
        )
        await c.executemany(
            """INSERT INTO wms.operation_locations(operation_code,location_id,location_code,scope,is_active)
            VALUES($1,$2,$3,'direct',true)""",
            [
                (op, zone["location_id"], zone["location_code"])
                for op in ("kit_operations", "re_sorting_operations")
            ],
        )
        await c.executemany(
            "INSERT INTO wms.receipt_items(guid,product_id,quantity,document_number) VALUES($1,'part',10,$2)",
            [("A", "DOC-A"), ("B", "DOC-B")],
        )
    app = FastAPI()
    app.include_router(api_router, prefix="/api")
    app.dependency_overrides[get_db_pool] = lambda: kiz_pool
    add_exception_handlers(app)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, kiz_pool, zone, child, destination


async def receive(client, location, quantity, batch=None, product="part"):
    r = await client.post(
        "/api/movements",
        json=[
            dict(
                movement_type="receive",
                product_id=product,
                to_location_code=location["location_code"],
                quantity=quantity,
                batch_number=batch,
            )
        ],
    )
    assert r.status_code == 201, r.text


def kit_request(zone, **extra):
    return dict(
        operation_type="assembly",
        kit_product_id="kit",
        quantity="2",
        author="test",
        location_code=zone["location_code"],
        **extra,
    )


def sort_request(zone, **extra):
    return dict(
        from_product_id="part",
        to_product_id="other",
        quantity=3,
        author="test",
        reason="test",
        location_code=zone["location_code"],
        **extra,
    )


@pytest.mark.asyncio
async def test_old_request_stays_unbatched_auto_assembly_splits_sources_and_history(batch_env):
    client, pool, zone, _, _ = batch_env
    await receive(client, zone, 1)
    await receive(client, zone, 2, "A")
    await receive(client, zone, 4, "B")
    old = await client.post("/api/kit-operations", json=kit_request(zone))
    assert old.status_code == 409, old.text
    r = await client.post("/api/kit-operations", json=kit_request(zone, stock_selection="auto"))
    assert r.status_code == 201, r.text
    data = r.json()
    sources = [i for i in data["items"] if i["role"] == "component_consumption"]
    assert [(i["batch_number"], Decimal(i["total_quantity"])) for i in sources] == [
        (None, 1),
        ("A", 2),
        ("B", 1),
    ]
    assert [i["batch_number"] for i in data["items"] if i["role"] == "kit_result"] == [None]
    history = await client.get(f"/api/kit-operations/{data['operation_id']}")
    assert history.status_code == 200, history.text
    assert [i["document_number"] for i in history.json()["items"][:3]] == [None, "DOC-A", "DOC-B"]
    async with pool.acquire() as c:
        assert (
            await c.fetchval(
                "SELECT quantity FROM wms.inventory WHERE product_id='kit' AND batch_number IS NULL"
            )
            == 2
        )
        assert (
            await c.fetchval(
                "SELECT quantity FROM wms.inventory WHERE product_id='part' AND batch_number='B'"
            )
            == 3
        )


@pytest.mark.asyncio
async def test_exact_batch_never_falls_back_and_insufficient_auto_rolls_back(batch_env):
    client, pool, zone, _, _ = batch_env
    await receive(client, zone, 2, "A")
    await receive(client, zone, 1, "B")
    for fields in (
        dict(stock_selection="auto"),
        dict(stock_selection="auto", source_batches={"part": "A"}),
    ):
        r = await client.post("/api/kit-operations", json=kit_request(zone, **fields))
        assert r.status_code == 409, r.text
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM wms.kit_operations") == 0
        assert (
            await c.fetchval("SELECT sum(quantity) FROM wms.inventory WHERE product_id='part'") == 3
        )


@pytest.mark.asyncio
async def test_re_sorting_preserves_each_source_batch_and_renumbering_is_live(batch_env):
    client, pool, zone, _, _ = batch_env
    await receive(client, zone, 1, "A")
    await receive(client, zone, 2, "B")
    old = await client.post("/api/re-sorting-operations", json=sort_request(zone))
    assert old.status_code == 409, old.text
    r = await client.post(
        "/api/re-sorting-operations", json=sort_request(zone, stock_selection="auto")
    )
    assert r.status_code == 201, r.text
    items = r.json()["items"]
    assert [
        (i["batch_number"], i["quantity"]) for i in items if i["role"] == "target_incoming"
    ] == [("A", 1), ("B", 2)]
    async with pool.acquire() as c:
        await c.execute("UPDATE wms.receipt_items SET document_number='RENAMED' WHERE guid='A'")
    history = await client.get(f"/api/re-sorting-operations/{r.json()['operation_id']}")
    assert history.status_code == 200, history.text
    assert all(
        i["document_number"] == "RENAMED"
        for i in history.json()["items"]
        if i["batch_number"] == "A"
    )
    doc = await client.get("/api/receipts/A/stock")
    assert doc.status_code == 200, doc.text
    assert doc.json()["document_number"] == "RENAMED"
    assert doc.json()["items"][0]["product_id"] == "other"


@pytest.mark.asyncio
async def test_disassembly_result_is_always_unbatched(batch_env):
    client, _, zone, _, _ = batch_env
    await receive(client, zone, 2, "A", product="kit")
    r = await client.post(
        "/api/kit-operations",
        json={**kit_request(zone, source_batches={"kit": "A"}), "operation_type": "disassembly"},
    )
    assert r.status_code == 201, r.text
    assert [(i["role"], i["batch_number"]) for i in r.json()["items"]] == [
        ("kit_consumption", "A"),
        ("component_result", None),
    ]


@pytest.mark.asyncio
async def test_concurrent_auto_operations_have_one_winner(batch_env):
    client, pool, zone, _, _ = batch_env
    await receive(client, zone, 4, "A")
    responses = await asyncio.gather(
        *(
            client.post("/api/kit-operations", json=kit_request(zone, stock_selection="auto"))
            for _ in range(2)
        )
    )
    assert sorted(r.status_code for r in responses) == [201, 409]
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT quantity FROM wms.inventory WHERE product_id='kit'") == 2


@pytest.mark.asyncio
async def test_zone_documents_include_subtree_and_containers_without_double_count(batch_env):
    client, pool, zone, child, _ = batch_env
    async with pool.acquire() as c:
        await c.execute(
            """UPDATE wms.receipt_items
            SET supplier_name='Supplier A',supplier_code='SUP-A' WHERE guid='A'"""
        )
    await receive(client, child, 5, "A")
    r = await client.post(
        "/api/containers/register",
        json=dict(
            qr_code="BATCH-BOX",
            container_type="box",
            location_code=child["location_code"],
            contents=[],
        ),
    )
    assert r.status_code == 201, r.text
    payload = dict(
        container_id=r.json()["container_id"],
        author="test",
        source_system="test",
        external_operation_id="fill",
        items=[dict(external_line_id="1", product_id="part", quantity="2", batch_number="A")],
    )
    r = await client.post("/api/container-operations/fill", json=payload)
    assert r.status_code == 201, r.text
    r = await client.get("/api/receipts", params=dict(location_code=zone["location_code"]))
    assert r.status_code == 200, r.text
    item = r.json()["items"][0]
    assert item["guid"] == "A" and Decimal(item["total_quantity"]) == 5
    assert item["supplier_name"] == "Supplier A"
    assert item["supplier_code"] == "SUP-A"
    assert Decimal(item["loose_quantity"]) == 3 and Decimal(item["contained_quantity"]) == 2
    r = await client.get(
        "/api/receipts/A/stock", params=dict(location_code=zone["location_code"], limit=1, offset=1)
    )
    assert r.status_code == 200 and r.json()["total"] == 2 and len(r.json()["items"]) == 1, r.text
    assert (await client.get("/api/receipts/MISSING/stock")).status_code == 404
    assert (
        await client.get("/api/receipts", params=dict(location_code="MISSING"))
    ).status_code == 404


@pytest.mark.asyncio
async def test_zone_documents_supplier_nulls_and_pagination(batch_env):
    client, pool, zone, _, _ = batch_env
    async with pool.acquire() as c:
        await c.execute(
            """UPDATE wms.receipt_items
            SET supplier_name='Supplier A',supplier_code='SUP-A' WHERE guid='A'"""
        )
    await receive(client, zone, 2, "A")
    await receive(client, zone, 3, "B")
    # Multiple stock rows must not multiply quantities or split document groups.
    await receive(client, zone, 4, "A", product="other")
    params = dict(location_code=zone["location_code"], status="available", limit=1)
    first = await client.get("/api/receipts", params=params)
    second = await client.get("/api/receipts", params={**params, "offset": 1})
    assert first.status_code == second.status_code == 200
    assert first.json()["total"] == second.json()["total"] == 2
    a, b = first.json()["items"][0], second.json()["items"][0]
    assert a["guid"] == "A" and a["supplier_code"] == "SUP-A"
    assert a["product_count"] == 2 and Decimal(a["total_quantity"]) == 6
    assert b["guid"] == "B"
    assert b["supplier_name"] is None and b["supplier_code"] is None


@pytest.mark.asyncio
async def test_zone_documents_supplier_follows_latest_valid_legacy_header(batch_env):
    client, pool, zone, _, _ = batch_env
    async with pool.acquire() as c:
        await c.execute("DELETE FROM wms.receipt_items WHERE guid='B'")
        await c.executemany(
            """INSERT INTO public.supply_to_sellers_warehouse
            (guid,document_number,supplier_name,supplier_code,local_vendor_code,
             update_document_datetime,is_valid)
            VALUES('B',$1,$2,$3,'part',$4::text::timestamp,$5)""",
            [
                ("OLD-B", "Old supplier", "OLD", "2026-01-01", True),
                ("LATEST-B", "Latest supplier", "LATEST", "2026-02-01", True),
                ("INVALID-B", "Invalid supplier", "INVALID", "2099-01-01", False),
            ],
        )
    await receive(client, zone, 3, "B")
    r = await client.get("/api/receipts", params=dict(location_code=zone["location_code"]))
    assert r.status_code == 200, r.text
    assert r.json()["total"] == 1
    item = r.json()["items"][0]
    assert item["guid"] == "B" and item["document_number"] == "LATEST-B"
    assert item["supplier_name"] == "Latest supplier" and item["supplier_code"] == "LATEST"
    assert Decimal(item["total_quantity"]) == 3


@pytest.mark.asyncio
async def test_mixed_kiz_and_receipt_batch_fill_extract_move(batch_env):
    client, pool, zone, _, destination = batch_env
    await receive(client, zone, 2)
    await receive(client, zone, 5, "A")
    r = await client.post(
        "/api/kiz/assign",
        json=dict(
            kiz_code="BATCH-KIZ",
            product_id="part",
            location_code=zone["location_code"],
            author="test",
        ),
    )
    assert r.status_code == 201, r.text
    r = await client.post(
        "/api/containers/register",
        json=dict(
            qr_code="MIXED", container_type="box", location_code=zone["location_code"], contents=[]
        ),
    )
    assert r.status_code == 201, r.text
    cid = r.json()["container_id"]
    payload = dict(
        container_id=cid,
        author="test",
        source_system="test",
        external_operation_id="fill",
        items=[
            dict(external_line_id="1", product_id="part", quantity="1", kiz_codes=["BATCH-KIZ"]),
            dict(external_line_id="2", product_id="part", quantity="5", batch_number="A"),
        ],
    )
    r = await client.post("/api/container-operations/fill", json=payload)
    assert r.status_code == 201, r.text
    r = await client.post(
        "/api/container-operations/extract",
        json={
            **payload,
            "external_operation_id": "extract",
            "items": [
                dict(external_line_id="1", product_id="part", quantity="5", batch_number="A")
            ],
        },
    )
    assert r.status_code == 201, r.text
    r = await client.post(
        "/api/container-operations/fill",
        json={**payload, "external_operation_id": "refill", "items": [payload["items"][1]]},
    )
    assert r.status_code == 201, r.text
    r = await client.post(
        "/api/container-operations/move",
        json=dict(
            container_id=cid,
            to_location_code=destination["location_code"],
            author="test",
            source_system="test",
            external_operation_id="move",
        ),
    )
    assert r.status_code == 201, r.text
    async with pool.acquire() as c:
        assert (
            await c.fetchval(
                "SELECT quantity FROM wms.inventory WHERE batch_number='A' AND container_code='MIXED' AND location_id=$1",
                destination["location_id"],
            )
            == 5
        )
        assert not await c.fetch("SELECT * FROM wms.check_kiz_holder_integrity()")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["legacy", "task_level"])
async def test_fbs_multiple_batches_link_each_task_to_actual_movement_and_retry_is_safe(
    batch_env, monkeypatch, mode
):
    from app.core.schemas.write_off_fbs import WriteOffAccordingToFBS
    from app.handlers.write_off_fbs_handler import handle_write_off_fbs
    from app.shared.config import settings

    client, pool, zone, _, _ = batch_env
    monkeypatch.setattr(settings, "FBS_LOCATION_CODE", zone["location_code"])
    monkeypatch.setattr(settings, "FBS_TASK_PROCESSING_MODE", mode)
    await receive(client, zone, 1)
    await receive(client, zone, 2, "A")
    await receive(client, zone, 2, "B")
    request = WriteOffAccordingToFBS(
        author="test",
        supply_id="test",
        product_id="part",
        warehouse_id=1,
        delivery_type="fbs",
        account="test",
        quantity=4,
        assembly_tasks=["1", "2", "3", "4"],
    )
    await handle_write_off_fbs([request], pool)
    await handle_write_off_fbs([request], pool)
    async with pool.acquire() as c:
        rows = await c.fetch(
            """SELECT t.task_id,m.batch_number FROM wms.fbs_tasks t
            JOIN wms.movements m ON m.movement_id=t.movement_id AND m.created_at=t.movement_created_at
            WHERE t.is_shipped ORDER BY t.task_id"""
        )
        assert [r["batch_number"] for r in rows] == [None, "A", "A", "B"]
        assert (
            await c.fetchval("SELECT sum(quantity) FROM wms.inventory WHERE product_id='part'") == 1
        )
        assert (
            await c.fetchval("SELECT sum(quantity) FROM wms.movements WHERE movement_type='ship'")
            == 4
        )
        if mode == "task_level":
            assert (
                await c.fetchval(
                    """SELECT count(*) FROM wms.fbs_shipment_task_results r
                JOIN wms.movements m ON m.movement_id=r.movement_id AND m.created_at=r.movement_created_at
                WHERE r.outcome='written_off'"""
                )
                == 4
            )


@pytest.mark.asyncio
async def test_fbs_kiz_bound_unit_stays_unbatched_anonymous_units_use_receipts(
    batch_env, monkeypatch
):
    from app.core.schemas.write_off_fbs import WriteOffAccordingToFBS
    from app.handlers.write_off_fbs_handler import handle_write_off_fbs
    from app.shared.config import settings

    client, pool, zone, _, _ = batch_env
    monkeypatch.setattr(settings, "FBS_LOCATION_CODE", zone["location_code"])
    monkeypatch.setattr(settings, "FBS_TASK_PROCESSING_MODE", "task_level")
    await receive(client, zone, 1)
    await receive(client, zone, 3, "A")
    r = await client.post(
        "/api/kiz/assign",
        json=dict(
            kiz_code="FBS-BATCH-KIZ",
            product_id="part",
            location_code=zone["location_code"],
            author="test",
        ),
    )
    assert r.status_code == 201, r.text
    request = WriteOffAccordingToFBS(
        author="test",
        supply_id="test",
        product_id="part",
        warehouse_id=1,
        delivery_type="fbs",
        account="test",
        quantity=4,
        assembly_tasks=["1", "2", "3", "4"],
        kiz_bindings=[dict(assembly_task="1", kiz_code="FBS-BATCH-KIZ")],
    )
    await handle_write_off_fbs([request], pool)
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM wms.fbs_tasks WHERE is_shipped") == 4
        rows = await c.fetch(
            "SELECT batch_number,quantity FROM wms.movements WHERE movement_type='ship' ORDER BY batch_number NULLS FIRST"
        )
        assert [(r["batch_number"], r["quantity"]) for r in rows] == [(None, 1), ("A", 3)]
        assert (
            await c.fetchval("SELECT lifecycle_status FROM wms.kiz WHERE kiz_code='FBS-BATCH-KIZ'")
            == "shipped"
        )


@pytest.mark.asyncio
async def test_report_multiple_receives_does_not_multiply_stock_and_null_is_exact(batch_env):
    from app.infrastructure.database.queries.reports import GET_BATCHES_REPORT

    client, pool, zone, _, _ = batch_env
    await receive(client, zone, 2, "A")
    await receive(client, zone, 3, "A")
    await receive(client, zone, 5)
    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO wms.movements(movement_type,product_id,to_location_id,quantity,batch_number) VALUES('receive','part',$1,7,'')",
            zone["location_id"],
        )
        rows = await c.fetch(GET_BATCHES_REPORT, "part")
        assert next(r["total_quantity"] for r in rows if r["batch_number"] == "A") == 5
    r = await client.post(
        "/api/movements",
        json=[
            dict(
                movement_type="ship",
                product_id="part",
                quantity=2,
                from_location_code=zone["location_code"],
            )
        ],
    )
    assert r.status_code == 201, r.text
    async with pool.acquire() as c:
        assert (
            await c.fetchval("SELECT quantity FROM wms.inventory WHERE batch_number IS NULL") == 3
        )
        assert await c.fetchval("SELECT quantity FROM wms.inventory WHERE batch_number=''") == 7
    r = await client.post(
        "/api/movements",
        json=[
            dict(
                movement_type="receive",
                product_id="part",
                quantity=1,
                to_location_code=zone["location_code"],
                batch_number="",
            )
        ],
    )
    assert r.status_code == 422, r.text


@pytest.mark.asyncio
async def test_daily_history_and_turnover_keep_aggregate_contract_with_multiple_batches(batch_env):
    from datetime import datetime, timezone

    client, pool, zone, child, _ = batch_env
    async with pool.acquire() as c:

        async def move(sku, batch, kind, quantity, day, source=None, target=None):
            await c.execute(
                """INSERT INTO wms.movements(product_id,batch_number,movement_type,quantity,
                   created_at,from_location_id,to_location_id) VALUES($1,$2,$3,$4,$5,$6,$7)""",
                sku,
                batch,
                kind,
                quantity,
                datetime(2026, 7, day, 9, tzinfo=timezone.utc),
                source,
                target,
            )

        for sku, a, b in [("part", None, None), ("other", "A", "B")]:
            await move(sku, a, "receive", 6, 1, target=zone["location_id"])
            await move(sku, b, "receive", 4, 1, target=zone["location_id"])
            await move(sku, a, "receive", 5, 2, target=zone["location_id"])
            await move(sku, a, "ship", 1, 2, source=zone["location_id"])
            await move(sku, b, "ship", 1, 2, source=zone["location_id"])
            await move(
                sku, b, "transfer", 1, 2, source=zone["location_id"], target=child["location_id"]
            )
    params = dict(date_from="2026-07-02", date_to="2026-07-03")
    r = await client.get("/api/inventory-history/daily-balances", params=params)
    assert r.status_code == 200, r.text
    by_sku = {item["product_id"]: item for item in r.json()["items"]}
    assert by_sku["part"]["days"] == by_sku["other"]["days"]
    assert by_sku["part"]["days"][0] == dict(
        date="2026-07-02",
        opening_quantity=10,
        incoming_quantity=6,
        outgoing_quantity=3,
        closing_quantity=13,
    )
    assert by_sku["part"]["days"][1] == dict(
        date="2026-07-03",
        opening_quantity=13,
        incoming_quantity=0,
        outgoing_quantity=0,
        closing_quantity=13,
    )
    assert set(by_sku["part"]) == {"product_id", "product_name", "days"}
    for group in ("day", "month"):
        r = await client.get(
            "/api/inventory-history/daily-turnover", params={**params, "group_by": group}
        )
        assert r.status_code == 200, r.text
        items = {i["product_id"]: i for i in r.json()["items"]}
        assert (
            items["part"]["totals"]
            == items["other"]["totals"]
            == dict(received_quantity=5, shipped_quantity=2)
        )
    for sku in ("part", "other"):
        r = await client.get(f"/api/inventory/product/{sku}")
        assert r.status_code == 200, r.text
        assert sum(item["quantity"] for item in r.json()) == 13
    r = await client.get(
        "/api/inventory-history/daily-balances",
        params={**params, "location_id": zone["location_id"]},
    )
    assert r.status_code == 200, r.text
    assert all(item["days"][-1]["closing_quantity"] == 12 for item in r.json()["items"])
    r = await client.get(
        "/api/inventory-history/daily-balances",
        params={**params, "location_id": zone["location_id"], "include_subtree": True},
    )
    assert r.status_code == 200, r.text
    assert all(item["days"][-1]["closing_quantity"] == 13 for item in r.json()["items"])


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["legacy", "task_level"])
async def test_unified_fbs_history_contains_every_batch_and_does_not_duplicate_movements(
    batch_env, monkeypatch, mode
):
    from app.core.schemas.write_off_fbs import WriteOffAccordingToFBS
    from app.handlers.write_off_fbs_handler import handle_write_off_fbs
    from app.shared.config import settings

    client, pool, zone, _, _ = batch_env
    monkeypatch.setattr(settings, "FBS_LOCATION_CODE", zone["location_code"])
    monkeypatch.setattr(settings, "FBS_TASK_PROCESSING_MODE", mode)
    await receive(client, zone, 1)
    await receive(client, zone, 2, "A")
    await receive(client, zone, 1, "B")
    request = WriteOffAccordingToFBS(
        author="test",
        supply_id="test",
        product_id="part",
        warehouse_id=1,
        delivery_type="fbs",
        account="test",
        quantity=4,
        assembly_tasks=["1", "2", "3", "4"],
    )
    shipment_id = await handle_write_off_fbs([request], pool)
    async with pool.acquire() as c:
        today = await c.fetchval("SELECT (now() AT TIME ZONE 'Europe/Moscow')::date")
        # A legacy duplicate ID in another partition must not hide an unrelated row
        # or make an exact task→movement coordinate ambiguous in this shipment.
        await c.execute(
            """INSERT INTO wms.movements(movement_id,created_at,movement_type,product_id,quantity,to_location_id)
            SELECT movement_id,created_at-interval '1 day','receive','other',9,$1
            FROM wms.movements WHERE movement_type='ship' ORDER BY movement_id LIMIT 1""",
            zone["location_id"],
        )
    detail = await client.get(f"/api/operations-history/fbs_shipment:{shipment_id}")
    assert detail.status_code == 200, detail.text
    data = detail.json()
    assert (
        len(data["movements"]) == 3 and sum(Decimal(m["quantity"]) for m in data["movements"]) == 4
    )
    assert {m["batch_number"] for m in data["movements"]} == {None, "A", "B"}
    assert {m["document_number"] for m in data["movements"]} == {None, "DOC-A", "DOC-B"}
    assert data["items"][0]["movement_id"] is None
    assert data["items"][0]["movement_event_id"] is None
    assert data["items"][0]["movement_link_status"] == "resolved"
    assert len(data["items"][0]["movement_event_ids"]) == 3
    assert data["warnings"] == []
    params = dict(date_from=str(today), date_to=str(today), product_id="part")
    r = await client.get("/api/operations-history", params=params)
    assert r.status_code == 200, r.text
    assert r.json()["total"] == 4  # Three receives plus one FBS event, not three standalone ships.
    assert sum(i["source_type"] == "fbs_shipment" for i in r.json()["items"]) == 1
    r = await client.get("/api/operations-history", params={**params, "operation_type": "ship"})
    assert r.status_code == 200 and r.json()["total"] == 0, r.text
