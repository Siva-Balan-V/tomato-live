from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.modules.riders.location_store import MAX_LNG, MIN_LNG, REDIS_GEO_MAX_LAT, REDIS_GEO_MIN_LAT
from app.modules.riders.service import MAX_RIDER_CAPACITY

ActorCount = Annotated[int, Field(ge=0, le=100)]


class Near(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    lat: float = Field(ge=REDIS_GEO_MIN_LAT, le=REDIS_GEO_MAX_LAT)
    lng: float = Field(ge=MIN_LNG, le=MAX_LNG)


class ActorRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    riders: ActorCount = 0
    restaurants: ActorCount = 0
    customers: ActorCount = 0
    near: Near = Field(default_factory=lambda: Near(lat=11.0168, lng=76.9558))
    rider_capacity: int = Field(default=1, ge=1, le=MAX_RIDER_CAPACITY)


class Actor(BaseModel):
    id: UUID
    token: str


class RiderActor(Actor):
    capacity: int


class Actors(BaseModel):
    riders: list[RiderActor]
    restaurants: list[Actor]
    customers: list[Actor]
