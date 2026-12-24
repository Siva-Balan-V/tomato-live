from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.common.constants import OrderStatus, PaymentStatus
from app.modules.support import delay
from app.modules.tracking.service import TrackingSnapshot


@pytest.fixture
def now():
    return datetime(2026, 1, 1, 12, tzinfo=timezone.utc)


@pytest.fixture
def order(now):
    def make(**overrides):
        fields = dict(
            order_id=uuid4(), status=OrderStatus.PLACED, payment_status=PaymentStatus.SUCCEEDED,
            order_created_at=now - timedelta(hours=2), order_updated_at=now,
            updated_at=now, location_state="unassigned",
        )
        return TrackingSnapshot(**(fields | overrides))

    return make


@pytest.fixture
def ready(order, now):
    return order(status=OrderStatus.READY, ready_at=now - timedelta(minutes=10))


@pytest.fixture
def picked_up(order, now):
    return order(
        status=OrderStatus.PICKED_UP, picked_up_at=now - timedelta(minutes=30),
        assignment_status="PICKED_UP", rider_id=uuid4(), location_state="live", rider_online=True,
        location_seen_at=now,
    )


@pytest.mark.parametrize(
    "stage,status,anchor,threshold",
    [
        ("PAYMENT", OrderStatus.PLACED, "order_created_at", 300),
        ("ACCEPTANCE", OrderStatus.PLACED, "paid_at", 600),
        ("PREPARATION", OrderStatus.ACCEPTED, "accepted_at", 1200),
        ("DISPATCH", OrderStatus.READY, "ready_at", 300),
        ("PICKUP", OrderStatus.READY, "assigned_at", 900),
        ("DELIVERY", OrderStatus.PICKED_UP, "picked_up_at", 1800),
    ],
)
@pytest.mark.parametrize("offset", [-0.000001, 0, 1])
def test_each_stage_uses_its_own_start_and_threshold(order, now, stage, status, anchor, threshold, offset):
    start = now - timedelta(seconds=threshold + offset)
    fields, dispatch, paid_at = dict(status=status), {}, None
    if stage == "PAYMENT":
        fields["payment_status"] = PaymentStatus.PENDING
    if stage == "ACCEPTANCE":
        paid_at = start
    else:
        fields[anchor] = start
    if stage == "DISPATCH":
        dispatch = {"status": "PENDING", "next_attempt_at": start}
    if stage == "PICKUP":
        fields.update(rider_id=uuid4(), assignment_status="ACTIVE", ready_at=start - timedelta(minutes=20))
    if stage == "DELIVERY":
        fields.update(rider_id=uuid4(), assignment_status="PICKED_UP", location_state="live", rider_online=True,
                      location_seen_at=now)

    result = delay.classify_delay(order(**fields), now=now, dispatch=dispatch, paid_at=paid_at)

    assert isinstance(result, delay.DelayAssessment)
    assert result.classification == ("NO_DELAY" if offset < 0 else f"{stage}_DELAY")
    assert result.threshold_seconds == threshold
    assert result.elapsed_seconds == threshold + offset
    assert result.timestamps[anchor] == start
    assert result.certainty is not None
    assert (result.recommended_action is not None) == (offset >= 0)
    assert "CURRENT_STAGE_ONLY_NOT_A_PROMISED_ETA_OR_CAUSE" in result.evidence


def test_settings_override_and_mixed_timezones(order, now, monkeypatch):
    monkeypatch.setattr(delay, "settings", SimpleNamespace(support_acceptance_delay_seconds=17))
    start = now.astimezone(timezone(timedelta(hours=5))) - timedelta(seconds=17)
    snapshot = order(order_created_at=(now - timedelta(hours=1)).replace(tzinfo=None))

    result = delay.classify_delay(snapshot, now=now.replace(tzinfo=None), dispatch={}, paid_at=start)

    assert result.classification == "ACCEPTANCE_DELAY"
    assert result.threshold_seconds == result.elapsed_seconds == 17
    assert result.timestamps["paid_at"].tzinfo == timezone.utc


@pytest.mark.parametrize(
    "status,reason",
    [
        (OrderStatus.PLACED, "MISSING_STAGE_START"),
        (OrderStatus.ACCEPTED, "MISSING_STAGE_START"),
        (OrderStatus.READY, "MISSING_STAGE_START"),
        (OrderStatus.PICKED_UP, "MISSING_STAGE_START"),
        (OrderStatus.DELIVERED, "NO_ACTIVE_STAGE"),
        (OrderStatus.CANCELLED, "NO_ACTIVE_STAGE"),
    ],
)
def test_no_elapsed_inference_from_order_age_or_terminal_status(order, now, status, reason):
    result = delay.classify_delay(order(status=status), now=now, dispatch={}, paid_at=None)

    assert result.classification == "UNKNOWN"
    assert reason in result.evidence
    assert result.elapsed_seconds is result.certainty is result.recommended_action is None


@pytest.mark.parametrize("offset", [-7201, 1])
def test_milestones_cannot_precede_order_or_be_in_future(order, now, offset):
    result = delay.classify_delay(order(), now=now, dispatch={}, paid_at=now + timedelta(seconds=offset))
    assert result.classification == "UNKNOWN"
    assert "INVALID_MILESTONE_TIME" in result.evidence


def test_failed_payment_is_not_pending(order, now):
    result = delay.classify_delay(order(payment_status=PaymentStatus.FAILED), now=now, dispatch={}, paid_at=None)
    assert result.classification == "UNKNOWN"
    assert "PAYMENT_FAILED_NOT_PENDING" in result.evidence


def test_later_milestone_conflicts_with_current_stage(ready, now):
    snapshot = ready.model_copy(update={"picked_up_at": now})
    result = delay.classify_delay(snapshot, now=now, dispatch={}, paid_at=None)
    assert result.classification == "UNKNOWN"
    assert "MILESTONE_AHEAD_OF_CURRENT_STAGE" in result.evidence


@pytest.mark.parametrize(
    "offset,expected",
    [(1, "LIVE_PENDING_OFFER"), (0, "PENDING_OFFER_PAST_DEADLINE"), (-1, "PENDING_OFFER_PAST_DEADLINE")],
)
def test_offer_deadline_does_not_establish_resolved_status_or_cause(ready, now, offset, expected):
    expires = now + timedelta(seconds=offset)
    dispatch = dict(
        status="OFFERED", offer_status="PENDING", last_attempt_at=now - timedelta(seconds=20),
        offer_expires_at=expires, last_error_code="NO_ELIGIBLE_RIDER",
    )

    result = delay.classify_delay(ready, now=now, dispatch=dispatch, paid_at=None)

    assert result.classification == "DISPATCH_DELAY"
    assert expected in result.evidence
    assert result.timestamps["offer_expires_at"] == expires
    assert "RECENT_SEARCH_FOUND_NO_ELIGIBLE_RIDER" not in result.evidence


@pytest.mark.parametrize(
    "attempt_age,retry_offset,expected,corroborated",
    [(1, 1, "DISPATCH_ATTEMPT_SCHEDULED", True), (300, 1, "DISPATCH_ATTEMPT_SCHEDULED", False),
     (1, 0, "DISPATCH_ATTEMPT_DUE", False)],
)
def test_search_failure_is_evidence_only_while_recent_and_retry_is_pending(
    ready, now, attempt_age, retry_offset, expected, corroborated,
):
    dispatch = dict(
        status="RETRY_PENDING", last_error_code="NO_ELIGIBLE_RIDER",
        last_attempt_at=now - timedelta(seconds=attempt_age), next_attempt_at=now + timedelta(seconds=retry_offset),
    )

    result = delay.classify_delay(ready, now=now, dispatch=dispatch, paid_at=None)

    assert result.classification == "DISPATCH_DELAY"
    assert expected in result.evidence
    assert ("RECENT_SEARCH_FOUND_NO_ELIGIBLE_RIDER" in result.evidence) == corroborated


def test_offer_resolution_newer_than_search_suppresses_search_failure(ready, now):
    dispatch = dict(
        status="RETRY_PENDING", last_error_code="NO_ELIGIBLE_RIDER", last_attempt_at=now - timedelta(seconds=2),
        next_attempt_at=now + timedelta(seconds=1), offer_status="EXPIRED", offer_resolved_at=now,
    )
    result = delay.classify_delay(ready, now=now, dispatch=dispatch, paid_at=None)
    assert result.classification == "DISPATCH_DELAY"
    assert "RECENT_SEARCH_FOUND_NO_ELIGIBLE_RIDER" not in result.evidence


@pytest.mark.parametrize(
    "dispatch,reason",
    [
        ({}, "NO_CONFIRMED_ACTIVE_DISPATCH_WORKFLOW"),
        ({"status": "ASSIGNED"}, "NO_CONFIRMED_ACTIVE_DISPATCH_WORKFLOW"),
        ({"status": "OFFERED", "offer_status": "PENDING"}, "NO_CONFIRMED_CURRENT_OFFER"),
        ({"status": "RETRY_PENDING", "last_error_code": "NO_ELIGIBLE_RIDER"}, "NO_CURRENT_DISPATCH_TIMING"),
        ({"status": "SEARCHING", "offer_status": "ACCEPTED"}, "CONFLICTING_DISPATCH_OFFER_STATE"),
        ({"status": "SEARCHING", "next_attempt_at": "not a timestamp"}, "INVALID_DISPATCH_TIME"),
    ],
)
def test_dispatch_missing_or_conflicting_evidence(ready, now, dispatch, reason):
    result = delay.classify_delay(ready, now=now, dispatch=dispatch, paid_at=None)
    assert result.classification == "UNKNOWN"
    assert result.elapsed_seconds == 600
    assert reason in result.evidence


@pytest.mark.parametrize(
    "state,online,age",
    [("stale", True, 0), ("unavailable", None, 0), ("missing", False, 0), ("live", False, 0),
     ("live", True, 60), ("live", True, -1)],
)
def test_undelivered_and_threshold_alone_do_not_establish_delivery_delay(picked_up, now, state, online, age):
    snapshot = picked_up.model_copy(update={
        "location_state": state, "rider_online": online, "updated_at": now, "eta_seconds": 0,
        "location_seen_at": now - timedelta(seconds=age),
    })
    result = delay.classify_delay(snapshot, now=now, dispatch={}, paid_at=None)
    assert result.classification == "UNKNOWN"
    assert result.elapsed_seconds == 1800
    assert "CURRENT_DELIVERY_TRACKING_UNAVAILABLE" in result.evidence


def test_delivery_uses_assignment_pickup_when_order_timestamp_is_missing(picked_up, now):
    snapshot = picked_up.model_copy(update={
        "picked_up_at": None, "assignment_picked_up_at": picked_up.picked_up_at,
    })
    result = delay.classify_delay(snapshot, now=now, dispatch={}, paid_at=None)
    assert result.classification == "DELIVERY_DELAY"
    assert result.timestamps["assignment_picked_up_at"] == picked_up.picked_up_at
