"""Task 12: refunds (item refunds, payment-level refunds, PSP submission, API)."""
import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.catalog.models import Event
from apps.common.models import AuditLog
from apps.inventory.models import EventSeat, EventSection
from apps.payments.models import Payment
from apps.payments.services import apply_webhook
from apps.refunds.models import MANAGER_REFUND_LIMIT_CENTS, Refund
from apps.refunds.services import (RefundExceedsPayment, refund_items, refund_order, refund_payment,
                                   sweep_flagged_payments)
from apps.refunds.tasks import MAX_RETRIES, submit_refund
from apps.sales.models import Order, OrderItem
from apps.tenancy.models import Role
from tests.concurrency import run_concurrently
from tests.factories import EventFactory, PriceTierFactory
from tests.payments.conftest import make_event
from tests.payments.test_finalize import age, buy, pay
from tests.sales.conftest import EARLY

from .conftest import paid

pytestmark = pytest.mark.django_db


def url(order):
    return f"/api/orders/{order.pk}/refunds/"


def items_of(order):
    return list(order.items.order_by("id"))


def paying_payment(order):
    return Payment.objects.get(order=order, status=Payment.Status.SUCCEEDED, needs_refund=False)


# --- plan tests ---------------------------------------------------------------------------------------------------

def test_partial_refund_amount_excludes_fee(paid_order_2_items, api_owner, seated, e):
    item = items_of(paid_order_2_items)[0]
    r = api_owner.post(url(paid_order_2_items), {"item_ids": [item.pk]}, format="json")
    assert r.status_code == 201, r.data
    assert r.data["amount_cents"] == item.net_cents + item.vat_ticket_cents
    assert r.data["fee_cents"] == r.data["vat_fee_cents"] == 0 and r.data["include_fee"] is False
    assert r.data["reason"] == "customer" and r.data["status"] == "pending" and r.data["items"] == [item.pk]
    paid_order_2_items.refresh_from_db()
    assert paid_order_2_items.status == Order.Status.PARTIALLY_REFUNDED
    assert [i.status for i in items_of(paid_order_2_items)] == [OrderItem.Status.REFUNDED, OrderItem.Status.SOLD]
    assert EventSection.objects.get(event=e, section=seated).sold_count == 1


def test_event_cancel_refund_includes_fee(paid_order_2_items):
    item = items_of(paid_order_2_items)[0]
    refund = refund_items(paid_order_2_items, [item.pk], None, Refund.Reason.EVENT_CANCELLED)
    assert refund.include_fee is True
    assert refund.amount_cents == item.total_cents == (item.net_cents + item.vat_ticket_cents + item.fee_cents
                                                       + item.vat_fee_cents)
    assert refund.fee_cents == item.fee_cents > 0


def test_sum_of_partial_refunds_equals_full_refund_minus_fees(paid_order_3_items_fixed_promo, api_owner):
    order = paid_order_3_items_fixed_promo
    assert order.discount_cents == 1001
    amounts = []
    for item in items_of(order):
        r = api_owner.post(url(order), {"item_ids": [item.pk]}, format="json")
        assert r.status_code == 201, r.data
        amounts.append(r.data["amount_cents"])
    assert len(set(amounts)) > 1  # the uneven discount split is reflected per line
    assert sum(amounts) == order.total_cents - order.fee_cents - order.vat_fee_cents
    order.refresh_from_db()
    assert order.status == Order.Status.REFUNDED


@pytest.fixture
def pricey(venue, seated, ga_section):
    """Seated ticket refunds 50 001 cents (41323 + 21% VAT), GA ticket exactly 50 000 (41322 + VAT)."""
    ev = EventFactory(venue=venue, status="on_sale")
    PriceTierFactory(event=ev, section=seated, price_cents=41323, valid_from=EARLY)
    PriceTierFactory(event=ev, section=ga_section, price_cents=41322, valid_from=EARLY)
    from apps.inventory.services import build_event_inventory
    build_event_inventory(ev)
    return ev


def test_manager_refund_over_500_eur_forbidden_owner_allowed(pricey, seats, ga_section, api_manager, api_owner):
    over, _ = paid(pricey, "big@x.io", [seats[0]])
    limit, _ = paid(pricey, "lim@x.io", ga=[(ga_section.id, 1)])
    r = api_manager.post(url(over), {}, format="json")
    assert r.status_code == 403 and r.data["code"] == "refund_limit_exceeded"
    assert not Refund.objects.exists()
    over.refresh_from_db()
    assert over.status == Order.Status.PAID  # rolled back
    r = api_manager.post(url(limit), {}, format="json")
    assert r.status_code == 201 and r.data["amount_cents"] == MANAGER_REFUND_LIMIT_CENTS
    r = api_owner.post(url(over), {}, format="json")
    assert r.status_code == 201 and r.data["amount_cents"] == MANAGER_REFUND_LIMIT_CENTS + 1


def test_refunding_already_refunded_item_rejected(paid_order_2_items, api_owner):
    item = items_of(paid_order_2_items)[0]
    assert api_owner.post(url(paid_order_2_items), {"item_ids": [item.pk]}, format="json").status_code == 201
    r = api_owner.post(url(paid_order_2_items), {"item_ids": [item.pk]}, format="json")
    assert r.status_code == 409 and r.data["code"] == "item_not_refundable"
    assert Refund.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_refunds_of_same_item_pay_once(paid_order, org, member, fake_psp):
    item = items_of(paid_order)[0]
    clients = [member(Role.OWNER), member(Role.OWNER)]
    responses = run_concurrently([lambda c=c: c.post(url(paid_order), {"item_ids": [item.pk]}, format="json")
                                  for c in clients])
    assert sorted(r.status_code for r in responses) == [201, 409]
    assert Refund.objects.count() == 1
    assert fake_psp.refund_calls == 1
    assert Refund.objects.get().status == Refund.Status.SUCCEEDED


def test_refund_frees_seat_for_resale(paid_order, api_owner, e, seats, seated):
    assert api_owner.post(url(paid_order), {}, format="json").status_code == 201
    row = EventSeat.objects.get(event=e, seat_id=seats[0])
    assert row.status == EventSeat.Status.AVAILABLE and row.order_item_id is None
    assert EventSection.objects.get(event=e, section=seated).sold_count == 0
    order, payment = buy(e, "next@x.io", [seats[0]])  # a new buyer can hold and buy it
    assert pay(payment) == "succeeded"
    assert EventSeat.objects.get(event=e, seat_id=seats[0]).order_item.order_id == order.pk


def test_submit_refund_retries_then_succeeds(paid_order, fake_psp, eager_retries):
    refund = refund_order(paid_order, None, Refund.Reason.CUSTOMER)  # on_commit never fires here
    fake_psp.refund_script = [503, "timeout"]
    submit_refund.delay(refund.pk)
    refund.refresh_from_db()
    assert refund.status == Refund.Status.SUCCEEDED and refund.psp_refund_id.startswith("re_test")
    assert fake_psp.refund_calls == 3
    assert AuditLog.objects.filter(action="refund.succeeded", entity_id=str(refund.pk)).count() == 1


# --- controller rulings -------------------------------------------------------------------------------------------

def test_permanent_psp_rejection_fails_without_retries(paid_order, fake_psp):
    refund = refund_order(paid_order, None, Refund.Reason.CUSTOMER)
    fake_psp.refund_script = [409]
    submit_refund.delay(refund.pk)
    refund.refresh_from_db()
    assert refund.status == Refund.Status.FAILED and "409" in refund.error
    assert fake_psp.refund_calls == 1
    assert AuditLog.objects.filter(action="refund.failed", entity_id=str(refund.pk)).exists()
    paid_order.refresh_from_db()
    assert paid_order.status == Order.Status.REFUNDED  # money is owed; the state is kept


def test_transient_errors_exhaust_retries_then_fail(paid_order, fake_psp, eager_retries):
    refund = refund_order(paid_order, None, Refund.Reason.CUSTOMER)
    fake_psp.refund_script = [502] * (MAX_RETRIES + 1)
    submit_refund.delay(refund.pk)
    refund.refresh_from_db()
    assert refund.status == Refund.Status.FAILED
    assert fake_psp.refund_calls == MAX_RETRIES + 1


def test_submit_is_idempotent(paid_order, fake_psp):
    refund = refund_order(paid_order, None, Refund.Reason.CUSTOMER)
    submit_refund.delay(refund.pk)
    assert submit_refund.delay(refund.pk).get() == Refund.Status.SUCCEEDED
    assert fake_psp.refund_calls == 1
    assert list(fake_psp.refunds) == [refund.idempotency_key]


def test_full_refund_without_item_ids(paid_order_2_items, api_owner):
    order = paid_order_2_items
    r = api_owner.post(url(order), {}, format="json")
    assert r.status_code == 201
    assert r.data["amount_cents"] == order.net_cents + order.vat_ticket_cents
    assert sorted(r.data["items"]) == [i.pk for i in items_of(order)]
    order.refresh_from_db()
    assert order.status == Order.Status.REFUNDED
    assert api_owner.post(url(order), {}, format="json").status_code == 409  # nothing left


def test_ga_refund_decrements_sold_count(e, ga_section, api_owner):
    order, _ = paid(e, "ga@x.io", ga=[(ga_section.id, 3)])
    assert EventSection.objects.get(event=e, section=ga_section).sold_count == 3
    first = items_of(order)[0]
    assert api_owner.post(url(order), {"item_ids": [first.pk]}, format="json").status_code == 201
    assert EventSection.objects.get(event=e, section=ga_section).sold_count == 2


def test_sold_out_event_reopens_after_commit(paid_order, e, api_owner, django_capture_on_commit_callbacks):
    Event.objects.filter(pk=e.pk).update(status=Event.Status.SOLD_OUT)
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        assert api_owner.post(url(paid_order), {}, format="json").status_code == 201
        assert Event.objects.get(pk=e.pk).status == Event.Status.SOLD_OUT  # not inside the refund txn
    for cb in callbacks:
        cb()
    assert Event.objects.get(pk=e.pk).status == Event.Status.ON_SALE


def test_idempotency_key_replay_returns_original(paid_order_2_items, api_owner):
    first, second = items_of(paid_order_2_items)
    r1 = api_owner.post(url(paid_order_2_items), {"item_ids": [first.pk]}, format="json",
                        HTTP_IDEMPOTENCY_KEY="k-1")
    r2 = api_owner.post(url(paid_order_2_items), {"item_ids": [second.pk]}, format="json",
                        HTTP_IDEMPOTENCY_KEY="k-1")
    assert r1.status_code == r2.status_code == 201 and r1.data["id"] == r2.data["id"]
    assert Refund.objects.count() == 1
    assert OrderItem.objects.get(pk=second.pk).status == OrderItem.Status.SOLD


@pytest.mark.parametrize("body", [{"item_ids": []}, {"item_ids": [1, 1]}, {"item_ids": ["x"]}])
def test_bad_item_ids_are_400(paid_order, api_owner, body):
    assert api_owner.post(url(paid_order), body, format="json").status_code == 400


def test_item_of_another_order_is_400(paid_order, e, seats, api_owner):
    other, _ = paid(e, "else@x.io", [seats[5]])
    r = api_owner.post(url(paid_order), {"item_ids": [items_of(other)[0].pk]}, format="json")
    assert r.status_code == 400 and r.data["code"] == "invalid_refund_request"


def test_unpaid_order_is_not_refundable(e, seats, api_owner):
    order, _ = buy(e, "pend@x.io", [seats[0]])
    r = api_owner.post(url(order), {}, format="json")
    assert r.status_code == 409 and r.data["code"] == "order_not_refundable"


def test_refund_never_exceeds_payment(paid_order):
    payment = paying_payment(paid_order)
    refund_items(paid_order, None, None, Refund.Reason.EVENT_CANCELLED)  # whole payment incl. fee
    with pytest.raises(RefundExceedsPayment):
        refund_payment(payment, Refund.Reason.DUPLICATE_CHARGE, "extra")
    assert Refund.objects.count() == 1


def _outcome(call):
    try:
        return call()
    except RefundExceedsPayment:
        return "exceeds"


@pytest.mark.django_db(transaction=True)
def test_concurrent_full_item_refund_and_payment_refund_never_exceed_payment(paid_order):
    """Two refunds that each take the whole payment: exactly one wins (Payment row lock + cap check)."""
    payment = paying_payment(paid_order)
    results = run_concurrently([
        lambda: _outcome(lambda: refund_items(paid_order, None, None, Refund.Reason.EVENT_CANCELLED)),
        lambda: _outcome(lambda: refund_payment(payment, Refund.Reason.DUPLICATE_CHARGE, "race-dup")),
    ])
    assert sorted(type(r).__name__ for r in results) == ["Refund", "str"] and "exceeds" in results
    assert Refund.objects.filter(payment=payment).count() == 1
    assert Refund.objects.get(payment=payment).amount_cents == payment.amount_cents


def test_psp_rejected_refund_frees_capacity_transient_failed_does_not(paid_order, fake_psp, eager_retries):
    payment = paying_payment(paid_order)
    rejected = refund_items(paid_order, None, None, Refund.Reason.EVENT_CANCELLED)
    fake_psp.refund_script = [409]
    submit_refund.delay(rejected.pk)
    rejected.refresh_from_db()
    assert rejected.status == Refund.Status.FAILED and rejected.rejected
    second = refund_payment(payment, Refund.Reason.DUPLICATE_CHARGE, "after-reject")  # no money moved: allowed
    fake_psp.refund_script = [503] * (MAX_RETRIES + 1)
    submit_refund.delay(second.pk)
    second.refresh_from_db()
    assert second.status == Refund.Status.FAILED and not second.rejected
    with pytest.raises(RefundExceedsPayment):  # the PSP may have paid it out: still counts
        refund_payment(payment, Refund.Reason.DUPLICATE_CHARGE, "third")


@pytest.mark.parametrize("code", [408, 429])
def test_psp_408_and_429_are_transient(paid_order, fake_psp, eager_retries, code):
    refund = refund_order(paid_order, None, Refund.Reason.CUSTOMER)
    fake_psp.refund_script = [code]
    submit_refund.delay(refund.pk)
    refund.refresh_from_db()
    assert refund.status == Refund.Status.SUCCEEDED and fake_psp.refund_calls == 2


def test_stale_pending_refunds_are_resubmitted(paid_order, fake_psp):
    from datetime import timedelta

    from django.utils import timezone

    from apps.refunds.services import resubmit_stale_refunds
    refund = refund_order(paid_order, None, Refund.Reason.CUSTOMER)  # on_commit never fires: stays PENDING
    assert resubmit_stale_refunds() == 0  # fresh
    Refund.objects.filter(pk=refund.pk).update(created_at=timezone.now() - timedelta(minutes=11))
    assert resubmit_stale_refunds() == 1
    refund.refresh_from_db()
    assert refund.status == Refund.Status.SUCCEEDED and list(fake_psp.refunds) == [refund.idempotency_key]
    assert resubmit_stale_refunds() == 0


def test_refund_always_schedules_reopen_check(paid_order, api_owner, monkeypatch):
    """No unlocked sold_out pre-check: the task decides under the Event lock (on_sale here: it is a no-op)."""
    from apps.refunds.tasks import reopen_sales
    scheduled = []
    monkeypatch.setattr(reopen_sales, "delay_on_commit", scheduled.append)
    assert api_owner.post(url(paid_order), {}, format="json").status_code == 201
    assert scheduled == [paid_order.event_id]
    assert reopen_sales(paid_order.event_id) is False


def test_release_count_mismatch_rolls_back(paid_order, api_owner, monkeypatch):
    import apps.refunds.services as svc
    monkeypatch.setattr(svc, "release_sold", lambda *a, **k: 0)
    r = api_owner.post(url(paid_order), {}, format="json")
    assert r.status_code == 409
    paid_order.refresh_from_db()
    assert paid_order.status == Order.Status.PAID and not Refund.objects.exists()
    assert set(paid_order.items.values_list("status", flat=True)) == {OrderItem.Status.SOLD}


def test_too_long_idempotency_key_is_400(paid_order, api_owner):
    r = api_owner.post(url(paid_order), {}, format="json", HTTP_IDEMPOTENCY_KEY="k" * 81)
    assert r.status_code == 400 and not Refund.objects.exists()


def test_promo_usage_not_given_back(paid_order_3_items_fixed_promo, api_owner):
    from apps.promos.models import PromoCode
    api_owner.post(url(paid_order_3_items_fixed_promo), {}, format="json")
    assert PromoCode.objects.get(code="FIX10").used_count == 1


def test_refund_is_audited(paid_order, api_owner):
    r = api_owner.post(url(paid_order), {}, format="json")
    log = AuditLog.objects.get(action="refund.created", entity_id=str(r.data["id"]))
    assert log.actor_id == api_owner.user.pk and log.data["amount_cents"] == r.data["amount_cents"]


# --- payment-level refunds ----------------------------------------------------------------------------------------

def test_late_payment_is_refunded_in_full(e, seats, django_capture_on_commit_callbacks, fake_psp):
    from apps.sales.holds import expire_due_holds
    order, payment = buy(e, "late@x.io", [seats[0]])
    age(order)
    expire_due_holds()
    paid(e, "winner@x.io", [seats[0]])
    with django_capture_on_commit_callbacks(execute=True):
        assert pay(payment) == "late_refunded"
    refund = Refund.objects.get(payment=payment)
    assert refund.reason == Refund.Reason.LATE_PAYMENT and refund.idempotency_key == f"late:{payment.pk}"
    assert refund.amount_cents == payment.amount_cents and not refund.items.exists()
    assert refund.status == Refund.Status.SUCCEEDED
    assert set(order.items.values_list("status", flat=True)) == {OrderItem.Status.VOID}
    order.refresh_from_db()
    assert refund_order(order, None, Refund.Reason.LATE_PAYMENT).pk == refund.pk  # same key, same refund


def test_duplicate_charge_is_refunded_in_full(paid_order, django_capture_on_commit_callbacks, fake_psp):
    dup = Payment.objects.create(organization_id=paid_order.organization_id, order=paid_order,
                                 psp_session_id="cs_dup", payment_url="http://psp.test/pay/cs_dup",
                                 amount_cents=paid_order.total_cents, currency="EUR")
    with django_capture_on_commit_callbacks(execute=True):
        assert apply_webhook(make_event(dup, "succeeded", payment_id="pay_dup")) == "duplicate_charge"
    refund = Refund.objects.get(payment=dup)
    assert refund.reason == Refund.Reason.DUPLICATE_CHARGE and refund.idempotency_key == "dup-cs_dup"
    assert refund.amount_cents == dup.amount_cents and refund.status == Refund.Status.SUCCEEDED
    paid_order.refresh_from_db()
    assert paid_order.status == Order.Status.PAID
    assert set(paid_order.items.values_list("status", flat=True)) == {OrderItem.Status.SOLD}


def test_sweep_refunds_unrefunded_flagged_payment_once(paid_order):
    flagged = Payment.objects.create(organization_id=paid_order.organization_id, order=paid_order,
                                     psp_session_id="cs_old", payment_url="http://psp.test/pay/cs_old",
                                     amount_cents=paid_order.total_cents, currency="EUR", psp_payment_id="pay_old",
                                     status=Payment.Status.SUCCEEDED, needs_refund=True)
    AuditLog.objects.create(organization_id=paid_order.organization_id, action="payment.duplicate_charge",
                            entity_type="payments.payment", entity_id=str(flagged.pk), data={})
    assert sweep_flagged_payments() == 1
    assert sweep_flagged_payments() == 0
    refund = Refund.objects.get(payment=flagged)
    assert refund.idempotency_key == "dup-cs_old" and refund.amount_cents == flagged.amount_cents


# --- API ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("role,read,refund", [
    (Role.OWNER, 200, 201), (Role.MANAGER, 200, 201), (Role.ANALYST, 200, 403), (Role.BOX_OFFICE, 403, 403)])
def test_role_matrix(paid_order, member, role, read, refund):
    client = member(role)
    assert client.get("/api/orders/").status_code == read
    assert client.get(f"/api/orders/{paid_order.pk}/").status_code == read
    assert client.post(url(paid_order), {}, format="json").status_code == refund


def test_outsider_and_foreign_org_get_404(paid_order, api, user, other_org, member):
    outsider = api(user, org=paid_order.organization)
    foreign = member(Role.OWNER, organization=other_org)
    for client in (outsider, foreign):
        assert client.get(f"/api/orders/{paid_order.pk}/").status_code == 404
        assert client.post(url(paid_order), {}, format="json").status_code == 404
    assert foreign.get("/api/orders/").data["results"] == []
    assert outsider.get("/api/orders/").status_code == 404
    assert not Refund.objects.exists()


def test_order_list_filters_and_order(e, seats, api_analyst):
    a, _ = paid(e, "a@x.io", [seats[0]])
    b, _ = paid(e, "b@x.io", [seats[1]])
    pending, _ = buy(e, "c@x.io", [seats[2]])
    numbers = [o["number"] for o in api_analyst.get("/api/orders/").data["results"]]
    assert numbers == [pending.number, b.number, a.number]
    assert [o["number"] for o in api_analyst.get("/api/orders/?status=paid").data["results"]] == [b.number, a.number]
    assert [o["number"] for o in api_analyst.get("/api/orders/?buyer_email=A@X.io").data["results"]] == [a.number]
    assert api_analyst.get(f"/api/orders/?event={e.pk}").data["count"] == 3
    assert api_analyst.get("/api/orders/?event=999999").data["count"] == 0


def test_order_list_has_no_n_plus_one(e, seats, api_analyst):
    paid(e, "a@x.io", [seats[0]])
    with CaptureQueriesContext(connection) as one:
        assert api_analyst.get("/api/orders/").status_code == 200
    for i in range(1, 4):
        paid(e, f"n{i}@x.io", [seats[i]])
    with CaptureQueriesContext(connection) as four:
        assert len(api_analyst.get("/api/orders/").data["results"]) == 4
    assert len(four.captured_queries) == len(one.captured_queries)


def test_order_detail_shows_items_payments_refunds(paid_order_2_items, api_owner, seats):
    item = items_of(paid_order_2_items)[0]
    api_owner.post(url(paid_order_2_items), {"item_ids": [item.pk]}, format="json")
    d = api_owner.get(f"/api/orders/{paid_order_2_items.pk}/").data
    assert d["status"] == "partially_refunded"
    assert [i["status"] for i in d["items"]] == ["refunded", "sold"] and d["items"][0]["seat"]["id"] == seats[0]
    assert d["payments"][0]["status"] == "succeeded" and d["payments"][0]["needs_refund"] is False
    assert d["refunds"][0]["items"] == [item.pk] and d["refunds"][0]["created_by"] == api_owner.user.username


def test_release_only_frees_seats_sold_to_the_refunded_item(paid_order, e, seats, api_owner):
    """A seat may only be freed by the refund of the item it is sold to (EventSeat.order_item)."""
    from django.db import transaction

    from apps.inventory.services import release_sold
    old_item = items_of(paid_order)[0]
    api_owner.post(url(paid_order), {}, format="json")
    new, _ = paid(e, "new@x.io", [seats[0]])
    with transaction.atomic():
        assert release_sold(e, [seats[0]], {}, order_item_ids=[old_item.pk]) == 0
    row = EventSeat.objects.get(event=e, seat_id=seats[0])
    assert row.status == EventSeat.Status.SOLD and row.order_item.order_id == new.pk


def test_order_detail_query_count_is_constant(e, seats, api_owner):
    small, _ = paid(e, "s@x.io", [seats[0]])
    big, _ = paid(e, "b@x.io", seats[1:5])
    for order in (small, big):
        for item in items_of(order)[:2]:
            assert api_owner.post(url(order), {"item_ids": [item.pk]}, format="json").status_code == 201
    counts = []
    for order in (small, big):
        with CaptureQueriesContext(connection) as ctx:
            assert api_owner.get(f"/api/orders/{order.pk}/").status_code == 200
        counts.append(len(ctx.captured_queries))
    assert counts[0] == counts[1]


def test_checkout_pay_partial_refund_with_promo_flows_into_sales_report(paid_order_3_items_fixed_promo, e, fake_psp,
                                                                        django_capture_on_commit_callbacks):
    """One real path end to end: hold -> checkout (fixed promo, discount split over 3 lines) -> webhook -> partial
    refund (fee kept) -> report numbers equal the order's own breakdown minus the refunded line."""
    from apps.reports.sales import sales_report

    order = paid_order_3_items_fixed_promo
    assert order.discount_cents == 1001
    first = order.items.order_by("id").first()
    with django_capture_on_commit_callbacks(execute=True):
        refund = refund_items(order, [first.pk], None, "customer")
    assert refund.amount_cents == first.net_cents + first.vat_ticket_cents and not refund.include_fee
    rep = sales_report(e)
    assert rep["totals"] == {
        "tickets_sold": 3, "gross_cents": order.gross_cents, "discount_cents": 1001, "net_cents": order.net_cents,
        "fee_cents": order.fee_cents, "vat_ticket_cents": order.vat_ticket_cents, "vat_fee_cents": order.vat_fee_cents,
        "refunded_cents": refund.amount_cents,
        "revenue_gross_cents": order.total_cents - refund.amount_cents,
        "revenue_net_cents": order.net_cents - first.net_cents}
    assert sum(s["tickets_sold"] for s in rep["sections"]) == 3
