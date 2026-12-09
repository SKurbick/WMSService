"""Add small batch/container/KIZ/task examples to the explicitly seeded test DB.

Default: validate and roll back. --apply commits; repeated committed runs replay
the saved summary without adding data. The source connection is read-only.
"""

import argparse
import asyncio
import json
import os
import secrets
import sys
from contextlib import asynccontextmanager

import asyncpg
import bcrypt
from dotenv import dotenv_values

try:
    from scripts.bootstrap_test_db import ROOT, connection_options, validate_target
    from scripts.seed_test_db import (
        columns,
        decode_records,
        insert_records,
        synchronize_sequence,
        validate_documents,
    )
except ModuleNotFoundError:
    from bootstrap_test_db import ROOT, connection_options, validate_target
    from seed_test_db import (
        columns,
        decode_records,
        insert_records,
        synchronize_sequence,
        validate_documents,
    )

AUTHOR = "wms.test.operator"
KIZ_CODES = [f"TEST-WMS-KIZ-{number:03d}" for number in range(1, 4)]
QR_EMPTY = "TEST-WMS-EMPTY"
QR_FILLED = "TEST-WMS-BATCH"
RECEIVING = "PUSHKINO-ПРИЁМКА"
FBS = "PUSHKINO-ФБС"


class TransactionPool:
    """Let existing pool-based services use the seed's connection and savepoints."""

    def __init__(self, conn):
        self.conn = conn

    @asynccontextmanager
    async def acquire(self):
        if not self.conn.is_in_transaction():
            raise RuntimeError("Examples require a caller-owned transaction")
        yield self.conn


async def existing_summary(conn):
    if await conn.fetchval("SELECT to_regclass('wms.test_data_examples')"):
        value = await conn.fetchval("SELECT summary FROM wms.test_data_examples")
        return json.loads(value) if isinstance(value, str) else value


async def select_extra_document(source_options, target):
    products = [dict(r) for r in await target.fetch("SELECT id FROM public.products")]
    stocks = await target.fetch(
        """
        SELECT product_id,batch_number,quantity FROM wms.inventory
        WHERE status='available' AND container_code IS NULL AND batch_number IS NOT NULL
          AND quantity>=25 ORDER BY product_id,inventory_id
    """
    )
    by_product = {row["product_id"]: dict(row) for row in stocks}
    guids = [r["guid"] for r in await target.fetch("SELECT guid FROM wms.receipt_documents")]
    source = await asyncpg.connect(
        **source_options,
        timeout=15,
        command_timeout=60,
        server_settings={"search_path": "wms,public", "default_transaction_read_only": "on"},
    )
    try:
        async with source.transaction(isolation="repeatable_read", readonly=True):
            candidate = await source.fetchval(
                """
                SELECT guid FROM wms.receipt_items
                WHERE NOT (guid=ANY($1::varchar[]))
                GROUP BY guid
                HAVING bool_and(event_status IN ('Проведён','Проведен'))
                   AND bool_and(product_id=ANY($2::varchar[]))
                   AND bool_or(product_id=ANY($3::varchar[]) AND quantity>=25)
                   AND count(*)<=10
                ORDER BY max(supply_date) DESC NULLS LAST,count(*),guid LIMIT 1
            """,
                guids,
                [p["id"] for p in products],
                list(by_product),
            )
            if not candidate:
                raise ValueError("No complete additional receipt for an existing test SKU")
            receipt_columns = await columns(source, "wms.receipt_items")
            history_columns = await columns(source, "public.supply_to_sellers_warehouse")
            receipts = decode_records(
                await source.fetch(
                    "SELECT * FROM wms.receipt_items WHERE guid=$1 ORDER BY receipt_item_id",
                    candidate,
                ),
                receipt_columns,
            )
            history = decode_records(
                await source.fetch(
                    "SELECT * FROM public.supply_to_sellers_warehouse WHERE guid=$1 ORDER BY id",
                    candidate,
                ),
                history_columns,
            )
            validate_documents(receipts, history, products)
            product_id = next(
                r["product_id"]
                for r in receipts
                if r["product_id"] in by_product and r["quantity"] >= 25
            )
            return (
                receipts,
                history,
                history_columns,
                product_id,
                by_product[product_id]["batch_number"],
            )
    finally:
        await source.close()


async def create_examples(conn, product_id, original_batch, extra_batch):
    # Imports happen only after the CLI has selected the TEST DB environment.
    from app.core.schemas.container_operations import ContainerFillRequest
    from app.core.schemas.kiz import KizAssignment
    from app.core.schemas.movement import MovementCreate
    from app.core.schemas.task import TaskCreate
    from app.core.services.container_fill_service import ContainerFillService
    from app.core.services.container_operation_idempotency_service import (
        ContainerOperationIdempotencyService,
    )
    from app.core.services.kiz_service import KizService
    from app.core.services.movement_service import MovementService
    from app.core.services.task_service import TaskService
    from app.infrastructure.database.repositories.container_operation_repository import (
        ContainerOperationRepository,
    )
    from app.infrastructure.database.repositories.kiz_repository import KizRepository
    from app.infrastructure.database.repositories.location_repository import LocationRepository
    from app.infrastructure.database.repositories.movement_repository import MovementRepository
    from app.infrastructure.database.repositories.task_repository import TaskRepository

    # Synthetic operator for task selection/ownership; no real user credentials.
    password_hash = bcrypt.hashpw(secrets.token_bytes(32), bcrypt.gensalt()).decode()
    user_id = await conn.fetchval(
        """
        INSERT INTO public.users(username,email,hashed_password,full_name,disabled,is_superuser)
        VALUES($1,'wms.test.operator@example.invalid',$2,'Тестовый оператор WMS',false,false)
        RETURNING id
    """,
        AUTHOR,
        password_hash,
    )
    await conn.execute(
        """
        INSERT INTO public.user_permissions(user_id,viewing,reception_of_goods,
            movement_of_goods_between_warehouse_zones,approve_discrepancies,
            crm_viewing_warehouse,crm_viewing_task_of_store,crm_viewing_products)
        VALUES($1,true,true,true,true,true,true,true)
    """,
        user_id,
    )
    pool = TransactionPool(conn)
    movement = MovementService(MovementRepository(pool), LocationRepository(pool))
    await movement.create_movement_in_transaction(
        conn,
        [
            MovementCreate(
                movement_type="adjust",
                product_id=product_id,
                quantity=10,
                to_location_code=RECEIVING,
                user_name=AUTHOR,
                reason="Test stand: 10 units without a document for compatibility and KIZ examples",
            )
        ],
    )
    for batch in (original_batch, extra_batch):
        await movement.create_movement_in_transaction(
            conn,
            [
                MovementCreate(
                    movement_type="transfer",
                    product_id=product_id,
                    quantity=10,
                    from_location_code=RECEIVING,
                    to_location_code=FBS,
                    batch_number=batch,
                    user_name=AUTHOR,
                    reason="Test stand: two loose receipt batches in FBS",
                )
            ],
        )
    kiz_service = KizService(KizRepository(pool))
    for code in KIZ_CODES:
        await kiz_service.assign_in_transaction(
            conn,
            KizAssignment(
                kiz_code=code,
                product_id=product_id,
                location_code=RECEIVING,
                author=AUTHOR,
                metadata={"test_seed": True},
            ),
        )
    containers = {}
    for qr in (QR_EMPTY, QR_FILLED):
        containers[qr] = await conn.fetchval(
            "SELECT container_id FROM wms.register_container($1,'box',$2,'[]'::jsonb)",
            qr,
            RECEIVING,
        )
    repo = ContainerOperationRepository(pool)
    fill = ContainerFillService(repo, ContainerOperationIdempotencyService(repo))
    request = ContainerFillRequest(
        source_system="test-seed",
        external_operation_id="examples-fill-v1",
        author=AUTHOR,
        container_id=containers[QR_FILLED],
        items=[
            dict(
                external_line_id="batch",
                product_id=product_id,
                quantity="4",
                batch_number=extra_batch,
            ),
            dict(
                external_line_id="identified",
                product_id=product_id,
                quantity="2",
                kiz_codes=KIZ_CODES[:2],
            ),
        ],
    )
    first = await fill.fill_in_transaction(conn, request)
    replay = await fill.fill_in_transaction(conn, request)
    if first.operation_id != replay.operation_id:
        raise ValueError("Container fill replay created another operation")
    storage_code = await conn.fetchval(
        """
        SELECT location_code FROM wms.locations WHERE is_active AND level=5
        ORDER BY location_id LIMIT 1
    """
    )
    if not storage_code:
        raise ValueError("No active storage cell for the putaway task")
    tasks_service = TaskService(TaskRepository(pool), None, None, None)
    tasks = []
    for kind, destination, batch in (
        ("transfer", FBS, extra_batch),
        ("putaway", storage_code, None),
    ):
        task = await tasks_service.create_task(
            TaskCreate(
                task_type=kind,
                from_location_code=RECEIVING,
                to_location_code=destination,
                created_by=user_id,
                notes="Test stand example; not a production task",
                reason="Frontend test stand",
                items=[dict(product_id=product_id, quantity_planned=2, batch_number=batch)],
            )
        )
        if task.warnings:
            raise ValueError("Insufficient stock for sample task")
        tasks.append(task.task_id)
    return dict(
        operator_id=user_id,
        operator=AUTHOR,
        containers=containers,
        kiz_codes=KIZ_CODES,
        task_ids=tasks,
        storage_code=storage_code,
        container_fill_operation_id=first.operation_id,
    )


async def seed(source_options, target_options, *, apply=False):
    conn = await asyncpg.connect(
        **target_options,
        timeout=15,
        command_timeout=120,
        server_settings={"search_path": "wms,public"},
    )
    transaction = conn.transaction(isolation="serializable")
    await transaction.start()
    try:
        await conn.execute("SELECT pg_advisory_xact_lock(728450619)")
        saved = await existing_summary(conn)
        if saved:
            print("ALREADY APPLIED:", json.dumps(saved, ensure_ascii=False), flush=True)
            await transaction.rollback()
            return saved
        if not await conn.fetchval("SELECT to_regclass('wms.test_data_seed')"):
            raise ValueError("Load the base test data first")
        await conn.execute("SET LOCAL lock_timeout='10s'")
        await conn.execute(
            """
            LOCK TABLE public.products,public.users,public.user_permissions,
                public.supply_to_sellers_warehouse,wms.receipt_items,wms.locations,
                wms.movements,wms.inventory,wms.containers,wms.kiz,wms.tasks,wms.task_items
            IN SHARE ROW EXCLUSIVE MODE
        """
        )
        if await conn.fetchval(
            "SELECT EXISTS(SELECT 1 FROM public.users WHERE username=$1)", AUTHOR
        ):
            raise ValueError("Example operator already exists without the seed marker")
        if await conn.fetchval(
            "SELECT EXISTS(SELECT 1 FROM wms.containers WHERE qr_code=ANY($1::varchar[]))",
            [QR_EMPTY, QR_FILLED],
        ):
            raise ValueError("Example containers already exist without the seed marker")
        receipts, history, history_columns, sku, old_batch = await select_extra_document(
            source_options, conn
        )
        new_batch = receipts[0]["guid"]
        await insert_records(conn, "public.supply_to_sellers_warehouse", history_columns, history)
        target_columns = await columns(conn, "wms.receipt_items")
        for row in receipts:
            row["stock_batch_number"] = row["guid"]
        await insert_records(conn, "wms.receipt_items", target_columns, receipts)
        receiving_id = await conn.fetchval(
            "SELECT location_id FROM wms.locations WHERE location_code=$1 AND is_active", RECEIVING
        )
        if not receiving_id:
            raise ValueError("Receiving zone is missing or inactive")
        await conn.executemany(
            """
            INSERT INTO wms.movements(product_id,quantity,to_location_id,batch_number,
                movement_type,user_name,reason,metadata)
            VALUES($1,$2,$3,$4,'receive','test-seed','Test stand: complete second receipt',
                   '{"test_seed":true}'::jsonb)
        """,
            [
                (r["product_id"], r["quantity"], receiving_id, r["guid"])
                for r in receipts
                if r["quantity"] > 0
            ],
        )
        examples = await create_examples(conn, sku, old_batch, new_batch)
        from app.infrastructure.database.queries.system import VALIDATE_INTEGRITY

        if await conn.fetch(VALIDATE_INTEGRITY) or await conn.fetch(
            "SELECT * FROM wms.check_kiz_holder_integrity()"
        ):
            raise ValueError("Stock or KIZ integrity failure")
        mismatches = await conn.fetchval(
            """
            WITH stock AS(SELECT batch_number AS guid,product_id,sum(quantity) AS quantity
                FROM wms.inventory WHERE batch_number IS NOT NULL GROUP BY batch_number,product_id)
            SELECT count(*) FROM wms.receipt_items r FULL JOIN stock i USING(guid,product_id)
            WHERE coalesce(r.quantity,0)<>coalesce(i.quantity,0)
        """
        )
        if mismatches:
            raise ValueError("Document integrity changed after example operations")
        await conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
        summary = dict(
            product_id=sku,
            batches=[old_batch, new_batch],
            added_document_number=receipts[0]["document_number"],
            added_document_lines=len(receipts),
            history_rows=len(history),
            unbatched_added=10,
            fbs_quantity=20,
            **examples,
        )
        summary["total_stock"] = str(await conn.fetchval("SELECT sum(quantity) FROM wms.inventory"))
        summary["sku_stock"] = str(
            await conn.fetchval("SELECT sum(quantity) FROM wms.inventory WHERE product_id=$1", sku)
        )
        await conn.execute(
            """
            CREATE TABLE wms.test_data_examples(applied_at timestamptz NOT NULL DEFAULT now(),
                                                summary jsonb NOT NULL)
        """
        )
        await conn.execute(
            "INSERT INTO wms.test_data_examples(summary) VALUES($1::jsonb)",
            json.dumps(summary, ensure_ascii=False),
        )
        if apply:
            await synchronize_sequence(conn, "public.supply_to_sellers_warehouse", "id")
            await synchronize_sequence(conn, "wms.receipt_items", "receipt_item_id")
            await transaction.commit()
            print("COMMITTED:", json.dumps(summary, ensure_ascii=False), flush=True)
        else:
            await transaction.rollback()
            print("VALIDATED AND ROLLED BACK:", json.dumps(summary, ensure_ascii=False), flush=True)
        return summary
    except BaseException:
        if conn.is_in_transaction():
            await transaction.rollback()
        raise
    finally:
        await conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-database", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    source = dotenv_values(ROOT / ".env")
    target_config = dotenv_values(ROOT / ".test_env")
    target = validate_target(target_config, args.expected_database, source)
    # Standalone process only: ensure lazily imported app settings select the stand.
    os.environ.update({k: v for k, v in target_config.items() if v is not None})
    for flag in (
        "CONSUMER_ENABLED",
        "RESERVATION_CONSUMER_ENABLED",
        "KIZ_IMPORT_CONSUMER_ENABLED",
        "KIZ_ACTIVATION_CONSUMER_ENABLED",
    ):
        os.environ[flag] = "false"
    sys.path.insert(0, str(ROOT))
    asyncio.run(seed(connection_options(source), target, apply=args.apply))


if __name__ == "__main__":
    main()
