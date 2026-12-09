"""Copy WMS reference data and COMPLETE recent receipts into an empty test stand.

Source is always read-only in a repeatable-read snapshot. By default the target
transaction is rolled back; --apply commits. Existing target data is never reset.
No users, credentials, production inventory, queues or integration settings copied.
"""

import argparse
import asyncio
import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import asyncpg
from dotenv import dotenv_values

try:
    from scripts.bootstrap_test_db import ROOT, connection_options, validate_target
except ModuleNotFoundError:  # Running the file directly from the repository root.
    from bootstrap_test_db import ROOT, connection_options, validate_target


TABLES = (
    "public.products",
    "wms.locations",
    "wms.operation_locations",
    "public.supply_to_sellers_warehouse",
    "wms.receipt_items",
)

SELECT_PRODUCTS = """
WITH docs AS (
    SELECT r.guid,
           max(COALESCE(r.supply_date,r.document_created_at,r.created_at)) AS document_at
    FROM wms.receipt_items r
    LEFT JOIN public.products p ON p.id=r.product_id
    GROUP BY r.guid
    HAVING bool_and(p.id IS NOT NULL)
       AND bool_and(r.event_status IN ('Проведён','Проведен'))
       AND sum(r.quantity)>0
), latest AS (
    SELECT DISTINCT ON (r.product_id) r.product_id,r.guid,d.document_at
    FROM wms.receipt_items r JOIN docs d USING(guid)
    JOIN public.products p ON p.id=r.product_id
    WHERE r.quantity>0 AND p.is_active
    ORDER BY r.product_id,d.document_at DESC NULLS LAST,r.updated_at DESC,r.guid
)
SELECT * FROM latest ORDER BY document_at DESC NULLS LAST,product_id LIMIT $1
"""


def quote_identifier(value):
    return '"' + value.replace('"', '""') + '"'


def quote_table(value):
    schema, table = value.split(".")
    return f"{quote_identifier(schema)}.{quote_identifier(table)}"


def encode_json(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"Unsupported seed data type: {type(value).__name__}")


async def columns(conn, table):
    return [
        dict(row)
        for row in await conn.fetch(
            """
        SELECT a.attname AS name,format_type(a.atttypid,a.atttypmod) AS type
        FROM pg_attribute a WHERE a.attrelid=$1::regclass
            AND a.attnum>0 AND NOT a.attisdropped ORDER BY a.attnum
    """,
            table,
        )
    ]


def decode_records(rows, column_info):
    json_fields = {c["name"] for c in column_info if c["type"] in {"json", "jsonb"}}
    result = []
    for row in rows:
        record = dict(row)
        for field in json_fields:
            if isinstance(record.get(field), str):
                record[field] = json.loads(record[field])
        result.append(record)
    return result


def validate_documents(receipts, history, products):
    """Reject partial/stale current revisions instead of manufacturing missing lines."""
    product_ids = {row["id"] for row in products}
    if not receipts:
        raise ValueError("No complete receipts selected")
    current = {}
    for row in receipts:
        key = (row["guid"], row["product_id"])
        if key in current or row["quantity"] < 0 or row["product_id"] not in product_ids:
            raise ValueError("Invalid receipt snapshot or missing product")
        if row["event_status"] not in {"Проведён", "Проведен"}:
            raise ValueError("Receipt is not posted")
        if not row["guid"] or len(row["guid"]) > 50:
            raise ValueError("Receipt GUID is not a valid batch identifier")
        current[key] = row["quantity"]
    guids = {r["guid"] for r in receipts}
    if guids != {r["guid"] for r in history}:
        raise ValueError("Every selected document must have its legacy history")
    valid = {}
    for row in history:
        if row["is_valid"] is True:
            key = (row["guid"], row["local_vendor_code"])
            valid[key] = valid.get(key, Decimal(0)) + (row["quantity"] or Decimal(0))
    if any(current.get(key, 0) != valid.get(key, 0) for key in current.keys() | valid.keys()):
        raise ValueError("Current document revision does not match the WMS snapshot")


async def read_source(source_options, product_count):
    source = await asyncpg.connect(
        **source_options,
        timeout=15,
        command_timeout=60,
        server_settings={"default_transaction_read_only": "on", "search_path": "wms,public"},
    )
    try:
        async with source.transaction(isolation="repeatable_read", readonly=True):
            snapshot_at = await source.fetchval("SELECT transaction_timestamp()")
            metadata = {table: await columns(source, table) for table in TABLES}
            selected = await source.fetch(SELECT_PRODUCTS, product_count)
            if len(selected) != product_count:
                raise ValueError("Insufficient products with complete posted receipts")
            guids = sorted({row["guid"] for row in selected})
            raw = {
                "public.products": await source.fetch("SELECT * FROM public.products ORDER BY id"),
                "wms.locations": await source.fetch(
                    "SELECT * FROM wms.locations ORDER BY nlevel(path),location_id"
                ),
                "wms.operation_locations": await source.fetch(
                    "SELECT * FROM wms.operation_locations ORDER BY operation_location_id"
                ),
                # GUID selects the entire document, including all historical revisions.
                "public.supply_to_sellers_warehouse": await source.fetch(
                    "SELECT * FROM public.supply_to_sellers_warehouse WHERE guid=ANY($1::varchar[]) ORDER BY id",
                    guids,
                ),
                "wms.receipt_items": await source.fetch(
                    "SELECT * FROM wms.receipt_items WHERE guid=ANY($1::varchar[]) ORDER BY receipt_item_id",
                    guids,
                ),
            }
            data = {table: decode_records(rows, metadata[table]) for table, rows in raw.items()}
            validate_documents(
                data["wms.receipt_items"],
                data["public.supply_to_sellers_warehouse"],
                data["public.products"],
            )
            return snapshot_at, metadata, data, guids
    finally:
        await source.close()


async def require_unseeded(conn):
    if not await conn.fetchval("SELECT to_regclass('wms.test_schema_bootstrap')"):
        raise ValueError("Expected the explicitly bootstrapped standalone test database")
    if await conn.fetchval("SELECT to_regclass('wms.test_data_seed')"):
        raise ValueError("Test data has already been seeded; no changes made")
    tables = await conn.fetch(
        """
        SELECT n.nspname||'.'||c.relname AS name FROM pg_class c
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname IN ('wms','public') AND c.relkind::text IN ('r','p')
            AND NOT c.relispartition
            AND c.relname NOT IN ('test_schema_bootstrap','container_label_counter')
        ORDER BY 1
    """
    )
    occupied = await conn.fetch(
        " UNION ALL ".join(
            f"SELECT '{row['name']}' AS name WHERE EXISTS(SELECT 1 FROM {quote_table(row['name'])})"
            for row in tables
        )
    )
    if occupied:
        raise ValueError("Target contains business data: " + ", ".join(r["name"] for r in occupied))


async def insert_records(conn, table, column_info, records):
    if not records:
        return
    names = ",".join(quote_identifier(c["name"]) for c in column_info)
    order = " ORDER BY nlevel(path),location_id" if table == "wms.locations" else ""
    await conn.execute(
        f"INSERT INTO {quote_table(table)} ({names}) "
        f"SELECT {names} FROM jsonb_populate_recordset(NULL::{quote_table(table)},$1::jsonb){order}",
        json.dumps(records, default=encode_json, ensure_ascii=False),
    )


async def synchronize_sequence(conn, table, column):
    sequence = await conn.fetchval("SELECT pg_get_serial_sequence($1,$2)", table, column)
    if sequence:
        maximum = await conn.fetchval(
            f"SELECT max({quote_identifier(column)}) FROM {quote_table(table)}"
        )
        if maximum is not None:
            await conn.fetchval("SELECT setval($1::regclass,$2,true)", sequence, maximum)


async def seed(source_options, target_options, *, product_count=20, apply=False):
    snapshot_at, metadata, data, guids = await read_source(source_options, product_count)
    summary = {
        "source_snapshot_at": snapshot_at.isoformat(),
        "selected_products": product_count,
        "documents": len(guids),
        "rows": {table: len(rows) for table, rows in data.items()},
        "receipt_products": len({r["product_id"] for r in data["wms.receipt_items"]}),
        "receipt_units": str(sum(r["quantity"] for r in data["wms.receipt_items"])),
    }
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    conn = await asyncpg.connect(
        **target_options,
        timeout=15,
        command_timeout=120,
        server_settings={"search_path": "wms,public"},
    )
    transaction = conn.transaction(isolation="serializable")
    await transaction.start()
    try:
        if await conn.fetchval("SELECT current_database()") != target_options["database"]:
            raise ValueError("Wrong target database")
        await conn.execute("SELECT pg_advisory_xact_lock(728450619)")
        await conn.execute("SET LOCAL lock_timeout='10s'")
        await conn.execute(
            "LOCK TABLE "
            + ",".join(quote_table(t) for t in TABLES)
            + ",wms.movements,wms.inventory,wms.containers IN SHARE ROW EXCLUSIVE MODE"
        )
        await require_unseeded(conn)
        for table in TABLES:
            target_columns = await columns(conn, table)
            target_by_name = {c["name"]: c["type"] for c in target_columns}
            if any(target_by_name.get(c["name"]) != c["type"] for c in metadata[table]):
                raise ValueError(f"Source/target schema mismatch: {table}")
            if table == "wms.receipt_items":
                for row in data[table]:
                    row["stock_batch_number"] = row["guid"]
                metadata[table] = target_columns
            if table == "wms.locations":
                # Restore existing identifiers verbatim. Production contains renamed
                # locations and manually assigned aliases; deriving codes from names
                # would change them or create duplicates. Only this INSERT generator
                # is suspended on the locked TEST table. FK/unique/path guards remain
                # active; rollback restores trigger state if any step fails.
                enabled = await conn.fetchval(
                    """
                    SELECT tgenabled::text FROM pg_trigger
                    WHERE tgrelid='wms.locations'::regclass
                        AND tgname='trg_generate_location_code'
                """
                )
                if enabled != "O":
                    raise ValueError("Unexpected location-code trigger state")
                await conn.execute(
                    "ALTER TABLE wms.locations DISABLE TRIGGER trg_generate_location_code"
                )
            await insert_records(conn, table, metadata[table], data[table])
            if table == "wms.locations":
                await conn.execute(
                    "ALTER TABLE wms.locations ENABLE TRIGGER trg_generate_location_code"
                )
            # Compare entire rows: this also catches code/path regeneration differences.
            actual = decode_records(
                await conn.fetch(f"SELECT * FROM {quote_table(table)}"), target_columns
            )
            sort_keys = {
                "public.products": "id",
                "wms.locations": "location_id",
                "wms.operation_locations": "operation_location_id",
                "public.supply_to_sellers_warehouse": "id",
                "wms.receipt_items": "receipt_item_id",
            }
            key = sort_keys[table]
            if sorted(actual, key=lambda r: r[key]) != sorted(data[table], key=lambda r: r[key]):
                raise ValueError(f"Copied rows changed, including generated fields: {table}")
            print(f"Copied {table}: {len(actual)}", flush=True)
        location = await conn.fetchrow(
            """
            SELECT location_id,location_code FROM wms.locations
            WHERE location_code='PUSHKINO-ПРИЁМКА' AND is_active AND zone_type='receiving'
        """
        )
        if not location:
            raise ValueError("Expected active PUSHKINO receiving zone")
        movements = [
            (
                row["product_id"],
                row["quantity"],
                location["location_id"],
                row["guid"],
                json.dumps(
                    {
                        "test_seed": True,
                        "receipt_guid": row["guid"],
                        "document_number": row["document_number"],
                        "source_snapshot_at": snapshot_at.isoformat(),
                    },
                    ensure_ascii=False,
                ),
            )
            for row in data["wms.receipt_items"]
            if row["quantity"] > 0
        ]
        await conn.executemany(
            """
            INSERT INTO wms.movements(product_id,quantity,to_location_id,batch_number,
                movement_type,user_name,reason,metadata)
            VALUES($1,$2,$3,$4,'receive','test-seed',
                   'Test stand: replay complete receipt document',$5::jsonb)
        """,
            movements,
        )
        mismatches = await conn.fetchval(
            """
            WITH stock AS (
                SELECT batch_number AS guid,product_id,sum(quantity) AS quantity
                FROM wms.inventory GROUP BY batch_number,product_id
            ) SELECT count(*) FROM wms.receipt_items r FULL JOIN stock i USING(guid,product_id)
              WHERE coalesce(r.quantity,0)<>coalesce(i.quantity,0)
        """
        )
        if mismatches:
            raise ValueError("Receipt quantities and batch balances do not reconcile")
        if await conn.fetchval("SELECT count(*) FROM wms.movement_registry") != len(movements):
            raise ValueError("Movement registry is incomplete")
        if await conn.fetchval("SELECT count(*) FROM wms.receipt_documents") != len(guids):
            raise ValueError("Document view is incomplete")
        await conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
        await conn.execute(
            """
            CREATE TABLE wms.test_data_seed (
                applied_at timestamptz NOT NULL DEFAULT now(),
                source_snapshot_at timestamptz NOT NULL,
                document_guids text[] NOT NULL,
                summary jsonb NOT NULL
            )
        """
        )
        await conn.execute(
            "INSERT INTO wms.test_data_seed(source_snapshot_at,document_guids,summary) VALUES($1,$2,$3::jsonb)",
            snapshot_at,
            guids,
            json.dumps(summary, ensure_ascii=False),
        )
        if apply:
            for table, column in (
                ("wms.locations", "location_id"),
                ("wms.operation_locations", "operation_location_id"),
                ("public.supply_to_sellers_warehouse", "id"),
                ("wms.receipt_items", "receipt_item_id"),
            ):
                await synchronize_sequence(conn, table, column)
            await transaction.commit()
            print("COMMITTED: references and whole receipt documents loaded", flush=True)
        else:
            await transaction.rollback()
            print("VALIDATED AND ROLLED BACK: target still has no business rows", flush=True)
        return summary
    except BaseException:
        if conn.is_in_transaction():
            await transaction.rollback()
        raise
    finally:
        await conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-env", type=Path, default=ROOT / ".env")
    parser.add_argument("--target-env", type=Path, default=ROOT / ".test_env")
    parser.add_argument("--expected-database", required=True)
    parser.add_argument("--product-count", type=int, default=20, choices=range(15, 21))
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if not args.source_env.is_file() or not args.target_env.is_file():
        parser.error("Both explicitly selected env files must exist")
    source = dotenv_values(args.source_env)
    target = validate_target(dotenv_values(args.target_env), args.expected_database, source)
    # Also refuse the ordinary application .env when a different source was chosen.
    if (ROOT / ".env").exists():
        validate_target(
            dotenv_values(args.target_env), args.expected_database, dotenv_values(ROOT / ".env")
        )
    asyncio.run(
        seed(connection_options(source), target, product_count=args.product_count, apply=args.apply)
    )


if __name__ == "__main__":
    main()
