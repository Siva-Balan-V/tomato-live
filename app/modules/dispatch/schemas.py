from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.common.schemas import ORMModel


class RiderOfferPublic(ORMModel):
    offer_id: UUID
    order_id: UUID
    status: str
    offered_at: datetime
    expires_at: datetime
    restaurant_id: UUID
    pickup: "PickupCoordinates"


class PickupCoordinates(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lat: float
    lng: float


class RiderOffersResponse(BaseModel):
    offers: list[RiderOfferPublic]


class AssignmentPublic(ORMModel):
    id: UUID
    order_id: UUID
    rider_id: UUID
    offer_id: UUID
    status: str
    assigned_at: datetime
    picked_up_at: datetime | None
    completed_at: datetime | None


class AcceptOfferResponse(BaseModel):
    status: str = "accepted"
    assignment: AssignmentPublic


RiderOfferPublic.model_rebuild()
