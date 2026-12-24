from uuid import UUID

from fastapi import APIRouter, Depends, Header, status
from sqlalchemy.orm import Session

from app.common.constants import UserRole
from app.core.auth import get_current_active_user, require_roles
from app.core.dependencies import get_db
from app.modules.orders import service
from app.modules.orders.schemas import (
    CreateOrderRequest,
    OrderResponse,
    OrderStatusUpdateRequest,
)
from app.modules.users.models import User

router = APIRouter(prefix="/api/orders", tags=["orders"])


@router.post(
    "",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        401: {"description": "Authentication required"},
        403: {"description": "Customer role required"},
        404: {"description": "Restaurant or menu item not found"},
        409: {"description": "Restaurant closed/inactive, unavailable item, or idempotency conflict"},
        422: {"description": "Invalid request payload or missing/invalid Idempotency-Key"},
    },
)
def create_order(
    payload: CreateOrderRequest,
    idempotency_key: str = Header(
        ...,
        alias="Idempotency-Key",
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9._:-]+$",
    ),
    db: Session = Depends(get_db),
    customer: User = Depends(require_roles(UserRole.CUSTOMER)),
) -> OrderResponse:
    snapshot = service.create_order(
        db, customer=customer, idempotency_key=idempotency_key, payload=payload
    )
    return OrderResponse.model_validate(snapshot)


@router.get(
    "/{order_id}",
    response_model=OrderResponse,
    responses={
        401: {"description": "Authentication required"},
        404: {"description": "Order not found or access denied"},
    },
)
def get_order(
    order_id: UUID,
    db: Session = Depends(get_db),
    actor: User = Depends(get_current_active_user),
) -> OrderResponse:
    order = service.get_order_for_actor(db, order_id=order_id, actor=actor)
    return OrderResponse.model_validate(order)


@router.post(
    "/{order_id}/status",
    response_model=OrderResponse,
    responses={
        401: {"description": "Authentication required"},
        403: {"description": "Not authorized for this transition"},
        404: {"description": "Order not found"},
        409: {"description": "Invalid or stale state transition, payment not confirmed, or invalid cancellation"},
        422: {"description": "Invalid request payload"},
    },
)
def update_order_status(
    order_id: UUID,
    payload: OrderStatusUpdateRequest,
    db: Session = Depends(get_db),
    actor: User = Depends(get_current_active_user),
) -> OrderResponse:
    order = service.transition_order(
        db,
        order_id=order_id,
        target_status=payload.status,
        actor=actor,
        reason=payload.reason,
    )
    return OrderResponse.model_validate(order)
