from celery import Celery

from app.core.config import settings

celery_app = Celery(
    "tomato-live",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["app.workers.dispatch_tasks"],
)
celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    task_default_queue="celery",
    worker_prefetch_multiplier=1,
    broker_transport_options={
        # Let the outbox schedule retries, including when opening a publish channel fails.
        "max_retries": 0,
        "socket_connect_timeout": settings.redis_socket_timeout_seconds,
        "socket_timeout": settings.redis_socket_timeout_seconds,
    },
)
