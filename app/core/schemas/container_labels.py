"""Requests for advance printing of unassigned container labels."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.core.json_validation import validate_jsonb_value


class ContainerLabelCheckResponse(BaseModel):
    qr_code: str = Field(description="Проверенный QR-код без нормализации.")
    issued: bool = Field(
        description=(
            "Код принадлежит сохранённому диапазону выпуска системы. "
            "Не подтверждает физическую печать или регистрацию контейнера."
        )
    )


class ContainerLabelsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quantity: int = Field(
        strict=True,
        ge=1,
        le=1000,
        description="Количество новых уникальных наклеек: целое число от 1 до 1000.",
        examples=[500],
    )
    label_size: Literal["58x40"] = Field(
        default="58x40",
        description="Размер одной страницы PDF в миллиметрах: 58 × 40.",
    )
    idempotency_key: Annotated[
        str, StringConstraints(min_length=1, max_length=200, pattern=r"^\S(?:.*\S)?$")
    ] = Field(
        description="Глобально уникальный ключ запроса печати. Для повторного скачивания сохранить прежний ключ.",
        examples=["print-20261120-001"],
    )

    @field_validator("idempotency_key")
    @classmethod
    def validate_key(cls, value: str) -> str:
        return validate_jsonb_value(value)
