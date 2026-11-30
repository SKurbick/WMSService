"""Queue configuration checks without RabbitMQ or PostgreSQL connections."""

from unittest.mock import AsyncMock

import pytest

from app import consumer
from app.core.enums import FbsShipmentSource
from app.shared.config import Settings


@pytest.fixture
def isolated_settings(monkeypatch):
    for name in (
        "FBS_DELIVERED_QUEUE", "RABBITMQ_QUEUE",
        "FBS_DELIVERED_EXCHANGE", "FBS_DELIVERED_ROUTING_KEY",
        "STOCK_RESERVATION_QUEUE", "STOCK_RESERVATION_EXCHANGE",
        "STOCK_RESERVATION_ROUTING_KEY",
    ):
        monkeypatch.delenv(name, raising=False)

    def load(**kwargs):
        return Settings(
            _env_file=None, DB_HOST="localhost", DB_USER="test",
            DB_PASSWORD="test", DB_NAME="test", **kwargs,
        )

    return load


def test_broker_queue_defaults(isolated_settings):
    settings = isolated_settings()
    assert settings.FBS_DELIVERED_QUEUE == "fbs2.orders.delivered.aggregated"
    assert settings.FBS_DELIVERED_EXCHANGE == "fbs2.orders"
    assert settings.FBS_DELIVERED_ROUTING_KEY == settings.FBS_DELIVERED_QUEUE
    assert settings.STOCK_RESERVATION_QUEUE == "fbs2.orders.stock.reservations"
    assert settings.STOCK_RESERVATION_EXCHANGE == "fbs2.orders"
    assert settings.STOCK_RESERVATION_ROUTING_KEY == settings.STOCK_RESERVATION_QUEUE


def test_queue_topology_can_be_overridden_from_env(monkeypatch, isolated_settings):
    values = {
        "FBS_DELIVERED_QUEUE": "custom.delivered",
        "FBS_DELIVERED_EXCHANGE": "custom.orders",
        "FBS_DELIVERED_ROUTING_KEY": "delivered",
        "STOCK_RESERVATION_QUEUE": "custom.reservations",
        "STOCK_RESERVATION_EXCHANGE": "custom.stock",
        "STOCK_RESERVATION_ROUTING_KEY": "reservations",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    settings = isolated_settings()
    for key, value in values.items():
        assert getattr(settings, key) == value


def test_legacy_queue_fallback_and_new_name_priority(monkeypatch, isolated_settings):
    monkeypatch.setenv("RABBITMQ_QUEUE", "legacy.delivered")
    assert isolated_settings().FBS_DELIVERED_QUEUE == "legacy.delivered"
    monkeypatch.setenv("FBS_DELIVERED_QUEUE", "new.delivered")
    assert isolated_settings().FBS_DELIVERED_QUEUE == "new.delivered"


def test_queue_names_load_from_dotenv(tmp_path, isolated_settings):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "FBS_DELIVERED_QUEUE=dotenv.delivered\n"
        "RABBITMQ_QUEUE=legacy.delivered\n"
        "STOCK_RESERVATION_QUEUE=dotenv.reservations\n",
        encoding="utf-8",
    )
    settings = Settings(
        _env_file=env_file, DB_HOST="localhost", DB_USER="test",
        DB_PASSWORD="test", DB_NAME="test",
    )
    assert settings.FBS_DELIVERED_QUEUE == "dotenv.delivered"
    assert settings.STOCK_RESERVATION_QUEUE == "dotenv.reservations"


@pytest.mark.asyncio
async def test_delivered_consumer_passes_configured_queue(monkeypatch):
    consume = AsyncMock()
    monkeypatch.setattr(consumer, "consume_fbs_queue", consume)
    monkeypatch.setattr(consumer.settings, "FBS_DELIVERED_QUEUE", "custom.delivered")

    await consumer.start_consumer()

    consume.assert_awaited_once_with(
        queue_name="custom.delivered", source=FbsShipmentSource.STANDARD,
    )
