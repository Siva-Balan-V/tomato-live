from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

from app.common.constants import OrderStatus, PaymentStatus
from app.core.config import settings
from app.modules.tracking.service import TrackingSnapshot

DelayClassification = Literal[
    "UNKNOWN", "NO_DELAY", "PAYMENT_DELAY", "ACCEPTANCE_DELAY", "PREPARATION_DELAY",
    "DISPATCH_DELAY", "PICKUP_DELAY", "DELIVERY_DELAY",
]


class DelayAssessment(BaseModel):
    classification: DelayClassification
    evidence: list[str] = Field(default_factory=list)
    timestamps: dict[str, datetime] = Field(default_factory=dict)
    threshold_seconds: int | None = None
    elapsed_seconds: float | None = None
    certainty: Literal["HIGH", "MEDIUM"] | None = None
    recommended_action: str | None = None


# Defaults also let this module run before the M8 settings fields land.
_STAGES = {
    "payment": (300, "PAYMENT_DELAY", "CHECK_PAYMENT_STATUS"),
    "acceptance": (600, "ACCEPTANCE_DELAY", "CHECK_ORDER_ACCEPTANCE"),
    "preparation": (1200, "PREPARATION_DELAY", "CHECK_PREPARATION_STATUS"),
    "dispatch": (300, "DISPATCH_DELAY", "CHECK_DISPATCH_WORKFLOW"),
    "pickup": (900, "PICKUP_DELAY", "CHECK_PICKUP_STATUS"),
    "delivery": (1800, "DELIVERY_DELAY", "CHECK_DELIVERY_STATUS"),
}


def _utc(value: datetime) -> datetime:
    # Match tracking's convention for naive database timestamps.
    return value.replace(tzinfo=timezone.utc) if value.utcoffset() is None else value.astimezone(timezone.utc)


def classify_delay(
    snapshot: TrackingSnapshot, *, now: datetime, dispatch: dict, paid_at: datetime | None,
) -> DelayAssessment:
    """Assess the current stage, not historical lateness or the cause of a wait.

    The caller should supply a freshly loaded snapshot and current dispatch job/latest offer.
    """
    now = _utc(now)
    timestamps = {"assessed_at": now}
    evidence: list[str] = []
    threshold = elapsed = None

    def unknown(reason: str) -> DelayAssessment:
        return DelayAssessment(
            classification="UNKNOWN", evidence=[*evidence, reason], timestamps=timestamps,
            threshold_seconds=threshold, elapsed_seconds=elapsed,
        )

    status = snapshot.status
    if status in (OrderStatus.DELIVERED, OrderStatus.CANCELLED):
        return unknown("NO_ACTIVE_STAGE")

    created = _utc(snapshot.order_created_at)
    if created > now:
        return unknown("INVALID_ORDER_CREATION_TIME")
    timestamps["order_created_at"] = created

    if snapshot.delivered_at is not None or snapshot.cancelled_at is not None:
        return unknown("CONFLICTING_TERMINAL_MILESTONE")
    if snapshot.payment_status == PaymentStatus.FAILED:
        return unknown("PAYMENT_FAILED_NOT_PENDING")
    if snapshot.payment_status == PaymentStatus.PENDING:
        if status != OrderStatus.PLACED or paid_at is not None:
            return unknown("CONFLICTING_PAYMENT_STATE")
        stage, anchor = "payment", "order_created_at"
    elif status == OrderStatus.PLACED:
        stage, anchor = "acceptance", "paid_at"
    elif status == OrderStatus.ACCEPTED:
        stage, anchor = "preparation", "accepted_at"
    elif status == OrderStatus.READY:
        if snapshot.rider_id is None and snapshot.assignment_status is None and snapshot.assigned_at is None:
            stage, anchor = "dispatch", "ready_at"
        elif snapshot.rider_id is not None and snapshot.assignment_status == "ACTIVE":
            stage, anchor = "pickup", "assigned_at"
        else:
            return unknown("CONFLICTING_ASSIGNMENT_STATE")
    elif status == OrderStatus.PICKED_UP:
        stage = "delivery"
        anchor = "picked_up_at" if snapshot.picked_up_at is not None else "assignment_picked_up_at"
    else:
        return unknown("UNRECOGNIZED_STAGE")

    default, delay, action = _STAGES[stage]
    threshold = getattr(settings, f"support_{stage}_delay_seconds", default)
    evidence.append(f"STAGE_{stage.upper()}")

    picked_up = snapshot.picked_up_at if snapshot.picked_up_at is not None else snapshot.assignment_picked_up_at
    milestones = (
        ("paid_at", paid_at), ("accepted_at", snapshot.accepted_at), ("ready_at", snapshot.ready_at),
        ("assigned_at", snapshot.assigned_at), (anchor if stage == "delivery" else "picked_up_at", picked_up),
    )
    last = created
    reached_anchor = anchor == "order_created_at"
    for key, raw in milestones:
        if raw is None:
            continue
        if reached_anchor:
            return unknown("MILESTONE_AHEAD_OF_CURRENT_STAGE")
        value = _utc(raw)
        if not last <= value <= now:
            return unknown("INVALID_MILESTONE_TIME")
        timestamps[key] = last = value
        reached_anchor = key == anchor

    if not reached_anchor:
        return unknown("MISSING_STAGE_START")
    elapsed = (now - timestamps[anchor]).total_seconds()

    if stage == "dispatch":
        reason = _dispatch_evidence(dispatch, timestamps, now=now, threshold=threshold, evidence=evidence)
        if reason is not None:
            return unknown(reason)

    if stage == "delivery" and elapsed >= threshold:
        seen = _utc(snapshot.location_seen_at) if snapshot.location_seen_at is not None else None
        if (
            snapshot.location_state != "live" or snapshot.rider_online is not True
            or snapshot.rider_id is None or seen is None or seen > now
            or (now - seen).total_seconds() >= settings.rider_location_ttl_seconds
        ):
            return unknown("CURRENT_DELIVERY_TRACKING_UNAVAILABLE")
        timestamps["location_seen_at"] = seen
        evidence.append("LIVE_TRACKING_REPORTED")

    exceeded = elapsed >= threshold
    evidence.extend(("STAGE_THRESHOLD_REACHED" if exceeded else "BELOW_STAGE_THRESHOLD",
                     "CURRENT_STAGE_ONLY_NOT_A_PROMISED_ETA_OR_CAUSE"))
    return DelayAssessment(
        classification=delay if exceeded else "NO_DELAY", evidence=evidence, timestamps=timestamps,
        threshold_seconds=threshold, elapsed_seconds=elapsed,
        certainty="MEDIUM" if exceeded and stage in ("dispatch", "delivery") else "HIGH",
        recommended_action=action if exceeded else None,
    )


def _dispatch_evidence(
    dispatch: dict, timestamps: dict[str, datetime], *, now: datetime, threshold: int, evidence: list[str],
) -> str | None:
    status, offer = dispatch.get("status"), dispatch.get("offer_status")
    if status not in ("PENDING", "SEARCHING", "RETRY_PENDING", "OFFERED"):
        return "NO_CONFIRMED_ACTIVE_DISPATCH_WORKFLOW"

    times = {}
    for key in ("last_attempt_at", "offer_expires_at", "offer_resolved_at", "next_attempt_at"):
        value = dispatch.get(key)
        if value is None:
            continue
        if not isinstance(value, datetime):
            return "INVALID_DISPATCH_TIME"
        value = _utc(value)
        if value < timestamps["ready_at"] or (key in ("last_attempt_at", "offer_resolved_at") and value > now):
            return "INVALID_DISPATCH_TIME"
        times[key] = value

    attempt, expiry = times.get("last_attempt_at"), times.get("offer_expires_at")
    resolved, next_attempt = times.get("offer_resolved_at"), times.get("next_attempt_at")
    if status == "OFFERED":
        if (offer != "PENDING" or expiry is None or resolved is not None or next_attempt is not None
                or (attempt is not None and expiry <= attempt)):
            return "NO_CONFIRMED_CURRENT_OFFER"
        evidence.append("LIVE_PENDING_OFFER" if now < expiry else "PENDING_OFFER_PAST_DEADLINE")
    else:
        if offer not in (None, "EXPIRED", "REJECTED", "INVALIDATED", "CANCELLED"):
            return "CONFLICTING_DISPATCH_OFFER_STATE"
        if next_attempt is not None and attempt is not None and next_attempt < attempt:
            return "INVALID_DISPATCH_TIME"
        fresh = attempt is not None and (now - attempt).total_seconds() < threshold
        if next_attempt is not None:
            evidence.append("DISPATCH_ATTEMPT_SCHEDULED" if now < next_attempt else "DISPATCH_ATTEMPT_DUE")
        elif not fresh:
            return "NO_CURRENT_DISPATCH_TIMING"
        else:
            evidence.append("RECENT_DISPATCH_ATTEMPT")

        # An old failure or a prior offer is not evidence of the current cause.
        # The worker records last_attempt_at for a completed rider search, but
        # not for every error path, so only corroborate its known search result.
        if (status == "RETRY_PENDING" and dispatch.get("last_error_code") == "NO_ELIGIBLE_RIDER"
                and fresh and next_attempt is not None and now < next_attempt
                and (offer is None or (resolved is not None and resolved < attempt))):
            evidence.append("RECENT_SEARCH_FOUND_NO_ELIGIBLE_RIDER")

    timestamps.update(times)
    return None
