import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.session import Base

DISPATCH_STATUSES = (
    "PENDING",
    "SEARCHING",
    "OFFERED",
    "RETRY_PENDING",
    "ASSIGNED",
    "CANCELLED",
    "EXHAUSTED",
)
DISPATCH_NONTERMINAL = frozenset({"PENDING", "SEARCHING", "OFFERED", "RETRY_PENDING"})
DISPATCH_TERMINAL = frozenset({"ASSIGNED", "CANCELLED", "EXHAUSTED"})

OFFER_STATUSES = ("PENDING", "ACCEPTED", "EXPIRED", "REJECTED", "CANCELLED", "INVALIDATED")
ASSIGNMENT_STATUSES = ("ACTIVE", "PICKED_UP", "COMPLETED", "CANCELLED", "RELEASED")
CAPACITY_CONSUMING_ASSIGNMENT_STATUSES = ("ACTIVE", "PICKED_UP")
OUTBOX_STATUSES = ("PENDING", "CLAIMED", "PUBLISHED")
OUTBOX_EVENT_TYPES = (
    "DISPATCH_REQUESTED",
    "DISPATCH_RETRY_REQUESTED",
    "OFFER_EXPIRATION_REQUESTED",
)


class DispatchJob(Base):
    __tablename__ = "dispatch_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING','SEARCHING','OFFERED','RETRY_PENDING','ASSIGNED','CANCELLED','EXHAUSTED')",
            name="ck_dispatch_jobs_status",
        ),
        CheckConstraint("attempt_count >= 0", name="ck_dispatch_jobs_attempt_count_non_negative"),
        Index("ix_dispatch_jobs_status_next_attempt", "status", "next_attempt_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("orders.id", ondelete="RESTRICT"), nullable=False, unique=True, index=True
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING", server_default="PENDING")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RiderOffer(Base):
    __tablename__ = "rider_offers"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING','ACCEPTED','EXPIRED','REJECTED','CANCELLED','INVALIDATED')",
            name="ck_rider_offers_status",
        ),
        CheckConstraint("expires_at > offered_at", name="ck_rider_offers_expires_after_offered"),
        CheckConstraint("attempt_number >= 1", name="ck_rider_offers_attempt_number_positive"),
        CheckConstraint("distance_km IS NULL OR distance_km >= 0", name="ck_rider_offers_distance_non_negative"),
        Index(
            "uq_rider_offers_one_pending_per_dispatch",
            "dispatch_id",
            unique=True,
            postgresql_where=text("status = 'PENDING'"),
        ),
        Index("ix_rider_offers_rider_status_expires", "rider_id", "status", "expires_at"),
        Index("ix_rider_offers_status_expires", "status", "expires_at"),
        Index("ix_rider_offers_dispatch_attempt", "dispatch_id", "attempt_number"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    dispatch_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("dispatch_jobs.id", ondelete="RESTRICT"), nullable=False
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("orders.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    rider_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("riders.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING", server_default="PENDING")
    offered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    distance_km: Mapped[float | None] = mapped_column(Numeric(8, 3), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class OrderAssignment(Base):
    __tablename__ = "order_assignments"
    __table_args__ = (
        CheckConstraint(
            "status IN ('ACTIVE','PICKED_UP','COMPLETED','CANCELLED','RELEASED')",
            name="ck_order_assignments_status",
        ),
        UniqueConstraint("offer_id", name="uq_order_assignments_offer"),
        Index(
            "uq_order_assignments_one_current_per_order",
            "order_id",
            unique=True,
            postgresql_where=text("status IN ('ACTIVE','PICKED_UP')"),
        ),
        Index("ix_order_assignments_rider_status", "rider_id", "status"),
        Index("ix_order_assignments_order_status", "order_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("orders.id", ondelete="RESTRICT"), nullable=False
    )
    rider_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("riders.id", ondelete="RESTRICT"), nullable=False
    )
    offer_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("rider_offers.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ACTIVE", server_default="ACTIVE")
    assigned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    picked_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class OutboxEvent(Base):
    __tablename__ = "outbox_events"
    __table_args__ = (
        CheckConstraint("status IN ('PENDING','CLAIMED','PUBLISHED')", name="ck_outbox_events_status"),
        CheckConstraint(
            "event_type IN ('DISPATCH_REQUESTED','DISPATCH_RETRY_REQUESTED','OFFER_EXPIRATION_REQUESTED')",
            name="ck_outbox_events_type",
        ),
        CheckConstraint("attempt_count >= 0", name="ck_outbox_events_attempt_count_non_negative"),
        Index("ix_outbox_events_status_available", "status", "available_at"),
        Index("ix_outbox_events_lease", "status", "lease_expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    aggregate_type: Mapped[str] = mapped_column(String(64), nullable=False)
    aggregate_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING", server_default="PENDING")
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    last_error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    claim_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
