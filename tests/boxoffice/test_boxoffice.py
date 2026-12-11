"""Task 14: box office sales (cash / card terminal) under the online locking rules, cashier shifts and reports."""
import pytest

from apps.boxoffice.exceptions import ShiftNotOpen
from apps.boxoffice.models import CashierShift
from apps.boxoffice.services import close_shift, open_shift, sell, shift_report
from apps.catalog.models import Event
from apps.catalog.services import transition_event
from apps.common.models import AuditLog
from apps.inventory.exceptions import CapacityExceeded, SeatsUnavailable
from apps.inventory.models import EventSeat, EventSection
from apps.payments.models import Payment
from apps.refunds.models import EventCancellationJob, Refund
from apps.sales.exceptions import HoldContention
from apps.sales.holds import GARequest, create_hold
from apps.sales.models import Hold, Order, OrderItem
from apps.sales.pricing import price_order
from apps.tenancy.models import Role
from tests.concurrency import run_concurrently
from tests.factories import EventFactory, VenueFactory

pytestmark = pytest.mark.django_db

SALES = "/api/boxoffice/sales/"
SHIFTS = "/api/boxoffice/shifts/"


def body(e, seat_ids=(), ga=(), method="cash", **extra):
    return {"event_id": e.id, "seat_ids": list(seat_ids),
            "general_admission": [{"section_id": s, "quantity": q} for s, q in ga],
            "payment_method": method, **extra}


# --- plan tests ---------------------------------------------------------------------------------------------------

def test_cash_sale_creates_paid_order_bound_to_cashier(cashier, shift, e, seats, ga_section, fake_psp):
    r = cashier.post(SALES, body(e, [seats[0]], [(ga_section.id, 2)], buyer_email="Walk@In.io"), format="json")
    assert r.status_code == 201, r.data
    order = Order.objects.get(pk=r.data["id"])
    assert (order.status, order.channel, order.payment_method) == (Order.Status.PAID, "box_office", "cash")
    assert order.cashier_id == cashier.user.pk and order.shift_id == shift.pk and order.paid_at
    assert order.buyer_email == "walk@in.io" and order.hold_id is None and order.promo_id is None
    assert order.total_cents == price_order([5000, 2000, 2000], None).total_cents == r.data["total_cents"]
    assert list(order.items.values_list("status", flat=True)) == [OrderItem.Status.SOLD] * 3
    es = EventSeat.objects.get(event=e, seat_id=seats[0])
    assert es.status == EventSeat.Status.SOLD and es.order_item.order_id == order.pk
    assert EventSection.objects.get(event=e, section=ga_section).sold_count == 2
    assert not Payment.objects.filter(order=order).exists() and not fake_psp.sessions
    actions = set(AuditLog.objects.filter(entity_id=str(order.pk), entity_type="sales.order")
                  .values_list("action", "actor_id"))
    assert {("order.created", cashier.user.pk), ("order.paid", cashier.user.pk)} <= actions


def test_sale_requires_open_shift(cashier, e, seats, org):
    r = cashier.post(SALES, body(e, [seats[0]]), format="json")
    assert r.status_code == 409 and r.data["code"] == "shift_not_open"
    shift = open_shift(org, cashier.user)
    close_shift(shift)
    r = cashier.post(SALES, body(e, [seats[0]]), format="json")
    assert r.status_code == 409 and r.data["code"] == "shift_not_open"
    with pytest.raises(ShiftNotOpen):
        sell(shift, e.id, [seats[1]], [], "cash")
    assert not Order.objects.exists()
    assert EventSeat.objects.filter(event=e, status=EventSeat.Status.SOLD).count() == 0


def test_cannot_sell_seat_held_by_online_buyer(cashier, shift, e, seats, ga_section):
    create_hold(e.id, "online@x.io", [seats[0]], [GARequest(ga_section.id, 7)])
    r = cashier.post(SALES, body(e, [seats[0]]), format="json")
    assert r.status_code == 409 and r.data["code"] == "seats_unavailable" and r.data["seat_ids"] == [seats[0]]
    r = cashier.post(SALES, body(e, ga=[(ga_section.id, 4)]), format="json")
    assert r.status_code == 409 and r.data["code"] == "capacity_exceeded" and r.data["available"] == 3
    assert EventSeat.objects.get(event=e, seat_id=seats[0]).status == EventSeat.Status.HELD
    assert not Order.objects.exists()
    # and the other way round: a seat sold at the box office cannot be held online
    sell(shift, e.id, [seats[1]], [], "cash")
    with pytest.raises(SeatsUnavailable):
        create_hold(e.id, "late@x.io", [seats[1]], [])


@pytest.mark.django_db(transaction=True)
def test_parallel_box_office_and_online_never_double_sell(org, member, e, seats):
    shift = open_shift(org, member(Role.BOX_OFFICE).user)
    seat = seats[0]

    def hold(i):
        def call():
            try:
                return create_hold(e.id, f"buyer{i}@x.io", [seat], [])
            except (SeatsUnavailable, HoldContention):
                return None
        return call

    def sale():
        try:
            return sell(shift, e.id, [seat], [], "card_terminal")
        except (SeatsUnavailable, HoldContention):
            return None

    calls = [hold(i) for i in range(25)] + [sale] * 25
    results = run_concurrently(calls)
    winners = [r for r in results if r is not None]
    assert len(winners) == 1
    es = EventSeat.objects.get(event=e, seat_id=seat)
    if isinstance(winners[0], Hold):
        assert es.status == EventSeat.Status.HELD and es.hold_id == winners[0].pk
        assert not Order.objects.exists()
    else:
        assert es.status == EventSeat.Status.SOLD and es.order_item.order_id == winners[0].pk
        assert not Hold.objects.exists()
    assert Order.objects.filter(status=Order.Status.PAID).count() == (0 if isinstance(winners[0], Hold) else 1)


def test_shift_report_breakdown(cashier, shift, e, seats, ga_section, api_manager):
    a = sell(shift, e.id, [seats[0]], [], "cash")
    b = sell(shift, e.id, [seats[1], seats[2]], [], "cash", buyer_email="b@x.io")
    c = sell(shift, e.id, [], [GARequest(ga_section.id, 3)], "card_terminal")
    expected = {
        "orders": 3, "tickets": 6, "total_cents": a.total_cents + b.total_cents + c.total_cents,
        "by_method": {"cash": {"orders": 2, "total_cents": a.total_cents + b.total_cents},
                      "card_terminal": {"orders": 1, "total_cents": c.total_cents}},
    }
    assert shift_report(shift) == expected
    r = cashier.get(f"{SHIFTS}{shift.pk}/report/")
    assert r.status_code == 200 and r.data == expected
    assert api_manager.get(f"{SHIFTS}{shift.pk}/report/").data == expected
    # another shift's sales are not mixed in; an empty shift reports zeros
    other = open_shift(shift.organization, api_manager.user)
    sell(other, e.id, [seats[3]], [], "cash")
    assert shift_report(shift) == expected
    closed = close_shift(other)
    assert closed.closed_at is not None
    empty = open_shift(shift.organization, api_manager.user)
    assert shift_report(empty) == {"orders": 0, "tickets": 0, "total_cents": 0,
                                   "by_method": {"cash": {"orders": 0, "total_cents": 0},
                                                 "card_terminal": {"orders": 0, "total_cents": 0}}}


def test_box_office_user_cannot_see_other_cashiers_shift(cashier, shift, member, api_manager, api_owner):
    colleague = member(Role.BOX_OFFICE)
    for path in (f"{SHIFTS}{shift.pk}/", f"{SHIFTS}{shift.pk}/report/"):
        assert colleague.get(path).status_code == 404
    assert colleague.post(f"{SHIFTS}{shift.pk}/close/").status_code == 404
    assert [s["id"] for s in colleague.get(SHIFTS).data["results"]] == []
    assert [s["id"] for s in cashier.get(SHIFTS).data["results"]] == [shift.pk]
    for boss in (api_manager, api_owner):
        assert boss.get(f"{SHIFTS}{shift.pk}/report/").status_code == 200
        assert [s["id"] for s in boss.get(SHIFTS).data["results"]] == [shift.pk]
    r = api_manager.post(f"{SHIFTS}{shift.pk}/close/")
    assert r.status_code == 200 and r.data["closed_at"] and r.data["report"]["orders"] == 0


# --- shifts --------------------------------------------------------------------------------------------------------

def test_open_and_close_shift_api(cashier, org):
    r = cashier.post(SHIFTS)
    assert r.status_code == 201 and r.data["cashier"] == cashier.user.pk and r.data["closed_at"] is None
    again = cashier.post(SHIFTS)
    assert again.status_code == 409 and again.data["code"] == "shift_already_open"
    sid = r.data["id"]
    r = cashier.post(f"{SHIFTS}{sid}/close/")
    assert r.status_code == 200 and r.data["closed_at"]
    assert cashier.post(f"{SHIFTS}{sid}/close/").data["code"] == "shift_not_open"
    assert cashier.post(SHIFTS).status_code == 201  # a new shift after closing
    assert CashierShift.objects.filter(cashier=cashier.user, closed_at__isnull=True).count() == 1
    assert {"shift.opened", "shift.closed"} <= set(AuditLog.objects.values_list("action", flat=True))


def test_one_open_shift_per_cashier_per_org(cashier, org, other_org):
    open_shift(org, cashier.user)
    open_shift(other_org, cashier.user)  # another organization: independent
    with pytest.raises(Exception) as exc:
        open_shift(org, cashier.user)
    assert type(exc.value).__name__ == "ShiftAlreadyOpen"


def test_roles_and_tenancy(api_analyst, api, user, other_org, member, e, seats):
    assert api_analyst.post(SHIFTS).status_code == 403
    assert api_analyst.post(SALES, body(e, [seats[0]]), format="json").status_code == 403
    outsider = member(Role.BOX_OFFICE, organization=other_org)
    assert outsider.post(SHIFTS).status_code == 201
    r = outsider.post(SALES, body(e, [seats[0]]), format="json")  # event of another organization
    assert r.status_code == 404
    assert api(user, org=other_org).post(SHIFTS).status_code == 404  # not a member: 404 like elsewhere
    assert api().post(SHIFTS).status_code in (401, 403)


# --- sale validation ----------------------------------------------------------------------------------------------

def test_sale_validation(cashier, shift, e, seats, venue, ga_section):
    assert cashier.post(SALES, body(e, [seats[0]], method="card"), format="json").status_code == 400
    assert cashier.post(SALES, body(e, [seats[0]], buyer_email="nope"), format="json").status_code == 400
    r = cashier.post(SALES, body(e, [seats[0], seats[0]]), format="json")
    assert r.status_code == 400 and r.data["code"] == "invalid_hold_request"
    r = cashier.post(SALES, body(e, seats[:9]), format="json")  # over MAX_SEATS_PER_HOLD, like online
    assert r.status_code == 400
    r = cashier.post(SALES, body(e), format="json")
    assert r.status_code == 400
    assert cashier.post(SALES, {**body(e, [seats[0]]), "event_id": 999999}, format="json").status_code == 404
    draft = EventFactory(venue=venue, status=Event.Status.PUBLISHED)
    r = cashier.post(SALES, body(draft, [seats[0]]), format="json")
    assert r.status_code == 409 and r.data["code"] == "event_not_on_sale"
    assert not Order.objects.exists()
    sell(shift, e.id, [], [GARequest(ga_section.id, 8)], "cash")
    with pytest.raises(CapacityExceeded):
        sell(shift, e.id, [], [GARequest(ga_section.id, 3)], "cash")
    assert Order.objects.count() == 1


def test_sale_without_email_sends_no_tickets(shift, e, seats, mailoutbox, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        order = sell(shift, e.id, [seats[0]], [], "cash")
    assert order.buyer_email == "" and mailoutbox == []
    with django_capture_on_commit_callbacks(execute=True):
        sell(shift, e.id, [seats[1]], [], "cash", buyer_email="fan@x.io")
    assert [m.to for m in mailoutbox] == [["fan@x.io"]]


def test_last_ticket_sold_at_box_office_marks_event_sold_out(org, cashier, django_capture_on_commit_callbacks):
    from apps.catalog.models import Section
    from apps.catalog.services import create_section
    from apps.inventory.services import build_event_inventory
    from tests.factories import PriceTierFactory
    from tests.sales.conftest import EARLY

    venue = VenueFactory(organization=org)
    small = create_section(venue, name="Box", kind=Section.Kind.GENERAL, capacity=2, rows=[])
    ev = EventFactory(venue=venue, status=Event.Status.ON_SALE)
    PriceTierFactory(event=ev, section=small, price_cents=1000, valid_from=EARLY)
    build_event_inventory(ev)
    shift = open_shift(org, cashier.user)
    with django_capture_on_commit_callbacks(execute=True):
        sell(shift, ev.id, [], [GARequest(small.id, 2)], "cash")
    ev.refresh_from_db()
    assert ev.status == Event.Status.SOLD_OUT


# --- offline refunds (hand-off from Tasks 12/13) --------------------------------------------------------------------

def test_offline_refund_succeeds_without_psp(shift, e, seats, api_owner, fake_psp, django_capture_on_commit_callbacks):
    order = sell(shift, e.id, seats[:2], [], "cash")
    first = order.items.order_by("id").first()
    with django_capture_on_commit_callbacks(execute=True):
        r = api_owner.post(f"/api/orders/{order.pk}/refunds/", {"item_ids": [first.pk]}, format="json")
    assert r.status_code == 201, r.data
    assert r.data["status"] == Refund.Status.SUCCEEDED and r.data["payment"] is None
    assert r.data["amount_cents"] == first.net_cents + first.vat_ticket_cents
    order.refresh_from_db()
    assert order.status == Order.Status.PARTIALLY_REFUNDED
    assert EventSeat.objects.get(event=e, seat_id=seats[0]).status == EventSeat.Status.AVAILABLE
    assert fake_psp.refund_calls == 0
    refund = Refund.objects.get(pk=r.data["id"])
    assert {"refund.created", "refund.succeeded"} <= set(
        AuditLog.objects.filter(entity_type="refunds.refund", entity_id=str(refund.pk))
        .values_list("action", flat=True))


def test_offline_refund_is_capped_by_the_order_total(shift, e, seats):
    from apps.refunds.services import RefundExceedsPayment, refund_items

    order = sell(shift, e.id, seats[:2], [], "cash")
    Refund.objects.create(organization=order.organization, order=order, payment=None,
                          amount_cents=order.total_cents - 1, idempotency_key="prior", status=Refund.Status.SUCCEEDED,
                          reason=Refund.Reason.CUSTOMER)
    with pytest.raises(RefundExceedsPayment):
        refund_items(order, None, None, Refund.Reason.CUSTOMER)
    order.refresh_from_db()
    assert order.status == Order.Status.PAID and Refund.objects.filter(order=order).count() == 1
    assert not order.items.exclude(status=OrderItem.Status.SOLD).exists()  # the failed refund rolled back


def test_offline_second_refund_of_the_same_item_is_refused(shift, e, seats):
    from apps.refunds.services import ItemNotRefundable, refund_items

    order = sell(shift, e.id, seats[:2], [], "cash")
    first = order.items.order_by("id").first()
    refund_items(order, [first.pk], None, Refund.Reason.CUSTOMER, idempotency_key="one")
    with pytest.raises(ItemNotRefundable):
        refund_items(order, [first.pk], None, Refund.Reason.CUSTOMER, idempotency_key="two")
    assert Refund.objects.filter(order=order).count() == 1


def test_offline_full_refund_order(shift, e, seats, ga_section, fake_psp, django_capture_on_commit_callbacks):
    from apps.refunds.services import refund_order

    order = sell(shift, e.id, [seats[0]], [GARequest(ga_section.id, 2)], "card_terminal")
    with django_capture_on_commit_callbacks(execute=True):
        refund = refund_order(order, None, Refund.Reason.CUSTOMER)
    order.refresh_from_db()
    assert order.status == Order.Status.REFUNDED
    assert (refund.status, refund.payment_id) == (Refund.Status.SUCCEEDED, None)
    assert refund.amount_cents == order.net_cents + order.vat_ticket_cents  # fee stays with the organizer
    assert not order.items.exclude(status=OrderItem.Status.REFUNDED).exists()
    assert EventSeat.objects.get(event=e, seat_id=seats[0]).status == EventSeat.Status.AVAILABLE
    assert EventSection.objects.get(event=e, section=ga_section).sold_count == 0
    assert fake_psp.refund_calls == 0


def test_event_cancellation_refunds_box_office_orders(shift, e, seats, ga_section, fake_psp,
                                                      django_capture_on_commit_callbacks):
    cash = sell(shift, e.id, [seats[0]], [GARequest(ga_section.id, 2)], "cash")
    terminal = sell(shift, e.id, [seats[1]], [], "card_terminal")
    with django_capture_on_commit_callbacks(execute=True):
        transition_event(e, Event.Status.CANCELLED, None)
    job = EventCancellationJob.objects.get(event=e)
    assert (job.status, job.total, job.processed, job.failed) == (EventCancellationJob.Status.DONE, 2, 2, 0)
    for order in (cash, terminal):
        order.refresh_from_db()
        refund = Refund.objects.get(order=order)
        assert order.status == Order.Status.REFUNDED
        assert (refund.status, refund.payment_id, refund.reason) == (Refund.Status.SUCCEEDED, None,
                                                                     Refund.Reason.EVENT_CANCELLED)
        assert refund.amount_cents == order.total_cents  # fee included on cancellation
    assert fake_psp.refund_calls == 0
    assert EventSeat.objects.filter(event=e, status=EventSeat.Status.SOLD).count() == 0
    assert EventSection.objects.get(event=e, section=ga_section).sold_count == 0
