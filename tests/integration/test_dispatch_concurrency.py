from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from queue import Queue
from threading import Barrier
from time import monotonic, sleep
from uuid import UUID

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import sessionmaker

from app.common.constants import OrderStatus, PaymentStatus
from app.core.config import settings
from app.core.exceptions import ConflictError, ForbiddenError
from app.modules.dispatch.models import DispatchJob, OrderAssignment, OutboxEvent, RiderOffer
from app.modules.dispatch.schemas import AssignmentPublic
from app.modules.orders.models import Order, OrderStatusHistory
from app.modules.orders.service import transition_order
from app.modules.payments.models import Payment
from app.modules.restaurants.models import Restaurant
from app.modules.riders.location_store import RiderLocationStore
from app.modules.riders.models import Rider
from app.modules.users.models import User
from tests.integration.helpers import create_menu_item, create_order, create_restaurant, create_rider, create_user


@dataclass(frozen=True)
class OfferedOrder:
    order_id: UUID
    dispatch_id: UUID
    offer_id: UUID


@pytest.fixture
def sessions(db_session):
    # The shared fixture cascades through orders, but the outbox has no order FK.
    db_session.execute(text("TRUNCATE outbox_events"))
    db_session.commit()
    yield sessionmaker(bind=db_session.get_bind(), autoflush=False, expire_on_commit=False)
    db_session.rollback()
    db_session.execute(text("TRUNCATE outbox_events"))
    db_session.commit()


@pytest.fixture
def paid_order(db_session, sessions):
    customer = create_user(db_session)
    restaurant = create_restaurant(db_session)
    menu_item = create_menu_item(db_session, restaurant=restaurant)

    def make(status=OrderStatus.READY):
        order = create_order(
            db_session,
            customer=customer,
            restaurant=restaurant,
            items=[(menu_item, 1)],
            status=status,
            payment_status=PaymentStatus.SUCCEEDED,
        )
        db_session.add(
            Payment(
                order_id=order.id, amount=order.total, currency=order.currency,
                status=PaymentStatus.SUCCEEDED, paid_at=order.created_at,
            )
        )
        ids = order.id, restaurant.owner_id
        db_session.commit()
        return ids

    return make


@pytest.fixture
def offered_order(sessions, paid_order):
    def make(rider_id, *, ttl=timedelta(seconds=30), picked_up=False):
        order_id, _ = paid_order(OrderStatus.PICKED_UP if picked_up else OrderStatus.READY)
        with sessions.begin() as db:
            now = db.scalar(select(func.clock_timestamp()))
            job = DispatchJob(order_id=order_id, status="ASSIGNED" if picked_up else "OFFERED", attempt_count=1)
            db.add(job)
            db.flush()
            offer = RiderOffer(
                dispatch_id=job.id,
                order_id=order_id,
                rider_id=rider_id,
                status="ACCEPTED" if picked_up else "PENDING",
                offered_at=now if ttl > timedelta(0) else now - timedelta(seconds=30),
                expires_at=now + ttl,
                accepted_at=now if picked_up else None,
                resolved_at=now if picked_up else None,
            )
            db.add(offer)
            db.flush()
            if picked_up:
                db.get(Order, order_id).picked_up_at = now
                job.completed_at = now
                db.add(OrderAssignment(
                    order_id=order_id, rider_id=rider_id, offer_id=offer.id, status="PICKED_UP",
                    assigned_at=now, picked_up_at=now,
                ))
            return OfferedOrder(order_id, job.id, offer.id)

    return make


def _accept(db, *, rider_id, user_id, offer_id):
    from app.modules.dispatch.service import accept_offer

    return accept_offer(db, rider_id=rider_id, offer_id=offer_id, actor=db.get(User, user_id))


def _transition(db, *, order_id, actor_id, target):
    return transition_order(
        db, order_id=order_id, actor=db.get(User, actor_id), target_status=target,
        reason="Restaurant cannot fulfill order" if target == OrderStatus.CANCELLED else None,
    ).status


def _run(sessions, operation, *, ready=None, start=None):
    with sessions() as db:
        db.execute(text("SET LOCAL statement_timeout = '12s'"))
        if ready is not None:
            ready.put(db.scalar(select(func.pg_backend_pid())))
        if start is not None:
            start.wait(timeout=8)
        return operation(db)


@contextmanager
def _blocked_calls(sessions, blocker, *operations):
    owner_pid = blocker.scalar(select(func.pg_backend_pid()))
    ready = Queue()
    with ThreadPoolExecutor(max_workers=len(operations)) as pool:
        futures = [pool.submit(_run, sessions, op, ready=ready) for op in operations]
        try:
            pids = [ready.get(timeout=8) for _ in operations]
            assert len(set([owner_pid, *pids])) == len(operations) + 1
            deadline = monotonic() + 5
            while True:
                waits = [blocker.scalar(select(func.pg_blocking_pids(pid))) for pid in pids]
                # Later waiters can be blocked by the first waiter as well as the holder.
                if all(waits) and any(owner_pid in blockers for blockers in waits):
                    break
                for future in futures:
                    if future.done():
                        pytest.fail(f"Contender finished before blocking: {future.exception()!r}")
                assert monotonic() < deadline, f"Workers {pids} did not wait on holder {owner_pid}: {waits}"
                sleep(0.01)
            yield futures
        finally:
            # Release the lock before the executor joins, including on assertion failures.
            blocker.rollback()


def _lock(db, model, key):
    return db.scalars(select(model).where(model.id == key).with_for_update()).one()


def _acceptances(futures):
    results = []
    for future in futures:
        try:
            assignment = future.result(timeout=12)
        except ConflictError:
            continue
        assert isinstance(assignment, AssignmentPublic)
        results.append(assignment)
    return results


def _assignments(db, rider_id):
    return db.scalars(select(OrderAssignment).where(OrderAssignment.rider_id == rider_id)).all()


def test_duplicate_accept_creates_one_assignment(db_session, sessions, offered_order):
    rider = create_rider(db_session, max_capacity=2)
    offer = offered_order(rider.id)
    accept = partial(_accept, rider_id=rider.id, user_id=rider.user_id, offer_id=offer.offer_id)
    with sessions() as blocker:
        _lock(blocker, Order, offer.order_id)
        with _blocked_calls(sessions, blocker, accept, accept) as futures:
            blocker.commit()

    results = _acceptances(futures)
    with sessions() as db:
        assignment, = _assignments(db, rider.id)
        # A duplicate may conflict or replay the committed assignment, but never allocate again.
        assert {result.id for result in results} == {assignment.id}
        assert {result.offer_id for result in results} == {offer.offer_id}
        assert assignment.offer_id == offer.offer_id
        assert assignment.status == "ACTIVE"
        assert db.get(RiderOffer, offer.offer_id).status == "ACCEPTED"
        assert db.get(DispatchJob, offer.dispatch_id).status == "ASSIGNED"
        assert db.get(Order, offer.order_id).status == OrderStatus.READY


@pytest.mark.parametrize("capacity", [1, 2])
def test_cross_order_accepts_serialize_on_rider_capacity(db_session, sessions, offered_order, capacity):
    rider = create_rider(db_session, max_capacity=capacity)
    offers = [offered_order(rider.id) for _ in range(3)]
    accepts = [partial(_accept, rider_id=rider.id, user_id=rider.user_id, offer_id=offer.offer_id) for offer in offers]
    with sessions() as blocker:
        _lock(blocker, Rider, rider.id)
        with _blocked_calls(sessions, blocker, *accepts) as futures:
            blocker.commit()

    results = _acceptances(futures)
    assert len(results) == capacity
    with sessions() as db:
        assignments = _assignments(db, rider.id)
        assert len(assignments) == capacity
        assert {row.id for row in assignments} == {result.id for result in results}
        assert {row.status for row in assignments} == {"ACTIVE"}
        accepted_ids = {row.offer_id for row in assignments}
        for offer in offers:
            won = offer.offer_id in accepted_ids
            assert (db.get(RiderOffer, offer.offer_id).status == "ACCEPTED") == won
            assert (db.get(DispatchJob, offer.dispatch_id).status == "ASSIGNED") == won


def test_deadline_is_rechecked_after_waiting_for_rider_lock(db_session, sessions, offered_order):
    from app.modules.dispatch.service import expire_offer

    rider = create_rider(db_session)
    offer = offered_order(rider.id, ttl=timedelta(seconds=3))
    accept = partial(_accept, rider_id=rider.id, user_id=rider.user_id, offer_id=offer.offer_id)
    with sessions() as blocker:
        deadline = blocker.get(RiderOffer, offer.offer_id).expires_at
        _lock(blocker, Rider, rider.id)
        with _blocked_calls(sessions, blocker, accept) as (waiting,):
            assert blocker.scalar(select(func.clock_timestamp())) < deadline
            blocker.execute(text(
                "SELECT pg_sleep(GREATEST(0, EXTRACT(EPOCH FROM CAST(:deadline AS timestamptz) - clock_timestamp())))"
            ), {"deadline": deadline})
            assert blocker.scalar(select(func.clock_timestamp())) >= deadline
            blocker.commit()

    with pytest.raises(ConflictError):
        waiting.result(timeout=12)
    with sessions() as db:
        expire_offer(db, offer.offer_id)
    with sessions() as db:
        assert not _assignments(db, rider.id)
        assert db.get(RiderOffer, offer.offer_id).status == "EXPIRED"
        assert db.get(DispatchJob, offer.dispatch_id).status != "ASSIGNED"


@pytest.mark.parametrize("change", ["profile_inactive", "user_inactive", "unavailable", "reduce_capacity"])
def test_accept_rechecks_current_rider_eligibility(db_session, sessions, offered_order, change):
    rider = create_rider(db_session, max_capacity=2)
    existing = offered_order(rider.id, picked_up=True) if change == "reduce_capacity" else None
    offer = offered_order(rider.id)
    accept = partial(_accept, rider_id=rider.id, user_id=rider.user_id, offer_id=offer.offer_id)
    with sessions() as blocker:
        profile = _lock(blocker, Rider, rider.id)
        if change == "profile_inactive":
            profile.is_active = False
        elif change == "user_inactive":
            blocker.get(User, rider.user_id).is_active = False
        elif change == "unavailable":
            profile.is_available = False
        else:
            profile.max_capacity = 1
        blocker.flush()
        with _blocked_calls(sessions, blocker, accept) as (waiting,):
            blocker.commit()

    with pytest.raises((ConflictError, ForbiddenError)):
        waiting.result(timeout=12)
    with sessions() as db:
        assert db.get(RiderOffer, offer.offer_id).status != "ACCEPTED"
        assert db.get(DispatchJob, offer.dispatch_id).status != "ASSIGNED"
        assert {row.offer_id: row.status for row in _assignments(db, rider.id)} == (
            {existing.offer_id: "PICKED_UP"} if existing else {}
        )


def test_cancellation_wins_before_ready_without_dispatch(sessions, paid_order):
    order_id, owner_id = paid_order(OrderStatus.ACCEPTED)
    change = partial(_transition, order_id=order_id, actor_id=owner_id)
    with sessions() as blocker:
        _lock(blocker, Order, order_id)
        with _blocked_calls(sessions, blocker, partial(change, target=OrderStatus.READY)) as (ready,):
            assert change(blocker, target=OrderStatus.CANCELLED) == OrderStatus.CANCELLED

    with pytest.raises(ConflictError):
        ready.result(timeout=12)
    with sessions() as db:
        assert db.get(Order, order_id).status == OrderStatus.CANCELLED
        assert db.scalar(select(Payment.refund_required).where(Payment.order_id == order_id)) is True
        assert db.scalar(select(DispatchJob).where(DispatchJob.order_id == order_id)) is None
        assert db.scalar(select(func.count()).select_from(OutboxEvent)) == 0


def test_cancellation_at_ready_cannot_interfere_with_accept(db_session, sessions, offered_order):
    rider = create_rider(db_session)
    offer = offered_order(rider.id)
    accept = partial(_accept, rider_id=rider.id, user_id=rider.user_id, offer_id=offer.offer_id)
    with sessions() as blocker:
        owner_id = blocker.get(Restaurant, blocker.get(Order, offer.order_id).restaurant_id).owner_id
        cancel = partial(_transition, order_id=offer.order_id, actor_id=owner_id, target=OrderStatus.CANCELLED)
        _lock(blocker, Order, offer.order_id)
        with _blocked_calls(sessions, blocker, cancel, accept) as (cancellation, acceptance):
            blocker.commit()

    with pytest.raises(ConflictError):
        cancellation.result(timeout=12)
    assignment = acceptance.result(timeout=12)
    with sessions() as db:
        assert db.get(Order, offer.order_id).status == OrderStatus.READY
        assert db.get(DispatchJob, offer.dispatch_id).status == "ASSIGNED"
        assert db.get(OrderAssignment, assignment.id).status == "ACTIVE"


def test_delivery_releases_capacity_for_waiting_accept(db_session, sessions, offered_order):
    rider = create_rider(db_session, max_capacity=1)
    delivering = offered_order(rider.id, picked_up=True)
    incoming = offered_order(rider.id)
    accept = partial(_accept, rider_id=rider.id, user_id=rider.user_id, offer_id=incoming.offer_id)
    with sessions() as blocker:
        _lock(blocker, Rider, rider.id)
        with _blocked_calls(sessions, blocker, accept) as (waiting,):
            assert _transition(
                blocker, order_id=delivering.order_id, actor_id=rider.user_id, target=OrderStatus.DELIVERED,
            ) == OrderStatus.DELIVERED

    assignment = waiting.result(timeout=12)
    with sessions() as db:
        assert db.get(Order, delivering.order_id).status == OrderStatus.DELIVERED
        assert db.get(Order, incoming.order_id).status == OrderStatus.READY
        assert {row.offer_id: row.status for row in _assignments(db, rider.id)} == {
            delivering.offer_id: "COMPLETED", incoming.offer_id: "ACTIVE",
        }
        assert db.get(OrderAssignment, assignment.id).order_id == incoming.order_id
        assert db.scalars(select(OrderStatusHistory).where(
            OrderStatusHistory.order_id == delivering.order_id, OrderStatusHistory.new_status == OrderStatus.DELIVERED,
        )).one().changed_by_user_id == rider.user_id


def _duplicate_worker_calls(sessions, operation):
    start = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_run, sessions, operation, start=start) for _ in range(2)]
        for future in futures:
            future.result(timeout=12)


def test_duplicate_attempt_workers_create_one_offer(
    db_session, sessions, paid_order, redis_client, redis_namespace, monkeypatch,
):
    from app.modules.dispatch.service import run_attempt

    rider = create_rider(db_session)
    monkeypatch.setattr(settings, "rider_redis_key_prefix", redis_namespace)
    monkeypatch.setattr(settings, "rider_location_ttl_seconds", 60)
    store = RiderLocationStore(redis_client, key_prefix=redis_namespace, online_ttl_seconds=60)
    store.record_location(rider.id, 11.0168, 76.9558)
    order_id, _ = paid_order()
    with sessions.begin() as db:
        job = DispatchJob(order_id=order_id)
        db.add(job)
        db.flush()
        dispatch_id = job.id

    _duplicate_worker_calls(sessions, lambda db: run_attempt(db, dispatch_id))

    with sessions() as db:
        offer = db.scalars(select(RiderOffer).where(RiderOffer.dispatch_id == dispatch_id)).one()
        assert (offer.status, offer.rider_id, offer.attempt_number) == ("PENDING", rider.id, 1)
        assert offer.expires_at - offer.offered_at == timedelta(seconds=30)
        job = db.get(DispatchJob, dispatch_id)
        assert (job.status, job.attempt_count) == ("OFFERED", 1)
        expiry = db.scalars(select(OutboxEvent).where(
            OutboxEvent.event_type == "OFFER_EXPIRATION_REQUESTED",
        )).one()
        assert expiry.available_at == offer.expires_at
        assert expiry.payload["args"] == [str(offer.id)]


def test_duplicate_expiry_workers_schedule_one_retry(db_session, sessions, offered_order):
    from app.modules.dispatch.service import expire_offer

    rider = create_rider(db_session)
    offer = offered_order(rider.id, ttl=timedelta(seconds=-1))

    _duplicate_worker_calls(sessions, lambda db: expire_offer(db, offer.offer_id))

    with sessions() as db:
        assert db.get(RiderOffer, offer.offer_id).status == "EXPIRED"
        assert not _assignments(db, rider.id)
        job = db.get(DispatchJob, offer.dispatch_id)
        assert job.status in {"PENDING", "RETRY_PENDING"}
        assert job.attempt_count == 1
        retry = db.scalars(select(OutboxEvent).where(
            OutboxEvent.event_type == "DISPATCH_RETRY_REQUESTED",
        )).one()
        assert retry.payload["args"] == [str(offer.dispatch_id)]
