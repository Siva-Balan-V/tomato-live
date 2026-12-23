"""add dispatch jobs, rider offers, assignments, and transactional outbox

Revision ID: a7f3d91c0b42
Revises: bee48ccbfa50
Create Date: 2026-12-23 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a7f3d91c0b42"
down_revision: Union[str, Sequence[str], None] = "bee48ccbfa50"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "dispatch_jobs",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("order_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="PENDING", nullable=False),
        sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('PENDING','SEARCHING','OFFERED','RETRY_PENDING','ASSIGNED','CANCELLED','EXHAUSTED')",
            name="ck_dispatch_jobs_status",
        ),
        sa.CheckConstraint("attempt_count >= 0", name="ck_dispatch_jobs_attempt_count_non_negative"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_dispatch_jobs_order_id", "dispatch_jobs", ["order_id"], unique=True)
    op.create_index("ix_dispatch_jobs_status_next_attempt", "dispatch_jobs", ["status", "next_attempt_at"])

    op.create_table(
        "rider_offers",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("dispatch_id", sa.UUID(), nullable=False),
        sa.Column("order_id", sa.UUID(), nullable=False),
        sa.Column("rider_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="PENDING", nullable=False),
        sa.Column("offered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("distance_km", sa.Numeric(precision=8, scale=3), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('PENDING','ACCEPTED','EXPIRED','REJECTED','CANCELLED','INVALIDATED')",
            name="ck_rider_offers_status",
        ),
        sa.CheckConstraint("expires_at > offered_at", name="ck_rider_offers_expires_after_offered"),
        sa.CheckConstraint("attempt_number >= 1", name="ck_rider_offers_attempt_number_positive"),
        sa.CheckConstraint("distance_km IS NULL OR distance_km >= 0", name="ck_rider_offers_distance_non_negative"),
        sa.ForeignKeyConstraint(["dispatch_id"], ["dispatch_jobs.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["rider_id"], ["riders.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_rider_offers_one_pending_per_dispatch",
        "rider_offers",
        ["dispatch_id"],
        unique=True,
        postgresql_where=sa.text("status = 'PENDING'"),
    )
    op.create_index("ix_rider_offers_order_id", "rider_offers", ["order_id"])
    op.create_index("ix_rider_offers_rider_status_expires", "rider_offers", ["rider_id", "status", "expires_at"])
    op.create_index("ix_rider_offers_status_expires", "rider_offers", ["status", "expires_at"])
    op.create_index("ix_rider_offers_dispatch_attempt", "rider_offers", ["dispatch_id", "attempt_number"])

    op.create_table(
        "order_assignments",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("order_id", sa.UUID(), nullable=False),
        sa.Column("rider_id", sa.UUID(), nullable=False),
        sa.Column("offer_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="ACTIVE", nullable=False),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("picked_up_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('ACTIVE','PICKED_UP','COMPLETED','CANCELLED','RELEASED')",
            name="ck_order_assignments_status",
        ),
        sa.UniqueConstraint("offer_id", name="uq_order_assignments_offer"),
        sa.ForeignKeyConstraint(["offer_id"], ["rider_offers.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["rider_id"], ["riders.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_order_assignments_one_current_per_order",
        "order_assignments",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('ACTIVE','PICKED_UP')"),
    )
    op.create_index("ix_order_assignments_rider_status", "order_assignments", ["rider_id", "status"])
    op.create_index("ix_order_assignments_order_status", "order_assignments", ["order_id", "status"])

    op.create_table(
        "outbox_events",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("aggregate_type", sa.String(length=64), nullable=False),
        sa.Column("aggregate_id", sa.UUID(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="PENDING", nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_error_code", sa.String(length=128), nullable=True),
        sa.Column("claim_token", sa.UUID(), nullable=True),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('PENDING','CLAIMED','PUBLISHED')", name="ck_outbox_events_status"),
        sa.CheckConstraint(
            "event_type IN ('DISPATCH_REQUESTED','DISPATCH_RETRY_REQUESTED','OFFER_EXPIRATION_REQUESTED')",
            name="ck_outbox_events_type",
        ),
        sa.CheckConstraint("attempt_count >= 0", name="ck_outbox_events_attempt_count_non_negative"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_outbox_events_aggregate_id", "outbox_events", ["aggregate_id"])
    op.create_index("ix_outbox_events_status_available", "outbox_events", ["status", "available_at"])
    op.create_index("ix_outbox_events_lease", "outbox_events", ["status", "lease_expires_at"])


def downgrade() -> None:
    op.drop_table("outbox_events")
    op.drop_table("order_assignments")
    op.drop_table("rider_offers")
    op.drop_table("dispatch_jobs")
