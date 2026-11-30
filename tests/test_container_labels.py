"""HTTP validation and machine-readable print output for advance labels."""

from unittest.mock import AsyncMock

import cv2
import fitz
import httpx
import numpy as np
import pytest
from fastapi import FastAPI

from app.api.v1.dependencies import get_container_label_service
from app.api.v1.endpoints.containers import router
from app.core.exceptions import ContainerLabelConflictError
from app.core.services.container_label_service import ContainerLabelService
from app.core.services.label_service import LabelService
from app.core.schemas.container_labels import ContainerLabelsRequest
from app.middleware.error_handler import add_exception_handlers


@pytest.fixture
def label_app():
    app = FastAPI()
    app.include_router(router, prefix="/api")
    add_exception_handlers(app)
    return app


@pytest.mark.parametrize(
    "updates",
    [
        {"quantity": 0},
        {"quantity": 1001},
        {"quantity": True},
        {"quantity": "10"},
        {"quantity": 1.0},
        {"label_size": "100x100"},
        {"idempotency_key": ""},
        {"idempotency_key": " key "},
        {"idempotency_key": "x" * 201},
        {"idempotency_key": "key\u0000value"},
        {"container_id": 1},
    ],
)
async def test_invalid_requests_do_not_allocate(label_app, updates):
    service = AsyncMock()
    label_app.dependency_overrides[get_container_label_service] = lambda: service
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=label_app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/containers/qr-labels",
            json={
                "quantity": 10,
                "idempotency_key": "key",
                **updates,
            },
        )
    assert response.status_code == 422
    service.generate.assert_not_awaited()


async def test_pdf_response_and_headers(label_app):
    service = AsyncMock()
    pdf = LabelService().generate_container_labels_pdf(1, 2)
    service.generate.return_value = {
        "batch_id": 42,
        "first_number": 1,
        "last_number": 2,
        "pdf_data": pdf,
    }
    label_app.dependency_overrides[get_container_label_service] = lambda: service
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=label_app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/containers/qr-labels",
            json={
                "quantity": 2,
                "idempotency_key": "key",
            },
        )
    assert response.status_code == 200
    assert response.content == pdf
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["x-label-first-code"] == "C-00000001"
    assert response.headers["x-label-last-code"] == "C-00000002"
    assert response.headers["x-label-batch-id"] == "42"
    assert response.headers["cache-control"] == "no-store"
    assert "container_labels_42.pdf" in response.headers["content-disposition"]


async def test_conflict_response(label_app):
    service = AsyncMock()
    service.generate.side_effect = ContainerLabelConflictError(
        "conflict",
        error_code="CONTAINER_LABEL_IDEMPOTENCY_CONFLICT",
    )
    label_app.dependency_overrides[get_container_label_service] = lambda: service
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=label_app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/containers/qr-labels",
            json={
                "quantity": 2,
                "idempotency_key": "key",
            },
        )
    assert response.status_code == 409
    assert response.json()["error_code"] == "CONTAINER_LABEL_IDEMPOTENCY_CONFLICT"


@pytest.mark.parametrize("first,last", [(1, 2), (99_999_999, 99_999_999)])
def test_pdf_physical_size_readable_text_and_decodable_qr(first, last):
    pdf = LabelService().generate_container_labels_pdf(first, last)
    with fitz.open(stream=pdf, filetype="pdf") as document:
        assert len(document) == last - first + 1
        for number, page in zip(range(first, last + 1), document):
            assert page.rect.width == pytest.approx(58 * 72 / 25.4, abs=0.01)
            assert page.rect.height == pytest.approx(40 * 72 / 25.4, abs=0.01)
            code = f"C-{number:08d}"
            assert page.get_text().strip() == code
            # Check physical ink bounds rather than just the PDF page dimensions.
            qr_bounds = page.get_drawings()[0]["rect"]
            assert tuple(qr_bounds) == pytest.approx(
                tuple(value * 72 / 25.4 for value in (1, 1, 39, 39)), abs=0.01,
            )
            line = page.get_text("dict")["blocks"][0]["lines"][0]
            assert line["dir"] == pytest.approx((0, -1))  # Bottom to top.
            span = line["spans"][0]
            assert span["size"] > 19
            text_bounds = fitz.Rect(span["bbox"])
            assert text_bounds.x0 > qr_bounds.x1
            assert page.rect.contains(text_bounds)
            # Decode at actual supported thermal printer resolutions.
            for dpi in (203, 300):
                pix = page.get_pixmap(dpi=dpi)
                pixels = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
                    pix.height,
                    pix.width,
                    pix.n,
                )
                decoded, _, _ = cv2.QRCodeDetector().detectAndDecode(pixels)
                assert decoded == code


async def test_cached_pdf_does_not_render_again(monkeypatch):
    repository = AsyncMock()
    repository.allocate.return_value = {"pdf_data": b"cached-pdf"}

    def unexpected_render(*args):
        pytest.fail("cached batch must not be rendered again")

    monkeypatch.setattr(LabelService, "generate_container_labels_pdf", unexpected_render)
    result = await ContainerLabelService(repository).generate(
        ContainerLabelsRequest(quantity=1, idempotency_key="key")
    )
    assert result["pdf_data"] == b"cached-pdf"
    repository.save_pdf.assert_not_awaited()


def test_maximum_batch_has_one_page_per_label():
    pdf = LabelService().generate_container_labels_pdf(1, 1000)
    with fitz.open(stream=pdf, filetype="pdf") as document:
        assert len(document) == 1000
        assert document[999].get_text().strip() == "C-00001000"
