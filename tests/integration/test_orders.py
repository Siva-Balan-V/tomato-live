import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from sqlalchemy import func, select

from app.common.constants import OrderStatus, PaymentStatus, UserRole
from app.modules.orders.models import Order, OrderItem, OrderStatusHistory
from tests.integration.helpers import (
    auth_headers,
    create_menu_item,
    create_order,
    create_restaurant,
    create_user,
)


def _order_payload(restaurant, items, **overrides):
    restaurant_id = restaurant if isinstance(restaurant, uuid.UUID) else restaurant.id
    payload = {
        "restaurant_id": str(restaurant_id),
        "items": items,
        "delivery_address": "Customer Street 7",
        "delivery_latitude": 11.0168,
        "delivery_longitude": 76.9558,
    }
    payload.update(overrides)
    return payload


def _item(menu_item, quantity=1):
    menu_item_id = menu_item if isinstance(menu_item, uuid.UUID) else menu_item.id
    return {"menu_item_id": str(menu_item_id), "quantity": quantity}


def _create(client, headers, payload, key="idem-key-123456"):
    return client.post("/api/orders", json=payload, headers={**headers, "Idempotency-Key": key})


def test_successful_order_creation_and_initial_history(client, db_session) -> None:
    customer = create_user(db_session, role=UserRole.CUSTOMER)
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant = create_restaurant(db_session, owner=owner)
    menu_item = create_menu_item(db_session, restaurant=restaurant, price=Decimal("10.50"))
    headers = auth_headers(client, customer.email)

    response = _create(client, headers, _order_payload(restaurant, [_item(menu_item, 2)], delivery_longitude=-179.1234567))
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "PLACED"
    assert body["payment_status"] == "PENDING"
    assert body["subtotal"] == 21.0
    assert body["delivery_fee"] == 2.5
    assert body["total"] == 23.5
    assert body["currency"] == "USD"
    assert len(body["items"]) == 1
    assert body["items"][0]["item_name"] == "Pizza"
    assert body["items"][0]["unit_price"] == 10.5
    assert body["items"][0]["line_total"] == 21.0
    assert len(body["status_history"]) == 1
    assert body["status_history"][0]["previous_status"] is None
    assert body["status_history"][0]["new_status"] == "PLACED"
    assert body["status_history"][0]["changed_by_user_id"] == str(customer.id)

    order = db_session.scalar(select(Order).where(Order.id == uuid.UUID(body["id"])))
    assert order is not None
    assert order.delivery_longitude == Decimal("-179.123457")
    assert order.status == OrderStatus.PLACED
    assert order.payment_status == PaymentStatus.PENDING
    assert db_session.scalar(select(func.count()).select_from(OrderItem)) == 1
    assert db_session.scalar(select(func.count()).select_from(OrderStatusHistory)) == 1


def test_multiple_items_and_duplicate_normalization(client, db_session) -> None:
    customer = create_user(db_session, role=UserRole.CUSTOMER)
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant = create_restaurant(db_session, owner=owner)
    pizza = create_menu_item(db_session, restaurant=restaurant, name="Pizza", price=Decimal("10.00"))
    salad = create_menu_item(db_session, restaurant=restaurant, name="Salad", price=Decimal("5.25"))

    response = _create(
        client,
        auth_headers(client, customer.email),
        _order_payload(restaurant, [_item(pizza, 1), _item(salad, 2), _item(pizza, 2)]),
        key="multi-item-key-1",
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert len(body["items"]) == 2
    assert body["subtotal"] == 40.5
    assert body["total"] == 43.0
    quantities = {item["menu_item_id"]: item["quantity"] for item in body["items"]}
    assert quantities[str(pizza.id)] == 3
    assert quantities[str(salad.id)] == 2


def test_missing_or_invalid_idempotency_key_rejected(client, db_session) -> None:
    customer = create_user(db_session, role=UserRole.CUSTOMER)
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant = create_restaurant(db_session, owner=owner)
    item = create_menu_item(db_session, restaurant=restaurant)
    headers = auth_headers(client, customer.email)
    payload = _order_payload(restaurant, [_item(item)])

    assert client.post("/api/orders", json=payload, headers=headers).status_code == 422
    short = _create(client, headers, payload, key="a")
    assert short.status_code == 201
    assert _create(client, headers, payload, key="a").json() == short.json()
    assert _create(client, headers, payload, key="invalid key with spaces").status_code == 422


def test_empty_items_and_invalid_quantities_rejected(client, db_session) -> None:
    customer = create_user(db_session, role=UserRole.CUSTOMER)
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant = create_restaurant(db_session, owner=owner)
    item = create_menu_item(db_session, restaurant=restaurant)
    headers = auth_headers(client, customer.email)

    assert _create(client, headers, _order_payload(restaurant, []), key="empty-items-key").status_code == 422
    assert _create(client, headers, _order_payload(restaurant, [_item(item, 0)]), key="zero-qty-key").status_code == 422
    assert _create(client, headers, _order_payload(restaurant, [_item(item, 21)]), key="high-qty-key").status_code == 422
    assert _create(client, headers, _order_payload(restaurant, [_item(item, 15), _item(item, 10)]), key="dup-qty-key").status_code == 422


def test_nonexistent_closed_and_inactive_restaurant(client, db_session) -> None:
    customer = create_user(db_session, role=UserRole.CUSTOMER)
    owner_a = create_user(db_session, role=UserRole.RESTAURANT)
    owner_b = create_user(db_session, role=UserRole.RESTAURANT)
    closed = create_restaurant(db_session, owner=owner_a, is_open=False)
    inactive = create_restaurant(db_session, owner=owner_b, is_active=False, is_open=True)
    item = create_menu_item(db_session, restaurant=closed)
    headers = auth_headers(client, customer.email)

    missing = _create(client, headers, _order_payload(uuid.uuid4(), [_item(item)]), key="missing-rest-key")
    assert missing.status_code == 404
    closed_resp = _create(client, headers, _order_payload(closed, [_item(item)]), key="closed-rest-key")
    assert closed_resp.status_code == 409 and closed_resp.json()["detail"] == "Restaurant closed"
    inactive_resp = _create(client, headers, _order_payload(inactive, [_item(item)]), key="inactive-rest-key")
    assert inactive_resp.status_code == 409 and inactive_resp.json()["detail"] == "Restaurant inactive"


def test_nonexistent_unavailable_and_cross_restaurant_menu_items(client, db_session) -> None:
    customer = create_user(db_session, role=UserRole.CUSTOMER)
    owner_a = create_user(db_session, role=UserRole.RESTAURANT)
    owner_b = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant_a = create_restaurant(db_session, owner=owner_a)
    restaurant_b = create_restaurant(db_session, owner=owner_b)
    unavailable = create_menu_item(db_session, restaurant=restaurant_a, is_available=False)
    item_b = create_menu_item(db_session, restaurant=restaurant_b)
    headers = auth_headers(client, customer.email)

    missing = _create(
        client, headers, _order_payload(restaurant_a, [_item(uuid.uuid4())]), key="missing-item-key"
    )
    assert missing.status_code == 404
    unavail = _create(
        client, headers, _order_payload(restaurant_a, [_item(unavailable)]), key="unavail-item-key"
    )
    assert unavail.status_code == 409 and unavail.json()["detail"] == "Menu item unavailable"
    cross = _create(
        client, headers, _order_payload(restaurant_a, [_item(item_b)]), key="cross-item-key"
    )
    assert cross.status_code == 409 and cross.json()["detail"] == "Menu item belongs to another restaurant"


def test_unauthorized_order_creation(client, db_session) -> None:
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant = create_restaurant(db_session, owner=owner)
    item = create_menu_item(db_session, restaurant=restaurant)
    payload = _order_payload(restaurant, [_item(item)])

    assert _create(client, {}, payload, key="no-auth-key").status_code == 401
    assert _create(client, auth_headers(client, owner.email), payload, key="owner-key").status_code == 403
    admin = create_user(db_session, role=UserRole.ADMIN)
    assert _create(client, auth_headers(client, admin.email), payload, key="admin-key").status_code == 403


def test_client_cannot_override_status_payment_or_prices(client, db_session) -> None:
    customer = create_user(db_session, role=UserRole.CUSTOMER)
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant = create_restaurant(db_session, owner=owner)
    item = create_menu_item(db_session, restaurant=restaurant)
    headers = auth_headers(client, customer.email)

    for field, value in [
        ("status", "ACCEPTED"),
        ("payment_status", "SUCCEEDED"),
        ("customer_id", str(uuid.uuid4())),
        ("total", 0.01),
        ("subtotal", 0.01),
    ]:
        payload = _order_payload(restaurant, [_item(item)], **{field: value})
        assert _create(client, headers, payload, key=f"override-{field}").status_code == 422


def test_historical_prices_unchanged_after_menu_price_update(client, db_session) -> None:
    customer = create_user(db_session, role=UserRole.CUSTOMER)
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant = create_restaurant(db_session, owner=owner)
    item = create_menu_item(db_session, restaurant=restaurant, price=Decimal("10.00"))
    headers = auth_headers(client, customer.email)

    response = _create(client, headers, _order_payload(restaurant, [_item(item, 2)]), key="history-price-key")
    assert response.status_code == 201
    original = response.json()

    client.patch(
        f"/api/restaurants/{restaurant.id}/menu/{item.id}",
        json={"price": "25.00"},
        headers=auth_headers(client, owner.email),
    )
    fetched = client.get(f"/api/orders/{original['id']}", headers=headers)
    assert fetched.status_code == 200
    assert fetched.json()["total"] == original["total"] == 22.5
    assert fetched.json()["items"][0]["unit_price"] == 10.0


def test_order_retrieval_authorization(client, db_session) -> None:
    customer_a = create_user(db_session, role=UserRole.CUSTOMER)
    customer_b = create_user(db_session, role=UserRole.CUSTOMER)
    owner_a = create_user(db_session, role=UserRole.RESTAURANT)
    owner_b = create_user(db_session, role=UserRole.RESTAURANT)
    admin = create_user(db_session, role=UserRole.ADMIN)
    rider = create_user(db_session, role=UserRole.RIDER)
    restaurant_a = create_restaurant(db_session, owner=owner_a)
    restaurant_b = create_restaurant(db_session, owner=owner_b)
    item = create_menu_item(db_session, restaurant=restaurant_a)
    order = create_order(db_session, customer=customer_a, restaurant=restaurant_a, items=[(item, 1)])

    assert client.get(f"/api/orders/{order.id}", headers=auth_headers(client, customer_a.email)).status_code == 200
    assert client.get(f"/api/orders/{order.id}", headers=auth_headers(client, customer_b.email)).status_code == 404
    assert client.get(f"/api/orders/{order.id}", headers=auth_headers(client, owner_a.email)).status_code == 200
    assert client.get(f"/api/orders/{order.id}", headers=auth_headers(client, owner_b.email)).status_code == 404
    assert client.get(f"/api/orders/{order.id}", headers=auth_headers(client, admin.email)).status_code == 200
    assert client.get(f"/api/orders/{order.id}", headers=auth_headers(client, rider.email)).status_code == 404
    assert client.get(f"/api/orders/{order.id}").status_code == 401
    assert client.get(f"/api/orders/{uuid.uuid4()}", headers=auth_headers(client, admin.email)).status_code == 404


def _status_update(client, headers, order_id, status_value, reason=None):
    payload = {"status": status_value}
    if reason is not None:
        payload["reason"] = reason
    return client.post(f"/api/orders/{order_id}/status", json=payload, headers=headers)


def test_paid_acceptance_and_ready_transitions(client, db_session) -> None:
    customer = create_user(db_session, role=UserRole.CUSTOMER)
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant = create_restaurant(db_session, owner=owner)
    item = create_menu_item(db_session, restaurant=restaurant)
    order = create_order(
        db_session, customer=customer, restaurant=restaurant, items=[(item, 1)], payment_status=PaymentStatus.SUCCEEDED
    )
    headers = auth_headers(client, owner.email)

    accepted = _status_update(client, headers, order.id, "ACCEPTED")
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "ACCEPTED"
    assert accepted.json()["accepted_at"] is not None
    assert len(accepted.json()["status_history"]) == 2
    assert accepted.json()["status_history"][1]["previous_status"] == "PLACED"
    assert accepted.json()["status_history"][1]["new_status"] == "ACCEPTED"

    ready = _status_update(client, headers, order.id, "READY")
    assert ready.status_code == 200
    assert ready.json()["status"] == "READY"
    assert ready.json()["ready_at"] is not None
    assert len(ready.json()["status_history"]) == 3
    assert db_session.scalar(select(func.count()).select_from(OrderStatusHistory).where(OrderStatusHistory.order_id == order.id)) == 3


def test_unpaid_acceptance_rejected_without_history(client, db_session) -> None:
    customer = create_user(db_session, role=UserRole.CUSTOMER)
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant = create_restaurant(db_session, owner=owner)
    item = create_menu_item(db_session, restaurant=restaurant)
    order = create_order(db_session, customer=customer, restaurant=restaurant, items=[(item, 1)])

    response = _status_update(client, auth_headers(client, owner.email), order.id, "ACCEPTED")
    assert response.status_code == 409
    assert response.json()["detail"] == "Payment not confirmed"
    assert db_session.scalar(select(func.count()).select_from(OrderStatusHistory).where(OrderStatusHistory.order_id == order.id)) == 1


def test_invalid_jump_and_terminal_transitions_rejected(client, db_session) -> None:
    customer = create_user(db_session, role=UserRole.CUSTOMER)
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant = create_restaurant(db_session, owner=owner)
    item = create_menu_item(db_session, restaurant=restaurant)
    headers = auth_headers(client, owner.email)

    placed = create_order(
        db_session, customer=customer, restaurant=restaurant, items=[(item, 1)], payment_status=PaymentStatus.SUCCEEDED
    )
    assert _status_update(client, headers, placed.id, "READY").status_code == 409
    assert _status_update(client, headers, placed.id, "DELIVERED").status_code == 409

    delivered = create_order(
        db_session, customer=customer, restaurant=restaurant, items=[(item, 1)], status=OrderStatus.DELIVERED
    )
    assert _status_update(client, headers, delivered.id, "CANCELLED", "Too late").status_code == 409
    assert _status_update(client, headers, delivered.id, "ACCEPTED").status_code == 409

    picked_up = create_order(
        db_session, customer=customer, restaurant=restaurant, items=[(item, 1)], status=OrderStatus.PICKED_UP
    )
    assert _status_update(client, headers, picked_up.id, "CANCELLED", "Too late").status_code == 409


def test_cancellation_rules_and_payment_status_preserved(client, db_session) -> None:
    customer = create_user(db_session, role=UserRole.CUSTOMER)
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    admin = create_user(db_session, role=UserRole.ADMIN)
    restaurant = create_restaurant(db_session, owner=owner)
    item = create_menu_item(db_session, restaurant=restaurant)

    paid_placed = create_order(
        db_session, customer=customer, restaurant=restaurant, items=[(item, 1)], payment_status=PaymentStatus.SUCCEEDED
    )
    missing_reason = _status_update(client, auth_headers(client, customer.email), paid_placed.id, "CANCELLED")
    assert missing_reason.status_code == 422

    cancelled = _status_update(
        client, auth_headers(client, customer.email), paid_placed.id, "CANCELLED", "Changed mind"
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "CANCELLED"
    assert cancelled.json()["payment_status"] == "SUCCEEDED"
    assert cancelled.json()["cancellation_reason"] == "Changed mind"
    assert cancelled.json()["cancelled_at"] is not None
    assert len(cancelled.json()["status_history"]) == 2
    assert cancelled.json()["status_history"][1]["reason"] == "Changed mind"

    repeated = _status_update(client, auth_headers(client, customer.email), paid_placed.id, "CANCELLED", "Again")
    assert repeated.status_code == 409
    assert "already in CANCELLED" in repeated.json()["detail"]
    assert db_session.scalar(
        select(func.count()).select_from(OrderStatusHistory).where(OrderStatusHistory.order_id == paid_placed.id)
    ) == 2

    accepted = create_order(
        db_session,
        customer=customer,
        restaurant=restaurant,
        items=[(item, 1)],
        status=OrderStatus.ACCEPTED,
        payment_status=PaymentStatus.SUCCEEDED,
    )
    assert _status_update(client, auth_headers(client, customer.email), accepted.id, "CANCELLED", "Too late").status_code == 403
    rest_cancel = _status_update(client, auth_headers(client, owner.email), accepted.id, "CANCELLED", "Kitchen closed")
    assert rest_cancel.status_code == 200
    assert rest_cancel.json()["payment_status"] == "SUCCEEDED"

    admin_order = create_order(db_session, customer=customer, restaurant=restaurant, items=[(item, 1)])
    assert _status_update(client, auth_headers(client, admin.email), admin_order.id, "CANCELLED", "Compliance").status_code == 200


def test_unauthorized_and_rider_transition_restrictions(client, db_session) -> None:
    customer = create_user(db_session, role=UserRole.CUSTOMER)
    other_customer = create_user(db_session, role=UserRole.CUSTOMER)
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    other_owner = create_user(db_session, role=UserRole.RESTAURANT)
    admin = create_user(db_session, role=UserRole.ADMIN)
    rider = create_user(db_session, role=UserRole.RIDER)
    restaurant = create_restaurant(db_session, owner=owner)
    other_restaurant = create_restaurant(db_session, owner=other_owner)
    item = create_menu_item(db_session, restaurant=restaurant)
    other_item = create_menu_item(db_session, restaurant=other_restaurant)
    paid_order = create_order(
        db_session, customer=customer, restaurant=restaurant, items=[(item, 1)], payment_status=PaymentStatus.SUCCEEDED
    )

    assert _status_update(client, {}, paid_order.id, "CANCELLED", "No auth").status_code == 401
    assert _status_update(client, auth_headers(client, other_customer.email), paid_order.id, "CANCELLED", "Not mine").status_code == 403
    assert _status_update(client, auth_headers(client, other_owner.email), paid_order.id, "ACCEPTED").status_code == 403
    assert _status_update(client, auth_headers(client, admin.email), paid_order.id, "ACCEPTED").status_code == 403
    assert _status_update(client, auth_headers(client, rider.email), paid_order.id, "ACCEPTED").status_code == 403

    other_order = create_order(
        db_session, customer=customer, restaurant=other_restaurant, items=[(other_item, 1)], payment_status=PaymentStatus.SUCCEEDED
    )
    assert _status_update(client, auth_headers(client, owner.email), other_order.id, "ACCEPTED").status_code == 403

    ready_order = create_order(
        db_session, customer=customer, restaurant=restaurant, items=[(item, 1)], status=OrderStatus.READY
    )
    blocked = _status_update(client, auth_headers(client, owner.email), ready_order.id, "PICKED_UP")
    assert blocked.status_code == 403
    assert "Rider assignment required" in blocked.json()["detail"]
    assert _status_update(client, auth_headers(client, rider.email), ready_order.id, "PICKED_UP").status_code == 403


def test_concurrent_status_transactions_cannot_corrupt_state(db_session, make_client) -> None:
    customer = create_user(db_session, role=UserRole.CUSTOMER)
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant = create_restaurant(db_session, owner=owner)
    item = create_menu_item(db_session, restaurant=restaurant)
    order = create_order(
        db_session, customer=customer, restaurant=restaurant, items=[(item, 1)], payment_status=PaymentStatus.SUCCEEDED
    )
    owner_headers = auth_headers(make_client(), owner.email)
    client_a = make_client()
    client_b = make_client()

    with ThreadPoolExecutor(max_workers=2) as pool:
        future_a = pool.submit(_status_update, client_a, owner_headers, order.id, "ACCEPTED")
        future_b = pool.submit(_status_update, client_b, owner_headers, order.id, "ACCEPTED")
        results = [future_a.result(), future_b.result()]

    assert sorted(result.status_code for result in results) == [200, 409]
    db_session.expire_all()
    final = db_session.scalar(select(Order).where(Order.id == order.id))
    assert final.status == OrderStatus.ACCEPTED
    history_count = db_session.scalar(
        select(func.count()).select_from(OrderStatusHistory).where(OrderStatusHistory.order_id == order.id)
    )
    assert history_count == 2
