"""Task 11: finalizing a paid order (normal path, late payment, refunds instead of overselling)."""
from datetime import timedelta

import pytest
from django.core import mail
from django.test import Client
from django.utils import timezone

from apps.catalog.models import Event
from apps.catalog.services import transition_event
from apps.common.models import AuditLog
from apps.inventory.models import EventSeat, EventSection
from apps.payments.models import Payment
from apps.payments.services import OrderNotPayable, apply_webhook, finalize_paid_order, start_payment
from apps.promos.models import PromoCode, PromoReservation
from apps.sales.checkout import checkout
from apps.sales.exceptions import HoldNotActive
from apps.sales.holds import GARequest, create_hold, expire_due_holds, release_hold
from apps.sales.models import Hold, Order, OrderItem
from apps.sales.tasks import send_tickets
from tests.concurrency import run_concurrently

from .conftest import make_event

pytestmark = pytest.mark.django_db


def buy(e, email, seat_ids=(), ga=(), promo=None):
    """Hold -> checkout -> PSP session. Returns (order, payment)."""
    hold = create_hold(e.id, email, list(seat_ids), [GARequest(s, q) for s, q in ga])
    order = checkout(hold.public_token, email, promo)
    return order, start_payment(order)


def pay(payment):
    return apply_webhook(make_event(payment, "succeeded", payment_id=f"pay_{payment.pk}"))


def age(order):
    """Move the order's hold (and everything derived from it) 20 minutes into the past."""
    past = timezone.now() - timedelta(minutes=20)
    Hold.objects.filter(pk=order.hold_id).update(expires_at=past)
    EventSeat.objects.filter(hold_id=order.hold_id).update(held_until=past)
    Order.objects.filter(pk=order.pk).update(expires_at=past)
    PromoReservation.objects.filter(order=order).update(expires_at=past)


def es(e, seat_id):
    return EventSeat.objects.get(event=e, seat_id=seat_id)


def sold(e, section):
    return EventSection.objects.get(event=e, section=section).sold_count


def assert_refunded(order, payment, reason="late_payment_inventory_lost"):
    order.refresh_from_db()
    payment.refresh_from_db()
    assert order.status == Order.Status.CANCELLED and order.cancel_reason == reason
    assert payment.status == Payment.Status.SUCCEEDED and payment.needs_refund
    req = AuditLog.objects.get(action="refund.requested", entity_id=str(payment.pk))
    assert req.data["reason"] == "late_payment" and req.data["amount_cents"] == order.total_cents
    assert req.data["include_fee"] is True
    assert set(order.items.values_list("status", flat=True)) == {OrderItem.Status.VOID}
    assert not AuditLog.objects.filter(action="order.paid", entity_id=str(order.pk)).exists()


def assert_honored(order, e, seat_ids=()):
    order.refresh_from_db()
    assert order.status == Order.Status.PAID and order.paid_at is not None
    assert Hold.objects.get(pk=order.hold_id).status == Hold.Status.CONVERTED
    assert set(order.items.values_list("status", flat=True)) == {OrderItem.Status.SOLD}
    for seat_id in seat_ids:
        row = es(e, seat_id)
        assert row.status == EventSeat.Status.SOLD and row.hold_id is None
        assert row.order_item.order_id == order.pk
    assert AuditLog.objects.filter(action="order.paid", entity_id=str(order.pk)).count() == 1


@pytest.fixture
def promo(org):
    return PromoCode.objects.create(organization=org, code="SAVE10", percent_off="10", usage_limit=1,
                                    valid_from=timezone.now() - timedelta(days=1))


# --- plan tests ---------------------------------------------------------------------------------------------------

def test_paid_order_marks_seats_sold_and_redeems_promo(e, seats, seated, promo):
    order, payment = buy(e, "a@x.io", seats[:2], promo="SAVE10")
    assert pay(payment) == "succeeded"
    assert_honored(order, e, seats[:2])
    assert sold(e, seated) == 2
    promo.refresh_from_db()
    assert promo.used_count == 1
    assert PromoReservation.objects.get(order=order).status == PromoReservation.Status.REDEEMED


def test_late_payment_with_free_seats_is_honored(e, seats, seated):
    order, payment = buy(e, "a@x.io", [seats[0]])
    age(order)
    assert expire_due_holds() == 1
    order.refresh_from_db()
    assert order.status == Order.Status.EXPIRED  # the beat expires the pending order with its hold
    assert pay(payment) == "succeeded"
    assert_honored(order, e, [seats[0]])
    assert sold(e, seated) == 1
    assert AuditLog.objects.get(action="order.paid", entity_id=str(order.pk)).data["late"] is True


def test_late_payment_with_taken_seats_is_auto_refunded_full(e, seats, seated):
    order, payment = buy(e, "a@x.io", [seats[0]])
    age(order)
    expire_due_holds()
    other, other_payment = buy(e, "b@x.io", [seats[0]])
    assert pay(other_payment) == "succeeded"
    assert pay(payment) == "late_refunded"
    assert_refunded(order, payment)
    assert es(e, seats[0]).order_item.order_id == other.pk  # the other buyer's item is still SOLD
    assert other.items.get().status == OrderItem.Status.SOLD
    assert sold(e, seated) == 1


def test_late_payment_with_exhausted_promo_is_auto_refunded(e, seats, seated, promo):
    order, payment = buy(e, "a@x.io", [seats[0]], promo="SAVE10")
    age(order)
    expire_due_holds()
    other, other_payment = buy(e, "b@x.io", [seats[1]], promo="SAVE10")  # takes the only promo use
    assert pay(other_payment) == "succeeded"
    assert pay(payment) == "late_refunded"
    assert_refunded(order, payment)
    assert es(e, seats[0]).status == EventSeat.Status.AVAILABLE  # inventory untouched (rolled back)
    assert sold(e, seated) == 1
    promo.refresh_from_db()
    assert promo.used_count == 1
    assert PromoReservation.objects.get(order=order).status == PromoReservation.Status.RELEASED


def test_finalize_twice_is_noop(e, seats, seated):
    order, payment = buy(e, "a@x.io", [seats[0]])
    pay(payment)
    payment.refresh_from_db()
    result = finalize_paid_order(payment)
    assert result.outcome == "not_payable" and result.order.status == Order.Status.PAID
    assert sold(e, seated) == 1
    assert AuditLog.objects.filter(action="order.paid", entity_id=str(order.pk)).count() == 1


# --- controller rulings -------------------------------------------------------------------------------------------

def test_buyer_release_cancels_pending_order_and_blocks_new_sessions(e, seats, promo):
    order, payment = buy(e, "a@x.io", [seats[0]], promo="SAVE10")
    r = Client().delete(f"/api/public/holds/{order.hold.public_token}/", data={"buyer_email": "a@x.io"},
                        content_type="application/json")
    assert r.status_code == 204
    order.refresh_from_db()
    assert order.status == Order.Status.CANCELLED and order.cancel_reason == "hold_released"
    assert PromoReservation.objects.get(order=order).status == PromoReservation.Status.RELEASED
    with pytest.raises(HoldNotActive):  # checkout replay -> 409 hold_not_active
        checkout(order.hold.public_token, "a@x.io", None)
    Payment.objects.filter(pk=payment.pk).update(status=Payment.Status.FAILED)
    with pytest.raises(OrderNotPayable):  # no new PSP session for a cancelled order
        start_payment(order)


def test_expiry_does_not_cancel_order(e, seats):
    order, _ = buy(e, "a@x.io", [seats[0]])
    age(order)
    release_hold(order.hold, Hold.Status.EXPIRED)  # direct expiry: the beat owns the order status
    order.refresh_from_db()
    assert order.status == Order.Status.PENDING_PAYMENT


def test_released_hold_paid_with_seat_still_free_is_honored(e, seats):
    order, payment = buy(e, "a@x.io", [seats[0]])
    release_hold(order.hold)
    assert pay(payment) == "succeeded"
    assert_honored(order, e, [seats[0]])
    order.refresh_from_db()
    assert order.cancel_reason == ""


def test_email_timeout_reaches_smtp_backend(settings):
    from django.core.mail import get_connection

    assert settings.EMAIL_TIMEOUT == 10
    settings.EMAIL_TIMEOUT = 3
    assert get_connection("django.core.mail.backends.smtp.EmailBackend").timeout == 3


def test_released_hold_paid_after_seat_resold_is_refunded(e, seats):
    order, payment = buy(e, "a@x.io", [seats[0]])
    release_hold(order.hold)
    _, other_payment = buy(e, "b@x.io", [seats[0]])
    pay(other_payment)
    assert pay(payment) == "late_refunded"
    assert_refunded(order, payment)


def test_seat_held_by_someone_else_is_refunded(e, seats):
    order, payment = buy(e, "a@x.io", [seats[0]])
    release_hold(order.hold)
    create_hold(e.id, "b@x.io", [seats[0]], [])  # held, not paid: still not ours to sell
    assert pay(payment) == "late_refunded"
    assert es(e, seats[0]).status == EventSeat.Status.HELD


def test_event_cancelled_then_paid_is_refunded(e, seats, seated):
    order, payment = buy(e, "a@x.io", [seats[0]])
    transition_event(e, Event.Status.CANCELLED, None)
    assert pay(payment) == "late_refunded"
    assert_refunded(order, payment, reason="late_payment_event_closed")
    assert sold(e, seated) == 0


def test_ga_late_path_honored_when_capacity_free(e, ga_section):
    order, payment = buy(e, "a@x.io", ga=[(ga_section.id, 2)])
    age(order)
    expire_due_holds()
    assert pay(payment) == "succeeded"
    assert_honored(order, e)
    assert sold(e, ga_section) == 2


def test_ga_late_path_refunded_when_capacity_gone(e, ga_section):
    order, payment = buy(e, "a@x.io", ga=[(ga_section.id, 2)])
    age(order)
    expire_due_holds()
    EventSection.objects.filter(event=e, section=ga_section).update(sold_count=9)  # only 1 left
    assert pay(payment) == "late_refunded"
    assert_refunded(order, payment)
    assert sold(e, ga_section) == 9


def test_ga_normal_path_ignores_own_hold(e, ga_section):
    order, payment = buy(e, "a@x.io", ga=[(ga_section.id, 8)])
    EventSection.objects.filter(event=e, section=ga_section).update(sold_count=2)  # 2 + own 8 held = full
    assert pay(payment) == "succeeded"
    assert sold(e, ga_section) == 10


def test_success_on_cancelled_order_stays_duplicate_charge(e, seats):
    order, payment = buy(e, "a@x.io", [seats[0]])
    Order.objects.filter(pk=order.pk).update(status=Order.Status.CANCELLED)
    assert pay(payment) == "duplicate_charge"
    assert es(e, seats[0]).status == EventSeat.Status.HELD


def _sell_all_but(e, seated, ga_section, seat_id):
    EventSeat.objects.filter(event=e).exclude(seat_id=seat_id).update(status=EventSeat.Status.SOLD)
    n = EventSeat.objects.filter(event=e, section=seated).count()
    EventSection.objects.filter(event=e, section=seated).update(sold_count=n - 1)
    EventSection.objects.filter(event=e, section=ga_section).update(sold_count=10)


def test_last_seat_sold_transitions_to_sold_out_after_commit(e, seats, seated, ga_section,
                                                              django_capture_on_commit_callbacks):
    _sell_all_but(e, seated, ga_section, seats[0])
    _, payment = buy(e, "a@x.io", [seats[0]])
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        pay(payment)
    e.refresh_from_db()
    assert e.status == Event.Status.ON_SALE  # never inside the finalize transaction
    for cb in callbacks:
        cb()
    e.refresh_from_db()
    assert e.status == Event.Status.SOLD_OUT


def test_not_sold_out_while_inventory_remains(e, seats, seated, ga_section, django_capture_on_commit_callbacks):
    _sell_all_but(e, seated, ga_section, seats[0])
    EventSection.objects.filter(event=e, section=ga_section).update(sold_count=9)
    _, payment = buy(e, "a@x.io", [seats[0]])
    with django_capture_on_commit_callbacks(execute=True):
        pay(payment)
    e.refresh_from_db()
    assert e.status == Event.Status.ON_SALE


def test_paid_order_schedules_ticket_email(e, seats, django_capture_on_commit_callbacks):
    order, payment = buy(e, "a@x.io", [seats[0]])
    with django_capture_on_commit_callbacks(execute=True):
        pay(payment)
    assert len(mail.outbox) == 1 and mail.outbox[0].to == ["a@x.io"]
    body = mail.outbox[0].body
    assert order.number in body and "Stalls" in body and "Row A" in body and e.name in body
    order.refresh_from_db()
    assert order.tickets_sent_at is not None


def test_send_tickets_sends_once_even_if_scheduled_twice(e, seats, ga_section):
    order, payment = buy(e, "a@x.io", [seats[0]], ga=[(ga_section.id, 2)])
    pay(payment)
    assert send_tickets(order.id) is True
    assert send_tickets(order.id) is False
    assert len(mail.outbox) == 1
    assert "Floor" in mail.outbox[0].body and "General admission" in mail.outbox[0].body


def test_send_tickets_skips_unpaid_order(e, seats):
    order, _ = buy(e, "a@x.io", [seats[0]])
    assert send_tickets(order.id) is False and mail.outbox == []


def test_send_tickets_failure_keeps_it_retryable(e, seats, monkeypatch):
    order, payment = buy(e, "a@x.io", [seats[0]])
    pay(payment)

    def boom(*a, **kw):
        raise ConnectionRefusedError("smtp down")

    monkeypatch.setattr("apps.sales.tasks.send_mail", boom)
    with pytest.raises(OSError):
        send_tickets.run(order.id)
    order.refresh_from_db()
    assert order.tickets_sent_at is None
    monkeypatch.undo()
    assert send_tickets(order.id) is True


# --- races (real threads) ----------------------------------------------------------------------------------------

def _state(order, e, seat_id):
    order.refresh_from_db()
    return order.status, es(e, seat_id).status


@pytest.mark.django_db(transaction=True)
def test_race_finalize_vs_release_hold(e, seats, seated):
    order, payment = buy(e, "a@x.io", [seats[0]])
    hold = Hold.objects.get(pk=order.hold_id)
    outcome, _ = run_concurrently([lambda: pay(payment), lambda: release_hold(hold)])
    # either order of execution: the seat was free for this buyer, so the order is honored exactly once
    assert outcome == "succeeded"
    assert_honored(order, e, [seats[0]])
    assert sold(e, seated) == 1


@pytest.mark.django_db(transaction=True)
def test_race_finalize_vs_beat_expiry(e, seats, seated):
    order, payment = buy(e, "a@x.io", [seats[0]])
    age(order)
    outcome, _ = run_concurrently([lambda: pay(payment), lambda: expire_due_holds()])
    assert outcome == "succeeded"
    assert_honored(order, e, [seats[0]])
    assert sold(e, seated) == 1


@pytest.mark.django_db(transaction=True)
def test_race_two_late_payments_for_the_same_seat(e, seats, seated):
    first, p1 = buy(e, "a@x.io", [seats[0]])
    age(first)
    expire_due_holds()
    second, p2 = buy(e, "b@x.io", [seats[0]])
    age(second)
    expire_due_holds()
    outcomes = run_concurrently([lambda: pay(p1), lambda: pay(p2)])
    assert sorted(outcomes) == ["late_refunded", "succeeded"]
    winner, loser = (first, second) if outcomes[0] == "succeeded" else (second, first)
    assert_honored(winner, e, [seats[0]])
    assert_refunded(loser, p2 if loser is second else p1)
    assert sold(e, seated) == 1


@pytest.mark.django_db(transaction=True)
def test_race_duplicate_deliveries_sell_once(e, seats, seated):
    order, payment = buy(e, "a@x.io", [seats[0]])
    event = make_event(payment, "succeeded", payment_id="pay_dup")
    outcomes = run_concurrently([lambda: apply_webhook(event) for _ in range(3)])
    assert sorted(outcomes) == ["duplicate", "duplicate", "succeeded"]
    assert_honored(order, e, [seats[0]])
    assert sold(e, seated) == 1
    assert len(mail.outbox) == 1  # on_commit -> eager send_tickets, once


@pytest.mark.django_db(transaction=True)
def test_race_send_tickets_twice(e, seats):
    order, payment = buy(e, "a@x.io", [seats[0]])
    Order.objects.filter(pk=order.pk).update(status=Order.Status.PAID)
    results = run_concurrently([lambda: send_tickets(order.id) for _ in range(3)])
    assert sorted(results) == [False, False, True]
    assert len(mail.outbox) == 1


@pytest.mark.django_db(transaction=True)
def test_race_two_late_ga_payments_for_the_last_tickets(e, ga_section):
    first, p1 = buy(e, "a@x.io", ga=[(ga_section.id, 2)])
    second, p2 = buy(e, "b@x.io", ga=[(ga_section.id, 2)])
    for o in (first, second):
        age(o)
    expire_due_holds()
    EventSection.objects.filter(event=e, section=ga_section).update(sold_count=7)  # 3 left: only one fits
    outcomes = run_concurrently([lambda: pay(p1), lambda: pay(p2)])
    assert sorted(outcomes) == ["late_refunded", "succeeded"]
    assert sold(e, ga_section) == 9
