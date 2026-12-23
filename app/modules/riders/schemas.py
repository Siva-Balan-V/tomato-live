from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.common.schemas import ORMModel
from app.modules.users.schemas import UserPublic


class _StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RiderProvisionRequest(_StrictRequest):
    full_name: str = Field(min_length=1, max_length=120)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    max_capacity: int = Field(default=1, ge=1, le=20)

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


class RiderLocationUpdateRequest(_StrictRequest):
    lat: float
    lng: float


class RiderAvailabilityUpdateRequest(_StrictRequest):
    is_available: bool


class RiderAdminUpdateRequest(_StrictRequest):
    is_active: bool | None = None
    is_available: bool | None = None
    max_capacity: int | None = Field(default=None, ge=1, le=20)


class RiderPublic(ORMModel):
    id: UUID
    user_id: UUID
    full_name: str
    email: EmailStr
    max_capacity: int
    is_active: bool
    is_available: bool
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_model(cls, rider) -> "RiderPublic":
        return cls(
            id=rider.id,
            user_id=rider.user_id,
            full_name=rider.user.full_name,
            email=rider.user.email,
            max_capacity=rider.max_capacity,
            is_active=rider.is_active,
            is_available=rider.is_available,
            created_at=rider.created_at,
            updated_at=rider.updated_at,
        )


class RiderResponse(ORMModel):
    rider: RiderPublic


class RiderLocationUpdateResponse(BaseModel):
    status: str = "updated"
    rider_id: UUID
    last_seen_at: datetime
