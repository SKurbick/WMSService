"""Shared, backwards compatible batch selection contract."""

from typing import Annotated, Literal

from pydantic import AfterValidator, StringConstraints


def validate_batch(value: str) -> str:
    if not value.strip() or value != value.strip() or "\x00" in value:
        raise ValueError("GUID партии не может быть пустым или содержать окружающие пробелы/NUL")
    return value


BatchNumber = Annotated[
    str, StringConstraints(min_length=1, max_length=50), AfterValidator(validate_batch)
]
StockSelection = Literal["unbatched", "auto"]
