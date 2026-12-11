"""Box office: cashier shifts, cash / card-terminal sales and the shift report.

A sale is a hold + checkout + payment in ONE transaction, with the same validation and locks as the online path
(D-11.1 / D-11.2): CashierShift FOR SHARE -> Event FOR SHARE -> EventSeat rows (one `claim_seats`, id order) ->
GA EventSections (asc id) -> seated EventSections (`mark_sold`). Online holds count as taken, so a seat is never
sold twice whichever channel claims it first. No promo codes, no PSP: the order is PAID when the transaction
commits. Refunds of these orders are offline (`apps.refunds.services.refund_items`: no Payment, SUCCEEDED at once).
"""

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, OperationalError, connection, transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from apps.catalog.models import Event
from apps.catalog.services import unit_price_at
from apps.common import audit
from apps.inventory.models import EventSeat
from apps.inventory.services import adjust_sold_count, claim_general_admission, claim_seats, mark_sold, unsold_count
from apps.sales.checkout import UnitLine, create_order
from apps.sales.exceptions import EventNotOnSale, EventNotVisible, HoldContention, InvalidHoldRequest
from apps.sales.holds import GARequest, is_deadlock, normalize_email, validate_against_event, validate_tickets
from apps.sales.models import Order, OrderItem

from .exceptions import ShiftAlreadyOpen, ShiftNotOpen
from .models import CashierShift

PAYMENT_METHODS = (Order.PaymentMethod.CASH, Order.PaymentMethod.CARD_TERMINAL)


def open_shift(org, cashier) -> CashierShift:
    """Open a shift for `cashier` in `org`. ShiftAlreadyOpen (409) if one is open (the partial unique index
    decides a race)."""
    try:
        with transaction.atomic():
            shift = CashierShift.objects.create(organization=org, cashier=cashier)
            audit.record("shift.opened", shift, actor=cashier, data={"cashier": cashier.pk})
    except IntegrityError:
        raise ShiftAlreadyOpen("You already have an open shift.") from None
    return shift


def close_shift(shift: CashierShift, actor=None) -> CashierShift:
    """Close an open shift (row FOR UPDATE: waits for sales in flight, which hold it FOR SHARE). ShiftNotOpen
    (409) if it is already closed. The audit row carries the final report."""
    with transaction.atomic():
        locked = CashierShift.objects.select_for_update().get(pk=shift.pk)
        if locked.closed_at is not None:
            raise ShiftNotOpen("The shift is already closed.")
        locked.closed_at = timezone.now()
        locked.save(update_fields=["closed_at"])
        audit.record("shift.closed", locked, actor=actor or locked.cashier, data=shift_report(locked))
    shift.closed_at = locked.closed_at
    return locked


def open_shift_of(org, cashier) -> CashierShift:
    """The cashier's open shift in `org`, else ShiftNotOpen (409)."""
    shift = CashierShift.objects.for_org(org).filter(cashier=cashier, closed_at__isnull=True).first()
    if shift is None:
        raise ShiftNotOpen("Open a shift before selling.")
    return shift


def sell(shift: CashierShift, event_id: int, seat_ids: list[int], general_admission: list[GARequest],
         payment_method: str, buyer_email: str = "") -> Order:
    """Sell tickets at the box office: validate like `create_hold`, then claim, price at now, create the order,
    sell and mark it PAID in one transaction. Raises InvalidHoldRequest (400), EventNotVisible (unknown or
    other organization), ShiftNotOpen / EventNotOnSale / SeatsUnavailable / CapacityExceeded / NoPriceTier /
    HoldContention (409). A Postgres deadlock is retried once (outside an outer transaction), like holds."""
    if payment_method not in PAYMENT_METHODS:
        raise ValueError(f"payment_method must be one of {PAYMENT_METHODS}")
    email = normalize_email(buyer_email or "")
    if email:
        try:
            validate_email(email)
        except ValidationError:
            raise InvalidHoldRequest("The buyer email is not valid.") from None
    seat_ids, ga = list(seat_ids), list(general_admission)
    validate_tickets(seat_ids, ga)
    for attempt in (1, 2):
        try:
            return _sell_once(shift, event_id, seat_ids, ga, payment_method, email)
        except OperationalError as exc:
            if not is_deadlock(exc) or connection.in_atomic_block:
                raise
            if attempt == 2:
                raise HoldContention("Too many concurrent requests; please retry.") from exc
    raise AssertionError("unreachable")


def _sell_once(shift: CashierShift, event_id: int, seat_ids: list[int], ga: list[GARequest], payment_method: str,
               email: str) -> Order:
    from apps.sales.tasks import check_sold_out, send_tickets  # lazy: tasks import sales/inventory services

    with transaction.atomic():
        with connection.cursor() as cur:
            # FOR SHARE: parallel sales of one shift do not block each other; close_shift (FOR UPDATE) waits
            cur.execute("SELECT closed_at FROM boxoffice_cashiershift WHERE id = %s FOR SHARE", [shift.pk])
            row = cur.fetchone()
            if row is None or row[0] is not None:
                raise ShiftNotOpen("The shift is closed.")
            # Event FOR SHARE before any seat (D-11.2): a concurrent cancel either commits first or waits for us
            cur.execute("SELECT status FROM catalog_event WHERE id = %s AND organization_id = %s FOR SHARE",
                        [event_id, shift.organization_id])
            row = cur.fetchone()
        if row is None:
            raise EventNotVisible(event_id)
        if row[0] != Event.Status.ON_SALE:
            raise EventNotOnSale("The event is not on sale.")
        event = Event.objects.select_related("organization").get(pk=event_id)
        validate_against_event(event, seat_ids, ga)
        now = timezone.now()  # read after the locks

        seats = claim_seats(event, seat_ids, now) if seat_ids else []  # online holds count as taken
        ga_rows = [(claim_general_admission(event, g.section_id, g.quantity, now), g.quantity)
                   for g in sorted(ga, key=lambda g: g.section_id)]
        prices: dict[int, int] = {}
        for section_id in [es.section_id for es in seats] + [g.section_id for g in ga]:
            if section_id not in prices:  # NoPriceTier raises before any write
                prices[section_id] = unit_price_at(event.id, section_id, now)

        lines: list[UnitLine] = [(es.section_id, es.pk, prices[es.section_id]) for es in seats]
        for row_, quantity in ga_rows:
            lines += [(row_.section_id, None, prices[row_.section_id])] * quantity
        order = create_order(event, email, lines, None, channel=Order.Channel.BOX_OFFICE,
                             payment_method=payment_method, now=now, cashier=shift.cashier, shift=shift)

        for row_, quantity in ga_rows:  # GA EventSections, ascending section id, locked by the claim
            adjust_sold_count(row_, quantity)
        mark_sold(seats)  # seated EventSections, ascending section id
        items_by_seat = dict(order.items.filter(event_seat__isnull=False).values_list("event_seat_id", "id"))
        for es in seats:
            es.order_item_id = items_by_seat[es.pk]
        EventSeat.objects.bulk_update(seats, ["order_item"])
        order.items.update(status=OrderItem.Status.SOLD)
        order.status, order.paid_at = Order.Status.PAID, now
        order.save(update_fields=["status", "paid_at"])
        audit.record("order.paid", order, actor=shift.cashier, data={
            "channel": Order.Channel.BOX_OFFICE, "payment_method": payment_method, "shift": shift.pk,
            "tickets": len(lines), "total_cents": order.total_cents})
        if email:
            send_tickets.delay_on_commit(order.pk)
        if unsold_count(event) == 0:
            check_sold_out.delay_on_commit(event.pk)
        return order


def shift_report(shift: CashierShift) -> dict:
    """Sales taken during the shift, from ONE aggregate query over its order items (line totals add up to the order
    total). Refunds are not netted out: this is what the cashier took (see D-14.4)."""
    cash, terminal = Q(order__payment_method=Order.PaymentMethod.CASH), Q(
        order__payment_method=Order.PaymentMethod.CARD_TERMINAL)
    agg = OrderItem.objects.filter(order__shift=shift).aggregate(
        orders=Count("order", distinct=True), tickets=Count("id"), total=Sum("total_cents"),
        cash_orders=Count("order", distinct=True, filter=cash), cash_total=Sum("total_cents", filter=cash),
        term_orders=Count("order", distinct=True, filter=terminal),
        term_total=Sum("total_cents", filter=terminal))
    return {
        "orders": agg["orders"], "tickets": agg["tickets"], "total_cents": agg["total"] or 0,
        "by_method": {
            "cash": {"orders": agg["cash_orders"], "total_cents": agg["cash_total"] or 0},
            "card_terminal": {"orders": agg["term_orders"], "total_cents": agg["term_total"] or 0},
        },
    }
