import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.database.session import SessionLocal
from app.modules.dispatch.models import OutboxEvent

logger = logging.getLogger(__name__)

OUTBOX_TASK_NAMES = {
    "DISPATCH_REQUESTED": "dispatch.run_attempt",
    "DISPATCH_RETRY_REQUESTED": "dispatch.run_attempt",
    "OFFER_EXPIRATION_REQUESTED": "dispatch.expire_offer",
}
MAX_PUBLISH_BACKOFF_SECONDS = 60
MAX_ATTEMPT_COUNT = 2**31 - 1  # PostgreSQL INTEGER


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
