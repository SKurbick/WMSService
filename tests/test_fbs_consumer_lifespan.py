"""FBS background tasks start and stop together without external connections."""

import asyncio
from unittest.mock import AsyncMock

import pytest

import app.main as main


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_fbs_consumer_and_retry_lifecycle(monkeypatch, enabled):
    monkeypatch.setattr(main.settings, "CONSUMER_ENABLED", enabled)
    for name in (
        "RESERVATION_CONSUMER_ENABLED", "KIZ_IMPORT_CONSUMER_ENABLED",
        "KIZ_ACTIVATION_CONSUMER_ENABLED",
    ):
        monkeypatch.setattr(main.settings, name, False)

    pool_open = AsyncMock()
    pool_close = AsyncMock()
    monkeypatch.setattr(main, "get_db_pool", pool_open)
    monkeypatch.setattr(main, "close_db_pool", pool_close)
    running = []

    async def wait_for_shutdown():
        running.append(asyncio.current_task())
        await asyncio.Event().wait()

    consumer = AsyncMock(side_effect=wait_for_shutdown)
    retry = AsyncMock(side_effect=wait_for_shutdown)
    monkeypatch.setattr(main, "start_consumer", consumer)
    monkeypatch.setattr(main, "start_retry_worker", retry)

    async with main.lifespan(main.app):
        await asyncio.sleep(0)
        assert consumer.await_count == int(enabled)
        assert retry.await_count == int(enabled)
        assert len(running) == (2 if enabled else 0)
        assert all(not task.done() for task in running)

    assert all(task.cancelled() for task in running)
    pool_open.assert_awaited_once()
    pool_close.assert_awaited_once()
