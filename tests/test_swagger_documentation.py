"""Контракт документации: русские описания и примеры, пригодные для реальных схем."""
import re

import pytest
from fastapi.testclient import TestClient
from pydantic import TypeAdapter

from app.api.v1.openapi_kiz import ASSIGNMENT, TERMINAL, INTEGRITY_EXAMPLE
from app.core.schemas.kiz import (
    KizAssignment,
    KizAssignmentResult,
    KizState,
    KizStockSummary,
    KizPage,
    KizEventPage,
    KizTerminalRequest,
    KizIntegrityViolation,
)
from app.core.schemas.kiz_history import KizHistory
from app.core.schemas.kiz_operations import (
    KizShipRequest,
    KizShipResponse,
    KizTransferRequest,
    KizTransferResponse,
)
from app.core.schemas.container import ContainerResponse, ContainerStatusUpdate
from app.core.schemas.container_operations import (
    ContainerFillRequest,
    ContainerFillResponse,
    ContainerExtractResponse,
    ContainerMoveResponse,
    ContainerUnpackAllResponse,
)
from app.core.schemas.movement import MovementBulkCreateResponse, MovementCreate
from app.core.schemas.system import RecalculateInventoryResponse, RecalculateInventoryRequest
from app.main import app


@pytest.mark.parametrize(
    "path,method,code,model",
    [
        ("/api/kiz/assign", "post", "201", KizAssignmentResult),
        ("/api/kiz/stock-summary", "get", "200", KizStockSummary),
        ("/api/kiz", "get", "200", KizPage),
        ("/api/kiz/{kiz_code}", "get", "200", KizState),
        ("/api/kiz/{kiz_code}/events", "get", "200", KizEventPage),
        ("/api/kiz/{kiz_code}/mark-error", "post", "200", KizState),
        ("/api/kiz/{kiz_code}/deactivate", "post", "200", KizState),
        ("/api/kiz-operations/transfer", "post", "201", KizTransferResponse),
        ("/api/kiz-operations/ship", "post", "201", KizShipResponse),
        ("/api/kiz-history", "get", "200", KizHistory),
        ("/api/container-operations/fill", "post", "201", ContainerFillResponse),
        ("/api/container-operations/extract", "post", "201", ContainerExtractResponse),
        ("/api/container-operations/move", "post", "201", ContainerMoveResponse),
        ("/api/containers/{qr_code}", "get", "200", ContainerResponse),
        ("/api/movements", "post", "201", MovementBulkCreateResponse),
        ("/api/system/recalculate-inventory", "post", "200", RecalculateInventoryResponse),
    ],
)
def test_documented_success_examples_validate(path, method, code, model):
    operation = app.openapi()["paths"][path][method]
    content = operation["responses"][code]["content"]["application/json"]
    assert content["schema"]
    model.model_validate(content["example"])


def test_request_examples_match_real_models():
    KizAssignment.model_validate(ASSIGNMENT)
    KizTerminalRequest.model_validate(TERMINAL)
    KizIntegrityViolation.model_validate(INTEGRITY_EXAMPLE)
    schema = app.openapi()
    transfer_examples = schema["paths"]["/api/kiz-operations/transfer"]["post"]["requestBody"][
        "content"
    ]["application/json"]["examples"]
    for item in transfer_examples.values():
        KizTransferRequest.model_validate(item["value"])
    ship_examples = schema["paths"]["/api/kiz-operations/ship"]["post"]["requestBody"]["content"][
        "application/json"
    ]["examples"]
    for item in ship_examples.values():
        KizShipRequest.model_validate(item["value"])
    fill_examples = schema["paths"]["/api/container-operations/fill"]["post"]["requestBody"][
        "content"
    ]["application/json"]["examples"]
    for item in fill_examples.values():
        ContainerFillRequest.model_validate(item["value"])
    for item in schema["paths"]["/api/movements"]["post"]["requestBody"]["content"][
        "application/json"
    ]["examples"].values():
        TypeAdapter(list[MovementCreate]).validate_python(item["value"])
    for item in schema["components"]["schemas"]["RecalculateInventoryRequest"]["examples"]:
        RecalculateInventoryRequest.model_validate(item)


def test_container_nesting_examples_and_required_status_fields():
    schema = app.openapi()
    paths = schema["paths"]
    examples = paths["/api/container-operations/unpack-all"]["post"]["responses"]["201"]["content"][
        "application/json"
    ]["examples"]
    statuses = {
        ContainerUnpackAllResponse.model_validate(example["value"]).container_status
        for example in examples.values()
    }
    assert statuses == {"empty", "open"}

    move = ContainerMoveResponse.model_validate(
        paths["/api/container-operations/move"]["post"]["responses"]["201"]["content"][
            "application/json"
        ]["example"]
    )
    assert move.root_operation_id == move.operation_id
    assert move.moved_containers
    assert all(node["container_id"] != move.container_id for node in move.moved_containers)

    status_examples = paths["/api/containers/{container_id}/status"]["patch"]["requestBody"][
        "content"
    ]["application/json"]["examples"]
    for example in status_examples.values():
        ContainerStatusUpdate.model_validate(example["value"])
    assert set(schema["components"]["schemas"]["ContainerStatusUpdate"]["required"]) == {
        "status",
        "author",
        "reason",
    }


def test_all_operation_summaries_are_russian_and_kiz_parameters_explained():
    schema = app.openapi()
    for path, methods in schema["paths"].items():
        for operation in methods.values():
            assert re.search("[А-Яа-я]", operation["summary"]), path
            assert re.search("[А-Яа-я]", operation.get("description", "")), path
            if path.startswith("/api/kiz"):
                for parameter in operation.get("parameters", []):
                    assert re.search("[А-Яа-я]", parameter.get("description", "")), parameter
    for name, model in schema["components"]["schemas"].items():
        if name.startswith("Kiz"):
            for field in model.get("properties", {}).values():
                assert re.search("[А-Яа-я]", field.get("description", "")), (name, field)


def test_conflicts_and_swagger_settings_are_published():
    schema = TestClient(app).get("/openapi.json").json()
    conflict = schema["paths"]["/api/movements"]["post"]["responses"]["409"]["content"][
        "application/json"
    ]
    assert conflict["schema"]["required"] == ["detail", "error_code"]
    assert conflict["examples"]["kiz"]["value"]["error_code"] == "KIZ_CONFLICT"
    assert "filter" in TestClient(app).get("/docs").text
    assert app.swagger_ui_parameters["filter"] is True


def test_kiz_endpoints_document_errors_and_current_holder_semantics():
    schema = app.openapi()
    for path, methods in schema["paths"].items():
        if not path.startswith("/api/kiz"):
            continue
        for operation in methods.values():
            expected = {"200", "500"} if path == "/api/kiz-import/integrity" else {"422", "500"}
            if path not in {
                "/api/kiz-import/messages",
                "/api/kiz-import/integrity",
                "/api/kiz-reports/summary",
            }:
                expected.add("404")
            assert expected <= operation["responses"].keys(), path
            for response in operation["responses"].values():
                assert re.search("[А-Яа-я]", response["description"]), path

    summary = schema["paths"]["/api/kiz/stock-summary"]["get"]["description"]
    assert all(value in summary for value in ("container_id", "container_qr_code", "ровно один"))
    assignment = schema["paths"]["/api/kiz/assign"]["post"]["description"]
    assert "/api/kiz-operations/transfer" in assignment
    assert "/api/kiz-operations/ship" in assignment
    for operation_type in ("transfer", "ship"):
        operation = schema["paths"][f"/api/kiz-operations/{operation_type}"]["post"]
        assert "KIZ_IDEMPOTENCY_CONFLICT" in operation["description"]
        assert "KIZ_IDEMPOTENCY_CONFLICT" in operation["responses"]["409"]["description"]


def test_kiz_documentation_preserves_both_registry_and_import_routes():
    paths = app.openapi()["paths"]
    assert "/api/kiz/activate" in paths
    assert "/api/kiz-import/messages/{message_id}/process" in paths
    assert "/api/kiz-import/integrity" in paths
    assert {
        "/api/kiz",
        "/api/kiz-history",
        "/api/kiz-operations/transfer",
        "/api/kiz-operations/ship",
    } <= paths.keys()
