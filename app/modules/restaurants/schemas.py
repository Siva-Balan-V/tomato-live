from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from app.common.schemas import ORMModel


def _money_to_float(value: Decimal) -> float:
    return float(value)


def _coordinate_to_float(value: Decimal) -> float:
    return float(value)


class _StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RestaurantOwnerCreate(_StrictRequest):
    full_name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=8, max_length=128)

    @field_validator("full_name")
    @classmethod
    def validate_full_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("full_name must not be empty")
        return value

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.strip().lower()


class RestaurantCreateRequest(RestaurantOwnerCreate):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    address: str = Field(min_length=1, max_length=500)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)

    @field_validator("name", "address")
    @classmethod
    def validate_non_empty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be empty")
        return value


class RestaurantUpdateRequest(_StrictRequest):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    address: str | None = Field(default=None, min_length=1, max_length=500)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    is_open: bool | None = None
    is_active: bool | None = None

    @field_validator("name", "address")
    @classmethod
    def validate_non_empty(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("must not be empty")
        return value


class RestaurantPublic(ORMModel):
    id: UUID
    name: str
    description: str | None
    address: str
    latitude: float
    longitude: float
    is_active: bool
    is_open: bool
    created_at: datetime
    updated_at: datetime

    @field_serializer("latitude", "longitude")
    def serialize_coordinates(self, value: Decimal) -> float:
        return _coordinate_to_float(value)


class RestaurantList(ORMModel):
    items: list[RestaurantPublic]
    total: int
    limit: int
    offset: int


class MenuItemCreateRequest(_StrictRequest):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    price: Decimal = Field(gt=Decimal("0"), le=Decimal("999999.99"))
    is_available: bool = True

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be empty")
        return value


class MenuItemUpdateRequest(_StrictRequest):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    price: Decimal | None = Field(default=None, gt=Decimal("0"), le=Decimal("999999.99"))
    is_available: bool | None = None
    is_active: bool | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("name must not be empty")
        return value


class MenuItemPublic(ORMModel):
    id: UUID
    restaurant_id: UUID
    name: str
    description: str | None
    price: float
    is_available: bool
    is_active: bool
    created_at: datetime
    updated_at: datetime

    @field_serializer("price")
    def serialize_price(self, value: Decimal) -> float:
        return _money_to_float(value)


class MenuItemList(ORMModel):
    items: list[MenuItemPublic]
    total: int
    limit: int
    offset: int
