import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import String, cast, delete, exists, func, or_, select, text, update
from sqlalchemy.orm import Session

from app.common.constants import OrderStatus
from app.core.config import settings
from app.database.session import SessionLocal
from app.modules.dispatch.models import DISPATCH_TERMINAL, DispatchJob, OutboxEvent, RiderOffer
from app.modules.orders.models import Order

logger = logging.getLogger(__name__)

OUTBOX_TASK_NAMES = {
    "DISPATCH_REQUESTED": "dispatch.run_attempt",
    "DISPATCH_RETRY_REQUESTED": "dispatch.run_attempt",
    "OFFER_EXPIRATION_REQUESTED": "dispatch.expire_offer",
}
MAX_PUBLISH_BACKOFF_SECONDS = 60
MAX_ATTEMPT_COUNT = 2**31 - 1  # PostgreSQL INTEGER
OUTBOX_RETENTION_SAFETY_INTERVAL = timedelta(days=7)
OUTBOX_RETENTION_BATCH_SIZE = 500


@dataclass(frozen=True)
class OutboxClaim:
    id: UUID
    event_type: str
    payload: dict
    claim_token: UUID
    attempt_count: int


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def enqueue_outbox(
    db: Session,
    *,
    event_type: str,
    aggregate_type: str,
    aggregate_id: UUID,
    payload: dict,
    available_at: datetime | None = None,
) -> OutboxEvent:
    event = OutboxEvent(
        event_type=event_type,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        payload=payload,
        status="PENDING",
        available_at=available_at or utc_now(),
    )
    db.add(event)
    return event


def claim_outbox_events(db: Session, *, limit: int | None = None) -> list[OutboxClaim]:
    now = db.execute(select(func.now())).scalar_one()
    batch_size = settings.outbox_batch_size if limit is None else limit
    events = list(
        db.scalars(
            select(OutboxEvent)
            .where(
                or_(
                    (OutboxEvent.status == "PENDING") & (OutboxEvent.available_at <= now),
                    (OutboxEvent.status == "CLAIMED") & (OutboxEvent.lease_expires_at <= now),
                )
            )
            .order_by(OutboxEvent.available_at, OutboxEvent.created_at, OutboxEvent.id)
            .limit(batch_size)
            .with_for_update(skip_locked=True)
        ).all()
    )
    lease_until = now + timedelta(seconds=settings.outbox_claim_lease_seconds)
    claims = []
    for event in events:
        token = uuid4()
        event.status = "CLAIMED"
        event.claim_token = token
        event.claimed_at = now
        event.lease_expires_at = lease_until
        event.attempt_count = min(event.attempt_count + 1, MAX_ATTEMPT_COUNT)
        # Capture ownership before commit expires the ORM state.
        claims.append(OutboxClaim(event.id, event.event_type, event.payload, token, event.attempt_count))
    db.commit()
    return claims


def _send_event(event: OutboxClaim) -> None:
    from app.workers.celery_app import celery_app

    task_name = OUTBOX_TASK_NAMES[event.event_type]
    args = event.payload["args"]
    if not isinstance(args, list) or len(args) != 1 or not isinstance(args[0], str):
        raise ValueError("expected one UUID string in outbox args")
    UUID(args[0])
    celery_app.send_task(
        task_name,
        args=args,
        task_id=f"outbox:{event.id}",
        queue="celery",
        retry=False,
        ignore_result=True,
    )


def publish_claimed_event(db: Session, event: OutboxClaim) -> str:
    owned = (
        update(OutboxEvent)
        .where(
            OutboxEvent.id == event.id,
            OutboxEvent.status == "CLAIMED",
            OutboxEvent.claim_token == event.claim_token,
        )
        .returning(OutboxEvent.id)
    )
    # Refresh a live lease just before sending, without holding DB locks over broker I/O.
    renewed = db.scalar(
        owned.where(OutboxEvent.lease_expires_at > func.now()).values(
            lease_expires_at=func.now() + timedelta(seconds=settings.outbox_claim_lease_seconds)
        )
    )
    db.commit()
    if renewed is None:
        return "stale"

    try:
        _send_event(event)
    except Exception as exc:
        error_code = type(exc).__name__[:128]
        delay = 2 ** min(event.attempt_count - 1, MAX_PUBLISH_BACKOFF_SECONDS.bit_length())
        updated = db.scalar(
            owned.values(
                status="PENDING",
                available_at=func.now() + timedelta(seconds=min(delay, MAX_PUBLISH_BACKOFF_SECONDS)),
                claim_token=None,
                claimed_at=None,
                lease_expires_at=None,
                last_error_code=error_code,
            )
        )
        db.commit()
        logger.warning(
            "outbox_publish_failed event_id=%s event_type=%s error_code=%s",
            event.id,
            event.event_type,
            error_code,
        )
        return "failed" if updated is not None else "stale"

    # A crash between send and commit can cause a duplicate; the task must be idempotent.
    updated = db.scalar(
        owned.values(
            status="PUBLISHED",
            published_at=func.now(),
            claim_token=None,
            lease_expires_at=None,
            last_error_code=None,
        )
    )
    db.commit()
    return "published" if updated is not None else "stale"


def publish_pending_outbox_events(*, limit: int | None = None) -> dict[str, int]:
    counts = {"claimed": 0, "published": 0, "failed": 0, "stale": 0}
    with SessionLocal() as db:
        events = claim_outbox_events(db, limit=limit)
        counts["claimed"] = len(events)
        for event in events:
            outcome = publish_claimed_event(db, event)
            counts[outcome] += 1
    return counts


def prune_published_outbox_events(db: Session, *, limit: int = OUTBOX_RETENTION_BATCH_SIZE) -> int:
    """Stage one bounded delete; the caller owns the transaction."""
    if not 1 <= limit <= OUTBOX_RETENTION_BATCH_SIZE:
        raise ValueError("invalid outbox retention batch size")
    cutoff = func.now() - OUTBOX_RETENTION_SAFETY_INTERVAL
    terminal_dispatch = (
        select(1).select_from(DispatchJob).join(Order, Order.id == DispatchJob.order_id)
        .where(
            DispatchJob.id == OutboxEvent.aggregate_id,
            DispatchJob.status.in_(sorted(DISPATCH_TERMINAL)),
            DispatchJob.completed_at <= cutoff,
            or_(
                (Order.status == OrderStatus.DELIVERED) & (Order.delivered_at <= cutoff),
                (Order.status == OrderStatus.CANCELLED) & (Order.cancelled_at <= cutoff),
            ),
        ).exists()
    )
    resolved_offer = exists().where(
        RiderOffer.id == OutboxEvent.aggregate_id,
        RiderOffer.status.in_(("ACCEPTED", "EXPIRED", "REJECTED", "CANCELLED", "INVALIDATED")),
        RiderOffer.resolved_at <= cutoff,
    )
    candidates = (
        select(OutboxEvent.id)
        .where(
            OutboxEvent.status == "PUBLISHED",
            OutboxEvent.published_at <= cutoff,
            OutboxEvent.available_at <= cutoff,
            OutboxEvent.claim_token.is_(None),
            OutboxEvent.lease_expires_at.is_(None),
            # The broker acts on the payload, not the aggregate ID. Keep ambiguous rows.
            OutboxEvent.payload["args"] == func.jsonb_build_array(cast(OutboxEvent.aggregate_id, String)),
            or_(
                (OutboxEvent.aggregate_type == DispatchJob.__tablename__)
                & OutboxEvent.event_type.in_(("DISPATCH_REQUESTED", "DISPATCH_RETRY_REQUESTED"))
                & terminal_dispatch,
                (OutboxEvent.aggregate_type == RiderOffer.__tablename__)
                & (OutboxEvent.event_type == "OFFER_EXPIRATION_REQUESTED")
                & resolved_offer,
            ),
        )
        .order_by(OutboxEvent.published_at, OutboxEvent.id)
        .limit(limit)
        .with_for_update(of=OutboxEvent, skip_locked=True)
        .cte("retention_candidates")
    )
    deleted = db.scalars(
        delete(OutboxEvent).where(OutboxEvent.id == candidates.c.id).returning(OutboxEvent.id)
    ).all()
    return len(deleted)


def run_outbox_retention() -> int:
    with SessionLocal.begin() as db:
        # Keep maintenance from monopolizing the polling loop on a large backlog.
        db.execute(text("SET LOCAL statement_timeout = '2s'"))
        return prune_published_outbox_events(db)


def has_pending_outbox_event(
    db: Session,
    *,
    event_type: str,
    aggregate_id: UUID,
) -> bool:
    db.flush()
    pending = exists().where(
        OutboxEvent.event_type == event_type,
        OutboxEvent.aggregate_id == aggregate_id,
        OutboxEvent.status.in_(("PENDING", "CLAIMED")),
    )
    return bool(db.scalar(select(pending)))
