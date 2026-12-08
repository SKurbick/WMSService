"""RabbitMQ consumer — списание из ФБС зоны"""

import asyncio
import json
import logging

import aio_pika
from pydantic import ValidationError

from app.shared.config import settings
from app.infrastructure.database.connection import get_db_pool
from app.infrastructure.database.repositories.fbs_shipment_repository import FbsShipmentRepository
from app.infrastructure.database.repositories.stock_reservation_repository import (
    StockReservationRepository,
)
from app.core.services.stock_reservation_service import StockReservationService
from app.infrastructure.database.repositories.kiz_import_repository import KizImportRepository
from app.core.services.kiz_import_service import KizImportService
from app.core.exceptions import KizImportBusinessError
from app.handlers.write_off_fbs_handler import handle_write_off_fbs
from app.core.services.fbs_input_validation import parse_fbs_items
from app.core.enums import FbsShipmentSource

logger = logging.getLogger(__name__)
reservation_logger = logging.getLogger(f"{__name__}.stock_reservation")
reservation_logger.setLevel(logging.INFO)
kiz_import_logger = logging.getLogger(f"{__name__}.kiz_import")
kiz_import_logger.setLevel(logging.INFO)

fbs_shipment_repo = FbsShipmentRepository()


async def consume_fbs_queue(*, queue_name: str, source: FbsShipmentSource) -> None:
    connection = await aio_pika.connect_robust(settings.RABBITMQ_URL)

    async with connection:
        channel = await connection.channel()
        queue = await channel.declare_queue(queue_name, passive=True)
        logger.info(f"FBS consumer запущен | queue_name={queue_name} | source={source.value}")

        async for message in queue:
            try:
                raw: list = json.loads(message.body)
            except json.JSONDecodeError as e:
                logger.error(
                    f"Битый JSON | queue_name={queue_name} | source={source.value} | error={e}"
                )
                await message.ack()
                continue

            pool = await get_db_pool()
            try:
                async with pool.acquire() as conn:
                    shipment_id = await fbs_shipment_repo.create_shipment(
                        conn,
                        raw_message=raw,
                        total_items=len(raw) if isinstance(raw, list) else 0,
                        source=source.value,
                    )
            except Exception as e:
                logger.error(
                    f"Не удалось сохранить shipment | queue_name={queue_name} | source={source.value} | error={e}",
                    exc_info=True,
                )
                await message.nack(requeue=True)
                continue

            await message.ack()
            try:
                items = parse_fbs_items(
                    raw, partial=settings.FBS_TASK_PROCESSING_MODE == "task_level"
                )
            except (ValidationError, ValueError, TypeError) as e:
                logger.error(
                    f"Ошибка валидации | shipment_id={shipment_id} | source={source.value} | error={e}"
                )
                async with pool.acquire() as conn:
                    await fbs_shipment_repo.mark_validation_failed(conn, shipment_id, str(e))
                continue

            try:
                await handle_write_off_fbs(
                    items, pool, raw_message=raw, shipment_id=shipment_id, source=source
                )
            except Exception as e:
                logger.error(
                    f"Ошибка обработки | shipment_id={shipment_id} | source={source.value} | error={e}",
                    exc_info=True,
                )


async def start_consumer() -> None:
    logger.info(
        "FBS delivered consumer | queue=%s | exchange=%s | routing_key=%s",
        settings.FBS_DELIVERED_QUEUE,
        settings.FBS_DELIVERED_EXCHANGE,
        settings.FBS_DELIVERED_ROUTING_KEY,
    )
    await consume_fbs_queue(
        queue_name=settings.FBS_DELIVERED_QUEUE, source=FbsShipmentSource.STANDARD
    )


async def start_stock_reservation_consumer() -> None:
    """RabbitMQ consumer для мягких резервов товара.

    Слушает отдельную очередь резервов и не обрабатывает FBS write-off сообщения.
    При пустой очереди consumer просто ожидает новые сообщения.
    """
    queue_name = settings.STOCK_RESERVATION_QUEUE
    stage = "connect"
    reservation_logger.info(
        "Stock reservation consumer: подключение | queue=%s | exchange=%s | routing_key=%s",
        queue_name,
        settings.STOCK_RESERVATION_EXCHANGE,
        settings.STOCK_RESERVATION_ROUTING_KEY,
    )

    try:
        connection = await aio_pika.connect_robust(settings.RABBITMQ_URL)
        reservation_logger.info(
            "Stock reservation consumer: RabbitMQ подключён | queue=%s", queue_name
        )

        async with connection:
            stage = "open_channel"
            channel = await connection.channel()

            stage = "declare_queue"
            queue = await channel.declare_queue(queue_name, passive=True)
            reservation_logger.info(
                "Stock reservation consumer готов и слушает очередь | queue=%s",
                queue_name,
            )

            stage = "consume"
            async for message in queue:
                await _process_stock_reservation_message(message, queue_name=queue_name)
    except asyncio.CancelledError:
        reservation_logger.info("Stock reservation consumer остановлен | queue=%s", queue_name)
        raise
    except Exception:
        reservation_logger.exception(
            "Stock reservation consumer завершился с ошибкой | queue=%s | stage=%s",
            queue_name,
            stage,
        )
        raise


async def _process_stock_reservation_message(message, *, queue_name: str) -> None:
    message_id = message.message_id or "-"
    routing_key = message.routing_key or "-"
    reservation_logger.info(
        "Stock reservation message получено | queue=%s | message_id=%s | "
        "routing_key=%s | redelivered=%s | body_size=%s",
        queue_name,
        message_id,
        routing_key,
        message.redelivered,
        len(message.body),
    )

    try:
        raw = json.loads(message.body)
    except json.JSONDecodeError as error:
        reservation_logger.error(
            "Битый JSON в сообщении резервов | queue=%s | message_id=%s | error=%s",
            queue_name,
            message_id,
            error,
        )
        await message.ack()
        reservation_logger.info(
            "Stock reservation message ACK | queue=%s | message_id=%s | reason=invalid_json",
            queue_name,
            message_id,
        )
        return

    reservation_logger.info(
        "Stock reservation DB processing начат | queue=%s | message_id=%s",
        queue_name,
        message_id,
    )

    try:
        pool = await get_db_pool()
        reservation_service = StockReservationService(StockReservationRepository(pool))
        stats = await reservation_service.process_rabbitmq_message(raw)
    except Exception as error:
        reservation_logger.error(
            "Stock reservation DB processing завершился ошибкой | queue=%s | "
            "message_id=%s | error=%s",
            queue_name,
            message_id,
            error,
            exc_info=True,
        )
        await message.nack(requeue=True)
        reservation_logger.warning(
            "Stock reservation message NACK/requeue | queue=%s | message_id=%s",
            queue_name,
            message_id,
        )
        return

    reservation_logger.info(
        "Stock reservation DB transaction зафиксирована | queue=%s | " "message_id=%s | stats=%s",
        queue_name,
        message_id,
        stats,
    )
    await message.ack()
    reservation_logger.info(
        "Stock reservation message ACK | queue=%s | message_id=%s",
        queue_name,
        message_id,
    )


async def start_kiz_import_consumer() -> None:
    queue_name = settings.KIZ_IMPORT_QUEUE
    stage = "connect"
    kiz_import_logger.info("KIZ import consumer: подключение | queue=%s", queue_name)

    try:
        connection = await aio_pika.connect_robust(settings.RABBITMQ_URL)
        async with connection:
            stage = "open_channel"
            channel = await connection.channel()
            stage = "declare_queue"
            queue = await channel.declare_queue(queue_name, passive=True)
            kiz_import_logger.info(
                "KIZ import consumer готов | queue=%s | exchange=%s | routing_key=%s",
                queue_name,
                settings.KIZ_IMPORT_EXCHANGE,
                settings.KIZ_IMPORT_ROUTING_KEY,
            )
            stage = "consume"
            async for message in queue:
                await _process_kiz_import_message(message, queue_name=queue_name)
    except asyncio.CancelledError:
        kiz_import_logger.info("KIZ import consumer остановлен | queue=%s", queue_name)
        raise
    except Exception:
        kiz_import_logger.exception(
            "KIZ import consumer завершился с ошибкой | queue=%s | stage=%s",
            queue_name,
            stage,
        )
        raise


async def _process_kiz_import_message(message, *, queue_name: str) -> None:
    rabbit_message_id = message.message_id
    try:
        pool = await get_db_pool()
        service = KizImportService(KizImportRepository(pool))
        result = await service.ingest(
            message.body,
            exchange_name=message.exchange or None,
            routing_key=message.routing_key or None,
            rabbit_message_id=rabbit_message_id,
            correlation_id=message.correlation_id,
            headers=message.headers,
        )
        try:
            applied = await service.process_message(
                result.message_id, settings.KIZ_IMPORT_RECEIPT_LOCATION_CODE
            )
            kiz_import_logger.info(
                "KIZ import зарегистрирован | message_id=%s | new=%s | existing=%s",
                result.message_id,
                applied["new_kiz_count"],
                applied["existing_kiz_count"],
            )
            if applied.get("is_partial"):
                kiz_import_logger.warning(
                    "KIZ import применён частично | message_id=%s | rejected_groups=%s",
                    result.message_id, applied["rejected_groups"],
                )
        except KizImportBusinessError as error:
            kiz_import_logger.warning(
                "KIZ import отклонён | message_id=%s | code=%s | error=%s",
                result.message_id,
                error.error_code,
                error,
            )
    except Exception as error:
        kiz_import_logger.error(
            "KIZ import получение/регистрация не завершены | queue=%s | rabbit_message_id=%s | error=%s",
            queue_name,
            rabbit_message_id or "-",
            error,
            exc_info=True,
        )
        await message.nack(requeue=True)
        return

    if result.used_supply_guid_alias:
        kiz_import_logger.info(
            "KIZ import GUID получен из supply_guid | message_id=%s",
            result.message_id,
        )
    kiz_import_logger.info(
        "KIZ import message сохранено | message_id=%s | order_guid=%s | "
        "supply_number=%s | organization=%s | wild_group_count=%s | "
        "mark_code_count=%s | parse_status=%s",
        result.message_id,
        result.order_guid,
        result.supply_number,
        result.organization,
        result.wild_group_count,
        result.mark_code_count,
        result.parse_status,
    )
    await message.ack()
