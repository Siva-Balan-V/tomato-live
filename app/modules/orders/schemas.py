from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator

from app.common.constants import OrderStatus, PaymentStatus
from app.common.schemas import ORMModel


class _StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OrderItemRequest(_StrictRequest):
    menu_item_id: UUID
    quantity: int = Field(ge=1, le=20)


class CreateOrderRequest(_StrictRequest):
    restaurant_id: UUID
    items: list[OrderItemRequest] = Field(min_length=1, max_length=50)
    delivery_address: str = Field(min_length=1, max_length=500)
    delivery_latitude: float = Field(ge=-90, le=90)
    delivery_longitude: float = Field(ge=-180, le=180)

    @field_validator("delivery_address")
    @classmethod
    def validate_address(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("delivery_address must not be empty")
        return value


class OrderStatusUpdateRequest(_StrictRequest):
    status: OrderStatus
    reason: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def validate_cancellation_reason(self) -> "OrderStatusUpdateRequest":
        if self.status == OrderStatus.CANCELLED and (not self.reason or not self.reason.strip()):
            raise ValueError("Cancellation reason is required")
        if self.reason is not None:
            self.reason = self.reason.strip() or None
        return self


class OrderItemPublic(ORMModel):
    id: UUID
    menu_item_id: UUID
    item_name: str
    unit_price: float
    quantity: int
    line_total: float

    @field_serializer("unit_price", "line_total")
    def serialize_money(self, value: Decimal) -> float:
        return float(value)


class OrderStatusHistoryPublic(ORMModel):
    id: UUID
    previous_status: OrderStatus | None
    new_status: OrderStatus
    changed_by_user_id: UUID | None
    reason: str | None
    created_at: datetime


class OrderResponse(ORMModel):
    id: UUID
    customer_id: UUID
    restaurant_id: UUID
    status: OrderStatus
    payment_status: PaymentStatus
    subtotal: float
    delivery_fee: float
    total: float
    currency: str
    delivery_address: str
    delivery_latitude: float
    delivery_longitude: float
    cancellation_reason: str | None
    cancelled_at: datetime | None
    accepted_at: datetime | None
    ready_at: datetime | None
    picked_up_at: datetime | None
    delivered_at: datetime | None
    created_at: datetime
    updated_at: datetime
    items: list[OrderItemPublic]
    status_history: list[OrderStatusHistoryPublic]

    @field_serializer("subtotal", "delivery_fee", "total")
    def serialize_money(self, value: Decimal) -> float:
        return float(value)

    @field_serializer("delivery_latitude", "delivery_longitude")
    def serialize_coordinates(self, value: Decimal) -> float:
        return float(value)
