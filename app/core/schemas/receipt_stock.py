"""Current physical stock by receipt document (not the document's planned items)."""

from decimal import Decimal
from pydantic import BaseModel


class ReceiptStockItem(BaseModel):
    inventory_id: int
    product_id: str
    product_name: str | None
    quantity: Decimal
    status: str
    location_code: str
    container_code: str | None
    batch_number: str


class ReceiptStockResponse(BaseModel):
    guid: str
    document_number: str | None
    total: int
    limit: int
    offset: int
    items: list[ReceiptStockItem]


class ReceiptZoneItem(BaseModel):
    guid: str
    document_number: str | None
    supplier_name: str | None = None
    supplier_code: str | None = None
    status: str
    total_quantity: Decimal
    loose_quantity: Decimal
    contained_quantity: Decimal
    product_count: int


class ReceiptZoneResponse(BaseModel):
    location_code: str
    total: int
    limit: int
    offset: int
    items: list[ReceiptZoneItem]
