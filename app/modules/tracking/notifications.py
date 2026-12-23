from uuid import UUID

from redis.exceptions import RedisError

from app.core.config import settings
from app.core.redis import get_redis_client


def tracking_channel() -> str:
    return f"{settings.rider_redis_key_prefix}:tracking:changes"


def _publish(message: str) -> None:
    try:
        get_redis_client().publish(tracking_channel(), message)
    except RedisError:
        # Tracking hints must not fail an already committed write.
        pass


def notify_order_changed(order_id: UUID) -> None:
    _publish(f"order:{order_id}")


def notify_rider_changed(rider_id: UUID) -> None:
    _publish(f"rider:{rider_id}")
