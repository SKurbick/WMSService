"""Optional RabbitMQ transport for activation; broker topology is managed externally."""

import asyncio
import logging

import aio_pika

from app.core.services.kiz_activation_inbox_service import KizActivationInboxService
from app.infrastructure.database.connection import get_db_pool
from app.infrastructure.database.repositories.kiz_activation_inbox_repository import (
    KizActivationInboxRepository,
)
from app.shared.config import settings

logger = logging.getLogger(__name__)


def activation_service(pool):
    return KizActivationInboxService(KizActivationInboxRepository(pool))


async def process_activation_delivery(message, service):
    try:
        message_id = await service.ingest(
            message.body,
            rabbit_message_id=message.message_id,
            exchange=message.exchange,
            routing_key=message.routing_key,
            correlation_id=message.correlation_id,
        )
        result = await service.process_message(message_id)
        logger.info(
            "Activation delivery saved | message_id=%s | status=%s", message_id, result["status"]
        )
    except Exception:
        logger.exception("Activation delivery failed; requeue")
        await message.nack(requeue=True)
        return
    await message.ack()


async def start_activation_consumer():
    if not settings.KIZ_ACTIVATION_QUEUE.strip():
        raise ValueError("KIZ_ACTIVATION_QUEUE must be configured before enabling consumer")
    logger.info(
        "Activation consumer | queue=%s | exchange=%s | routing_key=%s",
        settings.KIZ_ACTIVATION_QUEUE,
        settings.KIZ_ACTIVATION_EXCHANGE,
        settings.KIZ_ACTIVATION_ROUTING_KEY,
    )
    pool = await get_db_pool()
    service = activation_service(pool)
    connection = await aio_pika.connect_robust(settings.RABBITMQ_URL)
    async with connection:
        channel = await connection.channel()
        await channel.set_qos(prefetch_count=10)
        queue = await channel.declare_queue(settings.KIZ_ACTIVATION_QUEUE, passive=True)
        async for message in queue:
            await process_activation_delivery(message, service)


async def start_activation_retry_worker():
    pool = await get_db_pool()
    service = activation_service(pool)
    while True:
        try:
            # Each selected delivery gets a future next_attempt_at or terminal status.
            for _ in range(100):
                if await service.process_message() is None:
                    break
        except Exception:
            logger.exception("Activation pending retry failed")
        await asyncio.sleep(30)
