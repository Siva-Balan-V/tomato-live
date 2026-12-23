from uuid import UUID

from app.database.session import SessionLocal
from app.workers.celery_app import celery_app


@celery_app.task(
    name="dispatch.run_attempt", acks_late=True, reject_on_worker_lost=True, ignore_result=True
)
def run_attempt(dispatch_id: str) -> None:
    from app.modules.dispatch import service

    with SessionLocal() as db:
        service.run_attempt(db, UUID(dispatch_id))


@celery_app.task(
    name="dispatch.expire_offer", acks_late=True, reject_on_worker_lost=True, ignore_result=True
)
def expire_offer(offer_id: str) -> None:
    from app.modules.dispatch import service

    with SessionLocal() as db:
        service.expire_offer(db, UUID(offer_id))


@celery_app.task(name="dispatch.reconcile", ignore_result=True)
def reconcile() -> None:
    from app.modules.dispatch import service

    with SessionLocal.begin() as db:
        service.reconcile(db)
