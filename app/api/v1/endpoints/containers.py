"""API endpoints для контейнеров"""

from fastapi import APIRouter, Body, Depends, status, Query, Path
from fastapi.responses import Response
from typing import List, Optional

from app.core.schemas.container import (
    ContainerRegister,
    ContainerRegisterResponse,
    ContainerResponse,
    ContainerStatusUpdate,
    ContainerStatusUpdateResponse,
    ContainerHistoryItem,
    ContainerInLocation,
)
from app.core.services.container_service import ContainerService
from app.api.v1.dependencies import get_container_service
from app.api.v1.dependencies import get_container_label_service
from app.core.schemas.container_labels import ContainerLabelCheckResponse, ContainerLabelsRequest
from app.core.services.container_label_service import ContainerLabelService

router = APIRouter(prefix="/containers", tags=["Контейнеры"])

CONTAINER_CARD_EXAMPLE = {
    "container_id": 123,
    "qr_code": "C-00000123",
    "container_type": "pallet",
    "status": "open",
    "location_id": 10,
    "location_code": "A-01",
    "zone_type": None,
    "parent_container_id": None,
    "parent_qr_code": None,
    "root_container_id": 123,
    "root_qr_code": "C-00000123",
    "children": [
        {"container_id": 124, "qr_code": "C-00000124", "container_type": "box", "status": "open"}
    ],
    "metadata": {},
    "created_at": "2026-12-01T10:00:00Z",
    "updated_at": "2026-12-01T10:10:00Z",
    "contents": [
        {
            "product_id": "wild123",
            "product_name": "Товар",
            "quantity": 2.0,
            "identified_quantity": 0,
            "unidentified_quantity": 2.0,
            "batch_number": None,
            "is_scanned": False,
        }
    ],
}

CONTAINER_STATUS_REQUEST_EXAMPLES = {
    "seal": {
        "summary": "Явно закрыть контейнер",
        "value": {"status": "sealed", "author": "operator", "reason": "Подготовлен к перемещению"},
    },
    "unblock": {
        "summary": "Разблокировать контейнер с товаром или детьми",
        "value": {"status": "open", "author": "operator", "reason": "Проверка завершена"},
    },
    "unblock_empty": {
        "summary": "Разблокировать контейнер без товара и детей",
        "value": {"status": "empty", "author": "operator", "reason": "Проверка завершена"},
    },
}


@router.post(
    "/qr-labels",
    response_class=Response,
    summary="Выпустить наклейки для будущих контейнеров",
    description=(
        "Резервирует 1–1000 номеров C-XXXXXXXX и возвращает PDF: одна страница "
        "58 × 40 мм на наклейку, рисунок QR 38 × 38 мм с отступами 1 мм сверху, "
        "снизу и слева, крупный читаемый номер справа снизу вверх. Контейнеры не создаются. "
        "Печатать в масштабе 100%. Тот же idempotency_key и параметры возвращают "
        "тот же PDF; изменённые параметры с прежним ключом дают 409. "
        "После использования наклейки зарегистрируйте контейнер через /api/containers/register."
    ),
    responses={
        200: {
            "description": "PDF с этикетками; новый выпуск или повторное скачивание.",
            "content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}},
            "headers": {
                "X-Label-Batch-Id": {"schema": {"type": "integer"}},
                "X-Label-First-Code": {"schema": {"type": "string"}},
                "X-Label-Last-Code": {"schema": {"type": "string"}},
            },
        },
        409: {"description": "Конфликт ключа повтора либо исчерпание номеров."},
    },
)
async def generate_container_labels(
    data: ContainerLabelsRequest,
    service: ContainerLabelService = Depends(get_container_label_service),
):
    batch = await service.generate(data)
    return Response(
        content=batch["pdf_data"],
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="container_labels_{batch["batch_id"]}.pdf"',
            "Cache-Control": "no-store",
            "X-Label-Batch-Id": str(batch["batch_id"]),
            "X-Label-First-Code": f'C-{batch["first_number"]:08d}',
            "X-Label-Last-Code": f'C-{batch["last_number"]:08d}',
        },
    )


@router.get(
    "/qr-labels/check",
    response_model=ContainerLabelCheckResponse,
    summary="Проверить, выпущен ли QR-код системой",
    description=(
        "Проверяет точный код C-XXXXXXXX по сохранённым диапазонам выпусков наклеек. "
        "Неизвестный код или другой формат возвращает issued=false. Резервирование "
        "диапазона уже считается выпуском, даже если PDF ещё не сформирован. "
        "Физическую печать и регистрацию контейнера не подтверждает; данные не изменяет."
    ),
)
async def check_container_label(
    qr_code: str = Query(..., min_length=1, max_length=100, examples=["C-00000001"]),
    service: ContainerLabelService = Depends(get_container_label_service),
):
    return await service.check(qr_code)


@router.post(
    "/register",
    response_model=ContainerRegisterResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Зарегистрировать контейнер",
    description=(
        "Создаёт только пустой контейнер. contents должен быть пустым; товар добавляется "
        "через POST /api/container-operations/fill."
    ),
)
async def register_container(
    data: ContainerRegister,
    service: ContainerService = Depends(get_container_service),
):
    """
    Зарегистрировать контейнер

    Создаёт новый пустой контейнер.

    **Параметры:**
    - **qr_code**: QR-код контейнера
    - **container_type**: Тип контейнера (pallet, box, cage, trolley)
    - **location_code**: Код локации размещения
    - **contents**: Обязательный пустой список

    **Возвращает:**
    - ID созданного контейнера и количество зарегистрированных позиций
    """
    return await service.register_container(data)


@router.get(
    "/{qr_code}",
    response_model=ContainerResponse,
    summary="Получить контейнер по QR-коду",
    description=(
        "Возвращает карточку выбранного контейнера: location_id/location_code, статус, "
        "parent_container_id/parent_qr_code, root_container_id/root_qr_code и непосредственных "
        "children с ID, QR, типом и статусом. contents содержит только прямой товар, "
        "без товара потомков. Полное дерево и общая сводка доступны через "
        "/api/container-trees/{container_id}/tree и /summary. ID из карточки используются "
        "в запросах контейнерных операций."
    ),
    responses={200: {"content": {"application/json": {"example": CONTAINER_CARD_EXAMPLE}}}},
)
async def get_container(
    qr_code: str = Path(..., description="QR-код контейнера"),
    service: ContainerService = Depends(get_container_service),
):
    """
    Получить контейнер по QR-коду

    Возвращает детальную информацию о контейнере: тип, статус, локацию,
    родительский контейнер, корень, непосредственных детей и прямое содержимое.

    **Параметры:**
    - **qr_code**: QR-код контейнера

    **Возвращает:**
    - Полную информацию о контейнере с содержимым
    """
    return await service.get_container_by_qr(qr_code)


@router.patch(
    "/{container_id}/status",
    response_model=ContainerStatusUpdateResponse,
    summary="Изменить статус контейнера",
    description=(
        "Явно меняет статус, открывает или разблокирует контейнер. Обязательны status, "
        "author и reason; изменение записывается в аудит. При открытии/разблокировке "
        "клиент выбирает open при наличии прямого товара или детей, empty — при отсутствии обоих. "
        "Закрытый или заблокированный предок запрещает изменение статуса потомка; "
        "статусы других узлов автоматически не меняются. Для безопасного повтора "
        "с external_operation_id используйте POST /api/container-operations/status."
    ),
    responses={
        404: {"description": "Контейнер не найден."},
        409: {
            "description": "Целевой статус не соответствует содержимому либо смену запрещает статус предка."
        },
        422: {"description": "Не переданы status/author/reason либо поля некорректны."},
    },
)
async def update_container_status(
    container_id: int = Path(..., description="ID контейнера"),
    data: ContainerStatusUpdate = Body(..., openapi_examples=CONTAINER_STATUS_REQUEST_EXAMPLES),
    service: ContainerService = Depends(get_container_service),
):
    """
    Обновить статус контейнера

    Меняет статус контейнера (empty, open, sealed, blocked).
    Открытие и разблокировка явные, с проверкой содержимого и ограничений предков.

    **Параметры:**
    - **container_id**: ID контейнера
    - **status**: Новый статус
    - **author**: Автор изменения
    - **reason**: Причина изменения, открытия или разблокировки

    **Возвращает:**
    - Обновлённый статус контейнера
    """
    return await service.update_container_status(container_id, data)


@router.get(
    "/{qr_code}/history",
    response_model=List[ContainerHistoryItem],
    summary="Получить историю контейнера",
    description="Возвращает движения товаров, связанные с указанным QR-кодом контейнера.",
)
async def get_container_history(
    qr_code: str = Path(..., description="QR-код контейнера"),
    service: ContainerService = Depends(get_container_service),
):
    """
    Получить историю контейнера

    Возвращает все движения товаров связанные с контейнером.

    **Параметры:**
    - **qr_code**: QR-код контейнера

    **Возвращает:**
    - Список движений контейнера
    """
    return await service.get_container_history(qr_code)


# Этот endpoint логически относится к locations, но по ТЗ в модуле containers
@router.get(
    "/location/{location_id}",
    response_model=List[ContainerInLocation],
    summary="Получить контейнеры в локации",
    description="Возвращает контейнеры в указанной WMS-локации с фильтрами по статусу и типу.",
)
async def get_containers_in_location(
    location_id: int = Path(..., description="ID локации"),
    status: Optional[str] = Query(None, description="Фильтр по статусу"),
    container_type: Optional[str] = Query(None, description="Фильтр по типу контейнера"),
    service: ContainerService = Depends(get_container_service),
):
    """
    Получить контейнеры в локации

    Возвращает все контейнеры в указанной локации с возможностью фильтрации.

    **Параметры:**
    - **location_id**: ID локации
    - **status**: Фильтр по статусу (опционально)
    - **container_type**: Фильтр по типу контейнера (опционально)

    **Возвращает:**
    - Список контейнеров в локации
    """
    return await service.get_containers_in_location(location_id, status, container_type)
