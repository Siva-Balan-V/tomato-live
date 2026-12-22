from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from sqlalchemy import event, func, select

from app.common.constants import UserRole
from app.modules.orders.models import Order, OrderIdempotencyKey, OrderItem, OrderStatusHistory
from tests.integration.helpers import auth_headers, create_menu_item, create_restaurant, create_user


def _setup(db_session):
    customer = create_user(db_session, role=UserRole.CUSTOMER)
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant = create_restaurant(db_session, owner=owner)
    item = create_menu_item(db_session, restaurant=restaurant, price=Decimal("10.00"))
    return customer, owner, restaurant, item


def _payload(restaurant, item, quantity=2, **overrides):
    payload = {
        "restaurant_id": str(restaurant.id),
        "items": [{"menu_item_id": str(item.id), "quantity": quantity}],
        "delivery_address": "Idempotent Street 3",
        "delivery_latitude": 11.0168,
        "delivery_longitude": 76.9558,
    }
    payload.update(overrides)
    return payload


def _post(client, headers, payload, key="shared-key-123456"):
    return client.post("/api/orders", json=payload, headers={**headers, "Idempotency-Key": key})


def test_same_key_same_payload_replays_original_result(client, db_session) -> None:
    customer, _, restaurant, item = _setup(db_session)
    headers = auth_headers(client, customer.email)
    payload = _payload(restaurant, item)

    first = _post(client, headers, payload)
    second = _post(client, headers, payload)
    assert first.status_code == 201
    assert second.status_code == 201
    assert second.json() == first.json()
    assert db_session.scalar(select(func.count()).select_from(Order)) == 1
    assert db_session.scalar(select(func.count()).select_from(OrderItem)) == 1
    assert db_session.scalar(select(func.count()).select_from(OrderStatusHistory)) == 1


def test_same_key_different_payload_returns_conflict(client, db_session) -> None:
    customer, _, restaurant, item = _setup(db_session)
    headers = auth_headers(client, customer.email)
    first = _post(client, headers, _payload(restaurant, item, 2))
    assert first.status_code == 201

    conflict = _post(client, headers, _payload(restaurant, item, 3))
    assert conflict.status_code == 409
    assert conflict.json()["detail"] == "Idempotency key reused with a different request"
    assert db_session.scalar(select(func.count()).select_from(Order)) == 1


def test_different_customers_can_use_same_key(client, db_session) -> None:
    customer_a, _, restaurant, item = _setup(db_session)
    customer_b = create_user(db_session, role=UserRole.CUSTOMER)
    payload = _payload(restaurant, item)

    first = _post(client, auth_headers(client, customer_a.email), payload)
    second = _post(client, auth_headers(client, customer_b.email), payload)
    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["id"] != second.json()["id"]
    assert db_session.scalar(select(func.count()).select_from(Order)) == 2


def test_equivalent_normalized_requests_replay_same_order(client, db_session) -> None:
    customer, _, restaurant, item = _setup(db_session)
    second_item = create_menu_item(db_session, restaurant=restaurant, name="Salad")
    headers = auth_headers(client, customer.email)

    first = _post(
        client,
        headers,
        _payload(
            restaurant,
            item,
            1,
            items=[
                {"menu_item_id": str(item.id), "quantity": 1},
                {"menu_item_id": str(second_item.id), "quantity": 2},
                {"menu_item_id": str(item.id), "quantity": 1},
            ],
        ),
    )
    assert first.status_code == 201

    replay = _post(
        client,
        headers,
        _payload(
            restaurant,
            item,
            1,
            items=[
                {"menu_item_id": str(second_item.id), "quantity": 2},
                {"menu_item_id": str(item.id), "quantity": 2},
            ],
            delivery_address="  Idempotent Street 3  ",
            delivery_latitude=11.016800,
            delivery_longitude=76.955800,
        ),
    )
    assert replay.status_code == 201
    assert replay.json() == first.json()
    assert db_session.scalar(select(func.count()).select_from(Order)) == 1
    assert db_session.scalar(select(func.count()).select_from(OrderItem)) == 2


def test_replay_after_menu_price_change_returns_original_result(client, db_session) -> None:
    customer, owner, restaurant, item = _setup(db_session)
    headers = auth_headers(client, customer.email)
    payload = _payload(restaurant, item, 2)

    first = _post(client, headers, payload)
    assert first.status_code == 201

    client.patch(
        f"/api/restaurants/{restaurant.id}/menu/{item.id}",
        json={"price": "99.99"},
        headers=auth_headers(client, owner.email),
    )
    replay = _post(client, headers, payload)
    assert replay.status_code == 201
    assert replay.json() == first.json()
    assert replay.json()["total"] == 22.5


def test_concurrent_identical_requests_create_exactly_one_order(db_session, make_client) -> None:
    customer, _, restaurant, item = _setup(db_session)
    headers = auth_headers(make_client(), customer.email)
    payload = _payload(restaurant, item, 2)
    client_a = make_client()
    client_b = make_client()

    with ThreadPoolExecutor(max_workers=2) as pool:
        future_a = pool.submit(_post, client_a, headers, payload)
        future_b = pool.submit(_post, client_b, headers, payload)
        results = [future_a.result(), future_b.result()]

    assert sorted(r.status_code for r in results) == [201, 201]
    assert results[0].json()["id"] == results[1].json()["id"]
    assert db_session.scalar(select(func.count()).select_from(Order)) == 1
    assert db_session.scalar(select(func.count()).select_from(OrderItem)) == 1
    assert db_session.scalar(select(func.count()).select_from(OrderStatusHistory)) == 1
    assert db_session.scalar(select(func.count()).select_from(OrderIdempotencyKey)) == 1


def test_concurrent_conflicting_requests_do_not_create_multiple_orders(db_session, make_client) -> None:
    customer, _, restaurant, item = _setup(db_session)
    headers = auth_headers(make_client(), customer.email)
    client_a = make_client()
    client_b = make_client()

    with ThreadPoolExecutor(max_workers=2) as pool:
        future_a = pool.submit(_post, client_a, headers, _payload(restaurant, item, 1), "race-key-12345")
        future_b = pool.submit(_post, client_b, headers, _payload(restaurant, item, 2), "race-key-12345")
        results = [future_a.result(), future_b.result()]

    assert sorted(r.status_code for r in results) == [201, 409]
    assert db_session.scalar(select(func.count()).select_from(Order)) == 1
    assert db_session.scalar(select(func.count()).select_from(OrderItem)) == 1
    assert db_session.scalar(select(func.count()).select_from(OrderStatusHistory)) == 1
    assert db_session.scalar(select(func.count()).select_from(OrderIdempotencyKey)) == 1


def test_transaction_failure_rolls_back_all_records_and_retry_succeeds(client, db_session) -> None:
    customer, _, restaurant, item = _setup(db_session)
    headers = auth_headers(client, customer.email)
    payload = _payload(restaurant, item, 2)

    engine = db_session.get_bind()
    state = {"fail": True}

    def fail_once(conn, cursor, statement, parameters, context, executemany):
        if state["fail"] and statement.lstrip().upper().startswith("INSERT INTO ORDER_ITEMS"):
            state["fail"] = False
            raise RuntimeError("simulated transaction failure")

    event.listen(engine, "before_cursor_execute", fail_once)
    try:
        with pytest.raises(RuntimeError, match="simulated transaction failure"):
            _post(client, headers, payload, key="rollback-key-1")
    finally:
        event.remove(engine, "before_cursor_execute", fail_once)

    assert db_session.scalar(select(func.count()).select_from(Order)) == 0
    assert db_session.scalar(select(func.count()).select_from(OrderItem)) == 0
    assert db_session.scalar(select(func.count()).select_from(OrderStatusHistory)) == 0
    assert db_session.scalar(select(func.count()).select_from(OrderIdempotencyKey)) == 0

    retry = _post(client, headers, payload, key="rollback-key-1")
    assert retry.status_code == 201, retry.text
    assert db_session.scalar(select(func.count()).select_from(Order)) == 1
