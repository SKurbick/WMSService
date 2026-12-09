"""HTTP characterization of every /reports endpoint with receipt batches.

TOP/ABC and historical turnover tests expose existing semantics; they are not an
approval of those metrics as counts of logical operations or historical averages.
"""

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from test_document_batches import batch_env, receive  # noqa: F401


async def ledger(c, zone, sku, quantity, day, *, batch=None, kind="receive"):
    await c.execute(
        """INSERT INTO wms.movements(product_id,batch_number,movement_type,quantity,
           created_at,from_location_id,to_location_id) VALUES($1,$2,$3,$4,$5,$6,$7)""",
        sku,
        batch,
        kind,
        quantity,
        datetime(2026, 7, day, 9, tzinfo=timezone.utc),
        zone["location_id"] if kind == "ship" else None,
        zone["location_id"] if kind == "receive" else None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("batched", [False, True])
async def test_top_and_abc_expose_batch_dependent_activity_and_classification(
    batch_env, monkeypatch, batched
):
    from app.core.schemas.write_off_fbs import WriteOffAccordingToFBS
    from app.handlers.write_off_fbs_handler import handle_write_off_fbs
    from app.shared.config import settings

    client, pool, zone, _, _ = batch_env
    monkeypatch.setattr(settings, "FBS_LOCATION_CODE", zone["location_code"])
    monkeypatch.setattr(settings, "FBS_TASK_PROCESSING_MODE", "task_level")
    async with pool.acquire() as c:
        today = await c.fetchval("SELECT current_date")
        sources = [("A", 1), ("B", 2), ("C", 1)] if batched else [(None, 4)]
        for batch, quantity in sources:
            await c.execute(
                """INSERT INTO wms.movements(product_id,batch_number,movement_type,
                quantity,to_location_id,created_at) VALUES('part',$1,'receive',$2,$3,now()-interval '1 day')""",
                batch,
                quantity,
                zone["location_id"],
            )
    # Nine unrelated operations are unchanged between the two variants.
    for _ in range(9):
        await receive(client, zone, 1, product="kit")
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
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM wms.fbs_shipments") == 1
        assert await c.fetchval("SELECT count(*) FROM wms.fbs_tasks WHERE is_shipped") == 4
    params = dict(from_date=str(today), to_date=str(today))
    top = await client.get("/api/reports/top-products", params=params)
    abc = await client.get("/api/reports/abc-analysis", params=params)
    assert top.status_code == abc.status_code == 200, (top.text, abc.text)
    top = {i["product_id"]: i for i in top.json()}
    abc = {i["product_id"]: i for i in abc.json()}
    assert top["part"]["total_moved"] == 4  # One real FBS shipment of four units in both cases.
    assert top["part"]["movements_count"] == (3 if batched else 1)
    assert abc["kit"]["movements_count"] == 9 and abc["kit"]["total_quantity"] == 9
    # Even the class of an unrelated unchanged SKU is affected by the FBS split.
    assert abc["kit"]["abc_class"] == ("A" if batched else "B")


@pytest.mark.asyncio
async def test_zones_report_does_not_duplicate_units_products_or_locations(batch_env):
    client, pool, zone, _, _ = batch_env
    async with pool.acquire() as c:
        await c.execute(
            "UPDATE wms.locations SET zone_type='storage' WHERE location_id=$1", zone["location_id"]
        )
    await receive(client, zone, 3)
    before = await client.get("/api/reports/zones")
    assert before.status_code == 200, before.text
    for batch in ("A", "B", "C"):
        await receive(client, zone, 1, batch, product="other")
    after = await client.get("/api/reports/zones")
    assert after.status_code == 200, after.text
    assert (
        sum(r["total_units"] for r in after.json()) - sum(r["total_units"] for r in before.json())
        == 3
    )
    assert (
        sum(r["occupied_locations"] for r in before.json())
        == sum(r["occupied_locations"] for r in after.json())
        == 1
    )
    assert sum(r["products_count"] for r in before.json()) == 1
    assert sum(r["products_count"] for r in after.json()) == 2


@pytest.mark.asyncio
async def test_turnover_quantity_is_batch_independent_but_average_is_current_stock(batch_env):
    client, pool, zone, _, _ = batch_env
    async with pool.acquire() as c:
        await ledger(c, zone, "part", 10, 1)
        await ledger(c, zone, "part", 4, 2, kind="ship")
        for batch, quantity in (("A", 3), ("B", 3), ("C", 4)):
            await ledger(c, zone, "other", quantity, 1, batch=batch)
        for batch, quantity in (("A", 2), ("B", 1), ("C", 1)):
            await ledger(c, zone, "other", quantity, 2, batch=batch, kind="ship")
    params = dict(from_date="2026-07-01", to_date="2026-07-02")
    r = await client.get("/api/reports/turnover", params=params)
    assert r.status_code == 200, r.text
    rows = {i["product_id"]: i for i in r.json()}
    for field in ("shipped_quantity", "avg_inventory", "turnover_ratio", "days_of_inventory"):
        assert rows["part"][field] == rows["other"][field]
    assert rows["part"]["shipped_quantity"] == 4
    assert Decimal(rows["part"]["avg_inventory"]) == 6
    # A receipt outside the requested historical period changes its "average".
    async with pool.acquire() as c:
        await ledger(c, zone, "part", 100, 20)
    r = await client.get("/api/reports/turnover", params=params)
    assert r.status_code == 200, r.text
    changed = {i["product_id"]: i for i in r.json()}
    assert changed["part"]["shipped_quantity"] == 4
    assert Decimal(changed["part"]["avg_inventory"]) == 106
    assert Decimal(changed["other"]["avg_inventory"]) == 6


@pytest.mark.asyncio
async def test_batches_report_counts_repeated_receipts_and_container_stock_once(batch_env):
    client, _, zone, _, _ = batch_env
    await receive(client, zone, 2, "A")
    await receive(client, zone, 3, "A")
    r = await client.post(
        "/api/containers/register",
        json=dict(
            qr_code="REPORT-BOX",
            container_type="box",
            location_code=zone["location_code"],
            contents=[],
        ),
    )
    assert r.status_code == 201, r.text
    r = await client.post(
        "/api/container-operations/fill",
        json=dict(
            container_id=r.json()["container_id"],
            author="test",
            source_system="test",
            external_operation_id="report-fill",
            items=[dict(external_line_id="1", product_id="part", quantity="2", batch_number="A")],
        ),
    )
    assert r.status_code == 201, r.text
    r = await client.get("/api/reports/batches", params=dict(product_id="part"))
    assert r.status_code == 200, r.text
    assert len(r.json()) == 1
    assert r.json()[0]["total_quantity"] == 5
    assert r.json()[0]["document_number"] == "DOC-A"


@pytest.mark.asyncio
async def test_stock_and_identity_summaries_do_not_multiply_with_batches(batch_env):
    client, _, zone, _, _ = batch_env
    await receive(client, zone, 2)
    r = await client.post(
        "/api/kiz/assign",
        json=dict(
            kiz_code="REPORT-KIZ",
            product_id="part",
            location_code=zone["location_code"],
            author="test",
        ),
    )
    assert r.status_code == 201, r.text
    before = await client.get("/api/kiz-reports/summary", params=dict(product_id="part"))
    assert before.status_code == 200, before.text
    for batch in ("A", "B", "C"):
        await receive(client, zone, 1, batch)
    after = await client.get("/api/kiz-reports/summary", params=dict(product_id="part"))
    assert after.status_code == 200, after.text
    assert before.json()["totals"] == after.json()["totals"]
    for path in (
        "/api/inventory/summary",
        "/api/inventory/location/" + str(zone["location_id"]) + "/recursive-summary",
    ):
        r = await client.get(path)
        assert r.status_code == 200, r.text
        row = next(i for i in r.json() if i["product_id"] == "part")
        assert row["total_quantity"] == 5
        assert row["locations_count"] == 1
    r = await client.get("/api/inventory/product/part/availability")
    assert r.status_code == 200, r.text
    assert Decimal(r.json()["physical_qty"]) == 5


@pytest.mark.asyncio
async def test_report_period_excludes_exact_midnight_of_following_day(batch_env):
    client, pool, zone, _, _ = batch_env
    async with pool.acquire() as c:
        for at, kind, quantity in (
            (datetime(2026, 6, 30, 23, 59, 59, tzinfo=timezone.utc), "receive", 3),
            (datetime(2026, 7, 1, 0, tzinfo=timezone.utc), "receive", 5),
            (datetime(2026, 7, 1, 23, 59, 59, tzinfo=timezone.utc), "receive", 7),
            (datetime(2026, 7, 2, 0, tzinfo=timezone.utc), "receive", 11),
            (datetime(2026, 7, 1, 12, tzinfo=timezone.utc), "ship", 1),
            (datetime(2026, 7, 2, 0, tzinfo=timezone.utc), "ship", 1),
        ):
            await c.execute(
                """INSERT INTO wms.movements(product_id,movement_type,quantity,
                created_at,from_location_id,to_location_id) VALUES('part',$1,$2,$3,$4,$5)""",
                kind,
                quantity,
                at,
                zone["location_id"] if kind == "ship" else None,
                zone["location_id"] if kind == "receive" else None,
            )
    params = dict(from_date="2026-07-01", to_date="2026-07-01")
    for path, field, expected in (
        ("top-products", "total_moved", 13),
        ("abc-analysis", "total_quantity", 13),
        ("turnover", "shipped_quantity", 1),
    ):
        r = await client.get("/api/reports/" + path, params=params)
        assert r.status_code == 200, r.text
        assert len(r.json()) == 1 and r.json()[0][field] == expected, r.text
