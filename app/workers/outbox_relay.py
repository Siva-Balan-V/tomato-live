import logging
import signal
from threading import Event
from time import monotonic

from app.core.config import settings
from app.modules.dispatch.outbox import publish_pending_outbox_events, run_outbox_retention
from app.workers.dispatch_tasks import reconcile

logger = logging.getLogger(__name__)
RECONCILE_INTERVAL_SECONDS = 30
RETENTION_INTERVAL_SECONDS = 60


def run_relay(stop: Event) -> None:
    next_reconcile = monotonic()
    next_retention = monotonic()
    while not stop.is_set():
        if monotonic() >= next_reconcile:
            try:
                reconcile()
            except Exception as exc:
                logger.error("dispatch_reconcile_failed error_code=%s", type(exc).__name__)
            next_reconcile = monotonic() + RECONCILE_INTERVAL_SECONDS

        if stop.is_set():
            break
        try:
            publish_pending_outbox_events()
        except Exception as exc:
            logger.error("outbox_poll_failed error_code=%s", type(exc).__name__)

        if not stop.is_set() and monotonic() >= next_retention:
            try:
                deleted = run_outbox_retention()
                if deleted:
                    logger.info("outbox_retention_deleted count=%d", deleted)
            except Exception as exc:
                logger.error("outbox_retention_failed error_code=%s", type(exc).__name__)
            next_retention = monotonic() + RETENTION_INTERVAL_SECONDS

        stop.wait(settings.outbox_poll_interval_seconds)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    stop = Event()

    def request_stop(_signum: int, _frame: object) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    run_relay(stop)


if __name__ == "__main__":
    main()
