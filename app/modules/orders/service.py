import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.common.constants import OrderStatus, PaymentStatus, UserRole
from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    InvalidRequestError,
    NotFoundError,
)
from app.modules.orders.models import (
    Order,
    OrderIdempotencyKey,
    OrderItem,
    OrderStatusHistory,
)
from app.modules.orders.schemas import (
    CreateOrderRequest,
    OrderItemRequest,
    OrderResponse,
)
from app.modules.orders.state_machine import (
    LIFECYCLE_TIMESTAMP_FIELDS,
    evaluate_transition,
)
from app.modules.payments.models import Payment
from app.modules.restaurants.models import MenuItem, Restaurant
from app.modules.restaurants.service import COORDINATE_QUANT, MONEY_QUANT, to_decimal_coordinate
from app.modules.tracking.notifications import notify_order_changed
from app.modules.users.models import User

CURRENCY = "USD"
DELIVERY_FEE = Decimal("2.50")
MAX_QUANTITY_PER_LINE = 20
MAX_ITEMS_PER_ORDER = 50
IDEMPOTENCY_OPERATION = "create_order"
FINGERPRINT_VERSION = 1


def normalize_order_items(items: list[OrderItemRequest]) -> list[tuple[UUID, int]]:
    if not items or len(items) > MAX_ITEMS_PER_ORDER:
        raise InvalidRequestError(f"Order must contain between 1 and {MAX_ITEMS_PER_ORDER} items")
    combined: dict[UUID, int] = {}
    for item in items:
        combined[item.menu_item_id] = combined.get(item.menu_item_id, 0) + item.quantity
    for quantity in combined.values():
        if quantity < 1 or quantity > MAX_QUANTITY_PER_LINE:
            raise InvalidRequestError(f"Combined quantity per menu item must be between 1 and {MAX_QUANTITY_PER_LINE}")
    return [(item_id, combined[item_id]) for item_id in sorted(combined, key=str)]


def build_request_fingerprint(
    *,
    customer_id: UUID,
    restaurant_id: UUID,
    normalized_items: list[tuple[UUID, int]],
    delivery_address: str,
    delivery_latitude: float,
    delivery_longitude: float,
) -> str:
    canonical = {
        "version": FINGERPRINT_VERSION,
        "operation": IDEMPOTENCY_OPERATION,
        "customer_id": str(customer_id),
        "restaurant_id": str(restaurant_id),
        "items": [{"menu_item_id": str(item_id), "quantity": quantity} for item_id, quantity in normalized_items],
        "delivery_address": delivery_address.strip(),
        "delivery_latitude": str(Decimal(str(delivery_latitude)).quantize(COORDINATE_QUANT)),
        "delivery_longitude": str(Decimal(str(delivery_longitude)).quantize(COORDINATE_QUANT)),
        "currency": CURRENCY,
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def create_order(
    db: Session,
    *,
    customer: User,
    idempotency_key: str,
    payload: CreateOrderRequest,
) -> dict:
    normalized_items = normalize_order_items(payload.items)
    fingerprint = build_request_fingerprint(
        customer_id=customer.id,
        restaurant_id=payload.restaurant_id,
        normalized_items=normalized_items,
        delivery_address=payload.delivery_address,
        delivery_latitude=payload.delivery_latitude,
        delivery_longitude=payload.delivery_longitude,
    )

    def _find_idempotency() -> OrderIdempotencyKey | None:
        return db.scalar(
            select(OrderIdempotencyKey).where(
                OrderIdempotencyKey.customer_id == customer.id,
                OrderIdempotencyKey.key == idempotency_key,
                OrderIdempotencyKey.operation == IDEMPOTENCY_OPERATION,
            )
        )

    try:
        existing = _find_idempotency()
        if existing is not None:
            if existing.request_fingerprint != fingerprint:
                raise ConflictError("Idempotency key reused with a different request")
            return existing.response_snapshot

        restaurant = db.scalar(
            select(Restaurant).where(Restaurant.id == payload.restaurant_id).with_for_update()
        )
        if restaurant is None:
            raise NotFoundError("Restaurant not found")
        if not restaurant.is_active:
            raise ConflictError("Restaurant inactive")
        if not restaurant.is_open:
            raise ConflictError("Restaurant closed")

        requested_ids = [item_id for item_id, _ in normalized_items]
        menu_items = list(
            db.scalars(
                select(MenuItem)
                .where(MenuItem.id.in_(requested_ids))
                .order_by(MenuItem.id)
                .with_for_update()
            )
        )
        menu_by_id = {item.id: item for item in menu_items}
        if len(menu_by_id) != len(requested_ids):
            raise NotFoundError("Menu item not found")
        for item_id in requested_ids:
            menu_item = menu_by_id[item_id]
            if menu_item.restaurant_id != restaurant.id:
                raise ConflictError("Menu item belongs to another restaurant")
            if not menu_item.is_active or not menu_item.is_available:
                raise ConflictError("Menu item unavailable")

        order_items: list[OrderItem] = []
        subtotal = Decimal("0.00")
        for item_id, quantity in normalized_items:
            menu_item = menu_by_id[item_id]
            unit_price = Decimal(str(menu_item.price)).quantize(MONEY_QUANT)
            line_total = (unit_price * quantity).quantize(MONEY_QUANT)
            subtotal += line_total
            order_items.append(
                OrderItem(
                    menu_item_id=item_id,
                    item_name=menu_item.name,
                    unit_price=unit_price,
                    quantity=quantity,
                    line_total=line_total,
                )
            )
        total = (subtotal + DELIVERY_FEE).quantize(MONEY_QUANT)

        order = Order(
            customer_id=customer.id,
            restaurant_id=restaurant.id,
            status=OrderStatus.PLACED,
            payment_status=PaymentStatus.PENDING,
            subtotal=subtotal,
            delivery_fee=DELIVERY_FEE,
            total=total,
            currency=CURRENCY,
            delivery_address=payload.delivery_address.strip(),
            delivery_latitude=to_decimal_coordinate(payload.delivery_latitude, axis="latitude"),
            delivery_longitude=to_decimal_coordinate(payload.delivery_longitude, axis="longitude"),
        )
        for item in order_items:
            item.order = order
        history = OrderStatusHistory(
            previous_status=None,
            new_status=OrderStatus.PLACED,
            changed_by_user_id=customer.id,
            reason=None,
        )
        history.order = order

        db.add(order)
        db.flush()

        response = OrderResponse.model_validate(order)
        snapshot = response.model_dump(mode="json")

        db.add(
            OrderIdempotencyKey(
                customer_id=customer.id,
                key=idempotency_key,
                operation=IDEMPOTENCY_OPERATION,
                request_fingerprint=fingerprint,
                order_id=order.id,
                response_snapshot=snapshot,
            )
        )
        db.commit()
        return snapshot
    except IntegrityError:
        db.rollback()
        existing = _find_idempotency()
        if existing is not None:
            if existing.request_fingerprint != fingerprint:
                raise ConflictError("Idempotency key reused with a different request") from None
            return existing.response_snapshot
        raise ConflictError("Order creation conflict") from None
    except Exception:
        db.rollback()
        raise


def get_order_for_actor(db: Session, *, order_id: UUID, actor: User) -> Order:
    from app.modules.dispatch.models import OrderAssignment
    from app.modules.riders.models import Rider

    order = db.scalar(
        select(Order)
        .where(Order.id == order_id)
        .options(selectinload(Order.items), selectinload(Order.status_history))
    )
    if order is None:
        raise NotFoundError("Order not found")

    if actor.role == UserRole.ADMIN:
        return order
    if actor.role == UserRole.RIDER:
        assignment_id = db.scalar(select(OrderAssignment.id).join(Rider).where(
            OrderAssignment.order_id == order_id, Rider.user_id == actor.id,
            OrderAssignment.status.in_(("ACTIVE", "PICKED_UP", "COMPLETED")),
        ).limit(1))
        if assignment_id is not None:
            return order
    if actor.role == UserRole.CUSTOMER and order.customer_id == actor.id:
        return order
    if actor.role == UserRole.RESTAURANT:
        restaurant = db.scalar(select(Restaurant).where(Restaurant.owner_id == actor.id))
        if restaurant is not None and restaurant.id == order.restaurant_id:
            return order
    raise NotFoundError("Order not found")


def transition_order(
    db: Session,
    *,
    order_id: UUID,
    target_status: OrderStatus,
    actor: User,
    reason: str | None = None,
) -> Order:
    from app.modules.dispatch import service as dispatch

    try:
        order = db.scalar(
            select(Order)
            .where(Order.id == order_id)
            .options(selectinload(Order.items), selectinload(Order.status_history))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if order is None:
            if actor.role == UserRole.RIDER:
                raise ForbiddenError("Rider transitions require dispatch assignment")
            raise NotFoundError("Order not found")

        assignment = None
        assigned_rider_id = None
        transition_actor_id = actor.id
        if actor.role == UserRole.RIDER:
            assignment = dispatch.current_assignment(db, order.id, lock=True)
            if assignment is None:
                raise ForbiddenError("Rider transitions require dispatch assignment")
            rider, user = dispatch.lock_rider_account(db, assignment.rider_id)
            if user is None or not user.is_active or user.role != UserRole.RIDER or user.id != actor.id or not rider.is_active:
                raise ForbiddenError("Rider transitions require dispatch assignment")
            assigned_rider_id = assignment.rider_id
            transition_actor_id = rider.id
        if actor.role == UserRole.CUSTOMER and order.customer_id != actor.id:
            raise ForbiddenError("Not authorized to modify this order")
        restaurant = None
        if actor.role == UserRole.RESTAURANT:
            restaurant = db.scalar(select(Restaurant).where(Restaurant.owner_id == actor.id))
            if restaurant is None or restaurant.id != order.restaurant_id:
                raise ForbiddenError("Not authorized to modify this order")

        is_order_customer = actor.role == UserRole.CUSTOMER and order.customer_id == actor.id
        is_order_restaurant = restaurant is not None and restaurant.id == order.restaurant_id
        ok, code, detail = evaluate_transition(
            current=order.status,
            target=target_status,
            actor_role=actor.role,
            is_order_customer=is_order_customer,
            is_order_restaurant=is_order_restaurant,
            payment_status=order.payment_status,
            assigned_rider_id=assigned_rider_id,
            actor_id=transition_actor_id,
            reason=reason,
        )
        if not ok:
            if code == "FORBIDDEN":
                raise ForbiddenError(detail)
            raise ConflictError(detail)

        previous_status = order.status
        now = datetime.now(timezone.utc)
        order.status = target_status
        timestamp_field = LIFECYCLE_TIMESTAMP_FIELDS.get(target_status)
        if timestamp_field is not None:
            setattr(order, timestamp_field, now)
        if target_status == OrderStatus.READY:
            dispatch.request_dispatch(db, order)
        if target_status == OrderStatus.CANCELLED:
            dispatch.cancel_dispatch(db, order.id)
        if assignment and target_status == OrderStatus.PICKED_UP:
            if assignment.status != "ACTIVE":
                raise ConflictError("Assignment is not awaiting pickup")
            assignment.status, assignment.picked_up_at = "PICKED_UP", now
        if assignment and target_status == OrderStatus.DELIVERED:
            if assignment.status != "PICKED_UP":
                raise ConflictError("Assignment has not been picked up")
            assignment.status, assignment.completed_at = "COMPLETED", now
        if target_status == OrderStatus.CANCELLED and reason is not None:
            order.cancellation_reason = reason.strip()
        if target_status == OrderStatus.CANCELLED and order.payment_status == PaymentStatus.SUCCEEDED:
            payment = db.scalar(
                select(Payment).where(Payment.order_id == order.id).with_for_update()
            )
            if payment is not None:
                payment.refund_required = True
        history = OrderStatusHistory(
            order=order,
            previous_status=previous_status,
            new_status=target_status,
            changed_by_user_id=actor.id,
            reason=reason.strip() if reason is not None else None,
        )
        db.add(history)
        db.commit()
        notify_order_changed(order_id)
        db.refresh(order)
        return order
    except Exception:
        db.rollback()
        raise
