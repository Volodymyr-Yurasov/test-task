"""Task 13: cancelling an event refunds every paid order (Celery job, progress, idempotent)."""
import logging
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.catalog.models import Event
from apps.catalog.services import transition_event
from apps.inventory.models import EventSeat, EventSection
from apps.inventory.services import mark_sold_out_if_exhausted, reopen_if_available
from apps.payments.models import Payment
from apps.promos.models import PromoCode, PromoReservation
from apps.refunds import services
from apps.refunds.models import EventCancellationJob, Refund
from apps.refunds.services import refund_items, requeue_stale_cancellations, run_event_cancellation
from apps.refunds.tasks import refund_cancelled_event
from apps.sales.holds import GARequest, create_hold
from apps.sales.models import Hold, Order, OrderItem
from apps.tenancy.models import Role
from tests.concurrency import run_concurrently
from tests.factories import EventFactory, PriceTierFactory
from tests.payments.test_finalize import buy, pay
from tests.sales.conftest import EARLY

from .conftest import paid

pytestmark = pytest.mark.django_db


def cancel(e, capture, actor=None):
    """Cancel through the real transition; the job runs (eager Celery) after commit."""
    with capture(execute=True):
        transition_event(e, Event.Status.CANCELLED, actor)
    return EventCancellationJob.objects.get(event=e)


def progress(job):
    job.refresh_from_db()
    return job.status, job.total, job.processed, job.failed


@pytest.fixture
def eager_celery():
    """Celery is eager for every test (autouse `_celery_eager`); named here for readability."""
    return True


@pytest.fixture
def event_with_5_paid_orders(e, seats, ga_section):
    """4 one-seat orders and 1 GA order (2 tickets), all PAID through the webhook."""
    orders = [paid(e, f"b{i}@x.io", [seats[i]])[0] for i in range(4)]
    orders.append(paid(e, "ga@x.io", ga=[(ga_section.id, 2)])[0])
    return orders


# --- plan tests ---------------------------------------------------------------------------------------------------

def test_cancel_refunds_all_paid_orders_including_fee(event_with_5_paid_orders, eager_celery, e, seats, ga_section,
                                                      fake_psp, django_capture_on_commit_callbacks):
    job = cancel(e, django_capture_on_commit_callbacks)
    assert progress(job) == (EventCancellationJob.Status.DONE, 5, 5, 0)
    assert job.finished_at is not None
    for order in event_with_5_paid_orders:
        order.refresh_from_db()
        refund = Refund.objects.get(order=order)
        assert order.status == Order.Status.REFUNDED
        assert refund.reason == Refund.Reason.EVENT_CANCELLED and refund.include_fee
        assert refund.amount_cents == order.total_cents and refund.fee_cents == order.fee_cents > 0
        assert refund.idempotency_key == f"event-cancel:{e.id}:{order.id}"
        assert refund.status == Refund.Status.SUCCEEDED and refund.created_by is None
    assert fake_psp.refund_calls == 5
    assert not EventSeat.objects.filter(event=e, status=EventSeat.Status.SOLD).exists()
    assert EventSection.objects.get(event=e, section=ga_section).sold_count == 0


def test_rerunning_task_creates_no_duplicate_refunds(event_with_5_paid_orders, e, fake_psp,
                                                     django_capture_on_commit_callbacks):
    job = cancel(e, django_capture_on_commit_callbacks)
    with django_capture_on_commit_callbacks(execute=True):
        assert refund_cancelled_event.delay(job.id).get() == EventCancellationJob.Status.DONE
    assert Refund.objects.count() == 5
    assert fake_psp.refund_calls == 5
    assert progress(job) == (EventCancellationJob.Status.DONE, 5, 5, 0)


def test_progress_counts_failures(event_with_5_paid_orders, e, monkeypatch, django_capture_on_commit_callbacks):
    bad = event_with_5_paid_orders[2]
    real = services.refund_order

    def flaky(order, *args, **kwargs):
        if order.pk == bad.pk:
            raise RuntimeError("boom")
        return real(order, *args, **kwargs)

    monkeypatch.setattr(services, "refund_order", flaky)
    job = cancel(e, django_capture_on_commit_callbacks)
    assert progress(job) == (EventCancellationJob.Status.DONE_WITH_ERRORS, 5, 4, 1)
    bad.refresh_from_db()
    assert bad.status == Order.Status.PAID and not Refund.objects.filter(order=bad).exists()

    monkeypatch.setattr(services, "refund_order", real)  # the rerun retries only what is not refunded yet
    with django_capture_on_commit_callbacks(execute=True):
        run_event_cancellation(job.id)
    assert progress(job) == (EventCancellationJob.Status.DONE, 5, 5, 0)
    assert Refund.objects.count() == 5
    bad.refresh_from_db()
    assert bad.status == Order.Status.REFUNDED


def test_cancel_releases_active_holds(e, seats, ga_section, django_capture_on_commit_callbacks):
    h1 = create_hold(e.id, "h1@x.io", seats[:2], [])
    h2 = create_hold(e.id, "h2@x.io", [], [GARequest(ga_section.id, 3)])
    cancel(e, django_capture_on_commit_callbacks)
    assert {Hold.objects.get(pk=h.pk).status for h in (h1, h2)} == {Hold.Status.RELEASED}
    assert not EventSeat.objects.filter(event=e, status=EventSeat.Status.HELD).exists()
    assert not EventSeat.objects.filter(event=e, hold__isnull=False).exists()


# --- controller rulings -------------------------------------------------------------------------------------------

def test_transition_only_creates_job_and_defers_work(e, seats, django_capture_on_commit_callbacks):
    """D-11.2: nothing but the job row happens inside the transition transaction."""
    order, _ = buy(e, "p@x.io", [seats[0]])
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        transition_event(e, Event.Status.CANCELLED, None)
    job = EventCancellationJob.objects.get(event=e)
    assert job.status == EventCancellationJob.Status.RUNNING and job.total == 0
    order.refresh_from_db()
    assert order.status == Order.Status.PENDING_PAYMENT
    assert Hold.objects.get(pk=order.hold_id).status == Hold.Status.ACTIVE
    assert len(callbacks) == 1


def test_pending_orders_cancelled_and_later_payment_refunded(e, seats, fake_psp, django_capture_on_commit_callbacks):
    order, payment = buy(e, "p@x.io", [seats[0]])
    job = cancel(e, django_capture_on_commit_callbacks)
    order.refresh_from_db()
    assert order.status == Order.Status.CANCELLED and order.cancel_reason == "event_cancelled"
    assert Hold.objects.get(pk=order.hold_id).status == Hold.Status.RELEASED
    assert EventSeat.objects.get(event=e, seat_id=seats[0]).status == EventSeat.Status.AVAILABLE
    assert progress(job) == (EventCancellationJob.Status.DONE, 0, 0, 0)

    with django_capture_on_commit_callbacks(execute=True):
        assert pay(payment) == "late_refunded"  # Task 11 late path: event closed -> payment-level refund
    order.refresh_from_db()
    assert order.status == Order.Status.CANCELLED and order.cancel_reason == "late_payment_event_closed"
    refund = Refund.objects.get(order=order)
    assert refund.reason == Refund.Reason.LATE_PAYMENT and refund.amount_cents == payment.amount_cents
    assert refund.status == Refund.Status.SUCCEEDED
    assert EventSeat.objects.get(event=e, seat_id=seats[0]).status == EventSeat.Status.AVAILABLE

    with django_capture_on_commit_callbacks(execute=True):
        run_event_cancellation(job.id)
    assert Refund.objects.filter(order=order).count() == 1


def test_late_path_before_job_is_skipped_by_job(e, seats, django_capture_on_commit_callbacks):
    """The payment lands after the cancel committed but before the job ran: refunded once, by the late path."""
    order, payment = buy(e, "p@x.io", [seats[0]])
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        transition_event(e, Event.Status.CANCELLED, None)
    with django_capture_on_commit_callbacks(execute=True):
        assert pay(payment) == "late_refunded"
    with django_capture_on_commit_callbacks(execute=True):
        for cb in callbacks:
            cb()
    job = EventCancellationJob.objects.get(event=e)
    assert progress(job) == (EventCancellationJob.Status.DONE, 0, 0, 0)
    assert Refund.objects.filter(order=order).count() == 1
    assert not Refund.objects.filter(reason=Refund.Reason.EVENT_CANCELLED).exists()


@pytest.mark.django_db(transaction=True)
def test_cancel_vs_payment_webhook_refunds_exactly_once(e, seats, fake_psp):
    order, payment = buy(e, "race@x.io", [seats[0]])
    run_concurrently([lambda: transition_event(Event.objects.get(pk=e.pk), Event.Status.CANCELLED, None),
                      lambda: pay(payment)])
    order.refresh_from_db()
    refunds = list(Refund.objects.filter(order=order))
    assert len(refunds) == 1, refunds
    assert order.status in (Order.Status.REFUNDED, Order.Status.CANCELLED)  # never paid-and-kept
    if order.status == Order.Status.REFUNDED:  # honored first, then mass-refunded
        assert refunds[0].reason == Refund.Reason.EVENT_CANCELLED
    else:  # the cancel won: late path
        assert refunds[0].reason == Refund.Reason.LATE_PAYMENT
    assert refunds[0].amount_cents == order.total_cents
    assert refunds[0].status == Refund.Status.SUCCEEDED and fake_psp.refund_calls == 1
    assert EventSeat.objects.get(event=e, seat_id=seats[0]).status == EventSeat.Status.AVAILABLE
    assert EventCancellationJob.objects.get(event=e).status == EventCancellationJob.Status.DONE


def test_partially_refunded_order_gets_the_rest(e, seats, django_capture_on_commit_callbacks):
    order = paid(e, "two@x.io", seats[:2])[0]
    first = order.items.order_by("id").first()
    with django_capture_on_commit_callbacks(execute=True):
        refund_items(order, [first.pk], None, Refund.Reason.CUSTOMER)
    job = cancel(e, django_capture_on_commit_callbacks)
    assert progress(job) == (EventCancellationJob.Status.DONE, 1, 1, 0)
    order.refresh_from_db()
    assert order.status == Order.Status.REFUNDED
    ev = Refund.objects.get(order=order, reason=Refund.Reason.EVENT_CANCELLED)
    assert list(ev.items.values_list("order_item_id", flat=True)) == [order.items.order_by("id").last().pk]
    assert sum(Refund.objects.filter(order=order).values_list("amount_cents", flat=True)) < order.total_cents + 1


def test_reopen_never_revives_cancelled_event(e, seats, django_capture_on_commit_callbacks):
    paid(e, "a@x.io", [seats[0]])
    transition_event(e, Event.Status.SOLD_OUT, None)
    cancel(e, django_capture_on_commit_callbacks)  # every refund schedules reopen_sales (eager)
    e.refresh_from_db()
    assert e.status == Event.Status.CANCELLED
    assert reopen_if_available(e.id) is False and mark_sold_out_if_exhausted(e.id) is False
    e.refresh_from_db()
    assert e.status == Event.Status.CANCELLED


def test_promo_reservations_released(e, seats, org, django_capture_on_commit_callbacks):
    PromoCode.objects.create(organization=org, code="TEN", percent_off=10, usage_limit=1,
                             valid_from=timezone.now() - timedelta(days=1))
    order, _ = buy(e, "p@x.io", [seats[0]], promo="TEN")
    assert PromoReservation.objects.get(order=order).status == PromoReservation.Status.ACTIVE
    cancel(e, django_capture_on_commit_callbacks)
    assert PromoReservation.objects.get(order=order).status == PromoReservation.Status.RELEASED


def test_same_catalog_seat_in_two_events(e, seats, seated, venue, django_capture_on_commit_callbacks):
    other = EventFactory(venue=venue, status=Event.Status.ON_SALE)
    PriceTierFactory(event=other, section=seated, price_cents=5000, valid_from=EARLY)
    from apps.inventory.services import build_event_inventory
    build_event_inventory(other)
    paid(e, "a@x.io", [seats[0]])
    kept = paid(other, "b@x.io", [seats[0]])[0]
    sold_before = EventSection.objects.get(event=other, section=seated).sold_count
    cancel(e, django_capture_on_commit_callbacks)
    row = EventSeat.objects.get(event=other, seat_id=seats[0])
    assert row.status == EventSeat.Status.SOLD and row.order_item.order_id == kept.pk
    assert EventSection.objects.get(event=other, section=seated).sold_count == sold_before == 1
    assert EventSeat.objects.get(event=e, seat_id=seats[0]).status == EventSeat.Status.AVAILABLE
    kept.refresh_from_db()
    assert kept.status == Order.Status.PAID


def test_offline_order_refunded_without_psp(e, seats, fake_psp, django_capture_on_commit_callbacks):
    """Task 14 resolved the old DONE_WITH_ERRORS hand-off: box-office orders are refunded offline."""
    order = paid(e, "box@x.io", [seats[0]])[0]
    Order.objects.filter(pk=order.pk).update(channel=Order.Channel.BOX_OFFICE)
    Payment.objects.filter(order=order).delete()  # box office: no PSP payment
    calls = fake_psp.refund_calls
    job = cancel(e, django_capture_on_commit_callbacks)
    assert progress(job) == (EventCancellationJob.Status.DONE, 1, 1, 0)
    refund = Refund.objects.get(order=order)
    assert (refund.status, refund.payment_id) == (Refund.Status.SUCCEEDED, None)
    assert fake_psp.refund_calls == calls


def test_chunked_iteration_over_more_than_chunk_size(event_with_5_paid_orders, e,
                                                     django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=False):
        transition_event(e, Event.Status.CANCELLED, None)
    job = EventCancellationJob.objects.get(event=e)
    with django_capture_on_commit_callbacks(execute=True):
        assert run_event_cancellation(job.id, chunk_size=2) == EventCancellationJob.Status.DONE
    assert progress(job) == (EventCancellationJob.Status.DONE, 5, 5, 0)
    assert set(Order.objects.filter(event=e).values_list("status", flat=True)) == {Order.Status.REFUNDED}


def test_stale_running_job_is_requeued(event_with_5_paid_orders, e, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=False):
        transition_event(e, Event.Status.CANCELLED, None)  # the task is "lost"
    job = EventCancellationJob.objects.get(event=e)
    assert requeue_stale_cancellations() == 0  # fresh: left alone
    EventCancellationJob.objects.filter(pk=job.pk).update(updated_at=timezone.now() - timedelta(minutes=11))
    with django_capture_on_commit_callbacks(execute=True):
        assert requeue_stale_cancellations() == 1
    assert progress(job) == (EventCancellationJob.Status.DONE, 5, 5, 0)
    assert requeue_stale_cancellations() == 0


def test_superseded_run_stops(event_with_5_paid_orders, e, monkeypatch, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=False):
        transition_event(e, Event.Status.CANCELLED, None)
    job = EventCancellationJob.objects.get(event=e)
    real = services._refund_for_cancellation

    def takeover(order, event_id):  # a newer run claims the job while this one is working
        EventCancellationJob.objects.filter(pk=job.pk).update(run_id=None)
        return real(order, event_id)

    monkeypatch.setattr(services, "_refund_for_cancellation", takeover)
    with django_capture_on_commit_callbacks(execute=True):
        assert run_event_cancellation(job.id) == "superseded"
    assert Refund.objects.count() == 1  # stopped after the first order


# --- endpoint -----------------------------------------------------------------------------------------------------

def curl(e):
    return f"/api/events/{e.id}/cancellation/"


@pytest.mark.parametrize("role,code", [(Role.OWNER, 200), (Role.MANAGER, 200), (Role.ANALYST, 200),
                                       (Role.BOX_OFFICE, 403)])
def test_progress_endpoint_role_matrix(paid_order, e, member, role, code, django_capture_on_commit_callbacks):
    cancel(e, django_capture_on_commit_callbacks)
    r = member(role).get(curl(e))
    assert r.status_code == code
    if code == 200:
        assert set(r.data) == {"status", "total", "processed", "failed", "started_at", "finished_at"}
        assert (r.data["status"], r.data["total"], r.data["processed"], r.data["failed"]) == ("done", 1, 1, 0)
        assert r.data["finished_at"] is not None


def test_progress_endpoint_404_without_job_and_cross_tenant(e, other_org, member, api_owner,
                                                            django_capture_on_commit_callbacks):
    assert api_owner.get(curl(e)).status_code == 404
    cancel(e, django_capture_on_commit_callbacks)
    assert member(Role.OWNER, other_org).get(curl(e)).status_code == 404
    assert api_owner.get("/api/events/999999/cancellation/").status_code == 404


def test_progress_endpoint_needs_auth(e, django_capture_on_commit_callbacks):
    from rest_framework.test import APIClient

    cancel(e, django_capture_on_commit_callbacks)
    assert APIClient().get(curl(e), HTTP_X_ORGANIZATION="acme").status_code in (401, 403)


def test_cancel_via_api_then_cancel_again_is_409(paid_order, e, api_owner, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        assert api_owner.post(f"/api/events/{e.id}/cancel/").status_code == 200
    job = EventCancellationJob.objects.get(event=e)
    assert job.created_by_id == api_owner.user.pk
    assert progress(job) == (EventCancellationJob.Status.DONE, 1, 1, 0)
    r = api_owner.post(f"/api/events/{e.id}/cancel/")
    assert r.status_code == 409
    assert EventCancellationJob.objects.count() == 1 and Refund.objects.count() == 1


# --- polish: zero-amount orders, deterministic race branches --------------------------------------------------------

def test_order_with_nothing_to_refund_counts_as_processed_not_failed(event_with_5_paid_orders, e, monkeypatch,
                                                                    django_capture_on_commit_callbacks):
    zero = event_with_5_paid_orders[1]
    real = services.refund_order

    def refuse(order, *args, **kwargs):
        if order.pk == zero.pk:
            raise services.InvalidRefundRequest("The refund amount would be zero.")
        return real(order, *args, **kwargs)

    monkeypatch.setattr(services, "refund_order", refuse)
    job = cancel(e, django_capture_on_commit_callbacks)
    assert progress(job) == (EventCancellationJob.Status.DONE, 5, 5, 0)  # no DONE_WITH_ERRORS on every rerun
    with django_capture_on_commit_callbacks(execute=True):
        run_event_cancellation(job.id)
    assert progress(job) == (EventCancellationJob.Status.DONE, 5, 5, 0)
    assert Refund.objects.count() == 4


def test_cancellation_does_not_schedule_reopen_per_refund(event_with_5_paid_orders, e, monkeypatch,
                                                         django_capture_on_commit_callbacks):
    from apps.refunds import tasks

    calls = []
    monkeypatch.setattr(tasks.reopen_sales, "delay_on_commit", lambda event_id: calls.append(event_id))
    cancel(e, django_capture_on_commit_callbacks)
    assert calls == []  # a cancelled event can never reopen: no per-refund task


def test_race_branch_paid_before_cancel_job_refunds(e, seats, fake_psp, django_capture_on_commit_callbacks):
    order, payment = buy(e, "a@x.io", [seats[0]])
    with django_capture_on_commit_callbacks(execute=True):
        assert pay(payment) == "succeeded"
    job = cancel(e, django_capture_on_commit_callbacks)
    order.refresh_from_db()
    refunds = list(Refund.objects.filter(order=order))
    assert [r.reason for r in refunds] == [Refund.Reason.EVENT_CANCELLED]
    assert order.status == Order.Status.REFUNDED and refunds[0].amount_cents == order.total_cents
    assert fake_psp.refund_calls == 1 and progress(job) == (EventCancellationJob.Status.DONE, 1, 1, 0)
    assert EventSeat.objects.get(event=e, seat_id=seats[0]).status == EventSeat.Status.AVAILABLE


def test_race_branch_cancel_before_payment_late_path_refunds(e, seats, fake_psp,
                                                             django_capture_on_commit_callbacks):
    order, payment = buy(e, "b@x.io", [seats[0]])
    job = cancel(e, django_capture_on_commit_callbacks)
    with django_capture_on_commit_callbacks(execute=True):
        assert pay(payment) == "late_refunded"
    order.refresh_from_db()
    refunds = list(Refund.objects.filter(order=order))
    assert [r.reason for r in refunds] == [Refund.Reason.LATE_PAYMENT]
    assert order.status == Order.Status.CANCELLED and refunds[0].amount_cents == order.total_cents
    assert fake_psp.refund_calls == 1 and progress(job) == (EventCancellationJob.Status.DONE, 0, 0, 0)
    assert EventSeat.objects.get(event=e, seat_id=seats[0]).status == EventSeat.Status.AVAILABLE
