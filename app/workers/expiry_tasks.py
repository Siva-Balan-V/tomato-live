from app.workers.celery_app import celery_app


@celery_app.task(name="expiry.expire_payment_authorizations")
def expire_payment_authorizations() -> int:
    return 0
