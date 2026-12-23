from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from app.common.constants import OrderStatus, PaymentStatus, UserRole
from app.core.config import settings
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError, ServiceUnavailableError
from app.core.redis import get_redis_client
from app.modules.dispatch.models import (
    CAPACITY_CONSUMING_ASSIGNMENT_STATUSES, DispatchJob, OrderAssignment, OutboxEvent, RiderOffer,
)
from app.modules.dispatch.outbox import enqueue_outbox, has_pending_outbox_event
from app.modules.dispatch.schemas import AssignmentPublic, PickupCoordinates, RiderOfferPublic
from app.modules.dispatch.state_machine import is_dispatch_eligible_order
from app.modules.orders.models import Order
from app.modules.restaurants.models import Restaurant
from app.modules.riders.location_store import RiderLocationStore
from app.modules.riders.models import Rider
from app.modules.riders.service import is_location_fresh
from app.modules.tracking.notifications import notify_order_changed
from app.modules.users.models import User

OFFER_TTL = timedelta(seconds=30)
SEARCH_STATES = ("PENDING", "RETRY_PENDING", "SEARCHING")


def _now(db: Session) -> datetime:
    return db.scalar(select(func.clock_timestamp()))


def _lock(db: Session, model, identifier: UUID, *, skip_locked: bool = False):
    return db.scalar(select(model).where(model.id == identifier).with_for_update(
        skip_locked=skip_locked,
    ).execution_options(populate_existing=True))


def lock_rider_account(db: Session, rider_id: UUID, *, skip_locked: bool = False):
    rider = _lock(db, Rider, rider_id, skip_locked=skip_locked)
    user = _lock(db, User, rider.user_id, skip_locked=skip_locked) if rider else None
    return rider, user


def active_count(db: Session, rider_id: UUID) -> int:
    return db.scalar(select(func.count()).select_from(OrderAssignment).where(
        OrderAssignment.rider_id == rider_id,
        OrderAssignment.status.in_(CAPACITY_CONSUMING_ASSIGNMENT_STATUSES),
    ))


def current_assignment(db: Session, order_id: UUID, *, lock: bool = False):
    query = select(OrderAssignment).where(
        OrderAssignment.order_id == order_id,
        OrderAssignment.status.in_(CAPACITY_CONSUMING_ASSIGNMENT_STATUSES),
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def _eligible(order: Order) -> bool:
    return is_dispatch_eligible_order(status=order.status, payment_status=order.payment_status)


def _available(rider: Rider | None, user: User | None) -> bool:
    return bool(rider and user and rider.is_active and rider.is_available and user.is_active
                and user.role == UserRole.RIDER)


def _event(db: Session, event_type: str, key, due: datetime) -> None:
    enqueue_outbox(db, event_type=event_type, aggregate_type=key.__tablename__,
                   aggregate_id=key.id, payload={"args": [str(key.id)]}, available_at=due)


def request_dispatch(db: Session, order: Order) -> None:
    # The caller holds the order lock and commits READY and the outbox together.
    if not _eligible(order) or db.scalar(select(DispatchJob.id).where(DispatchJob.order_id == order.id)):
        return
    now = _now(db)
    job = DispatchJob(order_id=order.id, status="PENDING", next_attempt_at=now)
    db.add(job)
    db.flush()
    _event(db, "DISPATCH_REQUESTED", job, now)


def _retry(db: Session, job: DispatchJob, now: datetime, reason: str) -> None:
    job.status = "RETRY_PENDING"
    job.last_error_code = reason
    job.next_attempt_at = now + timedelta(seconds=settings.dispatch_retry_delay_seconds)
    _event(db, "DISPATCH_RETRY_REQUESTED", job, job.next_attempt_at)


def _pending_offer(db: Session, job: DispatchJob):
    return db.scalar(select(RiderOffer).where(
        RiderOffer.dispatch_id == job.id, RiderOffer.status == "PENDING",
    ).with_for_update().execution_options(populate_existing=True))


def cancel_dispatch(db: Session, order_id: UUID) -> None:
    job = db.scalar(select(DispatchJob).where(DispatchJob.order_id == order_id).with_for_update())
    if job is None or job.status == "CANCELLED":
        return
    offer = _pending_offer(db, job)
    assignment = current_assignment(db, order_id, lock=True)
    if assignment:
        lock_rider_account(db, assignment.rider_id)
    now = _now(db)
    if offer:
        offer.status, offer.resolved_at = "CANCELLED", now
    if assignment:
        assignment.status, assignment.released_at = "CANCELLED", now
    job.status, job.completed_at, job.next_attempt_at = "CANCELLED", now, None


def _search(db: Session, order: Order, job: DispatchJob):
    restaurant = db.get(Restaurant, order.restaurant_id)
    store = RiderLocationStore(get_redis_client())
    # Redis GEOSEARCH has no offset. Read the complete radius so a saturated
    # nearest prefix cannot hide eligible riders; bound each eligibility batch.
    size = settings.rider_search_max_candidates
    candidates = store.search_nearby(
        latitude=float(restaurant.latitude), longitude=float(restaurant.longitude),
        radius_km=min(settings.dispatch_search_radius_km, settings.rider_search_max_radius_km),
        limit=size, complete_radius=True,
    )
    prior = dict(db.execute(select(RiderOffer.rider_id, func.max(RiderOffer.attempt_number)).where(
        RiderOffer.dispatch_id == job.id,
    ).group_by(RiderOffer.rider_id)).all())
    # Try unoffered riders first, then cycle from the least recent offer.
    candidates.sort(key=lambda row: (prior.get(row["rider_id"], 0), row["distance_km"], row["rider_id"]))
    for start in range(0, len(candidates), size):
        batch = candidates[start:start + size]
        seen = store.get_last_seen_map([row["rider_id"] for row in batch])
        now = _now(db)
        for row in batch:
            identifier = row["rider_id"]
            if not is_location_fresh(seen.get(identifier), now=now):
                continue
            # Release unsuccessful rider locks on rollback to savepoint.
            with db.begin_nested() as candidate_tx:
                rider, user = lock_rider_account(db, identifier, skip_locked=True)
                now = _now(db)
                if (_available(rider, user) and is_location_fresh(seen[identifier], now=now)
                        and active_count(db, identifier) < rider.max_capacity):
                    return row
                candidate_tx.rollback()
    return None


def run_attempt(db: Session, dispatch_id: UUID) -> None:
    order_id = db.scalar(select(DispatchJob.order_id).where(DispatchJob.id == dispatch_id))
    order = _lock(db, Order, order_id) if order_id else None
    job = _lock(db, DispatchJob, dispatch_id) if order else None
    if not job or job.status not in SEARCH_STATES:
        db.commit()
        return
    now = _now(db)
    if job.next_attempt_at and job.next_attempt_at > now:
        db.commit()
        return
    if not _eligible(order):
        cancel_dispatch(db, order.id)
    else:
        try:
            candidate = _search(db, order, job)
        except ServiceUnavailableError:
            _retry(db, job, _now(db), "LOCATION_UNAVAILABLE")
        else:
            now = _now(db)
            job.last_attempt_at = now
            if candidate is None:
                _retry(db, job, now, "NO_ELIGIBLE_RIDER")
            else:
                job.attempt_count += 1
                offer = RiderOffer(dispatch_id=job.id, order_id=order.id, rider_id=candidate["rider_id"],
                                   offered_at=now, expires_at=now + OFFER_TTL,
                                   attempt_number=job.attempt_count, distance_km=candidate["distance_km"])
                db.add(offer)
                db.flush()
                job.status, job.next_attempt_at, job.last_error_code = "OFFERED", None, None
                _event(db, "OFFER_EXPIRATION_REQUESTED", offer, offer.expires_at)
    db.commit()


def _lock_offer_workflow(db: Session, offer_id: UUID):
    keys = db.execute(select(RiderOffer.order_id, RiderOffer.dispatch_id).where(
        RiderOffer.id == offer_id,
    )).one_or_none()
    if keys is None:
        return None, None, None
    order = _lock(db, Order, keys.order_id)
    job = _lock(db, DispatchJob, keys.dispatch_id)
    offer = _lock(db, RiderOffer, offer_id)
    if job.order_id != order.id:
        raise ConflictError("Offer does not belong to this order workflow")
    return order, job, offer


def _resolve(db: Session, job: DispatchJob, offer: RiderOffer, now: datetime, status: str) -> None:
    offer.status, offer.resolved_at = status, now
    if job.status == "OFFERED":
        _retry(db, job, now, f"OFFER_{status}")


def expire_offer(db: Session, offer_id: UUID) -> None:
    _, job, offer = _lock_offer_workflow(db, offer_id)
    if offer and offer.status == "PENDING":
        now = _now(db)
        if now >= offer.expires_at:
            _resolve(db, job, offer, now, "EXPIRED")
    db.commit()


def _own_rider(db: Session, rider_id: UUID, actor: User) -> Rider:
    rider = db.get(Rider, rider_id)
    if rider is None:
        raise NotFoundError("Rider not found")
    if actor.role != UserRole.RIDER or rider.user_id != actor.id:
        raise ForbiddenError("Not authorized to access these offers")
    return rider


def list_offers(db: Session, *, rider_id: UUID, actor: User) -> list[RiderOfferPublic]:
    rider = _own_rider(db, rider_id, actor)
    if not rider.is_active or not rider.is_available:
        return []
    rows = db.execute(select(RiderOffer, Restaurant).join(Order, RiderOffer.order_id == Order.id)
                      .join(Restaurant, Restaurant.id == Order.restaurant_id).where(
        RiderOffer.rider_id == rider_id, RiderOffer.status == "PENDING",
        RiderOffer.expires_at > func.clock_timestamp(), Order.status == OrderStatus.READY,
        Order.payment_status == PaymentStatus.SUCCEEDED,
    ).order_by(RiderOffer.expires_at, RiderOffer.id))
    return [RiderOfferPublic(offer_id=offer.id, order_id=offer.order_id, status=offer.status,
                            offered_at=offer.offered_at, expires_at=offer.expires_at,
                            restaurant_id=restaurant.id, pickup=PickupCoordinates(
                                lat=float(restaurant.latitude), lng=float(restaurant.longitude),
                            )) for offer, restaurant in rows]


def accept_offer(db: Session, *, rider_id: UUID, offer_id: UUID, actor: User) -> AssignmentPublic:
    _own_rider(db, rider_id, actor)
    actor_id = actor.id
    order, job, offer = _lock_offer_workflow(db, offer_id)
    if offer is None or offer.rider_id != rider_id:
        raise NotFoundError("Offer not found")
    if offer.status == "ACCEPTED":
        assignment = db.scalar(select(OrderAssignment).where(OrderAssignment.offer_id == offer.id))
        if assignment and assignment.rider_id == rider_id:
            result = AssignmentPublic.model_validate(assignment)
            db.commit()
            return result
    if offer.status != "PENDING" or job.status != "OFFERED" or not _eligible(order):
        raise ConflictError("Offer is no longer available")
    if current_assignment(db, order.id, lock=True):
        raise ConflictError("Order already assigned")
    rider, user = lock_rider_account(db, rider_id)
    now = _now(db)
    if now >= offer.expires_at:
        _resolve(db, job, offer, now, "EXPIRED")
        db.commit()
        raise ConflictError("Offer expired")
    if not _available(rider, user) or user.id != actor_id or active_count(db, rider_id) >= rider.max_capacity:
        _resolve(db, job, offer, now, "INVALIDATED")
        db.commit()
        raise ConflictError("Rider is unavailable or at capacity")
    now = _now(db)
    if now >= offer.expires_at:
        _resolve(db, job, offer, now, "EXPIRED")
        db.commit()
        raise ConflictError("Offer expired")
    assignment = OrderAssignment(order_id=order.id, offer_id=offer.id, rider_id=rider_id,
                                 assigned_at=now, status="ACTIVE")
    offer.status, offer.accepted_at, offer.resolved_at = "ACCEPTED", now, now
    job.status, job.completed_at, job.next_attempt_at = "ASSIGNED", now, None
    job.last_error_code = None
    db.add(assignment)
    db.flush()
    result = AssignmentPublic.model_validate(assignment)
    db.commit()
    notify_order_changed(result.order_id)
    return result


def reconcile(db: Session) -> None:
    now = _now(db)
    # Ignore recently due work; the relay and queued worker get the first chance.
    cutoff = now - timedelta(seconds=15)
    outstanding_search = exists().where(
        OutboxEvent.aggregate_id == DispatchJob.id,
        OutboxEvent.event_type.in_(("DISPATCH_REQUESTED", "DISPATCH_RETRY_REQUESTED")),
        OutboxEvent.status.in_(("PENDING", "CLAIMED")),
    )
    jobs = db.execute(select(DispatchJob.id, DispatchJob.order_id).outerjoin(
        RiderOffer, (RiderOffer.dispatch_id == DispatchJob.id) & (RiderOffer.status == "PENDING"),
    ).where(or_(
        DispatchJob.status.in_(SEARCH_STATES)
        & (func.coalesce(DispatchJob.next_attempt_at, DispatchJob.created_at) <= cutoff)
        & ~outstanding_search,
        (DispatchJob.status == "OFFERED") & or_(RiderOffer.id.is_(None), RiderOffer.expires_at <= now),
    )).order_by(func.coalesce(RiderOffer.expires_at, DispatchJob.next_attempt_at, DispatchJob.created_at),
                DispatchJob.id).limit(100)).all()
    for job_id, order_id in jobs:
        if not _lock(db, Order, order_id, skip_locked=True):
            continue
        job = _lock(db, DispatchJob, job_id)
        if job.status == "OFFERED":
            offer = _pending_offer(db, job)
            if offer and offer.expires_at <= now:
                _resolve(db, job, offer, now, "EXPIRED")
            elif offer is None:
                _retry(db, job, now, "MISSING_PENDING_OFFER")
        elif job.status in SEARCH_STATES and (job.next_attempt_at or job.created_at) <= cutoff:
            if not any(has_pending_outbox_event(db, event_type=kind, aggregate_id=job.id)
                       for kind in ("DISPATCH_REQUESTED", "DISPATCH_RETRY_REQUESTED")):
                _retry(db, job, now, "RECOVERED_DUE_WORK")
