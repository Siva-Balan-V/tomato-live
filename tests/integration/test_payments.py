import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

import pytest
from sqlalchemy import func, select

from app.common.constants import OrderStatus, PaymentStatus, UserRole
from app.core import config
from app.core.config import settings
from app.modules.orders.models import Order, OrderStatusHistory
from app.modules.payments import service as payment_service
from app.modules.payments.models import Payment, PaymentWebhookEvent
from app.modules.payments.signature import (
    MAX_WEBHOOK_BODY_BYTES,
    compute_signature,
)
from tests.integration.helpers import (
    auth_headers,
    create_menu_item,
    create_restaurant,
    create_user,
)

SECRET = settings.payment_webhook_secret
assert SECRET is not None


def _event_body(event_id: str, order_id: uuid.UUID | str, amount, event_type: str = "payment.succeeded") -> bytes:
    return json.dumps(
        {
            "id": event_id,
            "type": event_type,
            "data": {"order_id": str(order_id), "amount": amount},
        }
    ).encode("utf-8")


def _send_signed(
    client,
    body: bytes,
    *,
    secret: str = SECRET,
    timestamp: int | None = None,
    header: str | None = None,
):
    t = str(int(time.time()) if timestamp is None else timestamp)
    signature = header if header is not None else f"t={t},v1={compute_signature(secret, t, body)}"
    return client.post(
        "/api/payments/webhook",
        content=body,
        headers={"Content-Type": "application/json", "X-Signature": signature},
    )


def _setup(client, db_session, *, price: str = "23.00", key: str = "m4-order-key-0001"):
    customer = create_user(db_session, role=UserRole.CUSTOMER)
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant = create_restaurant(db_session, owner=owner)
    item = create_menu_item(db_session, restaurant=restaurant, price=Decimal(price))
    customer_headers = auth_headers(client, customer.email)
    owner_headers = auth_headers(client, owner.email)
    order_payload = {
        "restaurant_id": str(restaurant.id),
        "items": [{"menu_item_id": str(item.id), "quantity": 1}],
        "delivery_address": "Customer Street 7",
        "delivery_latitude": 11.0168,
        "delivery_longitude": 76.9558,
    }
    response = client.post(
        "/api/orders",
        json=order_payload,
        headers={**customer_headers, "Idempotency-Key": key},
    )
    assert response.status_code == 201, response.text
    order_data = response.json()
    return {
        "customer": customer,
        "owner": owner,
        "restaurant": restaurant,
        "item": item,
        "customer_headers": customer_headers,
        "owner_headers": owner_headers,
        "order_payload": order_payload,
        "order": order_data,
        "order_id": uuid.UUID(order_data["id"]),
        "total": Decimal(str(order_data["total"])),
    }


def _status_update(client, headers, order_id, target: str, reason: str | None = None):
    payload = {"status": target}
    if reason is not None:
        payload["reason"] = reason
    return client.post(f"/api/orders/{order_id}/status", json=payload, headers=headers)


def _payments(db_session, order_id: uuid.UUID) -> list[Payment]:
    return list(db_session.scalars(select(Payment).where(Payment.order_id == order_id)))


def _events(db_session, order_id: uuid.UUID | None = None) -> list[PaymentWebhookEvent]:
    query = select(PaymentWebhookEvent)
    if order_id is not None:
        query = query.where(PaymentWebhookEvent.order_id == order_id)
    return list(db_session.scalars(query))


def test_normal_payment_workflow(client, db_session) -> None:
    ctx = _setup(client, db_session)
    order_id = ctx["order_id"]
    assert ctx["total"] == Decimal("25.50")
    assert ctx["order"]["status"] == "PLACED"
    assert ctx["order"]["payment_status"] == "PENDING"

    before_payment = _status_update(client, ctx["owner_headers"], order_id, "ACCEPTED")
    assert before_payment.status_code == 409
    assert before_payment.json()["detail"] == "Payment not confirmed"

    exact_challenge_body = (
        b'{"id": "evt_payment_001", "type": "payment.succeeded", "data": {"order_id": "'
        + str(order_id).encode("utf-8")
        + b'", "amount": 25.50}}'
    )
    response = _send_signed(client, exact_challenge_body)
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "processed"}

    db_session.expire_all()
    payments = _payments(db_session, order_id)
    assert len(payments) == 1
    payment = payments[0]
    assert payment.amount == Decimal("25.50")
    assert payment.currency == "USD"
    assert payment.status == PaymentStatus.SUCCEEDED
    assert payment.provider_event_id == "evt_payment_001"
    assert payment.paid_at is not None
    assert payment.refund_required is False

    events = _events(db_session, order_id)
    assert len(events) == 1
    assert events[0].processing_status == "processed"
    assert events[0].payload_fingerprint is not None

    order = db_session.get(Order, order_id)
    assert order.status == OrderStatus.PLACED
    assert order.payment_status == PaymentStatus.SUCCEEDED
    assert db_session.scalar(
        select(func.count()).select_from(OrderStatusHistory).where(OrderStatusHistory.order_id == order_id)
    ) == 1

    accepted = _status_update(client, ctx["owner_headers"], order_id, "ACCEPTED")
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "ACCEPTED"
    assert accepted.json()["payment_status"] == "SUCCEEDED"

    ready = _status_update(client, ctx["owner_headers"], order_id, "READY")
    assert ready.status_code == 200, ready.text
    assert ready.json()["status"] == "READY"


def test_invalid_webhooks_do_not_alter_state(client, db_session) -> None:
    ctx = _setup(client, db_session)
    order_id = ctx["order_id"]
    valid = _event_body("evt_invalid_check", order_id, 25.50)
    now = int(time.time())

    cases = [
        ("missing signature", lambda: client.post("/api/payments/webhook", content=valid), 401),
        ("incorrect signature", lambda: _send_signed(client, valid, secret="wrong-webhook-secret-00001"), 401),
        (
            "modified body",
            lambda: client.post(
                "/api/payments/webhook",
                content=valid.replace(b"25.5", b"99.5"),
                headers={
                    "Content-Type": "application/json",
                    "X-Signature": f"t={now},v1={compute_signature(SECRET, str(now), valid)}",
                },
            ),
            401,
        ),
        ("expired timestamp", lambda: _send_signed(client, valid, timestamp=now - 400), 401),
        ("future timestamp", lambda: _send_signed(client, valid, timestamp=now + 400), 401),
        ("malformed json", lambda: _send_signed(client, b"not-json"), 422),
        ("invalid payload", lambda: _send_signed(client, _event_body("evt_bad_payload", order_id, "abc")), 422),
        ("invalid order id", lambda: _send_signed(client, _event_body("evt_bad_order", "not-a-uuid", 25.50)), 422),
        ("unknown order", lambda: _send_signed(client, _event_body("evt_unknown", uuid.uuid4(), 25.50)), 404),
        ("underpayment", lambda: _send_signed(client, _event_body("evt_under", order_id, 25.49)), 409),
        ("overpayment", lambda: _send_signed(client, _event_body("evt_over", order_id, 25.51)), 409),
        ("excess precision", lambda: _send_signed(client, _event_body("evt_precision", order_id, 25.501)), 422),
        (
            "unsupported event type",
            lambda: _send_signed(client, _event_body("evt_type", order_id, 25.50, "payment.failed")),
            422,
        ),
        ("oversized body", lambda: _send_signed(client, b"x" * (MAX_WEBHOOK_BODY_BYTES + 1)), 413),
        ("oversized streamed body", lambda: client.post(
            "/api/payments/webhook", content=iter([b"x" * MAX_WEBHOOK_BODY_BYTES, b"y"])
        ), 413),
    ]
    for label, request_fn, expected in cases:
        response = request_fn()
        assert response.status_code == expected, f"{label}: {response.status_code} {response.text}"

    db_session.expire_all()
    assert _payments(db_session, order_id) == []
    assert _events(db_session) == []
    order = db_session.get(Order, order_id)
    assert order.status == OrderStatus.PLACED
    assert order.payment_status == PaymentStatus.PENDING
    assert _status_update(client, ctx["owner_headers"], order_id, "ACCEPTED").status_code == 409


def test_idempotency_and_conflicting_reuse(client, db_session) -> None:
    ctx = _setup(client, db_session)
    order_id = ctx["order_id"]
    other_order_id = uuid.uuid4()
    event = _event_body("evt_payment_001", order_id, 25.50)

    assert _send_signed(client, event).json() == {"status": "processed"}
    assert _send_signed(client, event).json() == {"status": "already_processed"}
    assert _send_signed(client, event).json() == {"status": "already_processed"}
    assert _send_signed(client, event, timestamp=int(time.time())).json() == {"status": "already_processed"}

    assert _send_signed(client, _event_body("evt_payment_001", order_id, 25.49)).status_code == 409
    assert _send_signed(client, _event_body("evt_payment_001", other_order_id, 25.50)).status_code == 409

    duplicate_confirmation = _send_signed(client, _event_body("evt_payment_002", order_id, 25.5))
    assert duplicate_confirmation.status_code == 200, duplicate_confirmation.text
    assert duplicate_confirmation.json() == {"status": "duplicate_confirmation"}

    db_session.expire_all()
    payments = _payments(db_session, order_id)
    assert len(payments) == 1
    assert payments[0].amount == Decimal("25.50")
    assert payments[0].provider_event_id == "evt_payment_001"
    assert payments[0].paid_at is not None
    events = _events(db_session, order_id)
    assert len(events) == 2
    assert sorted(e.processing_status for e in events) == ["duplicate_confirmation", "processed"]
    order = db_session.get(Order, order_id)
    assert order.status == OrderStatus.PLACED
    assert order.payment_status == PaymentStatus.SUCCEEDED


def test_concurrent_identical_webhooks(db_session, make_client) -> None:
    ctx = _setup(make_client(), db_session)
    order_id = ctx["order_id"]
    event = _event_body("evt_concurrent_same", order_id, 25.50)
    clients = [make_client() for _ in range(6)]
    barrier = Barrier(len(clients))

    def deliver(c):
        barrier.wait()
        return _send_signed(c, event)

    with ThreadPoolExecutor(max_workers=len(clients)) as pool:
        responses = list(pool.map(deliver, clients))

    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert [r.json()["status"] for r in responses].count("processed") == 1
    assert [r.json()["status"] for r in responses].count("already_processed") == len(clients) - 1
    db_session.expire_all()
    assert len(_payments(db_session, order_id)) == 1
    assert len(_events(db_session, order_id)) == 1
    assert db_session.get(Order, order_id).payment_status == PaymentStatus.SUCCEEDED


def test_concurrent_conflicting_same_event_id(db_session, make_client) -> None:
    ctx = _setup(make_client(), db_session)
    order_id = ctx["order_id"]
    client_a, client_b = make_client(), make_client()
    barrier = Barrier(2)
    good = _event_body("evt_conflict_race", order_id, 25.50)
    bad = _event_body("evt_conflict_race", order_id, 12.00)

    def deliver(c, body):
        barrier.wait()
        return _send_signed(c, body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        future_a = pool.submit(deliver, client_a, good)
        future_b = pool.submit(deliver, client_b, bad)
        results = [future_a.result(timeout=30), future_b.result(timeout=30)]

    assert sorted(r.status_code for r in results) == [200, 409]
    db_session.expire_all()
    payments = _payments(db_session, order_id)
    assert len(payments) == 1
    assert payments[0].amount == Decimal("25.50")
    assert len(_events(db_session, order_id)) == 1


def test_concurrent_distinct_events_same_order(db_session, make_client) -> None:
    ctx = _setup(make_client(), db_session)
    order_id = ctx["order_id"]
    clients = [make_client() for _ in range(4)]
    barrier = Barrier(len(clients))

    def deliver(args):
        index, client = args
        body = _event_body(f"evt_distinct_{index}", order_id, 25.50)
        barrier.wait()
        return _send_signed(client, body)

    with ThreadPoolExecutor(max_workers=len(clients)) as pool:
        responses = list(pool.map(deliver, enumerate(clients)))

    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    statuses = [r.json()["status"] for r in responses]
    assert statuses.count("processed") == 1
    assert statuses.count("duplicate_confirmation") == len(clients) - 1
    db_session.expire_all()
    assert len(_payments(db_session, order_id)) == 1
    assert len(_events(db_session, order_id)) == len(clients)
    assert db_session.get(Order, order_id).payment_status == PaymentStatus.SUCCEEDED
    assert db_session.get(Order, order_id).status == OrderStatus.PLACED


def test_concurrent_payment_confirmation_and_acceptance(db_session, make_client) -> None:
    setup_client = make_client()
    ctx = _setup(setup_client, db_session)
    order_id = ctx["order_id"]
    owner_headers = auth_headers(setup_client, ctx["owner"].email)
    payment_client = make_client()
    accept_client = make_client()
    barrier = Barrier(2)

    def send_payment():
        barrier.wait()
        return _send_signed(payment_client, _event_body("evt_pay_vs_accept", order_id, 25.50))

    def send_accept():
        barrier.wait()
        return _status_update(accept_client, owner_headers, order_id, "ACCEPTED")

    with ThreadPoolExecutor(max_workers=2) as pool:
        payment_future = pool.submit(send_payment)
        accept_future = pool.submit(send_accept)
        payment_response = payment_future.result(timeout=30)
        accept_response = accept_future.result(timeout=30)

    assert payment_response.status_code == 200, payment_response.text
    assert accept_response.status_code in (200, 409), accept_response.text
    db_session.expire_all()
    order = db_session.get(Order, order_id)
    assert order.payment_status == PaymentStatus.SUCCEEDED
    assert order.status in (OrderStatus.PLACED, OrderStatus.ACCEPTED)
    assert len(_payments(db_session, order_id)) == 1
    assert len(_events(db_session, order_id)) == 1


def test_concurrent_payment_confirmation_and_cancellation(db_session, make_client) -> None:
    setup_client = make_client()
    ctx = _setup(setup_client, db_session)
    order_id = ctx["order_id"]
    customer_headers = auth_headers(setup_client, ctx["customer"].email)
    payment_client = make_client()
    cancel_client = make_client()
    barrier = Barrier(2)

    def send_payment():
        barrier.wait()
        return _send_signed(payment_client, _event_body("evt_pay_vs_cancel", order_id, 25.50))

    def send_cancel():
        barrier.wait()
        return _status_update(cancel_client, customer_headers, order_id, "CANCELLED", "Changed mind")

    with ThreadPoolExecutor(max_workers=2) as pool:
        payment_future = pool.submit(send_payment)
        cancel_future = pool.submit(send_cancel)
        payment_response = payment_future.result(timeout=30)
        cancel_response = cancel_future.result(timeout=30)

    assert payment_response.status_code == 200, payment_response.text
    assert cancel_response.status_code == 200, cancel_response.text
    db_session.expire_all()
    order = db_session.get(Order, order_id)
    assert order.status == OrderStatus.CANCELLED
    assert order.payment_status == PaymentStatus.SUCCEEDED
    payments = _payments(db_session, order_id)
    assert len(payments) == 1
    assert payments[0].refund_required is True
    assert len(_events(db_session, order_id)) == 1


def test_transaction_failure_rolls_back_and_retry_succeeds(client, db_session, monkeypatch) -> None:
    ctx = _setup(client, db_session)
    order_id = ctx["order_id"]
    event = _event_body("evt_rollback_001", order_id, 25.50)

    def fail_before_commit():
        raise RuntimeError("controlled failure")

    monkeypatch.setattr(payment_service, "_before_commit_hook", fail_before_commit)
    failed = _send_signed(client, event)
    assert failed.status_code == 503

    db_session.expire_all()
    assert _payments(db_session, order_id) == []
    assert _events(db_session, order_id) == []
    assert db_session.get(Order, order_id).payment_status == PaymentStatus.PENDING

    monkeypatch.undo()
    retry = _send_signed(client, event)
    assert retry.status_code == 200, retry.text
    assert retry.json() == {"status": "processed"}
    db_session.expire_all()
    assert len(_payments(db_session, order_id)) == 1
    assert len(_events(db_session, order_id)) == 1
    assert db_session.get(Order, order_id).payment_status == PaymentStatus.SUCCEEDED


def test_cancellation_and_payment_reconciliation(client, db_session) -> None:
    ctx = _setup(client, db_session)
    order_id = ctx["order_id"]

    cancelled = _status_update(client, ctx["customer_headers"], order_id, "CANCELLED", "No longer needed")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"
    assert cancelled.json()["payment_status"] == "PENDING"

    late_payment = _send_signed(client, _event_body("evt_late_payment", order_id, 25.50))
    assert late_payment.status_code == 200, late_payment.text
    assert late_payment.json() == {"status": "processed"}

    db_session.expire_all()
    order = db_session.get(Order, order_id)
    assert order.status == OrderStatus.CANCELLED
    assert order.payment_status == PaymentStatus.SUCCEEDED
    payments = _payments(db_session, order_id)
    assert len(payments) == 1
    assert payments[0].refund_required is True
    assert payments[0].status == PaymentStatus.SUCCEEDED
    assert _events(db_session, order_id)[0].outcome_detail == "cancelled_order_payment_recorded"

    second_ctx = _setup(client, db_session, key="m4-order-key-0002")
    second_id = second_ctx["order_id"]

    assert _send_signed(client, _event_body("evt_paid_before_cancel", second_id, 25.50)).status_code == 200
    cancelled_paid = _status_update(client, second_ctx["customer_headers"], second_id, "CANCELLED", "Changed mind")
    assert cancelled_paid.status_code == 200
    assert cancelled_paid.json()["status"] == "CANCELLED"
    assert cancelled_paid.json()["payment_status"] == "SUCCEEDED"
    db_session.expire_all()
    second_payments = _payments(db_session, second_id)
    assert len(second_payments) == 1
    assert second_payments[0].refund_required is True
    assert second_payments[0].status == PaymentStatus.SUCCEEDED


def test_security_and_regression(client, db_session, monkeypatch) -> None:
    ctx = _setup(client, db_session)
    order_id = ctx["order_id"]
    other_customer = create_user(db_session, role=UserRole.CUSTOMER)
    other_headers = auth_headers(client, other_customer.email)

    assert client.get(f"/api/orders/{order_id}").status_code == 401
    assert client.get(f"/api/orders/{order_id}", headers=other_headers).status_code == 404
    assert ctx["customer_headers"] != ctx["owner_headers"]

    tampered_order = {**ctx["order_payload"], "payment_status": "SUCCEEDED"}
    assert client.post(
        "/api/orders",
        json=tampered_order,
        headers={**ctx["customer_headers"], "Idempotency-Key": "tampered-order-0001"},
    ).status_code == 422
    assert client.post("/api/payments/mark-paid", json={"order_id": str(order_id)}).status_code in (404, 405)
    assert _status_update(client, ctx["customer_headers"], order_id, "ACCEPTED").status_code == 403
    assert _status_update(client, ctx["customer_headers"], order_id, "READY").status_code == 409

    replay = client.post(
        "/api/orders",
        json=ctx["order_payload"],
        headers={**ctx["customer_headers"], "Idempotency-Key": "m4-order-key-0001"},
    )
    assert replay.status_code == 201
    assert replay.json()["id"] == str(order_id)
    conflict = client.post(
        "/api/orders",
        json={**ctx["order_payload"], "delivery_address": "Different Street"},
        headers={**ctx["customer_headers"], "Idempotency-Key": "m4-order-key-0001"},
    )
    assert conflict.status_code == 409

    monkeypatch.setattr(config.settings, "payment_webhook_secret", None)
    unconfigured = _send_signed(client, _event_body("evt_unconfigured", order_id, 25.50))
    assert unconfigured.status_code == 503
    db_session.expire_all()
    assert _payments(db_session, order_id) == []
    assert _events(db_session, order_id) == []
