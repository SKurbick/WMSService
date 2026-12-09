"""Create the standalone WMS schema in an explicitly selected EMPTY test DB.

This is not a production migration runner. It restores the archived WMS schema
and its external table contracts, then applies the ordered repository migrations.
Run without --apply first: the complete DDL is validated and rolled back.
"""

import argparse
import asyncio
import hashlib
import json
import re
from datetime import date
from pathlib import Path

import asyncpg
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "docs/archive/runtime/2026-08-08-production"
MIGRATIONS = (
    "20260906_add_kiz_v1.sql",
    "20260910_movement_registry_preflight.sql",
    "20260910_add_movement_registry.sql",
    "20260910_kiz_phase2_preflight.sql",
    "20260910_add_kiz_movement_links.sql",
    "20260910_kiz_phase3_preflight.sql",
    "20260910_add_kiz_operations.sql",
    "20260910_kiz_phase4_preflight.sql",
    "20260910_add_kiz_transfer.sql",
    "20260911_kiz_phase5_preflight.sql",
    "20260911_add_kiz_ship.sql",
    "20260915_container_b1_preflight.sql",
    "20260915_add_container_b1_contract.sql",
    "20260915_container_b21_fill_preflight.sql",
    "20260915_add_container_b21_fill.sql",
    "20260916_container_b22_extract_preflight.sql",
    "20260916_add_container_b22_extract.sql",
    "20260916_container_b3_move_unpack_all_preflight.sql",
    "20260916_add_container_b3_move_unpack_all.sql",
    "20260917_container_b4_final_preflight.sql",
    "20260917_add_container_b4_final.sql",
    "20260918_container_c1_kiz_preflight.sql",
    "20260918_add_container_c1_kiz.sql",
    "20260923_kiz_import_inbox_preflight.sql",
    "20260923_add_kiz_import_inbox.sql",
    "20260924_kiz_import_b2_preflight.sql",
    "20260924_add_kiz_import_b2.sql",
    "20260928_kiz_receipt_b21_preflight.sql",
    "20260928_kiz_receipt_b21_registered.sql",
    "20260929_add_fbs_task_level_processing.sql",
    "20261001_kiz_activation_preflight.sql",
    "20261001_add_kiz_activation.sql",
    "20261002_fbs_kiz_stage1_preflight.sql",
    "20261002_add_fbs_kiz_stage1.sql",
    "20261002_extend_kiz_fbs_shipment.sql",
    "20261005_kiz_organization_preflight.sql",
    "20261005_add_kiz_organization.sql",
    "20261005_fbs_stage1_backward_compat_hotfix.sql",
    "20261021_kiz_code_prefix_preflight.sql",
    "20261021_normalize_kiz_code_prefix.sql",
    "20261023_add_kiz_product_corrections.sql",
    "20261116_add_fbs_task_registry.sql",
    "20261120_add_container_labels.sql",
    "20261124_add_kiz_activation_inbox.sql",
    "20261201_container_nesting_preflight.sql",
    "20261201_add_container_nesting.sql",
    "20261209_add_document_batches.sql",
)


def connection_options(config):
    return {
        "host": config["DB_HOST"],
        "port": int(config.get("DB_PORT") or 5432),
        "user": config["DB_USER"],
        "password": config["DB_PASSWORD"],
        "database": config["DB_NAME"],
    }


def validate_target(config, expected_database, production):
    options = connection_options(config)
    if options["database"] != expected_database or "test" not in expected_database.lower():
        raise ValueError("An exact, explicitly named test database is required")
    if all(production.get(k) for k in ("DB_HOST", "DB_NAME")):
        target = (options["host"], options["port"], options["database"])
        live = (
            production["DB_HOST"],
            int(production.get("DB_PORT") or 5432),
            production["DB_NAME"],
        )
        if target == live:
            raise ValueError("Refusing to use the application .env database")
    return options


def standalone_public_schema(sql):
    # assembly_task is no longer used by WMS. Its external article FK and the
    # product accounting triggers belong to other services, absent on this stand.
    # Remove the assembly_task dump sections rather than fabricate public.article.
    sections = re.split(r"(?=--\n-- Name: )", sql)
    sql = "".join(
        section
        for section in sections
        if not re.match(r"--\n-- Name: (?:COLUMN )?assembly_task(?:[_ ;.]|$)", section)
    )
    sql, removed = re.subn(
        r"CREATE TRIGGER trg_(?:after_insert_products|products_updated_at)[^;]+;",
        "",
        sql,
    )
    if removed != 2 or "public.assembly_task" in sql:
        raise ValueError("Unexpected public snapshot; inspect external dependencies")
    return sql


def in_transaction_sql(sql):
    """Use one caller transaction, retaining all preflight assertions and DO bodies.

    Files in the explicit manifest have standalone transaction-control lines;
    PL/pgSQL BEGIN lines have no semicolon and must remain intact.
    """
    lines = []
    for line in sql.splitlines():
        stripped = line.strip()
        if stripped.startswith("\\") or stripped == "SET transaction_timeout = 0;":
            continue
        if re.fullmatch(r"(?:BEGIN(?: [A-Z ]+)?|COMMIT|ROLLBACK);", stripped):
            continue
        if stripped == "SET TRANSACTION READ ONLY;":
            continue
        lines.append(line)
    return "\n".join(lines)


def schema_steps():
    public = standalone_public_schema((SNAPSHOT / "runtime_public_schema.sql").read_text())
    wms = (SNAPSHOT / "runtime_wms_schema.sql").read_text()
    if wms.count("CREATE SCHEMA wms;") != 1:
        raise ValueError("Unexpected WMS snapshot")
    wms = wms.replace(
        "CREATE SCHEMA wms;",
        "CREATE SCHEMA wms; CREATE EXTENSION ltree WITH SCHEMA wms;",
    )
    steps = [("public contracts", public), ("WMS base schema", wms)]
    steps.append(("function validation", "SET check_function_bodies = true;"))
    steps.extend((name, (ROOT / "scripts/migrations" / name).read_text()) for name in MIGRATIONS)
    steps.append(
        (
            "manual FBS source prerequisite",
            """
        ALTER TABLE wms.fbs_shipments DROP CONSTRAINT chk_fbs_shipments_source;
        ALTER TABLE wms.fbs_shipments ADD CONSTRAINT chk_fbs_shipments_source
            CHECK (source IN ('standard', 'external_detected', 'http_api'));
    """,
        )
    )
    return [(name, in_transaction_sql(sql)) for name, sql in steps]


async def require_empty(conn):
    if await conn.fetchval("SELECT current_setting('server_version_num')::int") < 150000:
        raise ValueError("PostgreSQL >= 15 is required")
    # Refuse even a partially initialized database. No DROP/clean/reset operation.
    occupied = await conn.fetchval(
        """
        SELECT EXISTS (
            SELECT 1 FROM pg_namespace WHERE nspname NOT IN
                ('public', 'information_schema') AND nspname NOT LIKE 'pg_%'
            UNION ALL
            SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname='public'
            UNION ALL
            SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
                WHERE n.nspname='public'
            UNION ALL
            SELECT 1 FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace
                WHERE n.nspname='public'
            UNION ALL
            SELECT 1 FROM pg_extension WHERE extname <> 'plpgsql'
        )
    """
    )
    if occupied:
        raise ValueError("Database is not empty; existing objects will not be changed")


async def add_movement_partitions(conn):
    # The snapshot has 2026 partitions. Also cover the DB's actual current month
    # and two following months, using the existing Moscow month boundaries.
    today = await conn.fetchval("SELECT (now() AT TIME ZONE 'Europe/Moscow')::date")
    for offset in range(3):
        month_index = today.year * 12 + today.month - 1 + offset
        start = date(month_index // 12, month_index % 12 + 1, 1)
        end = date((month_index + 1) // 12, (month_index + 1) % 12 + 1, 1)
        name = f"movements_{start:%Y_%m}"
        if not await conn.fetchval("SELECT to_regclass($1)", f"wms.{name}"):
            await conn.execute(
                f"""
                CREATE TABLE wms.{name} PARTITION OF wms.movements
                FOR VALUES FROM ('{start} 00:00:00+03') TO ('{end} 00:00:00+03')
            """
            )


async def bootstrap(options, apply=False):
    steps = schema_steps()  # Read and validate all local inputs before connecting.
    conn = await asyncpg.connect(**options, timeout=15, command_timeout=120)
    transaction = conn.transaction()
    await transaction.start()
    try:
        if await conn.fetchval("SELECT current_database()") != options["database"]:
            raise ValueError("Connected database does not match the explicit target")
        await conn.execute("SELECT pg_advisory_xact_lock(728450619)")
        await require_empty(conn)
        await conn.execute("SET LOCAL TIME ZONE 'Europe/Moscow'")
        for name, sql in steps:
            print(f"Applying: {name}", flush=True)
            await conn.execute(sql)
        await add_movement_partitions(conn)
        await conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
        await conn.execute(
            """
            CREATE TABLE wms.test_schema_bootstrap (
                applied_at timestamptz NOT NULL DEFAULT now(),
                manifest jsonb NOT NULL,
                purpose text NOT NULL DEFAULT 'standalone test schema, no business data'
            )
        """
        )
        manifest = [
            {"step": name, "sha256": hashlib.sha256(sql.encode()).hexdigest()}
            for name, sql in steps
        ]
        await conn.execute(
            "INSERT INTO wms.test_schema_bootstrap(manifest) VALUES ($1::jsonb)",
            json.dumps(manifest),
        )
        summary = await conn.fetchrow(
            """
            SELECT count(*) FILTER (WHERE c.relkind IN ('r','p')) AS tables,
                   count(*) FILTER (WHERE c.relkind IN ('v','m')) AS views
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname IN ('wms','public')
        """
        )
        print("Schema:", json.dumps(dict(summary)), flush=True)
        if apply:
            await transaction.commit()
            print("COMMITTED: test schema created; no business data loaded", flush=True)
        else:
            await transaction.rollback()
            print("VALIDATED AND ROLLED BACK: target is still empty", flush=True)
    except BaseException:
        if conn.is_in_transaction():
            await transaction.rollback()
        raise
    finally:
        await conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=ROOT / ".test_env")
    parser.add_argument("--expected-database", required=True)
    parser.add_argument("--apply", action="store_true", help="Commit instead of rolling back")
    args = parser.parse_args()
    if not args.env_file.is_file():
        parser.error("The explicitly selected test env file does not exist")
    options = validate_target(
        dotenv_values(args.env_file),
        args.expected_database,
        dotenv_values(ROOT / ".env") if (ROOT / ".env").exists() else {},
    )
    asyncio.run(bootstrap(options, apply=args.apply))


if __name__ == "__main__":
    main()
