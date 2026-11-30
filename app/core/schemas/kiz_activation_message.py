"""External activation on existing stock, with optional container allocation."""

from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.core.json_validation import validate_jsonb_value
from app.core.kiz_code import KizCode

Text100 = Annotated[str, StringConstraints(min_length=1, max_length=100)]
Text200 = Annotated[str, StringConstraints(min_length=1, max_length=200)]


class ActivationContainer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    qr_code: Text100
    kiz_codes: list[KizCode] = Field(min_length=1, max_length=1000)

    @field_validator("qr_code")
    @classmethod
    def validate_qr(cls, value):
        validate_jsonb_value(value)
        if value != value.strip():
            raise ValueError("QR контейнера не должен иметь пробелов по краям")
        return value


class ActivationItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_id: Annotated[str, StringConstraints(min_length=1, max_length=50)]
    quantity: int = Field(strict=True, ge=1, le=1000)
    kiz_codes: list[KizCode] = Field(min_length=1, max_length=1000)

    @field_validator("product_id")
    @classmethod
    def validate_product(cls, value):
        validate_jsonb_value(value)
        if value != value.strip():
            raise ValueError("SKU не должен иметь пробелов по краям")
        return value

    @model_validator(mode="after")
    def validate_quantity(self):
        if self.quantity != len(self.kiz_codes):
            raise ValueError("quantity должно совпадать с числом kiz_codes строки")
        return self


class KizActivationMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_system: Text100 = "external"
    external_operation_id: Text200
    location_code: Text100
    author: Text100
    items: list[ActivationItem] = Field(min_length=1, max_length=1000)
    containers: list[ActivationContainer] = Field(default_factory=list, max_length=100)

    @property
    def kiz_codes(self) -> list[str]:
        """Internal flattened view; not a field of the external JSON contract."""
        return [code for item in self.items for code in item.kiz_codes]

    @field_validator("source_system", "external_operation_id", "location_code", "author")
    @classmethod
    def validate_text(cls, value):
        validate_jsonb_value(value)
        if value != value.strip():
            raise ValueError("Поле не должно содержать окружающие пробелы")
        return value

    @model_validator(mode="after")
    def validate_allocation(self):
        if len(self.kiz_codes) > 1000:
            raise ValueError("Операция не может содержать более 1000 КИЗов")
        if len(set(self.kiz_codes)) != len(self.kiz_codes):
            raise ValueError("КИЗ повторяется в списке активации")
        qrs = [container.qr_code for container in self.containers]
        if len(set(qrs)) != len(qrs):
            raise ValueError("QR контейнера повторяется")
        allocated = [code for container in self.containers for code in container.kiz_codes]
        if len(set(allocated)) != len(allocated):
            raise ValueError("КИЗ нельзя упаковать дважды")
        if not set(allocated).issubset(self.kiz_codes):
            raise ValueError("Контейнеры могут содержать только КИЗы этой операции")
        return self

    def canonical_payload(self):
        payload = self.model_dump(mode="json")
        for item in payload["items"]:
            item["kiz_codes"].sort()
        payload["items"].sort(key=lambda item: (item["product_id"], item["kiz_codes"]))
        payload["containers"].sort(key=lambda container: container["qr_code"])
        for container in payload["containers"]:
            container["kiz_codes"].sort()
        return payload
