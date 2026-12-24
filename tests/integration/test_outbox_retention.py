import json
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.common.constants import OrderStatus, PaymentStatus
from app.core.config import settings
from app.modules.dispatch.models import DispatchJob, OrderAssignment, OutboxEvent, RiderOffer
from app.modules.dispatch.outbox import OUTBOX_RETENTION_SAFETY_INTERVAL, prune_published_outbox_events
from app.modules.orders.models import OrderIdempotencyKey, OrderStatusHistory
from app.modules.payments.models import Payment, PaymentWebhookEvent
from scripts.audit_evaluation import main as audit
from tests.integration.conftest import _admin_url
from tests.integration.helpers import create_menu_item, create_order, create_restaurant, create_rider, create_user


@pytest.fixture(scope="module")
def private_db():
    name = f"retention_test_{uuid4().hex}"
    url = settings.database_url.rsplit("/", 1)[0] + f"/{name}"
    try:
        admin = psycopg.connect(_admin_url(url), autocommit=True, connect_timeout=5)
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL unavailable: {type(exc).__name__}")
    with admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        engine = create_engine(url)
        try:
            config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
            config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
            command.upgrade(config, "head")
            yield url, sessionmaker(bind=engine, expire_on_commit=False)
        finally:
            engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


def records(db):
    customer = create_user(db)
    restaurant = create_restaurant(db)
    menu = create_menu_item(db, restaurant=restaurant)
    rider = create_rider(db)

    def order(status):
        return create_order(db, customer=customer, restaurant=restaurant, items=[(menu, 1)], status=status)

    return order, customer, restaurant, menu, rider


def test_retention_only_prunes_safe_rows_in_bounded_batches(private_db):
    _, session = private_db
    with session() as db:
        order, _, _, _, rider = records(db)
        delivered, ready, recent, cancelled = [order(status) for status in (
            OrderStatus.DELIVERED, OrderStatus.READY, OrderStatus.DELIVERED, OrderStatus.CANCELLED,
        )]
        now = db.scalar(select(func.now()))
        old = now - OUTBOX_RETENTION_SAFETY_INTERVAL - timedelta(days=1)
        delivered.delivered_at, recent.delivered_at, cancelled.cancelled_at = old, now, old
        jobs = [DispatchJob(order_id=o.id, status=status, completed_at=old) for o, status in (
            (delivered, "ASSIGNED"), (ready, "ASSIGNED"), (recent, "ASSIGNED"), (cancelled, "CANCELLED"),
        )]
        db.add_all(jobs)
        db.flush()
        done, active, recent_delivery, cancelled_job = jobs
        offers = [RiderOffer(dispatch_id=active.id, order_id=ready.id, rider_id=rider.id,
                             status=status, offered_at=old, expires_at=old + timedelta(seconds=30),
                             resolved_at=resolved_at) for status, resolved_at in (
            ("EXPIRED", old), ("PENDING", None), ("EXPIRED", now),
        )]
        db.add_all(offers)
        db.flush()
        expired, pending, recently_resolved = offers

        def event(target, **overrides):
            is_offer = isinstance(target, RiderOffer)
            row = OutboxEvent(**{
                "event_type": "OFFER_EXPIRATION_REQUESTED" if is_offer else "DISPATCH_REQUESTED",
                "aggregate_type": target.__tablename__, "aggregate_id": target.id,
                "payload": {"args": [str(target.id)]}, "available_at": old,
                "status": "PUBLISHED", "published_at": old, **overrides,
            })
            db.add(row)
            return row

        oldest = event(done, published_at=old - timedelta(days=1))
        safe = [event(expired), event(cancelled_job, event_type="DISPATCH_RETRY_REQUESTED"), event(done)]
        kept = [event(done, status="PENDING", published_at=None),
                event(done, status="CLAIMED", published_at=None, lease_expires_at=old, claim_token=uuid4()),
                event(active), event(recent_delivery), event(pending), event(recently_resolved),
                event(done, published_at=now), event(done, published_at=None), event(done, available_at=now),
                event(done, claim_token=uuid4(), lease_expires_at=old),
                event(done, aggregate_id=uuid4()), event(done, aggregate_type="unknown"),
                event(done, payload={"args": [str(active.id)]})]
        db.commit()

        with session() as lock:
            lock.execute(select(OutboxEvent.id).where(OutboxEvent.id == oldest.id).with_for_update())
            assert prune_published_outbox_events(db, limit=2) == 2
            db.commit()
            remaining = set(db.scalars(select(OutboxEvent.id)))
            assert oldest.id in remaining
            assert len(remaining.intersection(row.id for row in safe)) == 1

        assert prune_published_outbox_events(db, limit=1) == 1
        db.commit()
        assert oldest.id not in set(db.scalars(select(OutboxEvent.id)))
        assert prune_published_outbox_events(db) == 1
        db.commit()
        assert set(db.scalars(select(OutboxEvent.id))) == {row.id for row in kept}
        assert prune_published_outbox_events(db) == 0


def test_audit_accepts_delivered_run_and_reports_scoped_violation(private_db, monkeypatch, tmp_path, capsys):
    url, session = private_db
    run_id = uuid4().hex
    event_id = f"evt_challenge_{run_id}_1"
    with session() as db:
        order, customer, restaurant, menu, rider = records(db)
        order(OrderStatus.PLACED)  # An unrelated, undelivered order is not a violation.
        delivered = order(OrderStatus.DELIVERED)
        now = db.scalar(select(func.now()))
        delivered.payment_status = PaymentStatus.SUCCEEDED
        delivered.ready_at, delivered.picked_up_at, delivered.delivered_at = (
            now, now + timedelta(seconds=3), now + timedelta(seconds=4),
        )
        job = DispatchJob(order_id=delivered.id, status="ASSIGNED", completed_at=now + timedelta(seconds=2))
        payment = Payment(order_id=delivered.id, status=PaymentStatus.SUCCEEDED, provider_event_id=event_id,
                          amount=delivered.total, currency=delivered.currency, paid_at=now)
        db.add_all([job, payment, OrderIdempotencyKey(customer_id=customer.id, key=f"challenge-{run_id}-1",
                    order_id=delivered.id, request_fingerprint="test", response_snapshot={})])
        db.flush()
        offer = RiderOffer(dispatch_id=job.id, order_id=delivered.id, rider_id=rider.id, status="ACCEPTED",
                           offered_at=now + timedelta(seconds=1), expires_at=now + timedelta(seconds=31),
                           accepted_at=job.completed_at, resolved_at=job.completed_at)
        db.add(offer)
        db.flush()
        assignment = OrderAssignment(order_id=delivered.id, rider_id=rider.id, offer_id=offer.id,
                                     status="COMPLETED", assigned_at=offer.accepted_at,
                                     picked_up_at=delivered.picked_up_at, completed_at=delivered.delivered_at)
        db.add_all([assignment, PaymentWebhookEvent(order_id=delivered.id, payment_id=payment.id,
                    provider_event_id=event_id, event_type="payment.succeeded", payload_fingerprint="test",
                    processing_status="processed", processed_at=now)])
        chain = (OrderStatus.PLACED, OrderStatus.ACCEPTED, OrderStatus.READY, OrderStatus.PICKED_UP,
                 OrderStatus.DELIVERED)
        for i, (previous, current) in enumerate(zip(chain, chain[1:]), start=1):
            db.add(OrderStatusHistory(order_id=delivered.id, previous_status=previous, new_status=current,
                                      changed_by_user_id=restaurant.owner_id if i <= 2 else rider.user_id,
                                      created_at=now + timedelta(seconds=i)))
        db.commit()
        report = {"run_id": run_id, "config": {"orders": 1, "riders": 1}, "orders": [{
            "sequence": 1, "order_id": str(delivered.id), "customer_id": str(customer.id),
            "restaurant_id": str(restaurant.id), "menu_item_id": str(menu.id), "paid": True,
            "payment_event_id": event_id, "status": "DELIVERED", "assignment_id": str(assignment.id),
            "offer_id": str(offer.id), "rider_id": str(rider.id),
        }], "riders": [{"rider_id": str(rider.id), "user_id": str(rider.user_id), "capacity": rider.max_capacity}]}
        path = tmp_path / "report.json"
        path.write_text(json.dumps(report), encoding="utf-8")
        monkeypatch.setenv("DATABASE_URL", url)
        assert audit([str(path)]) == 1
        result = json.loads(capsys.readouterr().out)
        assert {row["invariant"] for row in result["violations"]} == {"fresh_dispatch_outbox", "fresh_offer_outbox"}
        db.add_all([OutboxEvent(aggregate_id=aggregate_id, aggregate_type=aggregate_type,
                                event_type=event_type, available_at=now, status="PUBLISHED",
                                published_at=now, payload={"args": [str(aggregate_id)]})
                    for aggregate_id, aggregate_type, event_type in (
                        (job.id, "dispatch_jobs", "DISPATCH_REQUESTED"),
                        (offer.id, "rider_offers", "OFFER_EXPIRATION_REQUESTED"),
                    )])
        db.commit()
        assert audit([str(path)]) == 0
        assert json.loads(capsys.readouterr().out)["violations"] == []

        assignment.completed_at += timedelta(seconds=1)
        db.commit()
        assert audit([str(path)]) == 1
        result = json.loads(capsys.readouterr().out)
        assert [(row["invariant"], row["order_id"]) for row in result["violations"]] == [
            ("delivered_assignment", str(delivered.id)),
        ]
