import json
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.activation_consumer import process_activation_delivery
from app.core.schemas.kiz_activation_message import KizActivationMessage


def payload(**updates):
    return {
        "external_operation_id": "confirm-1",
        "location_code": "RECEIPT",
        "author": "operator",
        "items": [{"product_id": "testwild", "quantity": 2, "kiz_codes": ["K1", "K2"]}],
        **updates,
    }


@pytest.mark.parametrize(
    "updates",
    [
        {"items": []},
        {"items": [{"product_id": "testwild", "quantity": 2, "kiz_codes": ["K1", "K1"]}]},
        {
            "items": [
                {
                    "product_id": "testwild",
                    "quantity": 2,
                    "kiz_codes": ["x" * 24 + "a", "x" * 24 + "b"],
                }
            ]
        },
        {"items": [{"product_id": "testwild", "quantity": 3, "kiz_codes": ["K1", "K2"]}]},
        {"items": [{"product_id": "testwild", "quantity": "2", "kiz_codes": ["K1", "K2"]}]},
        {"items": [{"product_id": "testwild", "quantity": True, "kiz_codes": ["K1"]}]},
        {"items": [{"product_id": "testwild", "quantity": 2.0, "kiz_codes": ["K1", "K2"]}]},
        {
            "items": [
                {"product_id": "testwild", "quantity": 1, "kiz_codes": ["K1"]},
                {"product_id": "other", "quantity": 1, "kiz_codes": ["K1"]},
            ]
        },
        {"kiz_codes": ["K1", "K2"]},
        {"quantity": 2},
        {"external_operation_id": " "},
        {"author": "bad\u0000author"},
        {"containers": [{"qr_code": "BOX", "kiz_codes": ["K3"]}]},
        {"containers": [{"qr_code": "BOX", "container_type": "box", "kiz_codes": ["K1"]}]},
        {"containers": [{"qr_code": "BOX", "kiz_codes": ["K1", "K1"]}]},
        {
            "containers": [
                {"qr_code": "A", "kiz_codes": ["K1"]},
                {"qr_code": "B", "kiz_codes": ["K1"]},
            ]
        },
        {
            "containers": [
                {"qr_code": "A", "kiz_codes": ["K1"]},
                {"qr_code": "A", "kiz_codes": ["K2"]},
            ]
        },
    ],
)
def test_invalid_activation_payload(updates):
    with pytest.raises(ValidationError):
        KizActivationMessage.model_validate(payload(**updates))


def test_loose_activation_uses_items_and_does_not_require_containers():
    data = KizActivationMessage.model_validate(payload())
    assert data.containers == []
    assert data.items[0].quantity == 2
    assert data.kiz_codes == ["K1", "K2"]
    assert "kiz_codes" not in data.model_dump()


@pytest.mark.parametrize("count", [1001, 2920])
def test_large_activation_item_and_container_are_accepted(count):
    codes = [f"BULK-{index:08d}" for index in range(count)]
    data = KizActivationMessage.model_validate(
        payload(
            items=[{"product_id": "testwild", "quantity": count, "kiz_codes": codes}],
            containers=[{"qr_code": "BOX", "kiz_codes": codes}],
        )
    )
    assert data.items[0].quantity == count
    assert data.kiz_codes == data.containers[0].kiz_codes == codes


def test_large_total_across_several_items_is_accepted():
    data = KizActivationMessage.model_validate(
        payload(
            items=[
                {
                    "product_id": product,
                    "quantity": 600,
                    "kiz_codes": [f"{product}-{index:08d}" for index in range(600)],
                }
                for product in ("sku-a", "sku-b")
            ]
        )
    )
    assert len(data.kiz_codes) == 1200


def test_normalization_and_canonical_order():
    first = payload(containers=[{"qr_code": "A", "kiz_codes": ["K2", "K1"]}])
    second = payload(
        items=[{"product_id": "testwild", "quantity": 2, "kiz_codes": ["K2", "K1"]}],
        containers=[{"qr_code": "A", "kiz_codes": ["K1", "K2"]}],
    )
    assert (
        KizActivationMessage.model_validate(first).canonical_payload()
        == KizActivationMessage.model_validate(second).canonical_payload()
    )


def test_received_acceptance_payload_matches_contract():
    codes = [
        "0104610618770019215)0kfh4J--DPR",
        "01046106187700192158PHjCvRD.ugs",
        "0104610618770019215Mck1MjHIpH'<",
        "0104610618770019215XEa>rGih=UfS",
    ]
    data = KizActivationMessage.model_validate(
        {
            "external_operation_id": "203e9389-c577-4f1b-9e8b-c42e8f93be4f",
            "location_code": "PUSHKINO-ПРИЁМКА",
            "author": "operator",
            "items": [{"product_id": "wild1884", "quantity": 4, "kiz_codes": codes}],
            "containers": [{"qr_code": "C-00000405", "kiz_codes": codes}],
        }
    )
    assert data.items[0].product_id == "wild1884"
    assert data.kiz_codes == [code[:24] for code in codes]
    assert data.containers[0].kiz_codes == data.kiz_codes


def test_items_order_does_not_change_business_fingerprint():
    items = [
        {"product_id": "sku-a", "quantity": 1, "kiz_codes": ["K1"]},
        {"product_id": "sku-b", "quantity": 1, "kiz_codes": ["K2"]},
    ]
    assert (
        KizActivationMessage.model_validate(payload(items=items)).canonical_payload()
        == KizActivationMessage.model_validate(
            payload(items=list(reversed(items)))
        ).canonical_payload()
    )


@pytest.mark.parametrize("status", ["pending", "applied", "rejected"])
async def test_ack_only_after_durable_outcome(status):
    events = []
    service = AsyncMock()
    service.ingest.return_value = 12

    async def process(message_id):
        events.append("saved")
        return {"status": status}

    service.process_message.side_effect = process
    message = AsyncMock()
    message.body = json.dumps(payload()).encode()
    message.message_id, message.exchange, message.routing_key, message.correlation_id = (
        "1",
        "",
        "",
        None,
    )

    async def ack():
        events.append("ack")

    message.ack.side_effect = ack
    await process_activation_delivery(message, service)
    assert events == ["saved", "ack"]
    message.nack.assert_not_awaited()


async def test_database_failure_requeues_without_ack():
    message, service = AsyncMock(), AsyncMock()
    message.body = b"{}"
    message.message_id, message.exchange, message.routing_key, message.correlation_id = (
        "1",
        "",
        "",
        None,
    )
    service.ingest.side_effect = RuntimeError("database unavailable")
    await process_activation_delivery(message, service)
    message.nack.assert_awaited_once_with(requeue=True)
    message.ack.assert_not_awaited()


async def test_enabled_consumer_requires_queue_before_connecting(monkeypatch):
    from app import activation_consumer

    monkeypatch.setattr(activation_consumer.settings, "KIZ_ACTIVATION_QUEUE", "")
    connection = AsyncMock()
    monkeypatch.setattr(activation_consumer.aio_pika, "connect_robust", connection)
    with pytest.raises(ValueError, match="KIZ_ACTIVATION_QUEUE"):
        await activation_consumer.start_activation_consumer()
    connection.assert_not_awaited()
