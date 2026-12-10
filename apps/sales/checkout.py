"""Checkout: turn an ACTIVE hold into a priced PENDING_PAYMENT order (shared `create_order` with the box office).

Checkout does NOT convert the hold, sell seats or redeem the promo: payment (Task 11) does that. Seats stay HELD
by the hold until then; `order.expires_at = hold.expires_at`.

Lock order: Hold row (FOR UPDATE) -> PromoCode row (inside `reserve_promo`, always last). Checkout never locks
EventSeats, so it cannot deadlock with `release_hold` / `expire_due_holds` (EventSeats -> Hold).
"""
import hmac
import secrets
import string
from uuid import UUID

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.catalog.models import Event
from apps.common import audit

from .exceptions import EventNotOnSale, HoldNotActive
from .holds import normalize_email
from .models import Hold, Order, OrderItem
from .pricing import price_order

NUMBER_ALPHABET = string.ascii_uppercase + string.digits
NUMBER_ATTEMPTS = 5

UnitLine = tuple[int, int | None, int]  # (catalog section id, EventSeat id or None, unit price cents)


def _new_number() -> str:
    return "TH-" + "".join(secrets.choice(NUMBER_ALPHABET) for _ in range(8))


def _create_numbered(**fields) -> Order:
    """INSERT with a random number; a collision retries in a savepoint (max NUMBER_ATTEMPTS)."""
    for attempt in range(NUMBER_ATTEMPTS):
        try:
            with transaction.atomic():
                return Order.objects.create(number=_new_number(), **fields)
        except IntegrityError as exc:
            if "number" not in str(exc) or attempt == NUMBER_ATTEMPTS - 1:
                raise
    raise AssertionError("unreachable")


def create_order(event: Event, buyer_email: str, unit_lines: list[UnitLine], promo_code: str | None, *,
                 channel: str, payment_method: str, now, hold: Hold | None = None, cashier=None,
                 shift=None) -> Order:
    """Create a priced order with one OrderItem per ticket (status PENDING) and audit `order.created`.

    `unit_lines` already has one entry per ticket (callers expand GA quantities). With `promo_code` a promo
    reservation is taken (raises `PromoRejected`; the caller's transaction must roll back, and this function
    is atomic itself, so nothing is left behind).
    """
    from apps.promos.services import reserve_promo  # lazy: promos imports sales models

    if not unit_lines:
        raise ValueError("an order needs at least one ticket")
    units = [price for _, _, price in unit_lines]
    org = event.organization
    with transaction.atomic():
        order = _create_numbered(
            organization=org, event=event, buyer_email=normalize_email(buyer_email), channel=channel,
            payment_method=payment_method, hold=hold, cashier=cashier,
            shift_id=getattr(shift, "pk", shift), expires_at=hold.expires_at if hold else None,
            gross_cents=sum(units))
        terms = None
        if promo_code:
            # the order must exist before the reservation; the promo row lock is taken last
            order.promo = reserve_promo(org, event, promo_code, order.gross_cents, order, now)
            terms = order.promo.terms()
        priced = price_order(units, terms)
        for f in ("gross_cents", "discount_cents", "net_cents", "fee_cents", "vat_ticket_cents",
                  "vat_fee_cents", "total_cents"):
            setattr(order, f, getattr(priced, f))
        order.save(update_fields=["promo", "gross_cents", "discount_cents", "net_cents", "fee_cents",
                                  "vat_ticket_cents", "vat_fee_cents", "total_cents"])
        OrderItem.objects.bulk_create([
            OrderItem(organization=org, order=order, section_id=section_id, event_seat_id=event_seat_id,
                      unit_price_cents=line.unit_price_cents, discount_cents=line.discount_cents,
                      net_cents=line.net_cents, fee_cents=line.fee_cents, vat_ticket_cents=line.vat_ticket_cents,
                      vat_fee_cents=line.vat_fee_cents, total_cents=line.total_cents)
            for (section_id, event_seat_id, _), line in zip(unit_lines, priced.lines)])
        audit.record("order.created", order, actor=cashier, data={
            "number": order.number, "channel": channel, "hold": str(hold.public_token) if hold else None,
            "promo": order.promo.code if order.promo_id else None, "total_cents": order.total_cents})
    return order


def checkout(token: UUID, buyer_email: str, promo_code: str | None, now=None) -> Order:
    """Create (or return the existing) PENDING_PAYMENT order for an ACTIVE, unexpired hold.

    Raises `Hold.DoesNotExist` for an unknown token or a wrong email (same 404), `HoldNotActive` /
    `EventNotOnSale` (409), `PromoRejected` (409; no order is left behind). Idempotent per hold: a second call
    returns the pending order unchanged and ignores `promo_code`.
    """
    email = normalize_email(buyer_email)
    with transaction.atomic():
        hold = Hold.objects.select_for_update(of=("self",)).select_related("event").filter(
            public_token=token).first()
        now = now or timezone.now()  # read AFTER the lock: a checkout queued past expires_at must get 409
        if hold is None or not hmac.compare_digest(hold.buyer_email.encode(), email.encode()):
            raise Hold.DoesNotExist()
        # re-checked under the Hold row lock: a concurrent release/expiry either finished first or waits for us
        if hold.status != Hold.Status.ACTIVE or hold.expires_at <= now:
            raise HoldNotActive("The hold is no longer active.")
        # any non-cancelled order of this hold is THE order (a paid one then gets 409 from start_payment)
        existing = Order.objects.filter(hold=hold).exclude(status=Order.Status.CANCELLED).order_by("id").first()
        if existing is not None:
            return existing
        if hold.event.status not in (Event.Status.ON_SALE, Event.Status.SOLD_OUT):
            raise EventNotOnSale("The event is not on sale.")
        lines: list[UnitLine] = []
        for item in hold.items.order_by("id"):  # prices are the hold's snapshot; GA expands per ticket
            lines += [(item.section_id, item.event_seat_id, item.unit_price_cents)] * item.quantity
        return create_order(hold.event, email, lines, promo_code, channel=Order.Channel.ONLINE,
                            payment_method=Order.PaymentMethod.CARD, now=now, hold=hold)
