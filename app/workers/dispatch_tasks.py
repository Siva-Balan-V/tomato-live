from app.workers.celery_app import celery_app


@celery_app.task(name="dispatch.assign_rider")
def assign_rider(order_id: str) -> str:
    return order_id
