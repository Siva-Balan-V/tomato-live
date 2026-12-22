import logging

from redis import Redis
from sqlalchemy import text

from app.core.config import settings
from app.database.session import engine

logger = logging.getLogger(__name__)


def check_postgresql() -> bool:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return True
    except Exception:
        logger.exception("PostgreSQL readiness check failed")
        return False


def check_redis() -> bool:
    client: Redis | None = None
    try:
        client = Redis.from_url(settings.redis_url, socket_connect_timeout=1, socket_timeout=1)
        return bool(client.ping())
    except Exception:
        logger.exception("Redis readiness check failed")
        return False
    finally:
        if client is not None:
            client.close()
