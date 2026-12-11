"""Payments: start a PSP session for a pending order and apply signed PSP webhooks.

Lock order (D-11.1): Payment row (FOR UPDATE) -> Order -> Event FOR SHARE -> EventSeats -> GA EventSections ->
seated EventSections -> Hold -> PromoCode (inside `finalize_paid_order`). `start_payment` locks only the Order row
(and INSERTs a Payment), so the two paths cannot deadlock.
"""
import logging
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone as dt_timezone
from enum import StrEnum

from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from apps.catalog.models import Event
from apps.common import audit
from apps.inventory.exceptions import CapacityExceeded, InventoryStateError, SeatsUnavailable
from apps.inventory.models import EventSeat
from apps.inventory.services import (adjust_sold_count, claim_general_admission, claim_seats, mark_sold,
                                     unsold_count)
from apps.sales.holds import CANCEL_EVENT_CANCELLED, CANCEL_HOLD_RELEASED
from apps.sales.models import Hold, Order, OrderItem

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


class FinalizeOutcome(StrEnum):
    PAID = "paid"                    # honored: tickets sold, hold converted, promo redeemed
    LATE_REFUNDED = "late_refunded"  # inventory/promo lost or event closed: order CANCELLED, money queued back
    NOT_PAYABLE = "not_payable"      # order already PAID/refunded/CANCELLED: nothing changed (caller flags it)


@dataclass(frozen=True)
class Finalized:
    order: Order
    outcome: FinalizeOutcome


class _CannotHonor(Exception):
    """Internal: roll the sale savepoint back (promo has no free slot)."""


CANCEL_INVENTORY_LOST = "late_payment_inventory_lost"
CANCEL_EVENT_CLOSED = "late_payment_event_closed"


def request_auto_refund(order: Order, payment: Payment, reason: str) -> None:
    """Flag the payment (`needs_refund`: the money is not kept), audit `refund.requested` and create the full
    payment-level Refund in the same transaction (`refund_payment`, key `late:{payment.id}`); the PSP call happens
    after commit. Caller holds Payment -> Order locks (first in the refund lock order)."""
    from apps.refunds.services import refund_payment  # lazy: refunds imports payments models

    key = f"late:{payment.pk}"
    payment.needs_refund = True
    payment.save(update_fields=["needs_refund", "updated_at"])
    audit.record("refund.requested", payment, data={
        "order": order.number, "reason": reason, "amount_cents": payment.amount_cents, "include_fee": True,
        "idempotency_key": key})
    logger.warning("payment_auto_refund_requested", extra={
        "order": order.number, "session_id": payment.psp_session_id, "payment_id": payment.psp_payment_id,
        "reason": reason})
    refund_payment(payment, "late_payment", key)


def _is_late(order: Order, hold: Hold | None, now) -> bool:
    return (order.status != Order.Status.PENDING_PAYMENT
            or (order.expires_at is not None and order.expires_at <= now)
            or (hold is not None and (hold.status != Hold.Status.ACTIVE or hold.expires_at <= now)))


def _sell(order: Order, event: Event, now) -> bool:
    """Claim and sell the order's tickets (lock order D-11.1). Raises SeatsUnavailable / CapacityExceeded /
    InventoryStateError / _CannotHonor; the caller's savepoint rolls everything back. Returns True when the
    event may now be sold out."""
    from apps.promos.services import redeem_promo  # lazy: promos imports sales models

    items = list(order.items.select_related("event_seat").order_by("id"))
    seat_items = {i.event_seat_id: i for i in items if i.event_seat_id}
    ga = Counter(i.section_id for i in items if not i.event_seat_id)
    catalog_seat_ids = sorted(i.event_seat.seat_id for i in seat_items.values())
    # claims count our own hold's seats/tickets as free whatever its state; a seat another buyer holds or bought
    # is not, so a seat can never be sold twice (the one_sold_item_per_seat constraint is only the backstop)
    seats = claim_seats(event, catalog_seat_ids, now, ignore_hold_id=order.hold_id) if catalog_seat_ids else []
    ga_rows = [(claim_general_admission(event, sid, q, now, ignore_hold_id=order.hold_id), q)
               for sid, q in sorted(ga.items())]
    for row, q in ga_rows:  # GA EventSections, ascending section id, already locked by the claim
        adjust_sold_count(row, q)
    mark_sold(seats)  # seated EventSections, ascending section id
    for es in seats:
        es.order_item_id = seat_items[es.pk].pk
    EventSeat.objects.bulk_update(seats, ["order_item"])
    OrderItem.objects.filter(order=order, status=OrderItem.Status.PENDING).update(status=OrderItem.Status.SOLD)
    if order.hold_id:
        Hold.objects.select_for_update().filter(pk=order.hold_id).update(status=Hold.Status.CONVERTED)
    if order.promo_id and not redeem_promo(order, now):  # PromoCode row: always the last lock
        raise _CannotHonor("promo exhausted")
    return unsold_count(event) == 0


def _cancel_and_refund(order: Order, payment: Payment, cancel_reason: str) -> Finalized:
    """Money is always returned; inventory is never touched (whatever the sale attempt did was rolled back)."""
    from apps.promos.services import release_promo  # lazy: promos imports sales models

    order.status, order.cancel_reason = Order.Status.CANCELLED, cancel_reason
    order.save(update_fields=["status", "cancel_reason"])
    OrderItem.objects.filter(order=order, status=OrderItem.Status.PENDING).update(status=OrderItem.Status.VOID)
    release_promo(order)
    audit.record("order.cancelled", order, data={"reason": cancel_reason, "payment": payment.psp_payment_id})
    request_auto_refund(order, payment, "late_payment")
    return Finalized(order, FinalizeOutcome.LATE_REFUNDED)


def finalize_paid_order(payment: Payment, now=None) -> Finalized:
    """Turn a succeeded payment into a PAID order, or cancel the order and queue a full refund.

    Lock order (D-11.1, keep it everywhere): Payment (caller) -> Order -> Event FOR SHARE -> EventSeat rows (one
    claim_seats) -> GA EventSections (asc id) -> seated EventSections (mark_sold) -> Hold -> PromoCode.
    - Order not PENDING_PAYMENT/EXPIRED/CANCELLED("hold_released"|"event_cancelled") -> NOT_PAYABLE, nothing changes (the caller flags the duplicate charge).
    - Event not on_sale/sold_out -> CANCELLED `late_payment_event_closed` + refund.
    - Otherwise the tickets are re-claimed (own hold counts as free, also when it is EXPIRED/RELEASED: the
      "late" path). All free and promo redeemable -> PAID; else CANCELLED `late_payment_inventory_lost` + refund.
    After commit: `send_tickets`, and the sold-out check when nothing may be left (never inside this transaction).
    """
    from apps.sales.tasks import check_sold_out, send_tickets  # lazy: tasks import sales/inventory services

    with transaction.atomic():
        order = Order.objects.select_for_update(of=("self",)).get(pk=payment.order_id)
        # a buyer-released hold or a cancelled event cancels the pending order; money that still arrives for it
        # takes the late path (an event_cancelled order then always hits "event closed": payment-level refund)
        released = order.status == Order.Status.CANCELLED and order.cancel_reason in (CANCEL_HOLD_RELEASED,
                                                                                      CANCEL_EVENT_CANCELLED)
        if order.status not in (Order.Status.PENDING_PAYMENT, Order.Status.EXPIRED) and not released:
            return Finalized(order, FinalizeOutcome.NOT_PAYABLE)
        with connection.cursor() as cur:  # FOR SHARE: a concurrent transition (FOR UPDATE) waits or went first
            cur.execute("SELECT status FROM catalog_event WHERE id = %s FOR SHARE", [order.event_id])
            event_status = cur.fetchone()[0]
        if event_status not in (Event.Status.ON_SALE, Event.Status.SOLD_OUT):
            return _cancel_and_refund(order, payment, CANCEL_EVENT_CLOSED)
        now = now or timezone.now()  # read after the locks
        event = Event.objects.get(pk=order.event_id)
        hold = Hold.objects.filter(pk=order.hold_id).first() if order.hold_id else None
        late = _is_late(order, hold, now)
        try:
            with transaction.atomic():  # savepoint: a failed claim or redeem leaves inventory untouched
                maybe_sold_out = _sell(order, event, now)
        except (SeatsUnavailable, CapacityExceeded, InventoryStateError, _CannotHonor):
            return _cancel_and_refund(order, payment, CANCEL_INVENTORY_LOST)
        order.status, order.paid_at, order.cancel_reason = Order.Status.PAID, now, ""
        order.save(update_fields=["status", "paid_at", "cancel_reason"])
        audit.record("order.paid", order, data={"payment": payment.psp_payment_id,
                                                "session": payment.psp_session_id, "late": late})
        send_tickets.delay_on_commit(order.id)
        if maybe_sold_out and event_status == Event.Status.ON_SALE:
            check_sold_out.delay_on_commit(order.event_id)
        return Finalized(order, FinalizeOutcome.PAID)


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
        result = finalize_paid_order(payment)
        if result.outcome == FinalizeOutcome.PAID:
            return "succeeded"
        if result.outcome == FinalizeOutcome.LATE_REFUNDED:
            return "late_refunded"  # order CANCELLED, payment flagged + Refund created by request_auto_refund
        # money is real but the order is already paid (by a sibling session) or cancelled/refunded
        payment.needs_refund = True
        payment.save(update_fields=["needs_refund", "updated_at"])
        order_status = Order.objects.values_list("status", flat=True).get(pk=payment.order_id)
        audit.record("payment.duplicate_charge", payment, data={
            "payment": payment.psp_payment_id, "session": payment.psp_session_id, "order_status": order_status,
            "amount_cents": payment.amount_cents})
        logger.warning("payment_duplicate_charge", extra={"session_id": payment.psp_session_id,
                                                          "payment_id": payment.psp_payment_id,
                                                          "order_status": order_status})
        from apps.refunds.services import refund_payment  # lazy: refunds imports payments models
        refund_payment(payment, "duplicate_charge", f"dup-{payment.psp_session_id}")
        return "duplicate_charge"
    return "failed"  # the order stays PENDING_PAYMENT; its hold expires on its own schedule


def apply_webhook(event: dict) -> str:
    """Apply one verified PSP event exactly once. Returns duplicate | ignored_unknown_session | ignored_mismatch |
    ignored_stale | failed | succeeded | late_refunded (succeeded late and the tickets/promo were lost or the
    event closed: order CANCELLED, payment flagged `needs_refund`) | duplicate_charge (succeeded, but the order
    was already paid/cancelled: payment flagged `needs_refund`). Raises InvalidEvent for a malformed event (nothing stored).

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
