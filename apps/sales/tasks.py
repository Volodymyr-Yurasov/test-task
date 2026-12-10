from celery import shared_task

from .holds import expire_due_holds


@shared_task(name="sales.expire_holds")
def expire_holds() -> int:
    return expire_due_holds()
