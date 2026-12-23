import pytest
from redis.exceptions import RedisError

from app.core.exceptions import InvalidRequestError, ServiceUnavailableError
from app.modules.riders.location_store import RiderLocationStore


class FakeRedis:
    def __init__(self, fail=False):
        self.fail = fail
    def eval(self, *a, **k):
        if self.fail:
            raise RedisError('down')
        return [1, '1000']
    def hgetall(self, key):
        return {}
    def zscore(self, key, member):
        return None


def test_record_location_redis_failure_maps_to_503() -> None:
    store = RiderLocationStore(FakeRedis(fail=True), key_prefix='t', online_ttl_seconds=60)
    with pytest.raises(ServiceUnavailableError):
        store.record_location('11111111-1111-1111-1111-111111111111', 1.0, 2.0)


def test_search_validates_inputs() -> None:
    store = RiderLocationStore(FakeRedis(), key_prefix='t', online_ttl_seconds=60)
    with pytest.raises(InvalidRequestError):
        store.search_nearby(latitude=0, longitude=0, radius_km=0, limit=10)
    with pytest.raises(InvalidRequestError):
        store.search_nearby(latitude=0, longitude=0, radius_km=1, limit=0)
