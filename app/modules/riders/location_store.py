from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
from typing import Any
from uuid import UUID

from redis import Redis
from redis.exceptions import RedisError

from app.core.config import settings
from app.core.exceptions import InvalidRequestError, ServiceUnavailableError

logger = logging.getLogger(__name__)

REDIS_GEO_MIN_LAT = -85.05112878
REDIS_GEO_MAX_LAT = 85.05112878
MIN_LNG = -180.0
MAX_LNG = 180.0

_UPDATE_LOCATION_LUA = """
local geo_key = KEYS[1]
local last_seen_key = KEYS[2]
local location_key = KEYS[3]
local rider_id = ARGV[1]
local lng = ARGV[2]
local lat = ARGV[3]
local now_ms = tonumber(ARGV[4])

local existing = redis.call('ZSCORE', last_seen_key, rider_id)
if existing then
  local existing_ms = tonumber(existing)
  if existing_ms and existing_ms > now_ms then
    return {0, tostring(existing_ms)}
  end
end

redis.call('GEOADD', geo_key, lng, lat, rider_id)
redis.call('ZADD', last_seen_key, now_ms, rider_id)
redis.call('HSET', location_key,
  'rider_id', rider_id,
  'lat', lat,
  'lng', lng,
  'last_seen_at_ms', tostring(now_ms)
)
return {1, tostring(now_ms)}
"""

_CLEANUP_STALE_LUA = """
local geo_key = KEYS[1]
local last_seen_key = KEYS[2]
local key_prefix = ARGV[1]
local cutoff_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local stale_ids = redis.call('ZRANGEBYSCORE', last_seen_key, '-inf', cutoff_ms, 'LIMIT', 0, limit)
local removed = 0
for i, rider_id in ipairs(stale_ids) do
  local score = redis.call('ZSCORE', last_seen_key, rider_id)
  if score then
    local score_ms = tonumber(score)
    if score_ms and score_ms <= cutoff_ms then
      redis.call('ZREM', last_seen_key, rider_id)
      redis.call('ZREM', geo_key, rider_id)
      redis.call('DEL', key_prefix .. rider_id .. ':location')
      removed = removed + 1
    end
  end
end
return {removed, #stale_ids}
"""


@dataclass(frozen=True)
class RiderLocation:
    rider_id: UUID
    latitude: float
    longitude: float
    last_seen_at: datetime


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _now_ms(now: datetime | None = None) -> int:
    current = now or utc_now()
    return int(current.timestamp() * 1000)


def _ms_to_datetime(value_ms: int) -> datetime:
    return datetime.fromtimestamp(value_ms / 1000, tz=timezone.utc)


def _as_uuid(value: str | UUID) -> UUID:
    if isinstance(value, UUID):
        return value
    return UUID(str(value))


def normalize_coordinates(latitude: float, longitude: float) -> tuple[float, float]:
    if isinstance(latitude, bool) or isinstance(longitude, bool):
        raise InvalidRequestError("Latitude and longitude must be numeric values")
    if not isinstance(latitude, (int, float)) or not isinstance(longitude, (int, float)):
        raise InvalidRequestError("Latitude and longitude must be numeric values")
    lat = float(latitude)
    lng = float(longitude)
    if not isfinite(lat) or not isfinite(lng):
        raise InvalidRequestError("Latitude and longitude must be finite values")
    if lat < -90.0 or lat > 90.0:
        raise InvalidRequestError("Latitude must be between -90 and 90 degrees")
    if lng < MIN_LNG or lng > MAX_LNG:
        raise InvalidRequestError("Longitude must be between -180 and 180 degrees")
    if lat < REDIS_GEO_MIN_LAT or lat > REDIS_GEO_MAX_LAT:
        raise InvalidRequestError("Latitude is outside the supported Redis GEO range")
    return lat, lng


class RiderLocationStore:
    def __init__(
        self,
        redis_client: Redis,
        *,
        key_prefix: str | None = None,
        online_ttl_seconds: int | None = None,
    ) -> None:
        self.redis = redis_client
        self.key_prefix = (key_prefix or settings.rider_redis_key_prefix).strip()
        self.online_ttl_seconds = int(online_ttl_seconds or settings.rider_location_ttl_seconds)

    @property
    def geo_key(self) -> str:
        return f"{self.key_prefix}:riders:geo"

    @property
    def last_seen_key(self) -> str:
        return f"{self.key_prefix}:riders:last_seen"

    def location_key(self, rider_id: UUID | str) -> str:
        return f"{self.key_prefix}:rider:{rider_id}:location"

    def _execute(self, func, *args, **kwargs):
        try:
            return func(*args, **kwargs)
        except RedisError as exc:
            logger.warning("Redis operation failed: %s", exc.__class__.__name__)
            raise ServiceUnavailableError("Location service temporarily unavailable") from exc

    def record_location(self, rider_id: UUID | str, latitude: float, longitude: float, *, now: datetime | None = None) -> RiderLocation:
        lat, lng = normalize_coordinates(latitude, longitude)
        rider_id = _as_uuid(rider_id)
        now_ms = _now_ms(now)
        result = self._execute(
            self.redis.eval,
            _UPDATE_LOCATION_LUA,
            3,
            self.geo_key,
            self.last_seen_key,
            self.location_key(rider_id),
            str(rider_id),
            str(lng),
            str(lat),
            now_ms,
        )
        stored_ms = int(result[1])
        # when an older update arrives we keep the newer stored timestamp/coords
        if int(result[0]) == 0:
            existing = self.get_location(rider_id)
            if existing is not None:
                return existing
            return RiderLocation(rider_id=rider_id, latitude=lat, longitude=lng, last_seen_at=_ms_to_datetime(stored_ms))
        return RiderLocation(rider_id=rider_id, latitude=lat, longitude=lng, last_seen_at=_ms_to_datetime(stored_ms))

    def get_location(self, rider_id: UUID | str) -> RiderLocation | None:
        rider_id = _as_uuid(rider_id)
        data = self._execute(self.redis.hgetall, self.location_key(rider_id))
        if not data:
            return None
        try:
            return RiderLocation(
                rider_id=rider_id,
                latitude=float(data["lat"]),
                longitude=float(data["lng"]),
                last_seen_at=_ms_to_datetime(int(data["last_seen_at_ms"])),
            )
        except (KeyError, TypeError, ValueError):
            return None

    def get_last_seen_at(self, rider_id: UUID | str) -> datetime | None:
        rider_id = _as_uuid(rider_id)
        score = self._execute(self.redis.zscore, self.last_seen_key, str(rider_id))
        if score is None:
            return None
        return _ms_to_datetime(int(score))

    def is_online(self, rider_id: UUID | str, *, now: datetime | None = None) -> bool:
        last_seen = self.get_last_seen_at(rider_id)
        if last_seen is None:
            return False
        age = (now or utc_now()) - last_seen
        return age.total_seconds() < self.online_ttl_seconds

    def remove_rider(self, rider_id: UUID | str) -> None:
        rider_id = _as_uuid(rider_id)
        pipe = self.redis.pipeline(transaction=True)
        pipe.zrem(self.geo_key, str(rider_id))
        pipe.zrem(self.last_seen_key, str(rider_id))
        pipe.delete(self.location_key(rider_id))
        self._execute(pipe.execute)

    def search_nearby(
        self,
        *,
        latitude: float,
        longitude: float,
        radius_km: float,
        limit: int,
        complete_radius: bool = False,
    ) -> list[dict[str, Any]]:
        lat, lng = normalize_coordinates(latitude, longitude)
        if not isfinite(radius_km) or radius_km <= 0:
            raise InvalidRequestError("radius_km must be a positive number")
        max_radius = settings.rider_search_max_radius_km
        if radius_km > max_radius:
            raise InvalidRequestError(f"radius_km must not exceed {max_radius}")
        if limit < 1 or limit > settings.rider_search_max_candidates:
            raise InvalidRequestError(
                f"limit must be between 1 and {settings.rider_search_max_candidates}"
            )

        # bounded over-fetch so stale/ineligible rows do not hide eligible riders
        fetch_count = min(max(limit * 5, limit), settings.rider_search_max_candidates)
        raw = self._execute(
            self.redis.geosearch,
            self.geo_key,
            longitude=lng,
            latitude=lat,
            radius=radius_km,
            unit="km",
            withdist=True,
            withcoord=True,
            count=None if complete_radius else fetch_count,
            sort="ASC",
        )
        candidates: list[dict[str, Any]] = []
        for entry in raw or []:
            # redis-py returns (member, distance, [lon, lat]) with withdist+withcoord
            try:
                member, distance, coords = entry
                rider_id = _as_uuid(member)
                candidates.append(
                    {
                        "rider_id": rider_id,
                        "distance_km": float(distance),
                        "longitude": float(coords[0]),
                        "latitude": float(coords[1]),
                    }
                )
            except Exception:
                continue
        return candidates

    def get_last_seen_map(self, rider_ids: list[UUID]) -> dict[UUID, datetime]:
        if not rider_ids:
            return {}
        pipe = self.redis.pipeline(transaction=False)
        for rider_id in rider_ids:
            pipe.zscore(self.last_seen_key, str(rider_id))
        scores = self._execute(pipe.execute)
        result: dict[UUID, datetime] = {}
        for rider_id, score in zip(rider_ids, scores, strict=False):
            if score is not None:
                result[rider_id] = _ms_to_datetime(int(score))
        return result

    def cleanup_stale(self, *, now: datetime | None = None, batch_size: int = 100) -> dict[str, int]:
        if batch_size < 1 or batch_size > 1000:
            raise InvalidRequestError("batch_size must be between 1 and 1000")
        now_ms = _now_ms(now)
        cutoff_ms = now_ms - (self.online_ttl_seconds * 1000)
        result = self._execute(
            self.redis.eval,
            _CLEANUP_STALE_LUA,
            2,
            self.geo_key,
            self.last_seen_key,
            f"{self.key_prefix}:rider:",
            cutoff_ms,
            batch_size,
        )
        removed, scanned = int(result[0]), int(result[1])
        if removed or scanned:
            logger.info("Rider stale cleanup scanned=%s removed=%s", scanned, removed)
        return {"scanned": scanned, "removed": removed, "cutoff_ms": cutoff_ms}
