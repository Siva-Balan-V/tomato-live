from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field
from redis.exceptions import RedisError
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.common.constants import OrderStatus, PaymentStatus, UserRole
from app.core.exceptions import ForbiddenError, InvalidRequestError, NotFoundError, ServiceUnavailableError, UnauthorizedError
from app.core.redis import get_redis_client
from app.database.session import SessionLocal
from app.modules.dispatch.models import CAPACITY_CONSUMING_ASSIGNMENT_STATUSES, OrderAssignment
from app.modules.orders.models import Order
from app.modules.restaurants.models import Restaurant
from app.modules.riders.location_store import RiderLocationStore, normalize_coordinates, utc_now
from app.modules.tracking.eta import Coordinates, estimate_eta_seconds
from app.modules.users.models import User

LocationState = Literal["unassigned", "missing", "unavailable", "stale", "live", "terminal"]
TERMINAL_STATUSES = (OrderStatus.DELIVERED, OrderStatus.CANCELLED)


class TrackingSnapshot(BaseModel):
    order_id: UUID
    status: OrderStatus
    payment_status: PaymentStatus
    rider_id: UUID | None = None
    assignment_status: str | None = None
    lat: float | None = None
    lng: float | None = None
    eta_seconds: int | None = None
    rider_online: bool | None = None
    location_state: LocationState
    updated_at: datetime

    order_created_at: datetime = Field(exclude=True)
    order_updated_at: datetime = Field(exclude=True)
    accepted_at: datetime | None = Field(default=None, exclude=True)
    ready_at: datetime | None = Field(default=None, exclude=True)
    picked_up_at: datetime | None = Field(default=None, exclude=True)
    delivered_at: datetime | None = Field(default=None, exclude=True)
    cancelled_at: datetime | None = Field(default=None, exclude=True)
    assigned_at: datetime | None = Field(default=None, exclude=True)
    assignment_updated_at: datetime | None = Field(default=None, exclude=True)
    assignment_picked_up_at: datetime | None = Field(default=None, exclude=True)
    assignment_completed_at: datetime | None = Field(default=None, exclude=True)
    location_seen_at: datetime | None = Field(default=None, exclude=True)
    pickup: Coordinates | None = Field(default=None, exclude=True)
    delivery: Coordinates | None = Field(default=None, exclude=True)


def _latest(*timestamps: datetime | None) -> datetime:
    return max(
        ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts
        for ts in timestamps
        if ts is not None
    )


def load_snapshot(order_id: UUID, customer_id: UUID) -> TrackingSnapshot:
    """Load an owned order and its tracking state using synchronous I/O."""
    with SessionLocal() as db:
        snapshot = read_order_snapshot(db, order_id, customer_id)
    return enrich_rider_location(snapshot)


def read_order_snapshot(db: Session, order_id: UUID, customer_id: UUID) -> TrackingSnapshot:
    """Read the authorized PostgreSQL projection within the caller's transaction."""
    statement = (
        select(
            User.role,
            User.is_active,
            Order.id.label("order_id"),
            Order.status,
            Order.payment_status,
            Order.created_at.label("order_created_at"),
            Order.updated_at.label("order_updated_at"),
            Order.accepted_at,
            Order.ready_at,
            Order.picked_up_at,
            Order.delivered_at,
            Order.cancelled_at,
            Order.delivery_latitude,
            Order.delivery_longitude,
            Restaurant.latitude.label("pickup_latitude"),
            Restaurant.longitude.label("pickup_longitude"),
            Restaurant.updated_at.label("pickup_updated_at"),
            OrderAssignment.rider_id,
            OrderAssignment.status.label("assignment_status"),
            OrderAssignment.assigned_at,
            OrderAssignment.updated_at.label("assignment_updated_at"),
            OrderAssignment.picked_up_at.label("assignment_picked_up_at"),
            OrderAssignment.completed_at.label("assignment_completed_at"),
        )
        .select_from(User)
        .outerjoin(Order, and_(Order.customer_id == User.id, Order.id == order_id))
        .outerjoin(Restaurant, Restaurant.id == Order.restaurant_id)
        .outerjoin(
            OrderAssignment,
            and_(
                OrderAssignment.order_id == Order.id,
                or_(
                    and_(
                        Order.status.not_in(TERMINAL_STATUSES),
                        OrderAssignment.status.in_(CAPACITY_CONSUMING_ASSIGNMENT_STATUSES),
                    ),
                    and_(Order.status == OrderStatus.DELIVERED, OrderAssignment.status == "COMPLETED"),
                ),
            ),
        )
        .where(User.id == customer_id)
        .order_by(OrderAssignment.completed_at.desc().nulls_last(), OrderAssignment.id)
        .limit(1)
    )
    row = db.execute(statement).mappings().one_or_none()

    if row is None or not row.is_active:
        raise UnauthorizedError("Active account required")
    if row.role != UserRole.CUSTOMER:
        raise ForbiddenError("Only customers may track orders")
    if row.order_id is None:
        raise NotFoundError("Order not found")

    terminal = row.status in TERMINAL_STATUSES
    picked_up = row.status == OrderStatus.PICKED_UP or row.assignment_status == "PICKED_UP"
    updated_at = _latest(
        row.order_created_at,
        row.order_updated_at,
        row.accepted_at,
        row.ready_at,
        row.picked_up_at,
        row.delivered_at,
        row.cancelled_at,
        row.assigned_at,
        row.assignment_updated_at,
        row.assignment_picked_up_at,
        row.assignment_completed_at,
        row.pickup_updated_at if not terminal and not picked_up else None,
    )
    return TrackingSnapshot(
        **row,
        updated_at=updated_at,
        location_state="terminal" if terminal else "unassigned",
        pickup=None if terminal else (row.pickup_latitude, row.pickup_longitude),
        delivery=None if terminal else (row.delivery_latitude, row.delivery_longitude),
    )


def enrich_rider_location(snapshot: TrackingSnapshot) -> TrackingSnapshot:
    """Add Redis facts after the PostgreSQL transaction has closed."""
    if snapshot.status in TERMINAL_STATUSES:
        snapshot.eta_seconds = estimate_eta_seconds(snapshot.status)
        return snapshot
    if snapshot.rider_id is None:
        return snapshot

    try:
        store = RiderLocationStore(get_redis_client())
        # Heartbeat writes and removals update the hash and last-seen index atomically.
        # The hash already contains the timestamp that belongs to these coordinates.
        location = store.get_location(snapshot.rider_id)
        coordinates = normalize_coordinates(location.latitude, location.longitude) if location else None
    except (RedisError, ServiceUnavailableError):
        snapshot.location_state = "unavailable"
        return snapshot
    except (InvalidRequestError, OverflowError, OSError):
        location = coordinates = None

    snapshot.rider_online = False
    if location is None or coordinates is None:
        snapshot.location_state = "missing"
        return snapshot

    snapshot.location_seen_at = location.last_seen_at
    snapshot.updated_at = _latest(snapshot.updated_at, location.last_seen_at)
    if (utc_now() - location.last_seen_at).total_seconds() >= store.online_ttl_seconds:
        snapshot.location_state = "stale"
        return snapshot

    snapshot.location_state = "live"
    snapshot.rider_online = True
    snapshot.lat, snapshot.lng = coordinates
    snapshot.eta_seconds = estimate_eta_seconds(
        snapshot.status,
        rider_online=True,
        rider=coordinates,
        pickup=snapshot.pickup,
        delivery=snapshot.delivery,
        picked_up=snapshot.assignment_status == "PICKED_UP",
    )
    return snapshot
