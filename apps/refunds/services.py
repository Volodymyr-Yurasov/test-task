"""Refunds: item refunds (full/partial, per-line amounts) and payment-level refunds (late / duplicate payments).

Lock order (D-12.1, extends D-11.1): Payment (FOR UPDATE) -> Order -> OrderItems (id order) -> EventSeat rows (id
order, inside `release_sold`) -> GA EventSections (asc id) -> seated EventSections (asc id). The Event row is never
locked here: the sold_out -> on_sale reopen runs after commit in its own transaction (`refunds.reopen_sales`).
The PSP is called only after commit (`submit_refund`), never under these locks.
"""
import logging
import uuid
from collections import Counter
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from apps.common import audit
from apps.inventory.exceptions import InventoryStateError
from apps.inventory.services import release_sold
from apps.payments.models import Payment
from apps.sales.models import Order, OrderItem
from apps.tenancy.models import Membership, Role

from .models import MANAGER_REFUND_LIMIT_CENTS, Refund, RefundItem

logger = logging.getLogger("apps.refunds")

REFUNDABLE_ORDER_STATUSES = (Order.Status.PAID, Order.Status.PARTIALLY_REFUNDED)
FEE_REFUNDED_BY_DEFAULT = (Refund.Reason.EVENT_CANCELLED, Refund.Reason.LATE_PAYMENT)


class InvalidRefundRequest(Exception):
    """400: duplicate item ids, items of another order, or an empty item list."""


class ItemNotRefundable(Exception):
    """409: an item is not SOLD (already refunded, void or never paid)."""


class OrderNotRefundable(Exception):
    """409: the order is not PAID/PARTIALLY_REFUNDED or has no captured payment to refund against."""


class RefundExceedsPayment(Exception):
    """409: the refunds of a payment would add up to more than the payment captured."""


class RefundLimitExceeded(Exception):
    """403: a manager may refund at most MANAGER_REFUND_LIMIT_CENTS per refund; owners have no limit."""


def start_event_cancellation(event, actor) -> None:
    """Hook called by `catalog.services.transition_event` on `-> cancelled`. Filled in by Task 13."""
    return None


def _role(actor, organization_id) -> str | None:
    if actor is None:
        return None
    return (Membership.objects.filter(user=actor, organization_id=organization_id)
            .values_list("role", flat=True).first())


def _existing(key: str, order: Order) -> Refund | None:
    refund = Refund.objects.filter(idempotency_key=key).first()
    if refund is not None and refund.order_id != order.pk:
        raise ValueError(f"idempotency key {key!r} belongs to another order")
    return refund


def _check_payment_capacity(payment: Payment, amount: int) -> None:
    """Caller holds the Payment row lock: concurrent refunds of one payment serialize here. Every refund counts
    except one the PSP rejected (4xx: no money moved); a transient-exhausted FAILED one may have been paid out."""
    taken = (Refund.objects.filter(payment=payment).exclude(status=Refund.Status.FAILED, rejected=True)
             .aggregate(total=Sum("amount_cents"))["total"] or 0)
    if taken + amount > payment.amount_cents:
        raise RefundExceedsPayment(
            f"Refunds would exceed the payment: {taken} + {amount} > {payment.amount_cents} cents.")


def _schedule(refund: Refund) -> None:
    from .tasks import submit_refund  # lazy: tasks import this module

    audit.record("refund.created", refund, actor=refund.created_by, data={
        "order": refund.order.number, "payment": refund.payment.psp_payment_id if refund.payment else None,
        "amount_cents": refund.amount_cents, "reason": refund.reason, "include_fee": refund.include_fee,
        "items": [ri.order_item_id for ri in refund.items.all()], "idempotency_key": refund.idempotency_key})
    submit_refund.delay_on_commit(refund.pk)


def _paying_payment_id(order: Order) -> int:
    """The SUCCEEDED, unflagged payment that paid the order (flagged ones are late/duplicate money)."""
    pid = (Payment.objects.filter(order=order, status=Payment.Status.SUCCEEDED, needs_refund=False)
           .order_by("id").values_list("id", flat=True).first())
    if pid is None:
        raise OrderNotRefundable("The order has no captured payment to refund.")
    return pid


def refund_items(order: Order, item_ids: list[int] | None, actor, reason: str, *, include_fee: bool | None = None,
                 idempotency_key: str | None = None) -> Refund:
    """Refund SOLD items of a PAID/PARTIALLY_REFUNDED order (`item_ids=None`: every SOLD item).

    Per item: `net + vat_ticket`, plus `fee + vat_fee` when `include_fee` (default: only for EVENT_CANCELLED and
    LATE_PAYMENT). Discount, fee and VAT were allocated per line at checkout, so a partial refund is proportional
    by construction. Items -> REFUNDED, inventory released (seats only where `EventSeat.order_item` is the refunded
    item), order -> PARTIALLY_REFUNDED / REFUNDED, audit, PSP submission after commit. A replayed
    `idempotency_key` returns the original refund. Promo usage is not given back (D-12.4).
    """
    from .tasks import reopen_sales  # lazy: tasks import this module

    reason = Refund.Reason(reason)
    if include_fee is None:
        include_fee = reason in FEE_REFUNDED_BY_DEFAULT
    key = idempotency_key or f"refund-{uuid.uuid4().hex}"
    if (found := _existing(key, order)) is not None:
        return found
    if item_ids is not None:
        if not item_ids:
            raise InvalidRefundRequest("item_ids must not be empty.")
        if len(set(item_ids)) != len(item_ids):
            raise InvalidRefundRequest("item_ids must be unique.")
    payment_id = _paying_payment_id(order)

    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment_id)
        if (found := _existing(key, order)) is not None:  # a concurrent replay committed while we waited
            return found
        locked = Order.objects.select_for_update(of=("self",)).get(pk=order.pk)
        if locked.status not in REFUNDABLE_ORDER_STATUSES:
            raise OrderNotRefundable(f"An order in status {locked.status} cannot be refunded.")
        items = list(OrderItem.objects.select_for_update(of=("self",)).filter(order=locked)
                     .select_related("event_seat").order_by("id"))
        by_id = {i.pk: i for i in items}
        if item_ids is None:
            chosen = [i for i in items if i.status == OrderItem.Status.SOLD]
            if not chosen:
                raise OrderNotRefundable("The order has no refundable items.")
        else:
            if unknown := sorted(set(item_ids) - by_id.keys()):
                raise InvalidRefundRequest(f"Items {unknown} do not belong to this order.")
            chosen = [by_id[i] for i in sorted(item_ids)]
            if bad := [i.pk for i in chosen if i.status != OrderItem.Status.SOLD]:
                raise ItemNotRefundable(f"Items {bad} are not refundable (not sold or already refunded).")

        net = sum(i.net_cents for i in chosen)
        vat_ticket = sum(i.vat_ticket_cents for i in chosen)
        fee = sum(i.fee_cents for i in chosen) if include_fee else 0
        vat_fee = sum(i.vat_fee_cents for i in chosen) if include_fee else 0
        amount = net + vat_ticket + fee + vat_fee
        if _role(actor, locked.organization_id) == Role.MANAGER and amount > MANAGER_REFUND_LIMIT_CENTS:
            raise RefundLimitExceeded(
                f"Managers may refund at most {MANAGER_REFUND_LIMIT_CENTS} cents; this refund is {amount}.")
        if amount <= 0:  # D-12.8: e.g. 100%-off tickets without the fee: nothing to pay back, refused (400)
            raise InvalidRefundRequest("The refund amount would be zero.")
        _check_payment_capacity(payment, amount)

        try:
            with transaction.atomic():
                refund = Refund.objects.create(
                    organization_id=locked.organization_id, order=locked, payment=payment, amount_cents=amount,
                    net_cents=net, vat_ticket_cents=vat_ticket, fee_cents=fee, vat_fee_cents=vat_fee,
                    include_fee=include_fee, reason=reason, idempotency_key=key, created_by=actor)
        except IntegrityError:  # backstop: the key was used by a payment-level refund of another payment
            return Refund.objects.get(idempotency_key=key)
        RefundItem.objects.bulk_create([RefundItem(organization_id=locked.organization_id, refund=refund,
                                                   order_item=i) for i in chosen])
        OrderItem.objects.filter(pk__in=[i.pk for i in chosen]).update(status=OrderItem.Status.REFUNDED)

        seat_items = [i for i in chosen if i.event_seat_id]
        ga = Counter(i.section_id for i in chosen if not i.event_seat_id)
        if seat_items or ga:
            released = release_sold(locked.event, sorted(i.event_seat.seat_id for i in seat_items), dict(ga),
                                    order_item_ids=[i.pk for i in seat_items])
            if released != len(seat_items):  # a seat is no longer sold to this item: refuse, roll everything back
                raise InventoryStateError(f"Only {released} of {len(seat_items)} seats could be released.")

        left = any(i.status == OrderItem.Status.SOLD and i.pk not in {c.pk for c in chosen} for i in items)
        locked.status = Order.Status.PARTIALLY_REFUNDED if left else Order.Status.REFUNDED
        locked.save(update_fields=["status"])
        audit.record("order.refunded", locked, actor=actor, data={"refund": refund.pk, "status": locked.status,
                                                                 "amount_cents": amount})
        _schedule(refund)
        # always: the task re-checks sold_out and the count under the Event row lock after commit (an unlocked
        # pre-check here could miss a sold_out transition that commits concurrently)
        reopen_sales.delay_on_commit(locked.event_id)
        return refund


def refund_order(order: Order, actor, reason: str, *, include_fee: bool | None = None,
                 idempotency_key: str | None = None) -> Refund:
    """Refund every SOLD item. A CANCELLED order paid late has no sold items: its flagged payment is refunded in
    full instead (`refund_payment`, reason LATE_PAYMENT, key `late:{payment.id}`)."""
    if order.status == Order.Status.CANCELLED:
        payment = (Payment.objects.filter(order=order, status=Payment.Status.SUCCEEDED, needs_refund=True)
                   .order_by("id").first())
        if payment is None:
            raise OrderNotRefundable("The cancelled order has no captured payment to refund.")
        return refund_payment(payment, Refund.Reason.LATE_PAYMENT, idempotency_key or f"late:{payment.pk}",
                              actor=actor)
    return refund_items(order, None, actor, reason, include_fee=include_fee, idempotency_key=idempotency_key)


def refund_payment(payment: Payment, reason: str, idempotency_key: str, *, actor=None) -> Refund:
    """Refund a flagged (`needs_refund`) payment in full: late payments of CANCELLED orders and duplicate charges.
    Touches no items or inventory. The flag stays True (it records that the money was not kept); the Refund links
    it. Idempotent on `idempotency_key`. Locks only the Payment row (first in the lock order)."""
    reason = Refund.Reason(reason)
    with transaction.atomic():
        locked = Payment.objects.select_for_update(of=("self",)).select_related("order").get(pk=payment.pk)
        if (found := _existing(idempotency_key, locked.order)) is not None:
            return found
        if locked.status != Payment.Status.SUCCEEDED:
            raise OrderNotRefundable("Only a succeeded payment can be refunded.")
        _check_payment_capacity(locked, locked.amount_cents)
        order = locked.order
        same = locked.amount_cents == order.total_cents  # then the order's breakdown describes this payment
        refund = Refund.objects.create(
            organization_id=locked.organization_id, order=order, payment=locked, amount_cents=locked.amount_cents,
            net_cents=order.net_cents if same else 0, vat_ticket_cents=order.vat_ticket_cents if same else 0,
            fee_cents=order.fee_cents if same else 0, vat_fee_cents=order.vat_fee_cents if same else 0,
            include_fee=True, reason=reason, idempotency_key=idempotency_key, created_by=actor)
        if not locked.needs_refund:
            locked.needs_refund = True
            locked.save(update_fields=["needs_refund", "updated_at"])
        _schedule(refund)
        return refund


def flagged_refund_key(payment: Payment) -> tuple[str, str]:
    """(reason, idempotency key) for a flagged payment: duplicate charges were audited as such by the webhook;
    everything else flagged is a late payment of a cancelled order."""
    from apps.common.models import AuditLog

    duplicate = AuditLog.objects.filter(action="payment.duplicate_charge", entity_type="payments.payment",
                                        entity_id=str(payment.pk)).exists()
    if duplicate:
        return Refund.Reason.DUPLICATE_CHARGE, f"dup-{payment.psp_session_id}"
    return Refund.Reason.LATE_PAYMENT, f"late:{payment.pk}"


STALE_PENDING_AFTER = timedelta(minutes=10)


def resubmit_stale_refunds(now=None, batch: int = 200) -> int:
    """Safety net (beat): a PENDING refund older than 10 min lost its task (broker/worker loss, on_commit hook
    never ran). Re-enqueue `submit_refund`; the same idempotency key makes a double submission harmless."""
    from .tasks import submit_refund  # lazy: tasks import this module

    cutoff = (now or timezone.now()) - STALE_PENDING_AFTER
    ids = list(Refund.objects.filter(status=Refund.Status.PENDING, created_at__lt=cutoff)
               .order_by("id").values_list("id", flat=True)[:batch])
    for rid in ids:
        submit_refund.delay(rid)
    return len(ids)


def sweep_flagged_payments(batch: int = 100) -> int:
    """Safety net (beat): refund flagged, succeeded payments that still have no Refund. Returns how many."""
    ids = list(Payment.objects.filter(status=Payment.Status.SUCCEEDED, needs_refund=True, refunds__isnull=True)
               .order_by("id").values_list("id", flat=True)[:batch])
    done = 0
    for pid in ids:
        payment = Payment.objects.get(pk=pid)
        reason, key = flagged_refund_key(payment)
        try:
            refund_payment(payment, reason, key)
            done += 1
        except (RefundExceedsPayment, OrderNotRefundable):
            logger.exception("refund_sweep_failed", extra={"payment": pid})
    return done
