"""Контракты структурных операций без товарных движений."""

from typing import Literal
from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field, field_validator
from app.core.schemas.container_operations import Text100, Text200, _text


class ContainerStructureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_system: Text100 = Field(description="Система-источник")
    external_operation_id: Text200 = Field(description="Уникальный ключ повтора операции")
    author: Text100 = Field(description="Автор операции")
    container_id: int = Field(strict=True, gt=0, description="ID выбранного контейнера")
    _validate_text = field_validator("source_system", "external_operation_id", "author")(_text)


class ContainerAttachRequest(ContainerStructureRequest):
    parent_container_id: int = Field(strict=True, gt=0, description="ID целевого родителя")


class ContainerDetachRequest(ContainerAttachRequest):
    """parent_container_id — ожидаемый текущий родитель."""


class ContainerReparentRequest(ContainerStructureRequest):
    old_parent_container_id: int = Field(
        strict=True, gt=0, description="ID ожидаемого прежнего родителя"
    )
    new_parent_container_id: int = Field(strict=True, gt=0, description="ID нового родителя")


class ContainerStatusRequest(ContainerStructureRequest):
    status: Literal["empty", "open", "sealed", "blocked"] = Field(
        description="Явно выбранный целевой статус"
    )
    reason: Text200 = Field(description="Причина смены статуса, открытия или разблокировки")
    _validate_reason = field_validator("reason")(_text)


class ContainerStructureResponse(BaseModel):
    operation_id: int
    operation_type: Literal["attach", "detach", "detach_all", "reparent", "status"]
    source_system: str
    external_operation_id: str
    container_id: int
    container_qr_code: str
    location_id: int
    location_code: str
    updated_at: datetime
    changes: list[dict] = Field(description="Сохранённые изменения связей или статуса")
