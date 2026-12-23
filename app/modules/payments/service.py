import logging
import time
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.common.constants import OrderStatus, PaymentStatus
from app.core.config import settings
from app.core.exceptions import (
    AppError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.modules.orders.models import Order
from app.modules.payments.models import (
    EVENT_STATUS_DUPLICATE_CONFIRMATION,
    EVENT_STATUS_PROCESSED,
    EVENT_SUCCEEDED,
    PROVIDER_MOCK,
    Payment,
    PaymentWebhookEvent,
)
from app.modules.payments.schemas import (
    MONEY_QUANT,
    WebhookAckResponse,
    compute_event_fingerprint,
    parse_webhook_payload,
)
from app.modules.payments.signature import get_webhook_secret, verify_webhook_signature
from app.modules.tracking.notifications import notify_order_changed

logger = logging.getLogger(__name__)


def _before_commit_hook() -> None:
    pass


def _lookup_event(db: Session, provider_event_id: str) -> PaymentWebhookEvent | None:
    return db.scalar(
        select(PaymentWebhookEvent).where(
            PaymentWebhookEvent.provider == PROVIDER_MOCK,
            PaymentWebhookEvent.provider_event_id == provider_event_id,
        )
    )


def process_webhook_event(
    db: Session,
    *,
    raw_body: bytes,
    signature_header: str | None,
    tolerance_seconds: int | None = None,
) -> WebhookAckResponse:
    started = time.monotonic()
    secret = get_webhook_secret()
    tolerance = (
        tolerance_seconds
        if tolerance_seconds is not None
        else settings.payment_webhook_tolerance_seconds
    )
    verify_webhook_signature(raw_body, signature_header, secret=secret, tolerance_seconds=tolerance)

    payload = parse_webhook_payload(raw_body)
    if payload.type != EVENT_SUCCEEDED:
        raise InvalidRequestError("Unsupported webhook event type")

    amount = payload.data.amount
    order_id: UUID = payload.data.order_id
    event_id = payload.id
    fingerprint = compute_event_fingerprint(event_type=payload.type, order_id=order_id, amount=amount)

    try:
        existing_event = _lookup_event(db, event_id)
        if existing_event is not None:
            if existing_event.payload_fingerprint != fingerprint:
                raise ConflictError("Webhook event ID reused with a different payload")
            return WebhookAckResponse(status="already_processed")

        order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
        if order is None:
            raise NotFoundError("Order not found")

        authoritative_amount = Decimal(order.total).quantize(MONEY_QUANT)
        if amount != authoritative_amount:
            raise ConflictError("Payment amount does not match order total")

        payment = db.scalar(
            select(Payment).where(Payment.order_id == order.id).with_for_update()
        )
        now = datetime.now(timezone.utc)
        is_cancelled = order.status == OrderStatus.CANCELLED
        tracking_changed = payment is None

        if payment is not None:
            if payment.status != PaymentStatus.SUCCEEDED or payment.amount != authoritative_amount:
                raise ConflictError("Existing payment record conflicts with confirmed amount")
            if is_cancelled and not payment.refund_required:
                payment.refund_required = True
                tracking_changed = True
            processing_status = EVENT_STATUS_DUPLICATE_CONFIRMATION
            outcome_detail = (
                "cancelled_order_duplicate_confirmation"
                if is_cancelled
                else "duplicate_confirmation_for_paid_order"
            )
        else:
            payment = Payment(
                order_id=order.id,
                provider=PROVIDER_MOCK,
                amount=authoritative_amount,
                currency=order.currency,
                status=PaymentStatus.SUCCEEDED,
                provider_event_id=event_id,
                paid_at=now,
                refund_required=is_cancelled,
            )
            db.add(payment)
            db.flush()
            order.payment_status = PaymentStatus.SUCCEEDED
            processing_status = EVENT_STATUS_PROCESSED
            outcome_detail = "cancelled_order_payment_recorded" if is_cancelled else None

        db.add(
            PaymentWebhookEvent(
                provider=PROVIDER_MOCK,
                provider_event_id=event_id,
                event_type=payload.type,
                order_id=order.id,
                payload_fingerprint=fingerprint,
                processing_status=processing_status,
                payment_id=payment.id,
                outcome_detail=outcome_detail,
                processed_at=now,
            )
        )
        _before_commit_hook()
        db.commit()
    except IntegrityError:
        db.rollback()
        existing_event = _lookup_event(db, event_id)
        if existing_event is not None:
            if existing_event.payload_fingerprint != fingerprint:
                raise ConflictError("Webhook event ID reused with a different payload") from None
            return WebhookAckResponse(status="already_processed")
        raise ServiceUnavailableError("Payment webhook could not be committed; retry") from None
    except AppError:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        logger.exception(
            "payment_webhook_processing_failed",
            extra={"event_id": event_id, "order_id": str(order_id)},
        )
        raise ServiceUnavailableError("Payment webhook processing failed; retry") from None

    if tracking_changed:
        notify_order_changed(order_id)

    logger.info(
        "payment_webhook_processed",
        extra={
            "event_id": event_id,
            "order_id": str(order_id),
            "processing_status": processing_status,
            "duration_ms": round((time.monotonic() - started) * 1000, 2),
        },
    )
    return WebhookAckResponse(
        status="processed" if processing_status == EVENT_STATUS_PROCESSED else "duplicate_confirmation"
    )
