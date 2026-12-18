import os
from pathlib import Path

import asyncpg
import pytest

from app.infrastructure.database.queries import stock_reservations as queries


ROOT = Path(__file__).resolve().parents[1]
DATABASE_URL = os.getenv("STOCK_AVAILABILITY_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="STOCK_AVAILABILITY_TEST_DATABASE_URL must point to an empty PostgreSQL database",
)


@pytest.mark.asyncio
async def test_availability_reports_new_tasks_separately():
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        transaction = conn.transaction()
        await transaction.start()
        try:
            await conn.execute("""
                CREATE SCHEMA wms;
                CREATE EXTENSION IF NOT EXISTS ltree;
                CREATE TABLE public.products (id text PRIMARY KEY);
                CREATE TABLE wms.locations (location_id int PRIMARY KEY, path ltree);
                CREATE TABLE wms.inventory (
                    product_id text, location_id int, status text, quantity numeric
                );
                CREATE FUNCTION wms.update_updated_at_column() RETURNS trigger
                LANGUAGE plpgsql AS $$ BEGIN NEW.updated_at = now(); RETURN NEW; END $$;

                INSERT INTO public.products VALUES ('mixed'), ('short'), ('only_new');
                INSERT INTO wms.locations VALUES (1, 'a'), (2, 'a.child'), (3, 'b');
                INSERT INTO wms.inventory VALUES
                    ('mixed', 1, 'available', 4), ('mixed', 2, 'available', 6),
                    ('mixed', 3, 'available', 5), ('mixed', 2, 'blocked', 20),
                    ('short', 1, 'available', 1);
            """)
            await conn.execute((ROOT / "scripts/migrations.sql").read_text())
            await conn.execute("""
                INSERT INTO wms.stock_reservation_orders
                    (product_id, external_order_id, external_status, is_reserved, reserved_qty)
                VALUES
                    ('mixed', 1, 'new', true, 1), ('mixed', 2, 'new', true, 1),
                    ('mixed', 3, 'new', true, 1), ('mixed', 4, 'processing', true, 2),
                    ('mixed', 5, 'fictitious', true, 1), ('mixed', 6, 'shipped', false, 1),
                    ('short', 7, 'processing', true, 3), ('only_new', 8, 'new', true, 1),
                    ('only_new', 9, 'new', false, 1);

                CREATE VIEW wms.existing_availability_consumer AS
                SELECT product_id, free_qty FROM wms.v_product_availability;
            """)
            migration = ROOT / "scripts/migrations/20261217_update_stock_availability.sql"
            await conn.execute(migration.read_text())
            await conn.execute(migration.read_text())

            mixed = await conn.fetchrow(queries.GET_PRODUCT_AVAILABILITY, "mixed")
            assert dict(mixed) == {
                "product_id": "mixed",
                "physical_qty": 15,
                "reserved_qty": 3,
                "new_assembly_task": 3,
                "free_qty": 12,
                "shortage_qty": 0,
            }
            absent = await conn.fetchrow(queries.GET_PRODUCT_AVAILABILITY, "absent")
            assert absent["new_assembly_task"] == absent["free_qty"] == 0

            reserved = await conn.fetch(
                queries.LIST_PRODUCT_AVAILABILITY, None, False, True, 100, 0
            )
            assert [row["product_id"] for row in reserved] == ["mixed", "only_new", "short"]
            assert reserved[1]["new_assembly_task"] == 1
            assert reserved[1]["shortage_qty"] == reserved[1]["reserved_qty"] == 0
            shortages = await conn.fetch(
                queries.LIST_PRODUCT_AVAILABILITY, None, True, False, 100, 0
            )
            assert [(row["product_id"], row["shortage_qty"]) for row in shortages] == [("short", 2)]

            totals = await conn.fetchrow(queries.GET_AVAILABILITY_TOTALS)
            assert dict(totals) == {
                "physical_qty": 16,
                "reserved_qty": 6,
                "new_assembly_task": 4,
                "free_qty": 10,
                "shortage_qty": 2,
                "products_total": 3,
                "products_with_shortage": 1,
                "products_with_active_reserve": 3,
            }

            location = await conn.fetch(queries.GET_LOCATION_SUBTREE_AVAILABILITY, 1)
            by_product = {row["product_id"]: row for row in location}
            assert dict(by_product["mixed"]) == dict(mixed) | {"physical_qty": 10, "free_qty": 7}
            assert by_product["only_new"]["new_assembly_task"] == 1
            assert by_product["only_new"]["free_qty"] == 0
        finally:
            await transaction.rollback()
    finally:
        await conn.close()
