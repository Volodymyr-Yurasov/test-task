"""Payments: start a PSP session for a pending order and apply signed PSP webhooks.

Lock order: Payment row (FOR UPDATE) -> Order row (inside `finalize_paid_order`). `start_payment` locks only the
Order row (and INSERTs a Payment), so the two paths cannot deadlock.
"""
import logging
from datetime import datetime, timezone as dt_timezone

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.common import audit
from apps.sales.models import Order

from . import psp_client
from .models import Payment, WebhookEvent

logger = logging.getLogger("apps.payments")

EVENT_TYPES = {"payment.succeeded": Payment.Status.SUCCEEDED, "payment.failed": Payment.Status.FAILED}


class OrderNotPayable(Exception):
    """Only a PENDING_PAYMENT, unexpired order may start a payment."""


class InvalidEvent(Exception):
    """A correctly signed webhook whose JSON does not match the PSP event contract."""


def start_payment(order: Order) -> Payment:
    """Return the order's live (CREATED) payment, or open a PSP session for it.

    Locks the Order row for the whole call, so concurrent checkout replays serialize and only one session is
    opened per order. The PSP call (5 s timeout) happens under that lock but never inside the checkout
    transaction. Raises `OrderNotPayable` (409) or `psp_client.PspError` (503; nothing is stored, a replay retries).
    """
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if locked.status != Order.Status.PENDING_PAYMENT or (
                locked.expires_at is not None and locked.expires_at <= timezone.now()):
            raise OrderNotPayable("The order cannot be paid.")
        live = Payment.objects.filter(order=locked, status=Payment.Status.CREATED).first()
        if live is not None:
            return live
        currency = settings.PAYMENT_CURRENCY
        session = psp_client.create_session(locked.total_cents, locked.number, settings.PSP_CALLBACK_URL,
                                            currency=currency)
        payment = Payment.objects.create(
            organization_id=locked.organization_id, order=locked, psp_session_id=session.session_id,
            payment_url=session.payment_url, amount_cents=locked.total_cents, currency=currency)
        audit.record("payment.created", payment, data={"order": locked.number, "session": session.session_id,
                                                       "amount_cents": payment.amount_cents})
        return payment


def finalize_paid_order(payment: Payment) -> bool:
    """PLACEHOLDER until Task 11 replaces the body (sell seats, convert the hold, redeem the promo, late-payment
    path). For now: lock the order, PENDING_PAYMENT/EXPIRED -> PAID, set paid_at, audit `order.paid`.
    Idempotent: returns False when the order was already past that point."""
    with transaction.atomic():
        order = Order.objects.select_for_update().get(pk=payment.order_id)
        if order.status not in (Order.Status.PENDING_PAYMENT, Order.Status.EXPIRED):
            return False
        order.status, order.paid_at = Order.Status.PAID, timezone.now()
        order.save(update_fields=["status", "paid_at"])
        audit.record("order.paid", order, data={"payment": payment.psp_payment_id,
                                                "session": payment.psp_session_id})
        return True


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_str(v) -> bool:
    return isinstance(v, str) and 0 < len(v) <= 64


def validate_event(event) -> None:
    """Raise InvalidEvent unless `event` has the PSP shape {id, type, created, data{session_id, payment_id,
    amount_cents, currency}} with a known type."""
    if not isinstance(event, dict) or not _is_str(event.get("id")) or event.get("type") not in EVENT_TYPES \
            or not _is_int(event.get("created")) or not 0 < event["created"] < 4_000_000_000 \
            or not isinstance(event.get("data"), dict):
        raise InvalidEvent("malformed event")
    data = event["data"]
    if not (_is_str(data.get("session_id")) and _is_str(data.get("payment_id")) and _is_int(data.get("amount_cents"))
            and isinstance(data.get("currency"), str) and len(data["currency"]) == 3):
        raise InvalidEvent("malformed event data")


def _apply(event: dict) -> str:
    data = event["data"]
    payment = Payment.objects.select_for_update().filter(psp_session_id=data["session_id"]).first()
    if payment is None:
        return "ignored_unknown_session"
    if (data["amount_cents"] != payment.amount_cents or data["currency"].upper() != payment.currency
            or (payment.psp_payment_id and payment.psp_payment_id != data["payment_id"])):
        return "ignored_mismatch"
    created = datetime.fromtimestamp(event["created"], tz=dt_timezone.utc)
    if payment.last_event_at is None or created > payment.last_event_at:
        payment.last_event_at = created
    if not payment.psp_payment_id and Payment.objects.filter(psp_payment_id=data["payment_id"]).exists():
        return "ignored_mismatch"  # that PSP payment already belongs to another session (unique column)
    target = EVENT_TYPES[event["type"]]
    # state-driven, not timestamp-driven: SUCCEEDED is terminal; FAILED -> SUCCEEDED is allowed (money is real)
    if payment.status == Payment.Status.SUCCEEDED or payment.status == target:
        payment.save(update_fields=["last_event_at", "updated_at"])
        return "ignored_stale"
    payment.status, payment.psp_payment_id = target, data["payment_id"]
    payment.save(update_fields=["status", "psp_payment_id", "last_event_at", "updated_at"])
    if target == Payment.Status.SUCCEEDED:
        if finalize_paid_order(payment):
            return "succeeded"
        # money is real but the order is already paid (by a sibling session) or not payable any more
        payment.needs_refund = True
        payment.save(update_fields=["needs_refund", "updated_at"])
        order_status = Order.objects.values_list("status", flat=True).get(pk=payment.order_id)
        audit.record("payment.duplicate_charge", payment, data={
            "payment": payment.psp_payment_id, "session": payment.psp_session_id, "order_status": order_status,
            "amount_cents": payment.amount_cents})
        logger.warning("payment_duplicate_charge", extra={"session_id": payment.psp_session_id,
                                                          "payment_id": payment.psp_payment_id,
                                                          "order_status": order_status})
        return "duplicate_charge"
    return "failed"  # the order stays PENDING_PAYMENT; its hold expires on its own schedule


def apply_webhook(event: dict) -> str:
    """Apply one verified PSP event exactly once. Returns duplicate | ignored_unknown_session | ignored_mismatch |
    ignored_stale | failed | succeeded | duplicate_charge (succeeded, but the order was already paid or is not
    payable: payment flagged `needs_refund`). Raises InvalidEvent for a malformed event (nothing stored).

    The event-id INSERT (dedupe) and the state change commit together: a concurrent copy blocks on the unique
    index until the first commits, then gets IntegrityError -> "duplicate"; if the first rolls back, the copy
    proceeds. No read-then-write check."""
    validate_event(event)
    with transaction.atomic():
        try:
            with transaction.atomic():  # savepoint: the IntegrityError must not poison the outer transaction
                record = WebhookEvent.objects.create(psp_event_id=event["id"], type=event["type"], payload=event)
        except IntegrityError:
            return "duplicate"
        outcome = _apply(event)
        record.outcome = outcome
        record.save(update_fields=["outcome"])
        return outcome
