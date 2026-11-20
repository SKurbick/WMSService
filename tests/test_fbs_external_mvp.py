import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.api.v1.endpoints import fbs_shipments as endpoint
from app import consumer
from app.consumer import consume_fbs_queue, start_consumer, start_external_fbs_consumer
from app.core.enums import FbsShipmentSource
from app.core.exceptions import (
    AssemblyTasksAlreadyProcessedError,
    FbsShipmentItemsUpdateError,
    InconsistentFbsShipmentError,
)
from app.shared.config import settings
from app.handlers.write_off_fbs_handler import (
    _process_shipment_group,
    validate_assembly_tasks,
)
from app.infrastructure.database.repositories import fbs_shipment_repository as repository


@pytest.fixture(autouse=True)
def enable_assembly_task_validation(monkeypatch):
    monkeypatch.setattr(settings, "FBS_VALIDATE_ASSEMBLY_TASKS", True)
    monkeypatch.setattr(settings, "FBS_TASK_PROCESSING_MODE", "legacy")


class AssemblyTaskConnection:
    def __init__(self, updated_ids):
        self.updated_ids = updated_ids
        self.fetch_calls = 0

    async def fetch(self, query, task_ids):
        self.fetch_calls += 1
        return [{"task_id": task_id, "is_shipped": False} for task_id in task_ids]


class FakeMovementService:
    def __init__(self):
        self.calls = 0

    async def create_movement_in_transaction(self, conn, movements):
        self.calls += 1
        return [SimpleNamespace(movement_id=501, created_at=datetime.now(timezone.utc))]


class FakeShipmentRepository:
    def __init__(self, updated_item_ids, linked_tasks=None):
        self.updated_item_ids = updated_item_ids
        self.linked_tasks = set(linked_tasks or [])
        self.shipment_status_updates = []

    async def lock_items_for_processing(self, conn, *, item_ids):
        return [
            {
                "item_id": item_id,
                "shipment_id": 77,
                "status": "new",
                "movement_id": None,
                "assembly_tasks": ["10", "11"],
            }
            for item_id in item_ids
        ]

    async def get_success_linked_assembly_tasks(self, conn, *, assembly_tasks):
        return self.linked_tasks

    async def register_assembly_tasks(self, conn, *, item_ids):
        pass

    async def mark_assembly_tasks_shipped(self, conn, *, results):
        return {str(task) for task in conn.updated_ids}

    async def mark_items_success_in_transaction(self, conn, **kwargs):
        return self.updated_item_ids

    async def update_shipment_status(self, conn, shipment_id):
        self.shipment_status_updates.append(shipment_id)


@pytest.mark.asyncio
async def test_locks_all_registered_tasks_before_movement():
    await validate_assembly_tasks(["10", "11"], AssemblyTaskConnection([10, 11]))


@pytest.mark.asyncio
async def test_partial_confirmation_raises_for_transaction_rollback():
    movement_service = FakeMovementService()
    with pytest.raises(AssemblyTasksAlreadyProcessedError):
        await _process_shipment_group(
            conn=AssemblyTaskConnection([10]),
            product_id="SKU-1",
            total_quantity=2,
            all_assembly_tasks=["10", "11"],
            author="test",
            movement_service=movement_service,
            shipment_repo=FakeShipmentRepository([100], linked_tasks=["10"]),
            item_ids=[100],
        )
    assert movement_service.calls == 1


@pytest.mark.asyncio
async def test_successful_group_marks_all_items_with_created_movement():
    movement_service = FakeMovementService()
    shipment_repo = FakeShipmentRepository([100, 101])
    movement_id = await _process_shipment_group(
        conn=AssemblyTaskConnection([10, 11]),
        product_id="SKU-1",
        total_quantity=2,
        all_assembly_tasks=["10", "11"],
        author="test",
        movement_service=movement_service,
        shipment_repo=shipment_repo,
        item_ids=[100, 101],
    )
    assert movement_id == 501
    assert movement_service.calls == 1
    assert shipment_repo.shipment_status_updates == [77]


@pytest.mark.asyncio
async def test_old_disable_flag_cannot_bypass_registry_validation(monkeypatch):
    monkeypatch.setattr(settings, "FBS_VALIDATE_ASSEMBLY_TASKS", False)
    conn = AssemblyTaskConnection([10, 11])
    movement_service = FakeMovementService()

    movement_id = await _process_shipment_group(
        conn=conn,
        product_id="SKU-1",
        total_quantity=2,
        all_assembly_tasks=["10", "11"],
        author="test",
        movement_service=movement_service,
        shipment_repo=FakeShipmentRepository([100, 101]),
        item_ids=[100, 101],
    )

    assert movement_id == 501
    assert movement_service.calls == 1
    assert conn.fetch_calls == 1


@pytest.mark.asyncio
async def test_duplicate_assembly_tasks_are_rejected():
    with pytest.raises(Exception, match="дубли"):
        await validate_assembly_tasks(["10", "10"], AssemblyTaskConnection([10]))


@pytest.mark.asyncio
async def test_missing_item_update_raises_and_forces_group_transaction_rollback():
    with pytest.raises(FbsShipmentItemsUpdateError):
        await _process_shipment_group(
            conn=AssemblyTaskConnection([10]),
            product_id="SKU-1",
            total_quantity=1,
            all_assembly_tasks=["10"],
            author="test",
            movement_service=FakeMovementService(),
            shipment_repo=FakeShipmentRepository([]),
            item_ids=[100],
        )


class AlreadyShippedConnection(AssemblyTaskConnection):
    async def fetch(self, query, task_ids):
        return [{"task_id": int(task_id), "is_shipped": True} for task_id in task_ids]


@pytest.mark.asyncio
async def test_already_shipped_with_linked_success_is_a_duplicate_not_an_orphan():
    movement_service = FakeMovementService()
    with pytest.raises(AssemblyTasksAlreadyProcessedError):
        await _process_shipment_group(
            conn=AlreadyShippedConnection([]),
            product_id="SKU-1",
            total_quantity=1,
            all_assembly_tasks=["10"],
            author="test",
            movement_service=movement_service,
            shipment_repo=FakeShipmentRepository([], linked_tasks=["10"]),
            item_ids=[100],
        )
    assert movement_service.calls == 0


@pytest.mark.asyncio
async def test_already_shipped_without_linked_success_reports_inconsistent_state():
    movement_service = FakeMovementService()
    with pytest.raises(InconsistentFbsShipmentError, match="неконсистентное FBS-списание"):
        await _process_shipment_group(
            conn=AlreadyShippedConnection([]),
            product_id="SKU-1",
            total_quantity=1,
            all_assembly_tasks=["10"],
            author="test",
            movement_service=movement_service,
            shipment_repo=FakeShipmentRepository([]),
            item_ids=[100],
        )
    assert movement_service.calls == 0


def test_source_sql_and_atomic_item_update_contract():
    assert "source" in repository.CREATE_SHIPMENT
    assert "source = $4" in repository.GET_SHIPMENTS
    assert "source = $1" in repository.GET_SHIPMENTS_STATS
    assert "WHERE item_id = ANY($2::bigint[])" in repository.MARK_ITEMS_SUCCESS
    assert "RETURNING item_id" in repository.MARK_ITEMS_SUCCESS
    assert "error_message = NULL" in repository.MARK_ITEMS_SUCCESS
    assert "next_retry_at = NULL" in repository.MARK_ITEMS_SUCCESS
    assert "FOR UPDATE" in repository.LOCK_ITEMS_FOR_PROCESSING
    assert "task.is_shipped" in repository.GET_SUCCESS_LINKED_ASSEMBLY_TASKS
    assert (
        "movement.created_at = task.movement_created_at"
        in repository.GET_SUCCESS_LINKED_ASSEMBLY_TASKS
    )


def test_fbs_consumers_are_thin_adapters_for_distinct_sources():
    assert "RABBITMQ_QUEUE" in start_consumer.__code__.co_names
    assert "STANDARD" in start_consumer.__code__.co_names
    assert "EXTERNAL_FBS_QUEUE" in start_external_fbs_consumer.__code__.co_names
    assert "EXTERNAL_DETECTED" in start_external_fbs_consumer.__code__.co_names


def test_manual_item_retry_route_is_registered_before_dynamic_shipment_route():
    paths = [route.path for route in endpoint.router.routes]
    assert "/items/{item_id}/retry" in paths
    assert paths.index("/items/{item_id}/retry") < paths.index("/{shipment_id}")


class FakeAcquire:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, exc_type, exc, tb):
        return False


class FakePool:
    def acquire(self):
        return FakeAcquire()


class FakeMessage:
    def __init__(self, payload):
        self.body = json.dumps(payload).encode()
        self.acked = False

    async def ack(self):
        self.acked = True

    async def nack(self, requeue):
        raise AssertionError("unexpected nack")


class FakeQueue:
    def __init__(self, message):
        self.message = message

    def __aiter__(self):
        async def iterator():
            yield self.message

        return iterator()


class FakeRabbitConnection:
    def __init__(self, queue):
        self.queue = queue

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def channel(self):
        return self

    async def declare_queue(self, queue_name, passive):
        return self.queue


class RecordingShipmentRepository:
    def __init__(self):
        self.sources = []

    async def create_shipment(self, conn, **kwargs):
        self.sources.append(kwargs["source"])
        return 700


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source", [FbsShipmentSource.STANDARD, FbsShipmentSource.EXTERNAL_DETECTED]
)
async def test_consumer_creates_shipment_with_adapter_source(monkeypatch, source):
    payload = [
        {
            "author": "producer",
            "supply_id": "SUP-1",
            "product_id": "SKU-1",
            "warehouse_id": 1,
            "delivery_type": "fbs",
            "account": "a",
            "quantity": 1,
            "assembly_tasks": ["10"],
        }
    ]
    message = FakeMessage(payload)
    recording_repo = RecordingShipmentRepository()

    async def fake_connect(url):
        return FakeRabbitConnection(FakeQueue(message))

    async def fake_get_pool():
        return FakePool()

    async def fake_handle(*args, **kwargs):
        return 700

    monkeypatch.setattr(consumer.aio_pika, "connect_robust", fake_connect)
    monkeypatch.setattr(consumer, "get_db_pool", fake_get_pool)
    monkeypatch.setattr(consumer, "handle_write_off_fbs", fake_handle)
    monkeypatch.setattr(consumer, "fbs_shipment_repo", recording_repo)

    await consume_fbs_queue(queue_name="queue", source=source)

    assert recording_repo.sources == [source.value]
    assert message.acked is True


def _valid_fbs_raw_item(product_id="SKU-1"):
    return {
        "author": "producer",
        "supply_id": "SUP-1",
        "product_id": product_id,
        "warehouse_id": 1,
        "delivery_type": "fbs",
        "account": "a",
        "quantity": 1,
        "assembly_tasks": ["10"],
    }


def test_retry_raw_message_parser_accepts_list_of_dicts():
    raw = [_valid_fbs_raw_item()]

    parsed = endpoint._parse_retry_raw_message(raw)

    assert parsed == raw


def test_retry_raw_message_parser_accepts_json_string():
    raw = [_valid_fbs_raw_item()]

    parsed = endpoint._parse_retry_raw_message(json.dumps(raw))

    assert parsed == raw


def test_retry_raw_message_parser_accepts_double_encoded_json_string():
    raw = [_valid_fbs_raw_item()]

    parsed = endpoint._parse_retry_raw_message(json.dumps(json.dumps(raw)))

    assert parsed == raw


def test_retry_raw_message_parser_rejects_invalid_string():
    with pytest.raises(ValueError, match="raw_message должен быть JSON array"):
        endpoint._parse_retry_raw_message("not json")


def test_retry_raw_message_parser_rejects_array_of_strings():
    with pytest.raises(ValueError, match="raw_message elements must be objects"):
        endpoint._parse_retry_raw_message(json.dumps(["not-object"]))


class FakeEndpointAcquire:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, exc_type, exc, tb):
        return False


class FakeEndpointPool:
    def acquire(self):
        return FakeEndpointAcquire()


class FakeRetryShipmentRepository:
    def __init__(self, raw_message):
        self.raw_message = raw_message
        self.errors = []
        self.get_calls = 0

    async def get_items_by_shipment_id(self, conn, shipment_id):
        return [{"error_message": None}]

    async def get_shipment_by_id(self, conn, shipment_id):
        self.get_calls += 1
        if self.get_calls == 1:
            return {
                "shipment_id": shipment_id,
                "raw_message": self.raw_message,
                "status": "validation_failed",
            }
        return {"shipment_id": shipment_id, "status": "completed"}

    async def update_shipment_error(self, conn, shipment_id, error_message):
        self.errors.append((shipment_id, error_message))


@pytest.mark.asyncio
async def test_single_retry_parses_json_string_and_calls_handle_with_parsed_raw(monkeypatch):
    raw = [_valid_fbs_raw_item()]
    repo = FakeRetryShipmentRepository(json.dumps(raw))
    calls = []

    async def fake_handle(items, pool, raw_message, shipment_id):
        calls.append(
            {
                "items": items,
                "pool": pool,
                "raw_message": raw_message,
                "shipment_id": shipment_id,
            }
        )
        return shipment_id

    monkeypatch.setattr(endpoint, "FbsShipmentRepository", lambda: repo)
    monkeypatch.setattr(endpoint, "handle_write_off_fbs", fake_handle)

    result = await endpoint.retry_shipment(23023, pool=FakeEndpointPool())

    assert result.shipment_id == 23023
    assert result.status == "completed"
    assert repo.errors == []
    assert len(calls) == 1
    assert calls[0]["shipment_id"] == 23023
    assert calls[0]["raw_message"] == raw
    assert calls[0]["items"][0].product_id == "SKU-1"


@pytest.mark.asyncio
async def test_single_retry_parse_error_does_not_call_handle(monkeypatch):
    repo = FakeRetryShipmentRepository(json.dumps(["not-object"]))
    calls = []

    async def fake_handle(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("handle_write_off_fbs should not be called")

    monkeypatch.setattr(endpoint, "FbsShipmentRepository", lambda: repo)
    monkeypatch.setattr(endpoint, "handle_write_off_fbs", fake_handle)

    result = await endpoint.retry_shipment(23023, pool=FakeEndpointPool())

    assert result.shipment_id == 23023
    assert result.status == "validation_failed"
    assert "raw_message elements must be objects" in result.error
    assert repo.errors == [(23023, result.error)]
    assert calls == []


class FakeMassRetryShipmentRepository:
    async def get_items_by_shipment_id(self, conn, shipment_id):
        return [{"error_message": None}]

    def __init__(self, raw_message):
        self.raw_message = raw_message
        self.errors = []

    async def get_shipments_by_status(self, conn, status):
        return [{"shipment_id": 23023, "raw_message": self.raw_message}]

    async def get_shipment_by_id(self, conn, shipment_id):
        return {"shipment_id": shipment_id, "status": "completed"}

    async def update_shipment_error(self, conn, shipment_id, error_message):
        self.errors.append((shipment_id, error_message))


@pytest.mark.asyncio
async def test_mass_retry_parses_json_string_and_calls_handle_with_parsed_raw(monkeypatch):
    raw = [_valid_fbs_raw_item(product_id="SKU-2")]
    repo = FakeMassRetryShipmentRepository(json.dumps(raw))
    calls = []

    async def fake_handle(items, pool, raw_message, shipment_id):
        calls.append((items, raw_message, shipment_id))
        return shipment_id

    monkeypatch.setattr(endpoint, "FbsShipmentRepository", lambda: repo)
    monkeypatch.setattr(endpoint, "handle_write_off_fbs", fake_handle)

    result = await endpoint.retry_shipments(
        body=endpoint.RetryRequest(shipment_ids=[23023]), pool=FakeEndpointPool()
    )

    assert result.total_requested == 1
    assert result.processed == 1
    assert result.results[0].status == "completed"
    assert repo.errors == []
    assert len(calls) == 1
    assert calls[0][1] == raw
    assert calls[0][0][0].product_id == "SKU-2"
    assert calls[0][2] == 23023


def test_normalize_assembly_tasks_accepts_list_and_json_string():
    expected = ["5292292386", "5292439182", "5292467594"]

    assert endpoint.normalize_assembly_tasks(expected) == expected
    assert endpoint.normalize_assembly_tasks(json.dumps(expected)) == expected


def test_normalize_assembly_tasks_rejects_non_numeric_values():
    with pytest.raises(ValueError, match="assembly_tasks содержит нечисловые значения"):
        endpoint.normalize_assembly_tasks('["5292292386", "abc"]')


class FakeItemRetryTransaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class FakeItemRetryConnection:
    def transaction(self):
        return FakeItemRetryTransaction()


class FakeItemRetryAcquire:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, exc_type, exc, tb):
        return False


class FakeItemRetryPool:
    def __init__(self):
        self.conn = FakeItemRetryConnection()

    def acquire(self):
        return FakeItemRetryAcquire(self.conn)


class FakeItemRetryRepository:
    def __init__(self, assembly_tasks, sibling_status="failed"):
        self.item = {
            "item_id": 101247,
            "shipment_id": 25570,
            "product_id": "wild163",
            "quantity": 3,
            "author": "FBS-service",
            "assembly_tasks": assembly_tasks,
            "status": "failed",
            "retry_count": 0,
            "max_retries": 5,
        }
        self.sibling_status = sibling_status
        self.status_updates = []
        self.shipment_status_updates = []

    async def get_item_by_id(self, conn, item_id):
        if item_id == self.item["item_id"]:
            return self.item
        return None

    async def update_item_status(self, conn, **kwargs):
        self.status_updates.append(kwargs)

    async def update_shipment_status(self, conn, shipment_id):
        self.shipment_status_updates.append(shipment_id)

    async def get_shipment_by_id(self, conn, shipment_id):
        return {
            "shipment_id": shipment_id,
            "received_at": "2026-07-10T12:00:00+03:00",
            "raw_message": [],
            "total_items": 2,
            "status": "partially_completed",
            "source": "standard",
            "error_message": None,
            "completed_at": None,
        }

    async def get_items_by_shipment_id(self, conn, shipment_id):
        return [
            {
                "item_id": 101247,
                "product_id": "wild163",
                "quantity": 3,
                "author": "FBS-service",
                "supply_id": "SUP-1",
                "account": "Вектор",
                "assembly_tasks": self.item["assembly_tasks"],
                "status": "success",
                "error_message": None,
                "retry_count": 1,
                "movement_id": 501,
                "created_at": "2026-07-10T12:00:00+03:00",
                "updated_at": "2026-07-10T12:01:00+03:00",
            },
            {
                "item_id": 101248,
                "product_id": "wild163",
                "quantity": 3,
                "author": "FBS-service",
                "supply_id": "SUP-1",
                "account": "ВЕКТОР3745",
                "assembly_tasks": ["5292645222"],
                "status": self.sibling_status,
                "error_message": "original error",
                "retry_count": 0,
                "movement_id": None,
                "created_at": "2026-07-10T12:00:00+03:00",
                "updated_at": "2026-07-10T12:01:00+03:00",
            },
        ]


@pytest.mark.asyncio
@pytest.mark.parametrize("as_json_string", [False, True])
async def test_item_retry_normalizes_tasks_and_processes_only_requested_item(
    monkeypatch, as_json_string
):
    tasks = ["5292292386", "5292439182", "5292467594"]
    stored_tasks = json.dumps(tasks) if as_json_string else list(tasks)
    repo = FakeItemRetryRepository(stored_tasks)
    calls = []

    async def fake_process_shipment_group(**kwargs):
        calls.append(kwargs)
        return 501

    async def fail_if_shipment_level_retry_is_used(*args, **kwargs):
        raise AssertionError("item-level retry must not call shipment-level handle_write_off_fbs")

    monkeypatch.setattr(endpoint, "FbsShipmentRepository", lambda: repo)
    monkeypatch.setattr(endpoint, "_process_shipment_group", fake_process_shipment_group)
    monkeypatch.setattr(endpoint, "handle_write_off_fbs", fail_if_shipment_level_retry_is_used)

    result = await endpoint.retry_shipment_item(101247, pool=FakeItemRetryPool())

    assert len(calls) == 1
    assert calls[0]["product_id"] == "wild163"
    # Response contains the whole shipment, but retry side effects are scoped to item A only.
    assert calls[0]["total_quantity"] == 3
    assert calls[0]["all_assembly_tasks"] == tasks
    assert calls[0]["item_ids"] == [101247]
    assert calls[0]["retry_count"] == 1
    assert result.items[0].item_id == 101247
    assert result.items[1].item_id == 101248
    assert result.items[1].status == "failed"
    assert result.items[1].movement_id is None
    assert result.items[1].error_message == "original error"
    assert result.items[1].updated_at.isoformat() == "2026-07-10T12:01:00+03:00"
    assert repo.status_updates == []


@pytest.mark.asyncio
async def test_item_retry_invalid_assembly_tasks_does_not_call_process_and_marks_failed(
    monkeypatch,
):
    repo = FakeItemRetryRepository('["5292292386", "abc"]')
    calls = []

    async def fake_process_shipment_group(**kwargs):
        calls.append(kwargs)
        raise AssertionError("process should not be called")

    monkeypatch.setattr(endpoint, "FbsShipmentRepository", lambda: repo)
    monkeypatch.setattr(endpoint, "_process_shipment_group", fake_process_shipment_group)

    await endpoint.retry_shipment_item(101247, pool=FakeItemRetryPool())

    assert calls == []
    assert repo.status_updates
    assert repo.status_updates[0]["item_id"] == 101247
    assert repo.status_updates[0]["status"] == "failed"
    assert "assembly_tasks содержит нечисловые значения" in repo.status_updates[0]["error_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mass", [False, True])
@pytest.mark.parametrize("code", ["KIZ_CONFLICT", "CONCURRENT_WRITE_CONFLICT"])
async def test_shipment_retries_return_409_with_saved_conflict(monkeypatch, mass, code):
    raw = [_valid_fbs_raw_item()]
    repository_class = FakeMassRetryShipmentRepository if mass else FakeRetryShipmentRepository
    repo = repository_class(raw)

    async def get_items(conn, shipment_id):
        return [{"error_message": code + ": conflict"}]

    async def handle(*args, **kwargs):
        return 23023

    monkeypatch.setattr(repo, "get_items_by_shipment_id", get_items)
    monkeypatch.setattr(endpoint, "FbsShipmentRepository", lambda: repo)
    monkeypatch.setattr(endpoint, "handle_write_off_fbs", handle)
    if mass:
        response = await endpoint.retry_shipments(
            body=endpoint.RetryRequest(shipment_ids=[23023]), pool=FakeEndpointPool()
        )
    else:
        response = await endpoint.retry_shipment(23023, pool=FakeEndpointPool())
    assert response.status_code == 409
    payload = json.loads(response.body)
    result = payload["results"][0] if mass else payload
    assert result["shipment_id"] == 23023
    assert result["error"] == code + ": conflict"
