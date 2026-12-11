import logging

from celery import shared_task
from django.db import transaction

from apps.common import audit
from apps.inventory.services import reopen_if_available
from apps.payments import psp_client
from apps.payments.psp_client import PspError, PspRejected

from .models import Refund
from .services import (requeue_stale_cancellations, resubmit_stale_refunds, run_event_cancellation,
                       sweep_flagged_payments)

logger = logging.getLogger("apps.refunds")

MAX_RETRIES = 8


def _fail(refund_id: int, error: str, *, rejected: bool = False) -> None:
    with transaction.atomic():
        refund = Refund.objects.select_for_update().get(pk=refund_id)
        if refund.status != Refund.Status.PENDING:
            return
        refund.status, refund.error, refund.rejected = Refund.Status.FAILED, error[:500], rejected
        refund.save(update_fields=["status", "error", "rejected", "updated_at"])
        audit.record("refund.failed", refund, data={"error": refund.error, "amount_cents": refund.amount_cents,
                                                    "rejected": rejected})
    logger.error("refund_failed", extra={"refund": refund_id, "error": error})


@shared_task(name="refunds.submit_refund", bind=True, autoretry_for=(PspError,), retry_backoff=True,
             max_retries=MAX_RETRIES)
def submit_refund(self, refund_id: int) -> str:
    """Send a PENDING refund to the PSP with its idempotency key (a retry or a duplicate task gets the original
    PSP refund back). Transient errors (timeouts, 5xx) retry with backoff, then FAILED; a 4xx is permanent: FAILED
    at once. FAILED keeps the order/items as refunded (money is owed; an admin retry comes in Task 17)."""
    refund = Refund.objects.select_related("payment").get(pk=refund_id)
    if refund.status != Refund.Status.PENDING:
        return refund.status
    if refund.payment is None or not refund.payment.psp_payment_id:
        _fail(refund_id, "no PSP payment to refund against")
        return Refund.Status.FAILED
    try:
        result = psp_client.refund(refund.payment.psp_payment_id, refund.amount_cents,
                                   idempotency_key=refund.idempotency_key)
    except PspRejected as exc:
        _fail(refund_id, f"rejected by PSP ({exc.status_code}): {exc}", rejected=True)
        return Refund.Status.FAILED
    except PspError as exc:
        if self.request.retries >= self.max_retries:
            _fail(refund_id, f"PSP unavailable after {self.request.retries} retries: {exc}")
            return Refund.Status.FAILED
        logger.warning("refund_retry", extra={"refund": refund_id, "retries": self.request.retries})
        raise  # autoretry_for: retried with exponential backoff
    with transaction.atomic():
        updated = Refund.objects.filter(pk=refund_id, status=Refund.Status.PENDING).update(
            status=Refund.Status.SUCCEEDED, psp_refund_id=result.refund_id)
        if updated:
            refund.refresh_from_db()
            audit.record("refund.succeeded", refund, data={"psp_refund_id": result.refund_id,
                                                           "amount_cents": refund.amount_cents})
    return Refund.Status.SUCCEEDED


@shared_task(name="refunds.reopen_sales")
def reopen_sales(event_id: int) -> bool:
    """Scheduled on commit by a refund of a sold_out event: back to on_sale if tickets are free again."""
    return reopen_if_available(event_id)


@shared_task(name="refunds.resubmit_stale")
def resubmit_stale() -> int:
    return resubmit_stale_refunds()


@shared_task(name="refunds.sweep_flagged_payments")
def sweep_flagged() -> int:
    return sweep_flagged_payments()


@shared_task(name="refunds.refund_cancelled_event")
def refund_cancelled_event(job_id: int) -> str:
    """Mass refund of a cancelled event (see `services.run_event_cancellation`); safe to run again."""
    return run_event_cancellation(job_id)


@shared_task(name="refunds.requeue_stale_cancellations")
def requeue_stale_cancellation_jobs() -> int:
    return requeue_stale_cancellations()
