from uuid import UUID

from app.common.constants import OrderStatus, PaymentStatus, UserRole

ALLOWED_TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    OrderStatus.PLACED: frozenset({OrderStatus.ACCEPTED, OrderStatus.CANCELLED}),
    OrderStatus.ACCEPTED: frozenset({OrderStatus.READY, OrderStatus.CANCELLED}),
    OrderStatus.READY: frozenset({OrderStatus.PICKED_UP}),
    OrderStatus.PICKED_UP: frozenset({OrderStatus.DELIVERED}),
    OrderStatus.DELIVERED: frozenset(),
    OrderStatus.CANCELLED: frozenset(),
}

RIDER_ONLY_TRANSITIONS: frozenset[tuple[OrderStatus, OrderStatus]] = frozenset(
    {(OrderStatus.READY, OrderStatus.PICKED_UP), (OrderStatus.PICKED_UP, OrderStatus.DELIVERED)}
)

LIFECYCLE_TIMESTAMP_FIELDS: dict[OrderStatus, str] = {
    OrderStatus.ACCEPTED: "accepted_at",
    OrderStatus.READY: "ready_at",
    OrderStatus.PICKED_UP: "picked_up_at",
    OrderStatus.DELIVERED: "delivered_at",
    OrderStatus.CANCELLED: "cancelled_at",
}


def can_transition(current: OrderStatus, target: OrderStatus) -> bool:
    return target in ALLOWED_TRANSITIONS[current]


def is_rider_transition(current: OrderStatus, target: OrderStatus) -> bool:
    return (current, target) in RIDER_ONLY_TRANSITIONS


def is_rider_transition_allowed(
    *,
    current: OrderStatus,
    target: OrderStatus,
    actor_role: UserRole,
    actor_id: UUID | None,
    assigned_rider_id: UUID | None,
) -> bool:
    return (
        is_rider_transition(current, target)
        and actor_role == UserRole.RIDER
        and actor_id is not None
        and assigned_rider_id == actor_id
    )


def evaluate_transition(
    *,
    current: OrderStatus,
    target: OrderStatus,
    actor_role: UserRole,
    is_order_customer: bool,
    is_order_restaurant: bool,
    payment_status: PaymentStatus,
    assigned_rider_id: UUID | None,
    actor_id: UUID | None,
    reason: str | None = None,
) -> tuple[bool, str, str]:
    if actor_role == UserRole.RIDER and (assigned_rider_id is None or assigned_rider_id != actor_id):
        return False, "FORBIDDEN", "Rider transitions require dispatch assignment"
    if current == target:
        return False, "CONFLICT", f"Order already in {current.value} status"
    if not can_transition(current, target):
        return False, "CONFLICT", "Invalid status transition"

    if target == OrderStatus.ACCEPTED:
        if not is_order_restaurant:
            return False, "FORBIDDEN", "Only the owning restaurant may accept orders"
        if payment_status != PaymentStatus.SUCCEEDED:
            return False, "PAYMENT_NOT_CONFIRMED", "Payment not confirmed"
        return True, "OK", ""

    if target == OrderStatus.READY:
        if not is_order_restaurant:
            return False, "FORBIDDEN", "Only the owning restaurant may mark orders ready"
        if payment_status != PaymentStatus.SUCCEEDED:
            return False, "PAYMENT_NOT_CONFIRMED", "Payment not confirmed"
        return True, "OK", ""

    if target == OrderStatus.CANCELLED:
        placed_actors = is_order_customer or is_order_restaurant or actor_role == UserRole.ADMIN
        accepted_actors = is_order_restaurant or actor_role == UserRole.ADMIN
        allowed = (current == OrderStatus.PLACED and placed_actors) or (
            current == OrderStatus.ACCEPTED and accepted_actors
        )
        if not allowed:
            return False, "FORBIDDEN", "Not authorized to cancel this order"
        if not reason or not reason.strip():
            return False, "REASON_REQUIRED", "Cancellation reason is required"
        return True, "OK", ""

    if is_rider_transition(current, target):
        if not is_rider_transition_allowed(
            current=current,
            target=target,
            actor_role=actor_role,
            actor_id=actor_id,
            assigned_rider_id=assigned_rider_id,
        ):
            return False, "FORBIDDEN", "Rider assignment required"
        return True, "OK", ""

    return False, "CONFLICT", "Invalid status transition"
