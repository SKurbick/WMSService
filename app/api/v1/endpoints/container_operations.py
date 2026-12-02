"""Explicit idempotent operations for ordinary containers."""

from fastapi import APIRouter, Body, Depends, status

from app.api.v1.dependencies import (
    get_container_extract_service,
    get_container_fill_service,
    get_container_move_service,
    get_container_unpack_all_service,
)
from app.core.schemas.container_operations import (
    ContainerExtractRequest,
    ContainerExtractResponse,
    ContainerFillRequest,
    ContainerFillResponse,
    ContainerMoveRequest,
    ContainerMoveResponse,
    ContainerUnpackAllRequest,
    ContainerUnpackAllResponse,
)
from app.core.services.container_extract_service import ContainerExtractService
from app.core.services.container_fill_service import ContainerFillService
from app.core.services.container_move_service import ContainerMoveService
from app.core.services.container_unpack_all_service import ContainerUnpackAllService

from app.api.v1.dependencies import get_db_pool
from app.core.schemas.container_structure import (
    ContainerAttachRequest,
    ContainerDetachRequest,
    ContainerReparentRequest,
    ContainerStructureRequest,
    ContainerStructureResponse,
    ContainerStatusRequest,
)
from app.core.services.container_structure_service import ContainerStructureService
from app.core.services.container_operation_idempotency_service import (
    ContainerOperationIdempotencyService,
)
from app.infrastructure.database.repositories.container_operation_repository import (
    ContainerOperationRepository,
)

router = APIRouter(prefix="/container-operations", tags=["Контейнеры"])

CONTAINER_OPERATION_ERRORS = {
    404: {"description": "Контейнер, товар или адрес не найден."},
    409: {
        "description": (
            "Конфликт статуса, структуры дерева, остатка, ключа повтора или конкурентной записи. "
            "Ответ содержит русский detail и error_code; при блокировке дерева diagnostics "
            "указывает запрошенный контейнер, блокирующий узел и причину."
        )
    },
    422: {"description": "Некорректные поля запроса; сообщения валидации на русском языке."},
}


def get_container_structure_service(pool=Depends(get_db_pool)):
    repository = ContainerOperationRepository(pool)
    return ContainerStructureService(repository, ContainerOperationIdempotencyService(repository))


@router.post(
    "/attach",
    response_model=ContainerStructureResponse,
    status_code=201,
    summary="Вложить контейнер",
    description="Привязывает самостоятельное поддерево к открытому родителю на том же адресе. Товар и КИЗы сохраняют своих держателей.",
)
async def attach_container(
    data: ContainerAttachRequest, service=Depends(get_container_structure_service)
):
    return await service.execute("attach", data)


@router.post(
    "/detach",
    response_model=ContainerStructureResponse,
    status_code=201,
    summary="Снять контейнер с родителя",
    description="Проверяет ожидаемого родителя и снимает поддерево целиком. Адрес и содержимое не меняются.",
)
async def detach_container(
    data: ContainerDetachRequest, service=Depends(get_container_structure_service)
):
    return await service.execute("detach", data)


@router.post(
    "/detach-all",
    response_model=ContainerStructureResponse,
    status_code=201,
    summary="Снять все дочерние контейнеры",
    description="Атомарно снимает непосредственных детей, сохраняя товар и структуру каждого снятого поддерева. Повтор возвращает прежний результат.",
)
async def detach_all_containers(
    data: ContainerStructureRequest, service=Depends(get_container_structure_service)
):
    return await service.execute("detach_all", data)


@router.post(
    "/reparent",
    response_model=ContainerStructureResponse,
    status_code=201,
    summary="Сменить родителя контейнера",
    description="Атомарно переносит поддерево от ожидаемого прежнего родителя к новому на одном адресе. Ошибка сохраняет прежнюю связь.",
)
async def reparent_container(
    data: ContainerReparentRequest, service=Depends(get_container_structure_service)
):
    return await service.execute("reparent", data)


@router.post(
    "/status",
    response_model=ContainerStructureResponse,
    status_code=201,
    summary="Явно изменить статус контейнера",
    description="Назначает статус, открывает или разблокирует контейнер с автором, причиной и ключом повтора. Ограничения предков сохраняются.",
)
async def change_container_status(
    data: ContainerStatusRequest, service=Depends(get_container_structure_service)
):
    return await service.execute("status", data)


FILL_REQUEST_EXAMPLES = {
    "fill": {
        "summary": "Поместить учтённую россыпь в пустой или открытый контейнер",
        "value": {
            "source_system": "manual",
            "external_operation_id": "fill-001",
            "author": "operator",
            "container_id": 123,
            "items": [
                {
                    "external_line_id": "1",
                    "product_id": "wild123",
                    "quantity": "4.00",
                    "batch_number": None,
                }
            ],
        },
    }
}

FILL_RESPONSE_EXAMPLE = {
    "operation_id": 1,
    "operation_type": "fill",
    "source_system": "manual",
    "external_operation_id": "fill-001",
    "container_id": 123,
    "container_qr_code": "C-001",
    "items": [
        {
            "external_line_id": "1",
            "product_id": "wild123",
            "batch_number": None,
            "quantity": "4.00",
            "movement_refs": [16001, 16002],
        }
    ],
}


@router.post(
    "/fill",
    response_model=ContainerFillResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Поместить россыпь в контейнер",
    description=(
        "Атомарно помещает доступный товар из россыпи в пустой или открытый контейнер "
        "на том же адресе. Поддерживает вложенный контейнер без снятия с родителя: "
        "проверяет статусы всех предков, sealed/blocked предок запрещает наполнение. "
        "Связи дерева и держатели остальных КИЗов сохраняются. Это не приёмка; "
        "суммарное физическое количество товара не меняется. "
        "Точный повтор с тем же ключом возвращает сохранённый результат (201)."
    ),
    responses={
        **CONTAINER_OPERATION_ERRORS,
        201: {"content": {"application/json": {"example": FILL_RESPONSE_EXAMPLE}}},
    },
)
async def fill_container(
    data: ContainerFillRequest = Body(..., openapi_examples=FILL_REQUEST_EXAMPLES),
    service: ContainerFillService = Depends(get_container_fill_service),
):
    return await service.fill(data)


EXTRACT_REQUEST_EXAMPLES = {
    "extract": {
        "summary": "Извлечь товар из открытого контейнера в россыпь",
        "value": {
            "source_system": "manual",
            "external_operation_id": "extract-001",
            "author": "operator",
            "container_id": 123,
            "items": [
                {
                    "external_line_id": "1",
                    "product_id": "wild123",
                    "quantity": "2.00",
                    "batch_number": None,
                }
            ],
        },
    }
}

EXTRACT_RESPONSE_EXAMPLE = {
    "operation_id": 2,
    "operation_type": "extract",
    "source_system": "manual",
    "external_operation_id": "extract-001",
    "container_id": 123,
    "container_qr_code": "C-001",
    "container_status": "open",
    "items": [
        {
            "external_line_id": "1",
            "product_id": "wild123",
            "batch_number": None,
            "quantity": "2.00",
            "movement_refs": [16010, 16011],
        }
    ],
}


@router.post(
    "/extract",
    response_model=ContainerExtractResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Извлечь товар из контейнера",
    description=(
        "Атомарно извлекает выбранный товар из открытого контейнера в россыпь на его адресе. "
        "Поддерживает вложенный контейнер без снятия: проверяет статусы всех предков; "
        "sealed/blocked предок запрещает извлечение. Товар не становится прямым содержимым "
        "родителя, дети и связи дерева сохраняются. После извлечения последнего прямого "
        "товара контейнер остаётся open при наличии детей, иначе становится empty. "
        "Суммарное физическое количество не меняется; точный повтор возвращает прежний результат (201)."
    ),
    responses={
        **CONTAINER_OPERATION_ERRORS,
        201: {"content": {"application/json": {"example": EXTRACT_RESPONSE_EXAMPLE}}},
    },
)
async def extract_from_container(
    data: ContainerExtractRequest = Body(..., openapi_examples=EXTRACT_REQUEST_EXAMPLES),
    service: ContainerExtractService = Depends(get_container_extract_service),
):
    return await service.extract(data)


MOVE_REQUEST_EXAMPLES = {
    "move": {
        "summary": "Переместить контейнер внутри одного склада",
        "value": {
            "source_system": "manual",
            "external_operation_id": "container-move-001",
            "author": "operator",
            "container_id": 123,
            "to_location_code": "B-01",
        },
    }
}

MOVE_RESPONSE_EXAMPLE = {
    "operation_id": 3,
    "operation_type": "move",
    "source_system": "manual",
    "external_operation_id": "container-move-001",
    "container_id": 123,
    "container_qr_code": "C-001",
    "container_status": "open",
    "from_location_code": "A-01",
    "to_location_code": "B-01",
    "items": [
        {
            "product_id": "wild123",
            "batch_number": None,
            "quantity": "2.00",
            "movement_refs": [16020],
        }
    ],
    "root_operation_id": 3,
    "parent_container_id_at_operation": None,
    "moved_containers": [
        {
            "container_id": 124,
            "qr_code": "C-002",
            "parent_container_id": 123,
            "operation_id": 5,
            "items": [
                {
                    "product_id": "wild123",
                    "batch_number": None,
                    "quantity": "3.00",
                    "movement_refs": [16023],
                    "kiz_codes": [],
                }
            ],
        }
    ],
}


@router.post(
    "/move",
    response_model=ContainerMoveResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Переместить контейнер",
    description=(
        "Атомарно перемещает только корень дерева вместе со всеми потомками и их прямым "
        "товаром между адресами одного склада. Для отдельного перемещения вложенного "
        "контейнера сначала выполните detach. Адрес обновляется у каждого узла; КИЗ "
        "сохраняет фактический контейнер-держатель. Sealed не запрещает перенос целого дерева; "
        "blocked у любого затронутого узла запрещает всю операцию. "
        "items содержит только прямой товар выбранного корня; moved_containers — снимок "
        "потомков с их товарами и operation_id. root_operation_id связывает перемещение дерева, "
        "parent_container_id_at_operation хранит родителя на момент операции. "
        "Пустые узлы переносятся без товарных движений. Ошибка откатывает всё дерево; "
        "точный повтор возвращает сохранённый снимок (201)."
    ),
    responses={
        **CONTAINER_OPERATION_ERRORS,
        201: {"content": {"application/json": {"example": MOVE_RESPONSE_EXAMPLE}}},
    },
)
async def move_container(
    data: ContainerMoveRequest = Body(..., openapi_examples=MOVE_REQUEST_EXAMPLES),
    service: ContainerMoveService = Depends(get_container_move_service),
):
    return await service.move(data)


UNPACK_ALL_REQUEST_EXAMPLES = {
    "unpack_all": {
        "summary": "Выгрузить весь прямой товар открытого контейнера",
        "value": {
            "source_system": "manual",
            "external_operation_id": "unpack-all-001",
            "author": "operator",
            "container_id": 123,
        },
    }
}

UNPACK_ALL_RESPONSE_EXAMPLE = {
    "operation_id": 4,
    "operation_type": "unpack_all",
    "source_system": "manual",
    "external_operation_id": "unpack-all-001",
    "container_id": 123,
    "container_qr_code": "C-001",
    "container_status": "empty",
    "location_code": "B-01",
    "items": [
        {
            "product_id": "wild123",
            "batch_number": None,
            "quantity": "2.00",
            "movement_refs": [16021, 16022],
        }
    ],
}

UNPACK_ALL_WITH_CHILDREN_RESPONSE_EXAMPLE = {
    **UNPACK_ALL_RESPONSE_EXAMPLE,
    "container_status": "open",
}


@router.post(
    "/unpack-all",
    response_model=ContainerUnpackAllResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Выгрузить весь прямой товар контейнера",
    description=(
        "Атомарно выгружает только прямой товар открытого контейнера в россыпь на его адресе. "
        "Поддерживает вложенный узел и проверяет статусы всех предков; sealed/blocked "
        "предок запрещает распаковку. Дочерние контейнеры, их внутренние связи, товары "
        "и КИЗы сохраняются. При оставшихся детях container_status=open; без детей "
        "и прямого товара container_status=empty. Узел только с детьми возвращает open "
        "и пустой items. Для снятия дочерних контейнеров есть отдельный detach-all. "
        "Состав прямого товара фиксирует сервер; точный повтор возвращает сохранённый результат (201)."
    ),
    responses={
        **CONTAINER_OPERATION_ERRORS,
        201: {
            "content": {
                "application/json": {
                    "examples": {
                        "with_children": {
                            "summary": "Прямой товар выгружен, дети остались — open",
                            "value": UNPACK_ALL_WITH_CHILDREN_RESPONSE_EXAMPLE,
                        },
                        "without_children": {
                            "summary": "Детей нет, прямой товар выгружен — empty",
                            "value": UNPACK_ALL_RESPONSE_EXAMPLE,
                        },
                    }
                }
            }
        },
    },
)
async def unpack_all_container(
    data: ContainerUnpackAllRequest = Body(..., openapi_examples=UNPACK_ALL_REQUEST_EXAMPLES),
    service: ContainerUnpackAllService = Depends(get_container_unpack_all_service),
):
    return await service.unpack_all(data)
