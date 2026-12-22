from decimal import Decimal

from sqlalchemy import event

from app.common.constants import UserRole
from tests.integration.helpers import auth_headers, create_menu_item, create_restaurant, create_user


def _count_statements(engine, action):
    statements = []

    def track(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", track)
    try:
        result = action()
    finally:
        event.remove(engine, "before_cursor_execute", track)
    return result, len(statements)


def test_order_creation_and_retrieval_query_counts_bounded(client, db_session) -> None:
    customer = create_user(db_session, role=UserRole.CUSTOMER)
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant = create_restaurant(db_session, owner=owner)
    items = [create_menu_item(db_session, restaurant=restaurant, name=f"Item {i}", price=Decimal("5.00")) for i in range(3)]
    headers = auth_headers(client, customer.email)
    payload = {
        "restaurant_id": str(restaurant.id),
        "items": [{"menu_item_id": str(item.id), "quantity": 2} for item in items],
        "delivery_address": "Query Budget Street",
        "delivery_latitude": 11.0168,
        "delivery_longitude": 76.9558,
    }

    create_response, create_queries = _count_statements(
        db_session.get_bind(),
        lambda: client.post("/api/orders", json=payload, headers={**headers, "Idempotency-Key": "query-budget-key"}),
    )
    assert create_response.status_code == 201
    assert create_queries <= 15

    order_id = create_response.json()["id"]
    get_response, get_queries = _count_statements(
        db_session.get_bind(), lambda: client.get(f"/api/orders/{order_id}", headers=headers)
    )
    assert get_response.status_code == 200
    assert get_queries <= 6
