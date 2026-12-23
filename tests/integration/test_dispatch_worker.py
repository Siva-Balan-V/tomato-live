from datetime import timedelta
from pathlib import Path
from queue import Queue
from time import monotonic, sleep
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from celery.contrib.testing.worker import start_worker
from celery.signals import task_postrun
from kombu.pools import ProducerPool
from psycopg import sql
from redis import Redis
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.common.constants import OrderStatus, PaymentStatus, UserRole
from app.core.config import settings
from app.database.session import SessionLocal
from app.modules.dispatch.models import DispatchJob, OrderAssignment, OutboxEvent, RiderOffer
from app.modules.dispatch.outbox import publish_pending_outbox_events
from app.modules.orders.models import Order, OrderStatusHistory
from app.modules.payments.models import Payment
from app.modules.users.models import User
from app.workers.celery_app import celery_app
from tests.integration.conftest import _admin_url
from tests.integration.helpers import (
    auth_headers,
    create_menu_item,
    create_order,
    create_restaurant,
    create_rider,
    create_user,
)

OFFER_TTL = timedelta(seconds=30)


@pytest.fixture
def migrated_test_db():
    # Override locally so running this alongside the suite never truncates or downgrades its DB.
    name = f"dispatch_smoke_{uuid4().hex}"
    url = settings.database_url.rsplit("/", 1)[0] + f"/{name}"
    with psycopg.connect(_admin_url(url), autocommit=True, connect_timeout=5) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            cfg = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
            cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
            command.upgrade(cfg, "head")
            yield url
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


@pytest.fixture
def redis_client():
    # Keep the shared namespace cleanup, but treat an unavailable Redis as a test error.
    with Redis.from_url(settings.redis_url, socket_connect_timeout=3, socket_timeout=3) as redis:
        assert redis.ping()
        yield redis


@pytest.fixture
def dispatch_sessions(isolated_engine, redis_namespace, monkeypatch):
    # The embedded worker and relay keep their real session factory, with a private bind.
    monkeypatch.setitem(SessionLocal.kw, "bind", isolated_engine)
    monkeypatch.setattr(settings, "rider_redis_key_prefix", redis_namespace)
    monkeypatch.setattr(settings, "rider_location_ttl_seconds", 120)
    monkeypatch.setattr(settings, "dispatch_retry_delay_seconds", 2.0)
    monkeypatch.setattr(settings, "dispatch_search_radius_km", 5.0)

    for key in ("broker_transport_options", "result_backend_transport_options"):
        monkeypatch.setitem(
            celery_app.conf, key, {**(celery_app.conf[key] or {}), "global_keyprefix": f"{redis_namespace}:"}
        )
    monkeypatch.setitem(celery_app.conf, "task_always_eager", False)
    monkeypatch.setitem(celery_app.conf, "broker_connection_retry_on_startup", False)
    monkeypatch.delenv("TEST_BROKER", raising=False)

    # Kombu caches pools by broker URL, which is shared even though the key prefix is not.
    connections = celery_app.connection_for_write().Pool(limit=2)
    producers = ProducerPool(connections, limit=2)
    try:
        monkeypatch.setattr(celery_app, "_pool", connections)
        monkeypatch.setattr(celery_app.amqp, "_producer_pool", producers)
        yield sessionmaker(bind=isolated_engine, expire_on_commit=False)
    finally:
        producers.force_close_all()
        connections.force_close_all()


@pytest.fixture
def paid_orders(make_client, dispatch_sessions):
    client = make_client()
    with dispatch_sessions() as db:
        owner = create_user(db, role=UserRole.RESTAURANT)
        customer = create_user(db)
        restaurant = create_restaurant(db, owner=owner)
        menu_item = create_menu_item(db, restaurant=restaurant)
    headers = auth_headers(client, owner.email)

    def accepted_order():
        with dispatch_sessions() as db:
            order = create_order(
                db,
                customer=customer,
                restaurant=restaurant,
                items=[(menu_item, 1)],
                payment_status=PaymentStatus.SUCCEEDED,
            )
            db.add(Payment(
                order_id=order.id, amount=order.total, currency=order.currency,
                status=PaymentStatus.SUCCEEDED, paid_at=order.created_at,
            ))
            db.commit()
        _order_status(client, headers, order.id, "ACCEPTED")
        return order.id

    return client, headers, accepted_order


def _order_status(client, headers, order_id, status):
    response = client.post(f"/api/orders/{order_id}/status", headers=headers, json={"status": status})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == status
    return response.json()


def _ping(client, rider_id, headers, lat):
    response = client.post(
        f"/api/riders/{rider_id}/location", headers=headers, json={"lat": lat, "lng": 76.9558}
    )
    assert response.status_code == 200, response.text


def _publish():
    counts = publish_pending_outbox_events()
    assert counts["failed"] == 0, counts
    return counts["published"]


def _wait_for(description, probe, *, timeout=15):
    deadline = monotonic() + timeout
    while True:
        _publish()
        value = probe()
        if value:
            return value
        if monotonic() >= deadline:
            pytest.fail(f"Timed out waiting for {description}")
        sleep(0.15)


def _offers(sessions, order_id):
    with sessions() as db:
        return list(db.scalars(
            select(RiderOffer).where(RiderOffer.order_id == order_id).order_by(RiderOffer.attempt_number)
        ))


def _worker():
    return start_worker(celery_app, pool="solo", perform_ping_check=False, shutdown_timeout=15)


def _queued_ready(client, headers, sessions, order_id):
    _order_status(client, headers, order_id, "READY")
    # Inspect committed state from another session, before allowing the relay to run.
    with sessions() as db:
        assert db.get(Order, order_id).status == OrderStatus.READY
        job = db.scalars(select(DispatchJob).where(DispatchJob.order_id == order_id)).one_or_none()
        assert job is not None, "READY committed without a dispatch job"
        assert job.status == "PENDING"
        assert job.attempt_count == 0
        event = db.scalars(
            select(OutboxEvent).where(OutboxEvent.event_type == "DISPATCH_REQUESTED")
        ).one_or_none()
        assert event is not None, "READY committed without an outbox event"
        assert event.status == "PENDING"
        assert event.attempt_count == 0
        assert event.payload["args"] == [str(job.id)]
    assert not _offers(sessions, order_id)
    return event.id


def test_ready_outbox_rollback_then_real_expiry_and_replacement(
    paid_orders, dispatch_sessions, isolated_engine, redis_client, redis_namespace, monkeypatch,
):
    monkeypatch.setattr(settings, "rider_search_max_candidates", 1)
    client, owner_headers, accepted_order = paid_orders
    with dispatch_sessions() as db:
        # Insert and ping the farther rider first: selection must follow distance, not arrival order.
        far = create_rider(db)
        near = create_rider(db)
    _ping(client, far.id, auth_headers(client, far.user.email), 11.0268)
    _ping(client, near.id, auth_headers(client, near.user.email), 11.0170)
    order_id = accepted_order()

    # Force only the outbox insert to fail and prove READY, history and dispatch roll back with it.
    with isolated_engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE outbox_events ADD CONSTRAINT smoke_reject_dispatch "
            "CHECK (event_type <> 'DISPATCH_REQUESTED')"
        ))
    try:
        with pytest.raises(IntegrityError, match="smoke_reject_dispatch"):
            _order_status(client, owner_headers, order_id, "READY")
        with dispatch_sessions() as db:
            assert db.get(Order, order_id).status == OrderStatus.ACCEPTED
            assert db.scalar(select(OrderStatusHistory).where(
                OrderStatusHistory.order_id == order_id, OrderStatusHistory.new_status == OrderStatus.READY,
            )) is None
            assert db.scalar(select(DispatchJob)) is None
            assert db.scalar(select(OutboxEvent)) is None
    finally:
        with isolated_engine.begin() as conn:
            conn.execute(text("ALTER TABLE outbox_events DROP CONSTRAINT smoke_reject_dispatch"))

    event_id = _queued_ready(client, owner_headers, dispatch_sessions, order_id)
    queue_key = f"{redis_namespace}:{celery_app.conf.task_default_queue}"
    assert redis_client.llen(queue_key) == 0
    assert _publish() == 1
    assert redis_client.llen(queue_key) == 1

    # Model a relay crash after broker send but before recording success. Reclaiming that
    # already-expired lease must republish the same intent, which the worker consumes twice.
    with dispatch_sessions.begin() as db:
        event = db.get(OutboxEvent, event_id)
        event.status = "CLAIMED"
        event.claim_token = uuid4()
        event.claimed_at = event.available_at - timedelta(minutes=2)
        event.lease_expires_at = event.available_at - timedelta(minutes=1)
        event.published_at = None
    assert _publish() == 1
    assert redis_client.llen(queue_key) == 2
    with dispatch_sessions() as db:
        event = db.get(OutboxEvent, event_id)
        assert (event.status, event.attempt_count) == ("PUBLISHED", 2)

    outcomes = Queue()

    def record_attempt(task_id, state, **_):
        if task_id == f"outbox:{event_id}":
            outcomes.put(state)

    task_postrun.connect(record_attempt, weak=False)
    started = monotonic()
    try:
        with _worker():
            assert [outcomes.get(timeout=15) for _ in range(2)] == ["SUCCESS", "SUCCESS"]
            (first,) = _offers(dispatch_sessions, order_id)
            assert (first.rider_id, first.status) == (near.id, "PENDING")
            assert first.expires_at - first.offered_at == OFFER_TTL

            def replacement():
                offers = _offers(dispatch_sessions, order_id)
                original = offers[0]
                if original.status != "PENDING":
                    assert original.status == "EXPIRED"
                    assert original.resolved_at >= first.expires_at
                return offers if len(offers) > 1 else None

            expired, next_offer = _wait_for("natural offer expiry and replacement", replacement, timeout=50)
            assert monotonic() - started >= OFFER_TTL.total_seconds()
            assert expired.status == "EXPIRED"
            assert (next_offer.rider_id, next_offer.status) == (far.id, "PENDING")
            assert next_offer.offered_at >= first.expires_at
    finally:
        task_postrun.disconnect(record_attempt)


def test_no_rider_retries_and_delivery_releases_capacity(paid_orders, dispatch_sessions):
    client, owner_headers, accepted_order = paid_orders
    with dispatch_sessions() as db:
        rider = create_rider(db, max_capacity=1)
    rider_headers = auth_headers(client, rider.user.email)
    order_id = accepted_order()
    event_id = _queued_ready(client, owner_headers, dispatch_sessions, order_id)

    # Model a published task lost before consumption. An overdue job must be recovered
    # even though the original outbox row is already acknowledged by the relay.
    from app.workers.dispatch_tasks import reconcile

    with dispatch_sessions.begin() as db:
        event = db.get(OutboxEvent, event_id)
        event.status = "PUBLISHED"
        event.published_at = event.available_at
        job = db.get(DispatchJob, event.aggregate_id)
        job.next_attempt_at = event.available_at - timedelta(minutes=1)
    reconcile()
    with dispatch_sessions() as db:
        recovered = db.scalar(select(OutboxEvent).where(OutboxEvent.event_type == "DISPATCH_RETRY_REQUESTED"))
        assert recovered is not None and recovered.status == "PENDING"

    def retry_pending(target_order_id):
        with dispatch_sessions() as db:
            job = db.scalars(select(DispatchJob).where(DispatchJob.order_id == target_order_id)).one()
            return job.status == "RETRY_PENDING" and job.last_error_code == "NO_ELIGIBLE_RIDER"

    def accept_next(target_order_id):
        (offer,) = _wait_for(f"offer for {target_order_id}", lambda: _offers(dispatch_sessions, target_order_id))
        assert (offer.rider_id, offer.status) == (rider.id, "PENDING")
        path = f"/api/riders/{rider.id}/offers"
        listing = client.get(path, headers=rider_headers)
        assert listing.status_code == 200
        assert [(row["offer_id"], row["order_id"]) for row in listing.json()["offers"]] == [
            (str(offer.id), str(target_order_id)),
        ]
        accepted = client.post(f"{path}/{offer.id}/accept", headers=rider_headers)
        assert accepted.status_code == 200, accepted.text
        with dispatch_sessions() as db:
            assignment = db.scalars(select(OrderAssignment).where(OrderAssignment.order_id == target_order_id)).one()
            assert (assignment.rider_id, assignment.offer_id, assignment.status) == (rider.id, offer.id, "ACTIVE")
        return assignment.id

    with _worker():
        _wait_for("a dispatch retry with no online riders", lambda: retry_pending(order_id))
        assert not _offers(dispatch_sessions, order_id)
        _ping(client, rider.id, rider_headers, 11.0170)
        assignment_id = accept_next(order_id)

        _order_status(client, rider_headers, order_id, "PICKED_UP")
        with dispatch_sessions() as db:
            assignment = db.get(OrderAssignment, assignment_id)
            assert assignment.status == "PICKED_UP"
            assert assignment.picked_up_at is not None

        waiting_order_id = accepted_order()
        _order_status(client, owner_headers, waiting_order_id, "READY")
        _wait_for("a dispatch retry while the rider is at capacity", lambda: retry_pending(waiting_order_id))
        assert not _offers(dispatch_sessions, waiting_order_id)

        delivered = _order_status(client, rider_headers, order_id, "DELIVERED")
        assert delivered["delivered_at"] is not None
        with dispatch_sessions() as db:
            assignment = db.get(OrderAssignment, assignment_id)
            assert assignment.status == "COMPLETED"
            assert assignment.completed_at is not None
        accept_next(waiting_order_id)
