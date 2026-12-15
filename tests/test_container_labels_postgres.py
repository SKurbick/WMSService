"""Real PostgreSQL allocation, concurrency, recovery and registration checks."""

import asyncio
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.api.v1.router import api_router
from app.core.exceptions import ContainerLabelConflictError
from app.core.schemas.container_labels import ContainerLabelsRequest
from app.core.services.container_label_service import ContainerLabelService
from app.core.services.label_service import LabelService
from app.infrastructure.database.connection import get_db_pool
from app.infrastructure.database.repositories.container_label_repository import (
    ContainerLabelRepository,
)
from app.middleware.error_handler import add_exception_handlers


@pytest.fixture
async def label_repository(kiz_pool):
    async with kiz_pool.acquire() as conn:
        await conn.execute(
            (
                Path(__file__).parents[1] / "scripts/migrations/20261120_add_container_labels.sql"
            ).read_text()
        )
    return ContainerLabelRepository(kiz_pool)


def request(key, quantity=2):
    return ContainerLabelsRequest(quantity=quantity, idempotency_key=key)


async def test_concurrent_batches_do_not_overlap(label_repository, kiz_pool):
    batches = await asyncio.gather(
        *[label_repository.allocate(request(f"batch-{i}", 3)) for i in range(12)]
    )
    numbers = [
        n for batch in batches for n in range(batch["first_number"], batch["last_number"] + 1)
    ]
    assert sorted(numbers) == list(range(1, 37))
    async with kiz_pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM wms.containers") == 0
        assert await conn.fetchval("SELECT count(*) FROM wms.movements") == 0


async def test_concurrent_replays_return_same_pdf(label_repository, kiz_pool):
    service = ContainerLabelService(label_repository)
    results = await asyncio.gather(*[service.generate(request("same")) for _ in range(6)])
    assert len({row["batch_id"] for row in results}) == 1
    assert len({row["pdf_data"] for row in results}) == 1
    assert results[0]["pdf_data"].startswith(b"%PDF")
    with pytest.raises(ContainerLabelConflictError) as error:
        await service.generate(request("same", 3))
    assert error.value.error_code == "CONTAINER_LABEL_IDEMPOTENCY_CONFLICT"
    async with kiz_pool.acquire() as conn:
        assert await conn.fetchval("SELECT last_number FROM wms.container_label_counter") == 2


async def test_render_failure_reuses_reserved_numbers(label_repository, monkeypatch):
    service = ContainerLabelService(label_repository)
    original = LabelService.generate_container_labels_pdf

    def failed(*args):
        raise RuntimeError("render failed")

    monkeypatch.setattr(LabelService, "generate_container_labels_pdf", failed)
    with pytest.raises(RuntimeError, match="render failed"):
        await service.generate(request("retry"))
    next_batch = await label_repository.allocate(request("next"))
    assert next_batch["first_number"] == 3
    monkeypatch.setattr(LabelService, "generate_container_labels_pdf", original)
    recovered = await service.generate(request("retry"))
    assert (recovered["first_number"], recovered["last_number"]) == (1, 2)
    assert recovered["pdf_data"].startswith(b"%PDF")


async def test_existing_codes_and_registration(label_repository, kiz_pool):
    async with kiz_pool.acquire() as conn:
        location = await conn.fetchrow(
            "INSERT INTO wms.locations(name,level) VALUES ('LABEL-RECEIPT',0) RETURNING location_id,location_code"
        )
        await conn.execute(
            "INSERT INTO wms.containers(qr_code,container_type,location_id,status) VALUES ('C-00001000','box',$1,'empty')",
            location["location_id"],
        )
    app = FastAPI()
    app.include_router(api_router, prefix="/api")
    app.dependency_overrides[get_db_pool] = lambda: kiz_pool
    add_exception_handlers(app)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        issued = await client.post(
            "/api/containers/qr-labels", json={"quantity": 2, "idempotency_key": "http"}
        )
        assert issued.status_code == 200
        assert issued.headers["x-label-first-code"] == "C-00001001"
        # A registered external code is not proof of system issuance. Nor is
        # an unused number below the allocator's current high-water mark.
        for code, expected in (
            ("C-00000001", False), ("C-00001000", False),
            ("C-00001001", True), ("C-00001002", True), ("C-00001003", False),
        ):
            checked = await client.get(
                "/api/containers/qr-labels/check", params={"qr_code": code}
            )
            assert checked.status_code == 200
            assert checked.json() == {"qr_code": code, "issued": expected}
        replay = await client.post(
            "/api/containers/qr-labels", json={"quantity": 2, "idempotency_key": "http"}
        )
        assert replay.content == issued.content
        payload = {
            "qr_code": "C-00001001",
            "container_type": "pallet",
            "location_code": location["location_code"],
            "contents": [],
        }
        registered = await client.post("/api/containers/register", json=payload)
        assert registered.status_code == 201, registered.text
        assert (await client.get("/api/containers/C-00001001")).json()["status"] == "empty"
        assert (await client.post("/api/containers/register", json=payload)).status_code == 409
        checked = await client.get(
            "/api/containers/qr-labels/check", params={"qr_code": "C-00001001"}
        )
        assert checked.json()["issued"] is True


async def test_reserved_range_counts_as_issued_before_pdf(label_repository, kiz_pool):
    await label_repository.allocate(request("reserved-without-pdf", 2))
    service = ContainerLabelService(label_repository)
    for code, expected in (
        ("C-00000000", False), ("C-00000001", True),
        ("C-00000002", True), ("C-00000003", False),
    ):
        assert (await service.check(code)).issued is expected
    async with kiz_pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM wms.containers") == 0
        assert await conn.fetchval("SELECT pdf_data FROM wms.container_label_batches") is None


async def test_exhaustion_does_not_consume_key_or_counter(label_repository, kiz_pool):
    async with kiz_pool.acquire() as conn:
        await conn.execute("UPDATE wms.container_label_counter SET last_number=99999998")
    with pytest.raises(ContainerLabelConflictError) as error:
        await label_repository.allocate(request("too-many", 2))
    assert error.value.error_code == "CONTAINER_LABEL_NUMBERS_EXHAUSTED"
    batch = await label_repository.allocate(request("last", 1))
    assert batch["last_number"] == 99999999
    async with kiz_pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM wms.container_label_batches") == 1
