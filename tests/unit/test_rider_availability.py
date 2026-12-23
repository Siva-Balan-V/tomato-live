from datetime import datetime, timedelta, timezone

from app.modules.riders.service import is_location_fresh


def test_location_freshness_boundary() -> None:
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert is_location_fresh(now - timedelta(seconds=59), now=now) is True
    assert is_location_fresh(now - timedelta(seconds=0), now=now) is True
    assert is_location_fresh(now - timedelta(seconds=60), now=now) is False
    assert is_location_fresh(now - timedelta(seconds=61), now=now) is False
    assert is_location_fresh(None, now=now) is False
