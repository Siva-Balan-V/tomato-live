import json
import socket
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from threading import Thread
from time import monotonic, sleep
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
import uvicorn
from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from app.common.constants import OrderStatus, PaymentStatus, UserRole
from app.core.config import get_settings, settings
from app.core.security import create_access_token
from app.database.session import SessionLocal
from app.main import app
from app.modules.dispatch.models import DispatchJob, RiderOffer
from app.modules.orders.models import Order
from app.modules.riders.location_store import RiderLocationStore
from tests.integration.helpers import (
    auth_headers,
    create_menu_item,
    create_order,
    create_restaurant,
    create_rider,
    create_user,
)


WAIT = 8.0
LOCATION_TTL = 60
RIDER_LNG = 76.9558
FAR_LAT = 11.0368
NEAR_LAT = 11.0188


@pytest.fixture
def tracking_db(monkeypatch):
    base = make_url(settings.database_url)
    name = f"tracking_test_{uuid4().hex}"
    admin_url = base.set(drivername="postgresql", database="postgres")
    try:
        admin = psycopg.connect(
            admin_url.render_as_string(hide_password=False), autocommit=True, connect_timeout=3
        )
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL unavailable: {type(exc).__name__}")

    with admin:
        try:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        except psycopg.errors.InsufficientPrivilege:
            pytest.skip("PostgreSQL test user cannot create an isolated database")
        try:
            url = base.set(database=name)
            cfg = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
            cfg.set_main_option("sqlalchemy.url", url.render_as_string(hide_password=False).replace("%", "%%"))
            command.upgrade(cfg, "head")
            engine = create_engine(url, pool_pre_ping=True)
            try:
                # Requests and independent stream snapshots must both use the test DB.
                with monkeypatch.context() as patch:
                    patch.setitem(SessionLocal.kw, "bind", engine)
                    yield SessionLocal
            finally:
                engine.dispose()
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


def _wait_for(check, description):
    deadline = monotonic() + WAIT
    while not check():
        assert monotonic() < deadline, f"Timed out waiting for {description}"
        sleep(0.01)


@pytest.fixture
def tracking_http(tracking_db, redis_namespace, monkeypatch):
    for config in (settings, get_settings()):
        monkeypatch.setattr(config, "rider_redis_key_prefix", redis_namespace)
        monkeypatch.setattr(config, "rider_location_ttl_seconds", LOCATION_TTL)
        monkeypatch.setattr(config, "tracking_refresh_seconds", 0.10)
        monkeypatch.setattr(config, "tracking_heartbeat_seconds", 0.20)

    server = uvicorn.Server(uvicorn.Config(
        app, lifespan="on", http="h11", ws="none", loop="asyncio", log_config=None,
        access_log=False, timeout_graceful_shutdown=2,
    ))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            _wait_for(lambda: server.started, "Uvicorn startup")
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=WAIT, trust_env=False) as client:
                yield client
        finally:
            server.should_exit = True
            thread.join(WAIT)
            assert not thread.is_alive(), "Uvicorn did not shut down"


@dataclass(frozen=True)
class TrackingOrder:
    order_id: UUID
    owner_id: UUID
    owner_headers: dict[str, str]
    rider_id: UUID
    rider_headers: dict[str, str]

    @property
    def stream_path(self):
        return f"/api/orders/{self.order_id}/track"


@pytest.fixture
def tracked_order(tracking_db, tracking_http):
    with tracking_db() as db:
        owner = create_user(db)
        restaurant = create_restaurant(db)
        item = create_menu_item(db, restaurant=restaurant)
        order = create_order(db, customer=owner, restaurant=restaurant, items=[(item, 1)])
        order.delivery_latitude = Decimal("11.026800")
        db.commit()
        rider = create_rider(db)
        return TrackingOrder(
            order.id, owner.id, auth_headers(tracking_http, owner.email),
            rider.id, auth_headers(tracking_http, rider.user.email),
        )


@contextmanager
def _open_stream(client, order):
    headers = {**order.owner_headers, "Accept": "text/event-stream"}
    with client.stream("GET", order.stream_path, headers=headers) as response:
        assert response.status_code == 200, response.status_code
        assert response.headers["content-type"].split(";", 1)[0] == "text/event-stream"
        yield response.iter_lines()


def _next_tracking(lines, *, eof=False):
    deadline = monotonic() + WAIT
    event = None
    data = []
    for line in lines:
        assert monotonic() < deadline, "Timed out waiting for tracking event or EOF"
        if not line:
            if data:
                assert not eof, "Unexpected data after the terminal tracking event"
                assert event == "tracking"
                snapshot = json.loads("\n".join(data))
                _timestamp(snapshot["updated_at"])
                return snapshot
            event = None
        elif not line.startswith(":"):
            field, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if field == "event":
                event = value
            elif field == "data":
                data.append(value)
    assert not data, "Incomplete SSE frame at EOF"
    assert eof, "Stream closed before the next tracking event"


def _read_until_eof(lines):
    deadline = monotonic() + WAIT
    result = []
    for line in lines:
        assert monotonic() < deadline, "Tracking stream did not close"
        result.append(line)
    return result


def _timestamp(value):
    parsed = datetime.fromisoformat(value)
    assert parsed.utcoffset() == timedelta(0)
    return parsed


def _assert_fields(snapshot, **expected):
    assert {key: snapshot[key] for key in expected} == expected


def _subscribers(expected):
    _wait_for(lambda: app.state.tracking_hub.subscriber_count == expected,
              f"{expected} tracking subscribers")


def _no_location(snapshot, state, *, online=None, eta=None):
    _assert_fields(snapshot, location_state=state, lat=None, lng=None, eta_seconds=eta, rider_online=online)


def _assign(db_factory, client, order):
    # Seed the worker's output; exercise the actual accept endpoint and commit hook.
    with db_factory.begin() as db:
        row = db.get(Order, order.order_id)
        now = datetime.now(timezone.utc)
        row.status, row.payment_status, row.ready_at = OrderStatus.READY, PaymentStatus.SUCCEEDED, now
        job = DispatchJob(order_id=row.id, status="OFFERED", attempt_count=1)
        db.add(job)
        db.flush()
        offer = RiderOffer(dispatch_id=job.id, order_id=row.id, rider_id=order.rider_id,
                           offered_at=now, expires_at=now + timedelta(minutes=2))
        db.add(offer)
        db.flush()
        offer_id = offer.id
    response = client.post(f"/api/riders/{order.rider_id}/offers/{offer_id}/accept", headers=order.rider_headers)
    assert response.status_code == 200, response.text
    return response.json()["assignment"]


def _ping(client, order, lat):
    response = client.post(f"/api/riders/{order.rider_id}/location", headers=order.rider_headers,
                           json={"lat": lat, "lng": RIDER_LNG})
    assert response.status_code == 200, response.text
    return response.json()


def _transition(client, order, status):
    response = client.post(f"/api/orders/{order.order_id}/status", headers=order.rider_headers,
                           json={"status": status})
    assert response.status_code == 200, response.text
    return response.json()


def _assert_live(snapshot, order, lat):
    _assert_fields(snapshot, rider_id=str(order.rider_id), rider_online=True, location_state="live",
                   lat=pytest.approx(lat), lng=pytest.approx(RIDER_LNG))
    assert type(snapshot["eta_seconds"]) is int and snapshot["eta_seconds"] > 0


def test_tracking_requires_order_owner_and_valid_jwt(tracking_http, tracking_db, tracked_order):
    order = tracked_order
    with tracking_db() as db:
        cases = [
            ("missing token", None, 401),
            ("malformed token", "not-a-jwt", 401),
            ("expired owner token", create_access_token(subject=order.owner_id, role=UserRole.CUSTOMER,
                                                       expires_delta=timedelta(minutes=-1)), 401),
            ("unknown user", create_access_token(subject=uuid4(), role=UserRole.CUSTOMER), 401),
        ]
        for role, status in [(UserRole.CUSTOMER, 404), (UserRole.ADMIN, 403),
                             (UserRole.RESTAURANT, 403), (UserRole.RIDER, 403)]:
            user = create_user(db, role=role)
            cases.append((role.value, create_access_token(subject=user.id, role=role), status))

    for label, token, status in cases:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        with tracking_http.stream("GET", order.stream_path, headers=headers) as response:
            assert response.status_code == status, (label, response.status_code)
            assert response.headers["content-type"].startswith("application/json"), label
            assert "detail" in json.loads(response.read()), label
    _subscribers(0)
    with _open_stream(tracking_http, order) as stream:
        initial = _next_tracking(stream)
        _assert_fields(initial, order_id=str(order.order_id), status="PLACED", payment_status="PENDING",
                       rider_id=None, assignment_status=None)
        _no_location(initial, "unassigned")
    _subscribers(0)


def test_tracking_assignment_location_eta_and_delivery(tracking_http, tracking_db, tracked_order):
    order = tracked_order
    with _open_stream(tracking_http, order) as stream:
        _no_location(_next_tracking(stream), "unassigned")
        assignment = _assign(tracking_db, tracking_http, order)
        # Refresh may observe READY before the accept transaction commits.
        assigned = _next_tracking(stream)
        if assigned["location_state"] == "unassigned":
            assigned = _next_tracking(stream)
        _assert_fields(assigned, status="READY", payment_status="SUCCEEDED", rider_id=str(order.rider_id),
                       assignment_status="ACTIVE")
        _no_location(assigned, "missing", online=False)
        assert _timestamp(assigned["updated_at"]) >= _timestamp(assignment["assigned_at"])

        first_ping = _ping(tracking_http, order, FAR_LAT)
        far = _next_tracking(stream)
        _assert_live(far, order, FAR_LAT)
        second_ping = _ping(tracking_http, order, NEAR_LAT)
        near = _next_tracking(stream)
        _assert_live(near, order, NEAR_LAT)
        assert near["eta_seconds"] < far["eta_seconds"]
        assert _timestamp(far["updated_at"]) >= _timestamp(first_ping["last_seen_at"])
        assert _timestamp(near["updated_at"]) >= _timestamp(second_ping["last_seen_at"])

        picked_up = _transition(tracking_http, order, "PICKED_UP")
        pickup = _next_tracking(stream)
        _assert_fields(pickup, status="PICKED_UP", assignment_status="PICKED_UP", payment_status="SUCCEEDED")
        _assert_live(pickup, order, NEAR_LAT)
        assert pickup["eta_seconds"] < near["eta_seconds"]
        assert _timestamp(pickup["updated_at"]) >= _timestamp(picked_up["picked_up_at"])

        delivered = _transition(tracking_http, order, "DELIVERED")
        terminal = _next_tracking(stream)
        _assert_fields(terminal, status="DELIVERED", payment_status="SUCCEEDED",
                       rider_id=str(order.rider_id), assignment_status="COMPLETED")
        _no_location(terminal, "terminal", eta=0)
        assert _timestamp(terminal["updated_at"]) >= _timestamp(delivered["delivered_at"])
        _next_tracking(stream, eof=True)
    _subscribers(0)

    with _open_stream(tracking_http, order) as stream:
        _assert_fields(_next_tracking(stream), status="DELIVERED", location_state="terminal")
        _next_tracking(stream, eof=True)
    _subscribers(0)


def test_tracking_stale_fanout_disconnect_and_reconnect(
    tracking_http, tracking_db, tracked_order, redis_client, redis_namespace,
):
    order = tracked_order
    _assign(tracking_db, tracking_http, order)
    _ping(tracking_http, order, FAR_LAT)
    store = RiderLocationStore(redis_client, key_prefix=redis_namespace)

    with _open_stream(tracking_http, order) as first:
        _assert_live(_next_tracking(first), order, FAR_LAT)
        with (
            httpx.Client(base_url=tracking_http.base_url, timeout=WAIT, trust_env=False) as other,
            _open_stream(other, order) as second,
        ):
            _assert_live(_next_tracking(second), order, FAR_LAT)
            _subscribers(2)
            # Age both Redis timestamps without a ping or waiting for the TTL.
            stale_at = datetime.now(timezone.utc) - timedelta(seconds=LOCATION_TTL + 1)
            stale_ms = int(stale_at.timestamp() * 1000)
            with redis_client.pipeline() as pipe:
                pipe.zadd(store.last_seen_key, {str(order.rider_id): stale_ms})
                pipe.hset(store.location_key(order.rider_id), "last_seen_at_ms", stale_ms)
                pipe.execute()
            for stream in (first, second):
                stale = _next_tracking(stream)
                _assert_fields(stale, rider_id=str(order.rider_id), assignment_status="ACTIVE")
                _no_location(stale, "stale", online=False)
        _subscribers(1)
        _ping(tracking_http, order, NEAR_LAT)
        _assert_live(_next_tracking(first), order, NEAR_LAT)
    _subscribers(0)

    _ping(tracking_http, order, FAR_LAT)
    with _open_stream(tracking_http, order) as reconnected:
        _assert_live(_next_tracking(reconnected), order, FAR_LAT)
    _subscribers(0)


def test_tracking_redis_read_failure_and_recovery(
    tracking_http, tracking_db, tracked_order, redis_client, redis_namespace,
):
    order = tracked_order
    _assign(tracking_db, tracking_http, order)
    _ping(tracking_http, order, FAR_LAT)
    store = RiderLocationStore(redis_client, key_prefix=redis_namespace)
    location_key = store.location_key(order.rider_id)
    saved_key = f"{location_key}:saved"

    with _open_stream(tracking_http, order) as stream:
        _assert_live(_next_tracking(stream), order, FAR_LAT)
        # Force a real Redis WRONGTYPE error on location reads, without stopping Redis.
        with redis_client.pipeline() as pipe:
            pipe.rename(location_key, saved_key)
            pipe.set(location_key, "not a location hash")
            pipe.execute()
        try:
            unavailable = _next_tracking(stream)
            _assert_fields(unavailable, status="READY", payment_status="SUCCEEDED",
                           rider_id=str(order.rider_id), assignment_status="ACTIVE")
            _no_location(unavailable, "unavailable")
        finally:
            redis_client.rename(saved_key, location_key)
        _assert_live(_next_tracking(stream), order, FAR_LAT)
    _subscribers(0)


def test_open_stream_expires_and_releases_subscription(tracking_http, tracked_order):
    order = tracked_order
    token = create_access_token(subject=order.owner_id, role=UserRole.CUSTOMER,
                                expires_delta=timedelta(seconds=2))
    with tracking_http.stream("GET", order.stream_path, headers={"Authorization": f"Bearer {token}"}) as response:
        assert response.status_code == 200
        lines = response.iter_lines()
        assert _next_tracking(lines)["order_id"] == str(order.order_id)
        remaining = _read_until_eof(lines)
        assert ": heartbeat" in remaining
        assert all(not item or item.startswith(":") for item in remaining)
    _subscribers(0)


def test_database_error_does_not_emit_order_state(tracking_http, tracked_order, monkeypatch):
    from app.modules.tracking import service

    with _open_stream(tracking_http, tracked_order) as stream:
        assert _next_tracking(stream)["status"] == "PLACED"

        def unavailable():
            raise OperationalError(None, None, RuntimeError("database down"))

        monkeypatch.setattr(service, "SessionLocal", unavailable)
        lines = _read_until_eof(stream)
        assert "event: tracking_error" in lines
        assert 'data: {"code":"state_unavailable"}' in lines
        assert "event: tracking" not in lines
    _subscribers(0)
    with tracking_http.stream("GET", tracked_order.stream_path, headers=tracked_order.owner_headers) as response:
        assert response.status_code == 503


def test_simultaneous_customers_receive_only_their_order(tracking_http, tracking_db, tracked_order):
    first = tracked_order
    with tracking_db() as db:
        customer = create_user(db)
        restaurant = create_restaurant(db)
        item = create_menu_item(db, restaurant=restaurant)
        order = create_order(db, customer=customer, restaurant=restaurant, items=[(item, 1)])
        second = TrackingOrder(order.id, customer.id, auth_headers(tracking_http, customer.email),
                               first.rider_id, first.rider_headers)
    with _open_stream(tracking_http, first) as a, _open_stream(tracking_http, second) as b:
        _subscribers(2)
        assert _next_tracking(a)["order_id"] == str(first.order_id)
        assert _next_tracking(b)["order_id"] == str(second.order_id)
        _assign(tracking_db, tracking_http, first)
        assigned = _next_tracking(a)
        if assigned["rider_id"] is None:
            _assert_fields(assigned, order_id=str(first.order_id), status="READY")
            assigned = _next_tracking(a)
        _assert_fields(assigned, order_id=str(first.order_id), rider_id=str(first.rider_id))
        response = tracking_http.post(f"/api/orders/{second.order_id}/status", headers=second.owner_headers,
                                      json={"status": "CANCELLED", "reason": "Changed plans"})
        assert response.status_code == 200
        final = _next_tracking(b)
        _assert_fields(final, order_id=str(second.order_id), status="CANCELLED", rider_id=None)
        _no_location(final, "terminal")
        _next_tracking(b, eof=True)
    _subscribers(0)
