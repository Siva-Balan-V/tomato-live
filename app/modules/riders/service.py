from __future__ import annotations

import logging
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.common.constants import UserRole
from app.core.config import settings
from app.core.exceptions import ConflictError, ForbiddenError, InvalidRequestError, NotFoundError
from app.core.redis import get_redis_client
from app.core.security import hash_password
from app.modules.riders.location_store import RiderLocation, RiderLocationStore, normalize_coordinates
from app.modules.riders.models import Rider
from app.modules.tracking.notifications import notify_rider_changed
from app.modules.users.models import User

logger = logging.getLogger(__name__)

MAX_RIDER_CAPACITY = 20


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _store() -> RiderLocationStore:
    return RiderLocationStore(get_redis_client())


def _ensure_capacity(max_capacity: int) -> int:
    if not isinstance(max_capacity, int) or isinstance(max_capacity, bool):
        raise InvalidRequestError("max_capacity must be an integer")
    if max_capacity < 1 or max_capacity > MAX_RIDER_CAPACITY:
        raise InvalidRequestError(f"max_capacity must be between 1 and {MAX_RIDER_CAPACITY}")
    return max_capacity


def provision_rider(
    db: Session,
    *,
    full_name: str,
    email: str,
    password: str,
    max_capacity: int = 1,
) -> Rider:
    normalized_email = email.strip().lower()
    _ensure_capacity(max_capacity)

    user = User(
        full_name=full_name.strip(),
        email=normalized_email,
        password_hash=hash_password(password),
        role=UserRole.RIDER,
        is_active=True,
    )
    rider = Rider(user=user, max_capacity=max_capacity, is_active=True, is_available=True)
    db.add(user)
    db.add(rider)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ConflictError("Email or rider profile already exists") from None
    db.refresh(rider)
    _ = rider.user
    logger.info("Rider provisioned rider_id=%s", rider.id)
    return rider


def get_rider_by_id(db: Session, rider_id: UUID) -> Rider | None:
    return db.scalar(select(Rider).options(joinedload(Rider.user)).where(Rider.id == rider_id))


def get_rider_for_user(db: Session, user_id: UUID) -> Rider | None:
    return db.scalar(select(Rider).options(joinedload(Rider.user)).where(Rider.user_id == user_id))


def get_rider_or_404(db: Session, rider_id: UUID) -> Rider:
    rider = get_rider_by_id(db, rider_id)
    if rider is None:
        raise NotFoundError("Rider not found")
    return rider


def require_rider_owner_or_admin(rider: Rider, actor: User) -> None:
    if actor.role == UserRole.ADMIN or rider.user_id == actor.id:
        return
    raise ForbiddenError("Not authorized to access this rider")


def require_own_rider_profile(rider: Rider, actor: User) -> None:
    if actor.role == UserRole.RIDER and rider.user_id == actor.id:
        return
    raise ForbiddenError("Not authorized to modify this rider location")


def get_rider_profile_for_actor(db: Session, *, rider_id: UUID, actor: User) -> Rider:
    rider = get_rider_or_404(db, rider_id)
    require_rider_owner_or_admin(rider, actor)
    return rider


def get_my_rider_profile(db: Session, *, actor: User) -> Rider:
    if actor.role != UserRole.RIDER:
        raise ForbiddenError("Rider profile required")
    rider = get_rider_for_user(db, actor.id)
    if rider is None:
        raise NotFoundError("Rider profile not found")
    return rider


def update_rider_availability(db: Session, *, rider_id: UUID, actor: User, is_available: bool) -> Rider:
    from app.modules.dispatch.service import lock_rider_account

    rider, user = lock_rider_account(db, rider_id)
    if rider is None:
        raise NotFoundError("Rider not found")
    if actor.role != UserRole.RIDER or rider.user_id != actor.id:
        raise ForbiddenError("Not authorized to modify this rider")
    if not rider.is_active or not user.is_active:
        raise ConflictError("Inactive rider cannot change availability")
    rider.is_available = bool(is_available)
    db.commit()
    db.refresh(rider)
    logger.info("Rider availability updated rider_id=%s is_available=%s", rider.id, rider.is_available)
    # best-effort cleanup: unavailable riders must not be dispatch candidates
    if not rider.is_available:
        try:
            _store().remove_rider(rider.id)
        except Exception:
            logger.warning("Failed to remove unavailable rider from Redis rider_id=%s", rider.id)
    return rider


def admin_update_rider(
    db: Session,
    *,
    rider_id: UUID,
    is_active: bool | None = None,
    is_available: bool | None = None,
    max_capacity: int | None = None,
) -> Rider:
    from app.modules.dispatch.service import active_count, lock_rider_account

    rider, user = lock_rider_account(db, rider_id)
    if rider is None:
        raise NotFoundError("Rider not found")
    capacity = _ensure_capacity(max_capacity) if max_capacity is not None else None
    occupied = active_count(db, rider.id) if capacity is not None or is_active is False else 0
    if is_active is False and occupied:
        raise ConflictError("Cannot deactivate a rider with an active assignment")
    if capacity is not None:
        if capacity < occupied:
            raise ConflictError("Capacity cannot be less than active assignments")
        rider.max_capacity = capacity
    if is_available is not None:
        rider.is_available = bool(is_available)
    if is_active is not None:
        rider.is_active = bool(is_active)
        user.is_active = bool(is_active)
    db.commit()
    db.refresh(rider)
    logger.info("Rider admin-updated rider_id=%s is_active=%s is_available=%s", rider.id, rider.is_active, rider.is_available)
    if not rider.is_active or not rider.is_available or not rider.user.is_active:
        try:
            _store().remove_rider(rider.id)
        except Exception:
            logger.warning("Failed to remove ineligible rider from Redis rider_id=%s", rider.id)
    return rider


def update_rider_location(
    db: Session,
    *,
    rider_id: UUID,
    actor: User,
    latitude: float,
    longitude: float,
    now: datetime | None = None,
) -> RiderLocation:
    rider = get_rider_or_404(db, rider_id)
    require_own_rider_profile(rider, actor)
    if not actor.is_active or not rider.user.is_active:
        raise ForbiddenError("Inactive account")
    if not rider.is_active:
        raise ForbiddenError("Inactive rider profile")
    # do not require rider.is_available; ping updates freshness/coords only.
    lat, lng = normalize_coordinates(latitude, longitude)
    now = now or _utc_now()
    location = _store().record_location(rider.id, lat, lng, now=now)
    # Stale pings return the stored location instead of writing a new one.
    if location.last_seen_at == datetime.fromtimestamp(int(now.timestamp() * 1000) / 1000, tz=timezone.utc):
        notify_rider_changed(rider_id)
    return location


def get_rider_location(rider_id: UUID) -> RiderLocation | None:
    return _store().get_location(rider_id)


def cleanup_stale_rider_locations(*, now: datetime | None = None, batch_size: int = 100) -> dict[str, int]:
    return _store().cleanup_stale(now=now, batch_size=batch_size)


def is_location_fresh(last_seen_at: datetime | None, *, now: datetime | None = None) -> bool:
    if last_seen_at is None:
        return False
    return ((now or _utc_now()) - last_seen_at).total_seconds() < settings.rider_location_ttl_seconds


def find_nearby_eligible_riders(
    db: Session,
    *,
    latitude: float,
    longitude: float,
    radius_km: float | None = None,
    limit: int = 10,
    now: datetime | None = None,
) -> list[dict[str, object]]:
    radius = settings.rider_search_default_radius_km if radius_km is None else radius_km
    lat, lng = normalize_coordinates(latitude, longitude)
    store = _store()
    candidates = store.search_nearby(latitude=lat, longitude=lng, radius_km=radius, limit=limit)
    if not candidates:
        return []

    rider_ids = [c["rider_id"] for c in candidates]
    last_seen_map = store.get_last_seen_map(rider_ids)
    rows = db.scalars(
        select(Rider)
        .options(joinedload(Rider.user))
        .where(Rider.id.in_(rider_ids))
    ).all()
    riders_by_id = {r.id: r for r in rows}

    eligible: list[dict[str, object]] = []
    for candidate in candidates:
        rider_id = candidate["rider_id"]
        rider = riders_by_id.get(rider_id)
        if rider is None:
            continue
        if not rider.is_active or not rider.is_available or not rider.user.is_active:
            continue
        last_seen_at = last_seen_map.get(rider_id)
        if not is_location_fresh(last_seen_at, now=now):
            continue
        eligible.append(
            {
                "rider_id": rider.id,
                "latitude": float(candidate["latitude"]),
                "longitude": float(candidate["longitude"]),
                "distance_km": float(candidate["distance_km"]),
                "last_seen_at": last_seen_at,
                "max_capacity": rider.max_capacity,
            }
        )
        if len(eligible) >= limit:
            break

    # preserve nearest-first order from GEOSEARCH
    return eligible
