import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.common.constants import UserRole
from app.core.config import get_settings
from app.modules.riders.location_store import RiderLocationStore
from app.modules.riders.service import find_nearby_eligible_riders
from tests.integration.helpers import auth_headers, create_rider, create_user


def _store(redis_client, redis_namespace):
    return RiderLocationStore(redis_client, key_prefix=redis_namespace, online_ttl_seconds=60)


def test_location_update_writes_geo_last_seen_and_retrievable(redis_client, redis_namespace) -> None:
    store = _store(redis_client, redis_namespace)
    rider_id = uuid.uuid4()
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    loc = store.record_location(rider_id, 11.0168, 76.9558, now=now)
    assert loc.rider_id == rider_id
    assert loc.last_seen_at == now

    # GEO stored (lon,lat order)
    pos = redis_client.geopos(store.geo_key, str(rider_id))[0]
    assert pos is not None
    assert abs(pos[0] - 76.9558) < 0.001
    assert abs(pos[1] - 11.0168) < 0.001
    score = redis_client.zscore(store.last_seen_key, str(rider_id))
    assert int(score) == int(now.timestamp() * 1000)
    fetched = store.get_location(rider_id)
    assert fetched is not None
    assert fetched.latitude == pytest.approx(11.0168)
    assert fetched.longitude == pytest.approx(76.9558)


def test_newer_ping_refreshes_and_older_does_not_overwrite(redis_client, redis_namespace) -> None:
    store = _store(redis_client, redis_namespace)
    rider_id = uuid.uuid4()
    t1 = datetime(2026, 1, 1, 0, 0, 10, tzinfo=timezone.utc)
    t2 = t1 + timedelta(seconds=5)
    store.record_location(rider_id, 10.0, 20.0, now=t2)
    store.record_location(rider_id, 50.0, 60.0, now=t1)  # older
    loc = store.get_location(rider_id)
    assert loc is not None
    assert loc.latitude == pytest.approx(10.0)
    assert loc.longitude == pytest.approx(20.0)
    assert loc.last_seen_at == t2


def test_nearby_search_orders_and_excludes_stale(redis_client, redis_namespace, db_session) -> None:
    store = _store(redis_client, redis_namespace)
    now = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    near = create_rider(db_session, email="near@example.com")
    far = create_rider(db_session, email="far@example.com")
    stale = create_rider(db_session, email="stale@example.com")
    unavailable = create_rider(db_session, email="unavail@example.com", is_available=False)
    inactive = create_rider(db_session, email="inactive@example.com", is_active=False)

    # center near Coimbatore-ish
    store.record_location(near.id, 11.0168, 76.9558, now=now)
    store.record_location(far.id, 11.0268, 76.9558, now=now)  # ~1.11km north
    store.record_location(stale.id, 11.0170, 76.9558, now=now - timedelta(seconds=61))
    store.record_location(unavailable.id, 11.0169, 76.9558, now=now)
    store.record_location(inactive.id, 11.0169, 76.9558, now=now)

    # monkeypatch settings prefix by using service helper
    from app.core.config import get_settings
    settings = get_settings()
    old = settings.rider_redis_key_prefix
    old_ttl = settings.rider_location_ttl_seconds
    old_max = settings.rider_search_max_candidates
    settings.rider_redis_key_prefix = redis_namespace
    settings.rider_location_ttl_seconds = 60
    settings.rider_search_max_candidates = 50
    import app.modules.riders.service as rider_service
    old_store = rider_service._store
    rider_service._store = lambda: RiderLocationStore(redis_client, key_prefix=redis_namespace, online_ttl_seconds=60)
    try:
        results = find_nearby_eligible_riders(
            db_session, latitude=11.0168, longitude=76.9558, radius_km=5, limit=10, now=now
        )
    finally:
        rider_service._store = old_store
        settings.rider_redis_key_prefix = old
        settings.rider_location_ttl_seconds = old_ttl
        settings.rider_search_max_candidates = old_max

    ids = [str(r["rider_id"]) for r in results]
    assert ids[0] == str(near.id)
    assert str(far.id) in ids
    assert str(stale.id) not in ids
    assert str(unavailable.id) not in ids
    assert str(inactive.id) not in ids
    assert results[0]["distance_km"] <= results[1]["distance_km"]


def test_stale_cleanup_removes_old_but_preserves_fresh(redis_client, redis_namespace) -> None:
    store = _store(redis_client, redis_namespace)
    now = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    stale_id = uuid.uuid4()
    fresh_id = uuid.uuid4()
    store.record_location(stale_id, 11.0, 76.0, now=now - timedelta(seconds=120))
    store.record_location(fresh_id, 11.1, 76.1, now=now - timedelta(seconds=10))

    result = store.cleanup_stale(now=now, batch_size=100)
    assert result["removed"] >= 1
    assert store.get_location(stale_id) is None
    assert redis_client.zscore(store.last_seen_key, str(stale_id)) is None
    assert store.get_location(fresh_id) is not None


def test_cleanup_does_not_remove_newer_location(redis_client, redis_namespace) -> None:
    store = _store(redis_client, redis_namespace)
    now = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    rider_id = uuid.uuid4()
    # stale then refreshed
    store.record_location(rider_id, 11.0, 76.0, now=now - timedelta(seconds=120))
    store.record_location(rider_id, 12.0, 77.0, now=now)
    result = store.cleanup_stale(now=now, batch_size=100)
    loc = store.get_location(rider_id)
    assert loc is not None
    assert loc.latitude == pytest.approx(12.0)
    # removed count may be 0
    assert result["scanned"] >= 0

def test_stale_rider_excluded_even_if_geo_member_remains(redis_client, redis_namespace, db_session) -> None:
    store = _store(redis_client, redis_namespace)
    now = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    rider = create_rider(db_session, email="oldgeo@example.com")
    store.record_location(rider.id, 11.0, 76.0, now=now - timedelta(seconds=61))
    # simulate missing/stale last_seen but geo remains by removing only last_seen
    redis_client.zrem(store.last_seen_key, str(rider.id))

    from app.core.config import get_settings
    import app.modules.riders.service as rider_service
    settings = get_settings()
    old = settings.rider_redis_key_prefix
    old_ttl = settings.rider_location_ttl_seconds
    old_max = settings.rider_search_max_candidates
    old_store = rider_service._store
    settings.rider_redis_key_prefix = redis_namespace
    settings.rider_location_ttl_seconds = 60
    settings.rider_search_max_candidates = 50
    rider_service._store = lambda: RiderLocationStore(redis_client, key_prefix=redis_namespace, online_ttl_seconds=60)
    try:
        results = find_nearby_eligible_riders(db_session, latitude=11.0, longitude=76.0, radius_km=5, limit=10, now=now)
    finally:
        rider_service._store = old_store
        settings.rider_redis_key_prefix = old
        settings.rider_location_ttl_seconds = old_ttl
        settings.rider_search_max_candidates = old_max
    assert results == []

def test_redis_failure_does_not_acknowledge_update(monkeypatch, redis_client, redis_namespace, client, db_session) -> None:
    from app.core.config import get_settings
    import app.modules.riders.service as rider_service
    from app.modules.riders.location_store import RiderLocationStore
    from redis.exceptions import RedisError
    from app.common.constants import UserRole
    from tests.integration.helpers import auth_headers, create_user

    settings = get_settings()
    old_prefix, old_ttl = settings.rider_redis_key_prefix, settings.rider_location_ttl_seconds
    old_store = rider_service._store
    settings.rider_redis_key_prefix = redis_namespace
    settings.rider_location_ttl_seconds = 60
    store = RiderLocationStore(redis_client, key_prefix=redis_namespace, online_ttl_seconds=60)
    rider_service._store = lambda: store
    try:
        admin = create_user(db_session, role=UserRole.ADMIN)
        admin_headers = auth_headers(client, admin.email)
        r = client.post('/api/admin/riders', json={'full_name':'R','email':'rfail@example.com','password':'SecurePassword123','max_capacity':1}, headers=admin_headers).json()['rider']
        headers = auth_headers(client, 'rfail@example.com')

        def boom(*args, **kwargs):
            raise RedisError('boom')
        monkeypatch.setattr(store.redis, 'eval', boom)
        resp = client.post(f"/api/riders/{r['id']}/location", json={'lat': 11.0, 'lng': 76.0}, headers=headers)
        assert resp.status_code == 503
        assert store.get_location(r['id']) is None
    finally:
        rider_service._store = old_store
        settings.rider_redis_key_prefix = old_prefix
        settings.rider_location_ttl_seconds = old_ttl

def test_stale_nearest_does_not_hide_farther_eligible(redis_client, redis_namespace, db_session) -> None:
    store = _store(redis_client, redis_namespace)
    now = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    stale_near = create_rider(db_session, email="stalenear@example.com")
    eligible_far = create_rider(db_session, email="eligfar@example.com")
    store.record_location(stale_near.id, 11.0169, 76.9558, now=now - timedelta(seconds=120))
    store.record_location(eligible_far.id, 11.0300, 76.9558, now=now)

    from app.core.config import get_settings
    import app.modules.riders.service as rider_service
    settings = get_settings()
    old = settings.rider_redis_key_prefix
    old_ttl = settings.rider_location_ttl_seconds
    old_max = settings.rider_search_max_candidates
    old_store = rider_service._store
    settings.rider_redis_key_prefix = redis_namespace
    settings.rider_location_ttl_seconds = 60
    settings.rider_search_max_candidates = 50
    rider_service._store = lambda: RiderLocationStore(redis_client, key_prefix=redis_namespace, online_ttl_seconds=60)
    try:
        results = find_nearby_eligible_riders(db_session, latitude=11.0168, longitude=76.9558, radius_km=10, limit=1, now=now)
    finally:
        rider_service._store = old_store
        settings.rider_redis_key_prefix = old
        settings.rider_location_ttl_seconds = old_ttl
        settings.rider_search_max_candidates = old_max
    assert [r["rider_id"] for r in results] == [eligible_far.id]


def test_freshness_boundary_at_ttl(redis_client, redis_namespace) -> None:
    store = _store(redis_client, redis_namespace)
    rider_id = uuid.uuid4()
    now = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

    store.record_location(rider_id, 11.0, 76.0, now=now - timedelta(seconds=59, milliseconds=900))
    assert store.is_online(rider_id, now=now) is True

    # exactly at TTL boundary is stale/offline
    store.record_location(rider_id, 11.0, 76.0, now=now - timedelta(seconds=60))
    # record_location keeps newer state if called out of order; set boundary directly
    redis_client.zadd(store.last_seen_key, {str(rider_id): int((now - timedelta(seconds=60)).timestamp() * 1000)})
    assert store.is_online(rider_id, now=now) is False

    redis_client.zadd(store.last_seen_key, {str(rider_id): int((now - timedelta(seconds=61)).timestamp() * 1000)})
    assert store.is_online(rider_id, now=now) is False


def test_missing_heartbeat_is_not_eligible(redis_client, redis_namespace, db_session) -> None:
    now = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    rider = create_rider(db_session, email="nohb@example.com")
    import app.modules.riders.service as rider_service
    from app.core.config import get_settings
    settings = get_settings()
    old = (settings.rider_redis_key_prefix, settings.rider_location_ttl_seconds, settings.rider_search_max_candidates)
    old_store = rider_service._store
    settings.rider_redis_key_prefix = redis_namespace
    settings.rider_location_ttl_seconds = 60
    settings.rider_search_max_candidates = 50
    rider_service._store = lambda: RiderLocationStore(redis_client, key_prefix=redis_namespace, online_ttl_seconds=60)
    try:
        results = find_nearby_eligible_riders(db_session, latitude=11.0, longitude=76.0, radius_km=5, limit=10, now=now)
    finally:
        rider_service._store = old_store
        settings.rider_redis_key_prefix, settings.rider_location_ttl_seconds, settings.rider_search_max_candidates = old
    assert all(str(r["rider_id"]) != str(rider.id) for r in results)


def test_redis_unavailable_makes_search_fail_closed(redis_client, redis_namespace, db_session, monkeypatch) -> None:
    now = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    rider = create_rider(db_session, email="redisdown@example.com")
    store = RiderLocationStore(redis_client, key_prefix=redis_namespace, online_ttl_seconds=60)
    store.record_location(rider.id, 11.0, 76.0, now=now)
    import app.modules.riders.service as rider_service
    from app.core.config import get_settings
    from redis.exceptions import RedisError
    from app.core.exceptions import ServiceUnavailableError
    settings = get_settings()
    old = (settings.rider_redis_key_prefix, settings.rider_location_ttl_seconds, settings.rider_search_max_candidates)
    old_store = rider_service._store
    settings.rider_redis_key_prefix = redis_namespace
    settings.rider_location_ttl_seconds = 60
    settings.rider_search_max_candidates = 50
    broken = RiderLocationStore(redis_client, key_prefix=redis_namespace, online_ttl_seconds=60)
    monkeypatch.setattr(broken.redis, "geosearch", lambda *a, **k: (_ for _ in ()).throw(RedisError("down")))
    rider_service._store = lambda: broken
    try:
        with pytest.raises(ServiceUnavailableError):
            find_nearby_eligible_riders(db_session, latitude=11.0, longitude=76.0, radius_km=5, limit=10, now=now)
    finally:
        rider_service._store = old_store
        settings.rider_redis_key_prefix, settings.rider_location_ttl_seconds, settings.rider_search_max_candidates = old


def test_concurrent_location_updates_leave_consistent_state(redis_client, redis_namespace) -> None:
    import threading
    store = _store(redis_client, redis_namespace)
    rider_id = uuid.uuid4()
    base = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    errors = []
    def worker(i):
        try:
            store.record_location(rider_id, 11.0 + i * 0.001, 76.0 + i * 0.001, now=base + timedelta(seconds=i))
        except Exception as e:
            errors.append(e)
    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in threads: t.start()
    for t in threads: t.join()
    assert not errors
    loc = store.get_location(rider_id)
    assert loc is not None
    # must correspond to latest timestamp
    assert loc.last_seen_at == base + timedelta(seconds=19)
    assert loc.latitude == pytest.approx(11.0 + 19 * 0.001)
    assert loc.longitude == pytest.approx(76.0 + 19 * 0.001)
    # no partial state: geo/last_seen/hash all present and consistent
    assert redis_client.zscore(store.last_seen_key, str(rider_id)) is not None
    assert redis_client.geopos(store.geo_key, str(rider_id))[0] is not None
    assert redis_client.hgetall(store.location_key(rider_id))


def test_cleanup_is_bounded_by_batch_size(redis_client, redis_namespace) -> None:
    store = _store(redis_client, redis_namespace)
    now = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    for i in range(5):
        store.record_location(uuid.uuid4(), 11.0 + i * 0.001, 76.0, now=now - timedelta(seconds=120))
    result = store.cleanup_stale(now=now, batch_size=2)
    assert result["scanned"] == 2
    assert result["removed"] == 2
    # remaining stale still exist until next batch
    remaining = redis_client.zcount(store.last_seen_key, "-inf", int((now.timestamp() - 60) * 1000))
    assert remaining == 3


def test_cleanup_race_does_not_remove_fresh_update(redis_client, redis_namespace) -> None:
    import threading
    store = _store(redis_client, redis_namespace)
    rider_id = uuid.uuid4()
    now = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    stale = now - timedelta(seconds=120)
    fresh = now
    store.record_location(rider_id, 11.0, 76.0, now=stale)
    errors = []
    def do_cleanup():
        try:
            for _ in range(50):
                store.cleanup_stale(now=now, batch_size=100)
        except Exception as e:
            errors.append(e)
    def do_refresh():
        try:
            for _ in range(50):
                store.record_location(rider_id, 12.0, 77.0, now=fresh)
        except Exception as e:
            errors.append(e)
    t1 = threading.Thread(target=do_cleanup)
    t2 = threading.Thread(target=do_refresh)
    t1.start(); t2.start(); t1.join(); t2.join()
    assert not errors
    loc = store.get_location(rider_id)
    assert loc is not None
    assert loc.last_seen_at == fresh
    assert loc.latitude == pytest.approx(12.0)


def test_nearby_search_fails_closed_when_db_unavailable(redis_client, redis_namespace, db_session, monkeypatch) -> None:
    from sqlalchemy.exc import OperationalError
    import app.modules.riders.service as rider_service
    from app.core.config import get_settings
    settings = get_settings()
    old = (settings.rider_redis_key_prefix, settings.rider_location_ttl_seconds, settings.rider_search_max_candidates)
    old_store = rider_service._store
    settings.rider_redis_key_prefix = redis_namespace
    settings.rider_location_ttl_seconds = 60
    settings.rider_search_max_candidates = 50
    rider_service._store = lambda: RiderLocationStore(redis_client, key_prefix=redis_namespace, online_ttl_seconds=60)
    now = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    rider = create_rider(db_session, email="dbdown@example.com")
    store = RiderLocationStore(redis_client, key_prefix=redis_namespace, online_ttl_seconds=60)
    store.record_location(rider.id, 11.0, 76.0, now=now)

    class BrokenSession:
        def scalars(self, *a, **k):
            raise OperationalError("select", {}, Exception("db down"))
    try:
        with pytest.raises(OperationalError):
            find_nearby_eligible_riders(BrokenSession(), latitude=11.0, longitude=76.0, radius_km=5, limit=10, now=now)
    finally:
        rider_service._store = old_store
        settings.rider_redis_key_prefix, settings.rider_location_ttl_seconds, settings.rider_search_max_candidates = old
