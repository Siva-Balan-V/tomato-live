from math import asin, ceil, cos, radians, sin, sqrt

from app.common.constants import OrderStatus
from app.core.config import settings

Coordinates = tuple[float, float]
EARTH_RADIUS_KM = 6371.0088


def haversine_km(origin: Coordinates, destination: Coordinates) -> float:
    lat1, lng1 = map(radians, origin)
    lat2, lng2 = map(radians, destination)
    a = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lng2 - lng1) / 2) ** 2
    return 2 * EARTH_RADIUS_KM * asin(sqrt(min(1.0, max(0.0, a))))


def estimate_eta_seconds(
    status: OrderStatus,
    *,
    rider_online: bool | None = None,
    rider: Coordinates | None = None,
    pickup: Coordinates | None = None,
    delivery: Coordinates | None = None,
    picked_up: bool = False,
) -> int | None:
    if status == OrderStatus.DELIVERED:
        return 0
    if status == OrderStatus.CANCELLED or not rider_online or rider is None or delivery is None:
        return None

    if picked_up or status == OrderStatus.PICKED_UP:
        distance_km = haversine_km(rider, delivery)
    elif pickup is not None:
        distance_km = haversine_km(rider, pickup) + haversine_km(pickup, delivery)
    else:
        return None

    speed_kmh = getattr(settings, "tracking_speed_kmh", 25.0)
    road_factor = getattr(settings, "tracking_road_factor", 1.25)
    return ceil(distance_km * road_factor * 3600 / speed_kmh)
