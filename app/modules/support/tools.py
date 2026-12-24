from copy import deepcopy
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select

from app.common.constants import UserRole
from app.core.exceptions import NotFoundError
from app.database.session import SessionLocal
from app.modules.dispatch.models import DispatchJob, RiderOffer
from app.modules.orders.models import Order, OrderStatusHistory
from app.modules.payments.models import Payment
from app.modules.support.delay import classify_delay
from app.modules.tracking.service import enrich_rider_location, read_order_snapshot
from app.modules.users.models import User

STATUS = "get_order_status"
TIMELINE = "get_order_timeline"
ASSIGNMENT = "get_assignment_status"
TRACKING = "get_tracking_snapshot"
PAYMENT = "get_payment_status"
DELAY = "classify_delay_reason"

TOOLS = {
    STATUS: "Read the confirmed order stage and lifecycle timestamps.",
    TIMELINE: "Read recent confirmed order status transitions and their times.",
    ASSIGNMENT: "Check whether a rider has been assigned and see current dispatch and offer state.",
    TRACKING: "Read rider-location freshness and the latest estimated remaining delivery time.",
    PAYMENT: "Read payment confirmation and whether refund review is required.",
    DELAY: "Assess the current stage against its time threshold, with evidence and a suggested check.",
}


class SupportTools:
    """Request-local, read-only facts. Tool execution takes no identity or order arguments."""

    def __init__(self, facts: dict[str, dict]):
        self._facts = facts
        self._executed: set[str] = set()

    def execute(self, name: str) -> dict:
        result = deepcopy(self._facts[name])
        self._executed.add(name)
        return result

    def executed(self, name: str) -> bool:
        return name in self._executed


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def load_tools(*, customer_id: UUID, order_id: UUID) -> SupportTools:
    scope = (Order.id == order_id, Order.customer_id == customer_id,
             User.is_active.is_(True), User.role == UserRole.CUSTOMER)
    latest_offer = (select(RiderOffer.id).where(RiderOffer.dispatch_id == DispatchJob.id)
                    .order_by(RiderOffer.attempt_number.desc(), RiderOffer.id.desc()).limit(1)
                    .correlate(DispatchJob).scalar_subquery())
    with SessionLocal() as db:
        # Keep payment, assignment, workflow and timeline on the same committed view.
        db.connection(execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True})
        snapshot = read_order_snapshot(db, order_id, customer_id)
        row = db.execute(select(
            Payment.paid_at, Payment.refund_required,
            DispatchJob.status.label("status"), DispatchJob.last_error_code,
            DispatchJob.last_attempt_at, DispatchJob.next_attempt_at,
            RiderOffer.status.label("offer_status"), RiderOffer.expires_at.label("offer_expires_at"),
            RiderOffer.resolved_at.label("offer_resolved_at"),
        ).select_from(Order).join(User, User.id == Order.customer_id)
          .outerjoin(Payment, Payment.order_id == Order.id)
          .outerjoin(DispatchJob, DispatchJob.order_id == Order.id)
          .outerjoin(RiderOffer, RiderOffer.id == latest_offer).where(*scope)).mappings().one_or_none()
        if row is None:
            raise NotFoundError("Order not found")
        history = db.execute(select(OrderStatusHistory.new_status, OrderStatusHistory.created_at)
                             .join(Order, Order.id == OrderStatusHistory.order_id)
                             .join(User, User.id == Order.customer_id).where(*scope)
                             .order_by(OrderStatusHistory.created_at.desc(), OrderStatusHistory.id.desc())
                             .limit(12)).all()

    snapshot = enrich_rider_location(snapshot)
    now = datetime.now(timezone.utc)
    offer_status = row.offer_status
    if offer_status == "PENDING" and row.offer_expires_at is not None and now >= row.offer_expires_at:
        offer_status = "PAST_DEADLINE"
    delay = classify_delay(snapshot, now=now, dispatch=dict(row), paid_at=row.paid_at)
    return SupportTools({
        STATUS: {"status": snapshot.status.value, "picked_up_at": _iso(snapshot.picked_up_at),
                 "delivered_at": _iso(snapshot.delivered_at), "cancelled_at": _iso(snapshot.cancelled_at)},
        TIMELINE: {"events": [{"status": status.value, "at": _iso(at)} for status, at in reversed(history)]},
        ASSIGNMENT: {"assigned": snapshot.rider_id is not None, "assignment_status": snapshot.assignment_status,
                     "assigned_at": _iso(snapshot.assigned_at), "dispatch_status": row.status,
                     "offer_status": offer_status, "offer_expires_at": _iso(row.offer_expires_at)},
        TRACKING: {"location_state": snapshot.location_state, "rider_online": snapshot.rider_online,
                   "eta_seconds": snapshot.eta_seconds, "updated_at": _iso(snapshot.updated_at)},
        PAYMENT: {"payment_status": snapshot.payment_status.value, "paid_at": _iso(row.paid_at),
                  "refund_required": row.refund_required},
        DELAY: delay.model_dump(mode="json"),
    })
