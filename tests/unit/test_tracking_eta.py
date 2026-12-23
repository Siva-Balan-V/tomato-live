from contextlib import contextmanager
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import create_engine, event, insert, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.common.constants import OrderStatus, PaymentStatus, UserRole
from app.core.exceptions import ForbiddenError, NotFoundError, UnauthorizedError
from app.modules.dispatch.models import OrderAssignment
from app.modules.orders.models import Order
from app.modules.restaurants.models import Restaurant
from app.modules.tracking import eta, service
from app.modules.tracking.router import tracking_frame
from app.modules.users.models import User

NOW = datetime(2025, 1, 1, tzinfo=timezone.utc)
CREATED = NOW - timedelta(minutes=5)
ORDER_UPDATED = NOW - timedelta(minutes=3)
ASSIGNMENT_UPDATED = NOW - timedelta(minutes=2)


def test_haversine_known_distances():
    assert eta.haversine_km((0, 0), (0, 0)) == 0
    assert eta.haversine_km((0, 0), (0, 1)) == pytest.approx(111.195, rel=1e-5)
    assert eta.haversine_km((0, 179), (0, -179)) == pytest.approx(222.390, rel=1e-5)


def test_sse_frame_contains_one_json_event():
    order_id = uuid4()
    snapshot = service.TrackingSnapshot(
        order_id=order_id, status=OrderStatus.PLACED, payment_status=PaymentStatus.PENDING,
        location_state="unassigned", updated_at=NOW, order_created_at=CREATED, order_updated_at=NOW,
    )
    event, data, end, eof = tracking_frame(snapshot).split(b"\n")
    assert event == b"event: tracking"
    assert end == eof == b""
    payload = json.loads(data.removeprefix(b"data: "))
    assert payload["order_id"] == str(order_id)
    assert payload["lat"] is None and "order_created_at" not in payload


def test_eta_uses_configured_speed_and_road_factor(monkeypatch):
    monkeypatch.setattr(eta, "settings", SimpleNamespace(tracking_speed_kmh=36, tracking_road_factor=1.5))
    route = dict(rider_online=True, rider=(0, 0), pickup=(0, 1), delivery=(0, 0))
    assert eta.estimate_eta_seconds(OrderStatus.READY, **route) == 33359
    assert eta.estimate_eta_seconds(OrderStatus.PICKED_UP, **route) == 0
    assert eta.estimate_eta_seconds(OrderStatus.READY, **(route | {"rider_online": False})) is None
    assert eta.estimate_eta_seconds(OrderStatus.READY, **(route | {"pickup": None})) is None


@pytest.fixture
def tracking(monkeypatch):
    engine = create_engine("sqlite://")
    for model in (User, Restaurant, Order, OrderAssignment):
        model.__table__.create(engine)
    customer, other, restaurant, order, rider = (uuid4() for _ in range(5))
    with engine.begin() as conn:
        for user_id in (customer, other):
            conn.execute(insert(User.__table__).values(
                id=user_id, full_name="Customer", email=f"{user_id}@example.test", password_hash="unused",
            ))
        conn.execute(insert(Restaurant.__table__).values(
            id=restaurant, owner_id=other, name="Pickup", address="Pickup address",
            latitude=0, longitude=1, created_at=CREATED, updated_at=CREATED,
        ))
        conn.execute(insert(Order.__table__).values(
            id=order, customer_id=customer, restaurant_id=restaurant, status=OrderStatus.READY,
            payment_status=PaymentStatus.SUCCEEDED, subtotal=10, delivery_fee=0, total=10,
            delivery_address="Delivery address", delivery_latitude=0, delivery_longitude=0,
            created_at=CREATED, updated_at=ORDER_UPDATED,
        ))

    selects = []
    session_open = False

    @event.listens_for(engine, "before_cursor_execute")
    def count_selects(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("SELECT"):
            selects.append(statement)

    @contextmanager
    def session_local():
        nonlocal session_open
        session_open = True
        try:
            with Session(engine) as db:
                yield db
        finally:
            session_open = False

    redis = Mock(spec=["hgetall"])

    def get_redis_client():
        assert not session_open
        return redis

    def assign(status):
        with engine.begin() as conn:
            conn.execute(insert(OrderAssignment.__table__).values(
                order_id=order, rider_id=rider, offer_id=uuid4(), status=status,
                assigned_at=ORDER_UPDATED, created_at=ORDER_UPDATED, updated_at=ASSIGNMENT_UPDATED,
            ))

    def load(actor=customer, order_id=order):
        return service.load_snapshot(order_id, actor)

    redis_client = Mock(side_effect=get_redis_client)
    monkeypatch.setattr(service, "SessionLocal", session_local)
    monkeypatch.setattr(service, "get_redis_client", redis_client)
    monkeypatch.setattr(service, "utc_now", lambda: NOW)
    monkeypatch.setattr(eta, "settings", SimpleNamespace())
    yield SimpleNamespace(
        engine=engine, load=load, assign=assign, redis=redis, redis_client=redis_client,
        selects=selects, other=other, order=order, rider=rider,
    )
    engine.dispose()


def redis_location(seen_at):
    return {"lat": "0", "lng": "0", "last_seen_at_ms": str(int(seen_at.timestamp() * 1000))}


@pytest.mark.parametrize(("assignment_status", "expected_eta"), [("ACTIVE", 40031), ("PICKED_UP", 0)])
def test_live_snapshot_uses_one_query_and_atomic_hash(tracking, assignment_status, expected_eta):
    tracking.assign(assignment_status)
    tracking.redis.hgetall.return_value = redis_location(NOW)

    snapshot = tracking.load()

    assert len(tracking.selects) == 1
    key = service.RiderLocationStore(tracking.redis).location_key(tracking.rider)
    tracking.redis.hgetall.assert_called_once_with(key)
    assert snapshot.location_state == "live"
    assert snapshot.rider_online is True
    assert (snapshot.lat, snapshot.lng, snapshot.eta_seconds) == (0, 0, expected_eta)
    assert snapshot.updated_at == NOW
    assert snapshot.assignment_updated_at.replace(tzinfo=timezone.utc) == ASSIGNMENT_UPDATED
    assert snapshot.order_updated_at.replace(tzinfo=timezone.utc) == ORDER_UPDATED
    assert {"pickup", "delivery"}.isdisjoint(snapshot.model_dump())


@pytest.mark.parametrize(("state", "online"), [("missing", False), ("stale", False), ("unavailable", None)])
def test_non_live_snapshot_hides_coordinates_and_eta(tracking, state, online):
    tracking.assign("ACTIVE")
    ttl = service.RiderLocationStore(tracking.redis).online_ttl_seconds
    last_seen = NOW - timedelta(seconds=ttl)
    tracking.redis.hgetall.return_value = redis_location(last_seen) if state == "stale" else {}
    if state == "unavailable":
        tracking.redis.hgetall.side_effect = RedisConnectionError("unavailable")

    snapshot = tracking.load()

    assert snapshot.location_state == state
    assert snapshot.rider_online is online
    assert snapshot.lat is snapshot.lng is snapshot.eta_seconds is None
    expected_time = max(ASSIGNMENT_UPDATED, last_seen) if state == "stale" else ASSIGNMENT_UPDATED
    assert snapshot.updated_at == expected_time


def test_sampling_time_does_not_change_updated_at(tracking, monkeypatch):
    tracking.assign("ACTIVE")
    tracking.redis.hgetall.return_value = redis_location(NOW)
    live = tracking.load()
    ttl = service.RiderLocationStore(tracking.redis).online_ttl_seconds
    monkeypatch.setattr(service, "utc_now", lambda: NOW + timedelta(seconds=ttl))

    stale = tracking.load()

    assert (live.location_state, stale.location_state) == ("live", "stale")
    assert live.updated_at == stale.updated_at == NOW


@pytest.mark.parametrize("assignment_status", [None, "COMPLETED", "RELEASED", "CANCELLED"])
def test_non_current_assignment_is_unassigned(tracking, assignment_status):
    if assignment_status is not None:
        tracking.assign(assignment_status)
    snapshot = tracking.load()
    assert snapshot.location_state == "unassigned"
    assert snapshot.rider_id is snapshot.assignment_status is snapshot.rider_online is None
    assert snapshot.updated_at == ORDER_UPDATED
    tracking.redis_client.assert_not_called()


@pytest.mark.parametrize("status", [OrderStatus.DELIVERED, OrderStatus.CANCELLED])
def test_terminal_snapshot_does_not_access_redis(tracking, status):
    delivered = status == OrderStatus.DELIVERED
    tracking.assign("COMPLETED" if delivered else "ACTIVE")
    with tracking.engine.begin() as conn:
        conn.execute(update(Order.__table__).values(status=status, updated_at=NOW))

    snapshot = tracking.load()

    assert snapshot.location_state == "terminal"
    assert snapshot.eta_seconds == (0 if delivered else None)
    assert snapshot.rider_id == (tracking.rider if delivered else None)
    assert snapshot.assignment_status == ("COMPLETED" if delivered else None)
    assert snapshot.lat is snapshot.lng is snapshot.rider_online is snapshot.pickup is snapshot.delivery is None
    assert snapshot.updated_at == NOW
    tracking.redis_client.assert_not_called()


def test_snapshot_requires_active_customer_and_owned_order(tracking):
    with pytest.raises(NotFoundError):
        tracking.load(actor=tracking.other)
    with pytest.raises(NotFoundError):
        tracking.load(order_id=uuid4())
    with pytest.raises(UnauthorizedError):
        tracking.load(actor=uuid4())
    with tracking.engine.begin() as conn:
        conn.execute(update(User.__table__).values(is_active=False))
    with pytest.raises(UnauthorizedError):
        tracking.load()
    with tracking.engine.begin() as conn:
        conn.execute(update(User.__table__).values(is_active=True, role=UserRole.ADMIN))
    with pytest.raises(ForbiddenError):
        tracking.load()
    tracking.redis_client.assert_not_called()


def test_snapshot_propagates_sqlalchemy_errors(tracking):
    OrderAssignment.__table__.drop(tracking.engine)
    with pytest.raises(OperationalError):
        tracking.load()
    tracking.redis_client.assert_not_called()
