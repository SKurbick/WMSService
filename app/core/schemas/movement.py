"""Pydantic схемы для движений товаров"""

from typing import List, Optional
from pydantic import BaseModel, Field
from app.core.schemas.batch_selection import BatchNumber

from datetime import datetime, date
from app.core.enums import MovementType


class MovementCreate(BaseModel):
    """Схема для создания движения"""

    movement_type: MovementType = Field(
        ...,
        description=(
            "Тип движения. Определяет бизнес-смысл операции. Фактическое изменение "
            "остатка зависит от направления: from_location_code уменьшает остаток, "
            "to_location_code увеличивает остаток. Для ручной корректировки используйте "
            "`adjust`."
        ),
        examples=["adjust"],
    )
    product_id: str = Field(
        ...,
        description=(
            "ID товара/SKU из public.products.id. В проекте обычно используется wild-код, "
            'например "wild1825".'
        ),
        examples=["wild1825"],
    )
    from_location_code: Optional[str] = Field(
        None,
        description=(
            "Код локации-источника. Если заполнен, quantity будет списано из этой "
            "локации. Для увеличения остатка через adjust оставьте null."
        ),
        examples=["RECEIVING-001"],
    )
    to_location_code: Optional[str] = Field(
        None,
        description=(
            "Код локации-получателя. Если заполнен, quantity будет добавлено в эту "
            "локацию. Для уменьшения остатка через adjust оставьте null."
        ),
        examples=["STORAGE-A-01"],
    )
    quantity: int = Field(
        ...,
        ge=1,
        description=(
            "Положительное количество товара. Для списания не используйте отрицательные "
            "значения: направление списания задается через from_location_code."
        ),
        examples=[10],
    )
    batch_number: BatchNumber | None = Field(
        None,
        description=(
            "Партия товара. Должна совпадать с партией в остатках при расходных "
            "операциях. null означает остаток без партии."
        ),
        examples=[None],
    )
    container_code: Optional[str] = Field(
        None,
        description=(
            "Только null/omitted. Generic movements работают исключительно с россыпью; "
            "контейнерный остаток меняется через container operations."
        ),
        examples=[None],
    )
    user_name: Optional[str] = Field(
        None,
        description="Пользователь/автор операции для аудита.",
        examples=["admin"],
    )
    reason: Optional[str] = Field(
        None,
        description=(
            "Причина операции. Для ручных корректировок обязательно передавать понятное "
            "описание причины."
        ),
        examples=["Ручная корректировка: добавление 10 шт после пересчета"],
    )

    class Config:
        json_schema_extra = {
            "description": (
                "Movement создаёт событие в wms.movements. Остатки в wms.inventory "
                "обновляются триггером после insert movement. Хотя бы одна сторона "
                "from_location_code или to_location_code должна быть заполнена."
            ),
            "examples": [
                {
                    "movement_type": "adjust",
                    "product_id": "wild1825",
                    "from_location_code": None,
                    "to_location_code": "RECEIVING-001",
                    "quantity": 10,
                    "batch_number": None,
                    "container_code": None,
                    "user_name": "admin",
                    "reason": "Ручная корректировка: добавление 10 шт после пересчета",
                }
            ],
        }


class MovementCreateResponse(BaseModel):
    """Ответ при создании движения"""

    movement_id: int = Field(..., description="ID созданного движения")
    movement_type: MovementType = Field(
        description="Тип движения; направление изменения остатка задаётся исходной и целевой локациями."
    )
    product_id: str = Field(description="Идентификатор товара (SKU).")
    from_location_id: Optional[int] = Field(
        None, description="Идентификатор исходной локации; null при чистом приходе."
    )
    to_location_id: Optional[int] = Field(
        None, description="Идентификатор целевой локации; null при чистом расходе."
    )
    quantity: int = Field(description="Положительное количество единиц товара.")
    created_at: datetime = Field(description="Дата и время регистрации движения с часовым поясом.")

    class Config:
        from_attributes = True


class MovementBulkCreateResponse(BaseModel):
    """Ответ при создании нескольких movements"""

    created: List[MovementCreateResponse] = Field(..., description="Список созданных movements")
    total: int = Field(..., description="Количество созданных movements")

    class Config:
        from_attributes = True


class MovementResponse(BaseModel):
    document_number: Optional[str] = None
    """Движение товара в ответе API"""

    movement_id: int = Field(description="Идентификатор движения в журнале.")
    movement_type: MovementType = Field(
        description="Тип движения; направление изменения остатка задаётся исходной и целевой локациями."
    )
    product_id: str = Field(description="Идентификатор товара (SKU).")
    product_name: Optional[str] = Field(None, description="Название товара.")
    from_location: Optional[str] = Field(None, description="Исходная локация движения.")
    to_location: Optional[str] = Field(None, description="Целевая локация движения.")
    quantity: int = Field(description="Положительное количество единиц товара.")
    batch_number: Optional[str] = Field(None, description="Номер партии; null — без партии.")
    container_code: Optional[str] = Field(None, description="Код контейнера; null — россыпь.")
    user_name: Optional[str] = Field(None, description="Автор движения.")
    reason: Optional[str] = Field(None, description="Причина движения.")
    created_at: datetime = Field(description="Дата и время регистрации движения с часовым поясом.")

    class Config:
        from_attributes = True


class MovementFilter(BaseModel):
    """Фильтры для получения движений"""

    product_id: Optional[str] = Field(None, description="Фильтр по ID товара")
    container_code: Optional[str] = Field(None, description="Фильтр по коду контейнера")
    movement_type: Optional[MovementType] = Field(None, description="Фильтр по типу движения")
    from_date: Optional[date] = Field(None, description="Дата начала периода")
    to_date: Optional[date] = Field(None, description="Дата окончания периода")
    limit: int = Field(default=100, ge=1, le=1000, description="Лимит записей")
    offset: int = Field(default=0, ge=0, description="Смещение")
