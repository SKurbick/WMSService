"""Activate existing stock and optionally pack it in one transaction. Never receive."""

from app.core.services.container_hierarchy import (
    lock_hierarchy,
    check_access,
    bounded_container_operation,
)

import hashlib
import json
from collections import defaultdict

import asyncpg
from pydantic import ValidationError

from app.core.exceptions import (
    DomainException,
    KizActivationNotFoundError,
    ContainerOperationTimeoutError,
)
from app.core.schemas.container_operations import ContainerFillRequest
from app.core.schemas.kiz_activation import KizActivationRequest
from app.core.schemas.kiz_activation_message import KizActivationMessage
from app.core.services.container_fill_service import ContainerFillService
from app.core.services.container_operation_idempotency_service import (
    ContainerOperationIdempotencyService,
)
from app.core.services.kiz_activation_service import (
    KizActivationService,
    KizActivationStockUnavailable,
)
from app.infrastructure.database.repositories.container_operation_repository import (
    ContainerOperationRepository,
)
from app.infrastructure.database.repositories.kiz_activation_repository import (
    KizActivationRepository,
)


class ActivationMessageError(Exception):
    def __init__(self, code, message, *, pending=False):
        super().__init__(message)
        self.code = code
        self.pending = pending


class KizActivationInboxService:
    def __init__(self, repository):
        self.repository = repository
        self.activation = KizActivationService(KizActivationRepository(repository.pool))
        container_repository = ContainerOperationRepository(repository.pool)
        self.fill = ContainerFillService(
            container_repository,
            ContainerOperationIdempotencyService(container_repository),
        )

    async def ingest(self, body, **metadata):
        return await self.repository.ingest(body, metadata)

    async def process_message(self, message_id=None):
        async with self.repository.pool.acquire() as conn:
            async with conn.transaction(isolation="read_committed"):
                message = await self.repository.lock_message(conn, message_id)
                if message is None:
                    return None
                if message["status"] != "pending":
                    return {"message_id": message["message_id"], "status": message["status"]}
                request_id = None
                try:
                    data = KizActivationMessage.model_validate_json(message["raw_body"])
                    payload = data.canonical_payload()
                    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
                    fingerprint = hashlib.sha256(encoded.encode()).hexdigest()
                    async with conn.transaction():
                        request = await self.repository.lock_request(
                            conn, data, fingerprint, payload
                        )
                    request_id = request["request_id"]
                    if request["request_fingerprint"] != fingerprint:
                        raise ActivationMessageError(
                            "ACTIVATION_IDEMPOTENCY_CONFLICT",
                            "ID операции уже использован с другим содержимым",
                        )
                    result = request["result_payload"]
                    if result is not None:
                        result = json.loads(result) if isinstance(result, str) else dict(result)
                    else:
                        # Failed packing must roll activation and all prior fills back too.
                        async with conn.transaction():
                            result = await self._apply(conn, data, request_id)
                            await self.repository.save_request(conn, request_id, result)
                except ValidationError as error:
                    status, code, detail, result = (
                        "rejected",
                        "INVALID_ACTIVATION_MESSAGE",
                        str(error),
                        None,
                    )
                except ActivationMessageError as error:
                    status = "pending" if error.pending else "rejected"
                    code, detail, result = error.code, str(error), None
                except (KizActivationNotFoundError, KizActivationStockUnavailable) as error:
                    status, code, detail, result = (
                        "pending",
                        "ACTIVATION_DEPENDENCY_MISSING",
                        str(error),
                        None,
                    )
                except ContainerOperationTimeoutError as error:
                    status, code, detail, result = "pending", "CONTAINER_TIMEOUT", str(error), None
                except DomainException as error:
                    status, code, detail, result = (
                        "rejected",
                        "ACTIVATION_CONFLICT",
                        str(error),
                        None,
                    )
                except asyncpg.PostgresError as error:
                    if error.sqlstate not in {"40001", "40P01", "55P03", "23505", "57014"}:
                        raise
                    status, code, detail, result = (
                        "pending",
                        "ACTIVATION_CONCURRENT_CONFLICT",
                        "Конкурентное изменение или превышение времени операции. Запрос будет повторён",
                        None,
                    )
                else:
                    status, code, detail = "applied", None, None
                await self.repository.save_message(
                    conn,
                    message["message_id"],
                    status=status,
                    request_id=request_id,
                    error_code=code,
                    error_message=detail,
                    result=result,
                    delay=min(3600, 60 * (2 ** min(message["attempts"], 6))),
                )
                return {
                    "message_id": message["message_id"],
                    "status": status,
                    "error_code": code,
                    "result": result,
                }

    @bounded_container_operation
    async def _apply(self, conn, data, request_id):
        # Acquire all roots in one order before location/container/stock locks.
        await lock_hierarchy(conn)
        ids = await conn.fetch(
            "SELECT container_id FROM wms.containers WHERE qr_code=ANY($1::varchar[])",
            [item.qr_code for item in data.containers],
        )
        if len(ids) != len({item.qr_code for item in data.containers}):
            # Do not acquire a newly registered root after location/stock locks.
            raise ActivationMessageError(
                "CONTAINER_NOT_FOUND", "Контейнер ещё не зарегистрирован", pending=True
            )
        await lock_hierarchy(conn, [row["container_id"] for row in ids])
        location = await self.activation.repository.lock_location(conn, data.location_code)
        if location is None:
            raise ActivationMessageError(
                "LOCATION_NOT_FOUND", "Адрес ещё не существует", pending=True
            )
        containers = []
        for allocation in sorted(data.containers, key=lambda container: container.qr_code):
            row = await self.repository.lock_container(conn, allocation.qr_code)
            if row is None:
                raise ActivationMessageError(
                    "CONTAINER_NOT_FOUND",
                    "Контейнер ещё не зарегистрирован",
                    pending=True,
                )
            await check_access(conn, row["container_id"])
            containers.append((allocation, row))

        for _, container in containers:
            if container["location_id"] != location["location_id"]:
                raise ActivationMessageError(
                    "CONTAINER_LOCATION_MISMATCH", "Контейнер находится на другом адресе"
                )

        declared_products = {
            code: item.product_id for item in data.items for code in item.kiz_codes
        }
        rows = await self.activation.repository.lock_kiz_by_codes(conn, sorted(data.kiz_codes))
        for row in rows:
            if row["product_id"] != declared_products[row["kiz_code"]]:
                raise ActivationMessageError(
                    "KIZ_PRODUCT_MISMATCH",
                    f"КИЗ '{row['kiz_code']}' не принадлежит товару '{declared_products[row['kiz_code']]}'",
                )

        activation = await self.activation.activate_in_transaction(
            conn,
            KizActivationRequest(
                kiz_codes=data.kiz_codes,
                location_code=data.location_code,
                user_name=data.author,
                idempotency_key=f"queue-activation:{request_id}",
            ),
        )
        product_by_code = {item["kiz_code"]: item["product_id"] for item in activation["items"]}
        packed = []
        allocated = set()
        for allocation, container in containers:
            by_product = defaultdict(list)
            for code in allocation.kiz_codes:
                by_product[product_by_code[code]].append(code)
                allocated.add(code)
            response = await self.fill.fill_in_transaction(
                conn,
                ContainerFillRequest(
                    source_system="queue_activation",
                    external_operation_id=f"request:{request_id}:container:{container['container_id']}",
                    author=data.author,
                    container_id=container["container_id"],
                    items=[
                        {
                            "external_line_id": product_id,
                            "product_id": product_id,
                            "quantity": str(len(codes)),
                            "kiz_codes": sorted(codes),
                        }
                        for product_id, codes in sorted(by_product.items())
                    ],
                ),
            )
            packed.append(response.model_dump(mode="json"))
        return {
            "request_id": request_id,
            "source_system": data.source_system,
            "external_operation_id": data.external_operation_id,
            "activation": activation,
            "containers": packed,
            "loose_kiz_codes": sorted(set(data.kiz_codes) - allocated),
        }
