import uuid

import pytest

from app.common.constants import OrderStatus, PaymentStatus, UserRole
from app.modules.orders.state_machine import (
    ALLOWED_TRANSITIONS,
    RIDER_ONLY_TRANSITIONS,
    can_transition,
    evaluate_transition,
    is_rider_transition,
    is_rider_transition_allowed,
)


def _evaluate(
    *,
    current: OrderStatus,
    target: OrderStatus,
    role: UserRole = UserRole.RESTAURANT,
    customer: bool = False,
    restaurant: bool = True,
    payment: PaymentStatus = PaymentStatus.SUCCEEDED,
    reason: str | None = None,
    rider_id: uuid.UUID | None = None,
    actor_id: uuid.UUID | None = None,
) -> tuple[bool, str, str]:
    return evaluate_transition(
        current=current,
        target=target,
        actor_role=role,
        is_order_customer=customer,
        is_order_restaurant=restaurant,
        payment_status=payment,
        assigned_rider_id=rider_id,
        actor_id=actor_id,
        reason=reason,
    )


def test_transition_table_matches_required_rules() -> None:
    assert ALLOWED_TRANSITIONS == {
        OrderStatus.PLACED: frozenset({OrderStatus.ACCEPTED, OrderStatus.CANCELLED}),
        OrderStatus.ACCEPTED: frozenset({OrderStatus.READY, OrderStatus.CANCELLED}),
        OrderStatus.READY: frozenset({OrderStatus.PICKED_UP}),
        OrderStatus.PICKED_UP: frozenset({OrderStatus.DELIVERED}),
        OrderStatus.DELIVERED: frozenset(),
        OrderStatus.CANCELLED: frozenset(),
    }
    assert can_transition(OrderStatus.PLACED, OrderStatus.ACCEPTED)
    assert not can_transition(OrderStatus.PLACED, OrderStatus.READY)
    assert not can_transition(OrderStatus.PICKED_UP, OrderStatus.CANCELLED)
    assert not can_transition(OrderStatus.DELIVERED, OrderStatus.CANCELLED)
    assert not can_transition(OrderStatus.CANCELLED, OrderStatus.ACCEPTED)


@pytest.mark.parametrize(
    ("current", "target"),
    sorted(RIDER_ONLY_TRANSITIONS),
)
def test_rider_transition_structural_rules(current: OrderStatus, target: OrderStatus) -> None:
    assert is_rider_transition(current, target)
    rider_id = uuid.uuid4()
    assert is_rider_transition_allowed(
        current=current,
        target=target,
        actor_role=UserRole.RIDER,
        actor_id=rider_id,
        assigned_rider_id=rider_id,
    )
    assert not is_rider_transition_allowed(
        current=current,
        target=target,
        actor_role=UserRole.RIDER,
        actor_id=rider_id,
        assigned_rider_id=uuid.uuid4(),
    )
    assert not is_rider_transition_allowed(
        current=current,
        target=target,
        actor_role=UserRole.ADMIN,
        actor_id=rider_id,
        assigned_rider_id=rider_id,
    )


def test_placed_to_accepted_requires_paid_order_and_owning_restaurant() -> None:
    ok, code, _ = _evaluate(current=OrderStatus.PLACED, target=OrderStatus.ACCEPTED)
    assert (ok, code) == (True, "OK")

    ok, code, detail = _evaluate(
        current=OrderStatus.PLACED, target=OrderStatus.ACCEPTED, payment=PaymentStatus.PENDING
    )
    assert (ok, code) == (False, "PAYMENT_NOT_CONFIRMED")
    assert "Payment not confirmed" in detail

    ok, code, _ = _evaluate(current=OrderStatus.PLACED, target=OrderStatus.ACCEPTED, restaurant=False, role=UserRole.ADMIN)
    assert (ok, code) == (False, "FORBIDDEN")


def test_accepted_to_ready_requires_owning_restaurant() -> None:
    assert _evaluate(current=OrderStatus.ACCEPTED, target=OrderStatus.READY)[0] is True
    assert _evaluate(current=OrderStatus.ACCEPTED, target=OrderStatus.READY, restaurant=False, role=UserRole.ADMIN)[1] == "FORBIDDEN"


def test_cancellation_policy() -> None:
    assert _evaluate(current=OrderStatus.PLACED, target=OrderStatus.CANCELLED, customer=True, restaurant=False, role=UserRole.CUSTOMER, reason="Changed mind")[0] is True
    assert _evaluate(current=OrderStatus.PLACED, target=OrderStatus.CANCELLED, customer=False, restaurant=True, reason="Out of stock")[0] is True
    assert _evaluate(current=OrderStatus.PLACED, target=OrderStatus.CANCELLED, customer=False, restaurant=False, role=UserRole.ADMIN, reason="Fraud")[0] is True
    assert _evaluate(current=OrderStatus.PLACED, target=OrderStatus.CANCELLED, customer=False, restaurant=False, role=UserRole.ADMIN)[1] == "REASON_REQUIRED"
    assert _evaluate(current=OrderStatus.ACCEPTED, target=OrderStatus.CANCELLED, customer=True, restaurant=False, role=UserRole.CUSTOMER, reason="Changed mind")[1] == "FORBIDDEN"
    assert _evaluate(current=OrderStatus.ACCEPTED, target=OrderStatus.CANCELLED, restaurant=True, reason="Kitchen closed")[0] is True
    assert _evaluate(current=OrderStatus.ACCEPTED, target=OrderStatus.CANCELLED, restaurant=False, role=UserRole.ADMIN, reason="Compliance")[0] is True
    assert _evaluate(current=OrderStatus.PICKED_UP, target=OrderStatus.CANCELLED, restaurant=False, role=UserRole.ADMIN, reason="Late")[1] == "CONFLICT"


def test_rider_role_never_allowed_on_public_transitions() -> None:
    ok, code, _ = _evaluate(
        current=OrderStatus.READY,
        target=OrderStatus.PICKED_UP,
        role=UserRole.RIDER,
        rider_id=uuid.uuid4(),
        actor_id=uuid.uuid4(),
    )
    assert (ok, code) == (False, "FORBIDDEN")


def test_repeated_same_state_returns_conflict() -> None:
    ok, code, detail = _evaluate(current=OrderStatus.ACCEPTED, target=OrderStatus.ACCEPTED)
    assert (ok, code) == (False, "CONFLICT")
    assert "already in ACCEPTED" in detail
