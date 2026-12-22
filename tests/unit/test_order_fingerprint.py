import uuid

import pytest

from app.core.exceptions import InvalidRequestError
from app.modules.orders.schemas import OrderItemRequest
from app.modules.orders.service import build_request_fingerprint, normalize_order_items


def test_normalize_order_items_combines_duplicates_and_sorts() -> None:
    id_a = uuid.uuid4()
    id_b = uuid.uuid4()
    items = normalize_order_items(
        [
            OrderItemRequest(menu_item_id=id_b, quantity=1),
            OrderItemRequest(menu_item_id=id_a, quantity=2),
            OrderItemRequest(menu_item_id=id_b, quantity=3),
        ]
    )
    assert items == sorted([(id_a, 2), (id_b, 4)], key=lambda pair: str(pair[0]))


def test_normalize_order_items_rejects_excessive_combined_quantity() -> None:
    item_id = uuid.uuid4()
    with pytest.raises(InvalidRequestError):
        normalize_order_items(
            [
                OrderItemRequest(menu_item_id=item_id, quantity=15),
                OrderItemRequest(menu_item_id=item_id, quantity=10),
            ]
        )


def test_fingerprint_ignores_item_ordering_duplicates_and_coordinate_format() -> None:
    customer_id = uuid.uuid4()
    restaurant_id = uuid.uuid4()
    item_a = uuid.uuid4()
    item_b = uuid.uuid4()
    first = build_request_fingerprint(
        customer_id=customer_id,
        restaurant_id=restaurant_id,
        normalized_items=normalize_order_items(
            [
                OrderItemRequest(menu_item_id=item_a, quantity=1),
                OrderItemRequest(menu_item_id=item_b, quantity=2),
                OrderItemRequest(menu_item_id=item_a, quantity=1),
            ]
        ),
        delivery_address="  Example Street  ",
        delivery_latitude=11.0168,
        delivery_longitude=76.9558,
    )
    second = build_request_fingerprint(
        customer_id=customer_id,
        restaurant_id=restaurant_id,
        normalized_items=normalize_order_items(
            [
                OrderItemRequest(menu_item_id=item_b, quantity=2),
                OrderItemRequest(menu_item_id=item_a, quantity=2),
            ]
        ),
        delivery_address="Example Street",
        delivery_latitude=11.016800,
        delivery_longitude=76.955800,
    )
    assert first == second
    assert len(first) == 64

    different = build_request_fingerprint(
        customer_id=customer_id,
        restaurant_id=restaurant_id,
        normalized_items=[(item_a, 2), (item_b, 3)],
        delivery_address="Example Street",
        delivery_latitude=11.0168,
        delivery_longitude=76.9558,
    )
    assert different != first
