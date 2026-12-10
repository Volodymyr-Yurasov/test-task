import uuid
from decimal import Decimal
from datetime import timedelta

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from apps.common.models import AuditLog
from apps.inventory.exceptions import SeatsUnavailable
from apps.inventory.models import EventSeat
from apps.promos.models import PromoCode, PromoReservation
from apps.sales.checkout import checkout, create_order
from apps.sales.exceptions import HoldNotActive
from apps.sales.holds import GARequest, create_hold, release_hold
from apps.sales.models import Hold, Order, OrderItem
from apps.sales.pricing import PromoTerms, price_order
from apps.promos.services import PromoRejected
from tests.concurrency import run_concurrently

pytestmark = pytest.mark.django_db


def url(token):
    return f"/api/public/holds/{token}/checkout/"


def post(token, email, promo=None):
    body = {"buyer_email": email}
    if promo is not None:
        body["promo_code"] = promo
    return APIClient().post(url(token), body, format="json")


@pytest.fixture
def active_hold(e, seats):
    return create_hold(e.id, "buyer@x.io", [seats[0]], [])


@pytest.fixture
def active_hold_2_tickets(e, seats, ga_section):
    """One seat (5000) plus 2 GA tickets (2000 each): GA expands to 2 order items."""
    return create_hold(e.id, "buyer@x.io", [seats[0]], [GARequest(ga_section.id, 2)])


@pytest.fixture
def promo(org):
    return PromoCode.objects.create(organization=org, code="SAVE10", percent_off="10", usage_limit=5,
                                    valid_from=timezone.now() - timedelta(days=1))


def test_checkout_snapshots_hold_prices_and_totals(active_hold_2_tickets, e):
    hold = active_hold_2_tickets
    e.price_tiers.update(price_cents=9999)  # snapshot, not the current tier
    r = post(hold.public_token, "Buyer@X.io")
    assert r.status_code == 201, r.content
    order = Order.objects.get(number=r.data["order_number"])
    expected = price_order([5000, 2000, 2000], None)
    assert r.data["total_cents"] == order.total_cents == expected.total_cents
    assert r.data["payment_url"].startswith("http://psp.test/pay/")
    assert r.data["breakdown"]["gross_cents"] == expected.gross_cents == 9000
    assert (order.gross_cents, order.discount_cents, order.net_cents, order.fee_cents, order.vat_ticket_cents,
            order.vat_fee_cents) == (expected.gross_cents, expected.discount_cents, expected.net_cents,
                                     expected.fee_cents, expected.vat_ticket_cents, expected.vat_fee_cents)
    assert order.status == Order.Status.PENDING_PAYMENT and order.channel == Order.Channel.ONLINE
    assert order.hold_id == hold.id and order.expires_at == hold.expires_at
    assert order.buyer_email == "buyer@x.io" and order.organization_id == e.organization_id
    items = list(order.items.order_by("id"))
    assert [i.unit_price_cents for i in items] == [5000, 2000, 2000]
    assert sum(1 for i in items if i.event_seat_id) == 1
    assert all(i.status == OrderItem.Status.PENDING for i in items)
    assert [i.total_cents for i in items] == [ln.total_cents for ln in expected.lines]
    # checkout does not convert the hold or sell seats (Task 11 does that at payment)
    hold.refresh_from_db()
    assert hold.status == Hold.Status.ACTIVE
    assert not EventSeat.objects.filter(event=e, status=EventSeat.Status.SOLD).exists()
    assert order.number.startswith("TH-") and len(order.number) == 11
    assert all(c.isupper() or c.isdigit() for c in order.number[3:])


def test_checkout_with_promo_reserves_and_discounts(active_hold_2_tickets, promo):
    r = post(active_hold_2_tickets.public_token, "buyer@x.io", "save10")
    assert r.status_code == 201, r.content
    order = Order.objects.get(number=r.data["order_number"])
    expected = price_order([5000, 2000, 2000], PromoTerms(percent_off=Decimal("10"), amount_off_cents=None))
    assert order.total_cents == expected.total_cents and order.discount_cents == 900
    assert order.promo_id == promo.id
    assert order.promo_reservation.status == PromoReservation.Status.ACTIVE
    promo.refresh_from_db()
    assert promo.used_count == 0  # counted at payment, not at checkout


def test_checkout_is_idempotent_per_hold(active_hold, promo):
    r1 = post(active_hold.public_token, "buyer@x.io")
    r2 = post(active_hold.public_token, "buyer@x.io", "SAVE10")  # new promo ignored on replay
    assert r1.status_code == r2.status_code == 201
    assert r1.data["order_number"] == r2.data["order_number"]
    assert r1.data["total_cents"] == r2.data["total_cents"]
    assert Order.objects.count() == 1 and not PromoReservation.objects.exists()


def test_checkout_rejects_expired_hold_and_wrong_email(e, seats, active_hold):
    assert post(active_hold.public_token, "other@x.io").status_code == 404
    assert post(uuid.uuid4(), "buyer@x.io").status_code == 404
    assert post(uuid.uuid4(), "buyer@x.io").data == post(active_hold.public_token, "other@x.io").data
    expired = create_hold(e.id, "late@x.io", [seats[1]], [], now=timezone.now() - timedelta(hours=1))
    r = post(expired.public_token, "late@x.io")
    assert r.status_code == 409 and r.data["code"] == "hold_not_active"
    release_hold(active_hold)
    assert post(active_hold.public_token, "buyer@x.io").status_code == 409
    assert not Order.objects.exists()


def test_checkout_service_rejects_inactive_hold(active_hold):
    release_hold(active_hold)
    with pytest.raises(HoldNotActive):
        checkout(active_hold.public_token, "buyer@x.io", None)


@pytest.mark.parametrize("kw,reason", [
    (dict(usage_limit=1, used_count=1), "exhausted"),
    (dict(code="OTHER"), "not_found"),
    (dict(min_order_cents=10**6), "below_minimum"),
])
def test_exhausted_promo_returns_409_with_reason(active_hold, org, kw, reason):
    defaults = dict(organization=org, code="SAVE10", percent_off="10", usage_limit=5,
                    valid_from=timezone.now() - timedelta(days=1))
    PromoCode.objects.create(**{**defaults, **kw})
    r = post(active_hold.public_token, "buyer@x.io", "SAVE10")
    assert r.status_code == 409 and r.data["code"] == f"promo_{reason}"
    assert not Order.objects.exists() and not OrderItem.objects.exists()
    assert not AuditLog.objects.filter(action="order.created").exists()
    # a later checkout without the promo still works
    assert post(active_hold.public_token, "buyer@x.io").status_code == 201


def test_db_unique_prevents_two_sold_items_for_one_seat(active_hold, e):
    order = checkout(active_hold.public_token, "buyer@x.io", None)
    item = order.items.get()
    OrderItem.objects.filter(pk=item.pk).update(status=OrderItem.Status.SOLD)
    other = Order.objects.create(organization=order.organization, event=e, number="TH-OTHER001",
                                 buyer_email="z@x.io")
    with pytest.raises(IntegrityError), transaction.atomic():
        OrderItem.objects.create(organization=order.organization, order=other, section_id=item.section_id,
                                 event_seat_id=item.event_seat_id, unit_price_cents=1,
                                 status=OrderItem.Status.SOLD)
    # a non-sold (e.g. refunded/void) second item for the same seat is allowed
    OrderItem.objects.create(organization=order.organization, order=other, section_id=item.section_id,
                             event_seat_id=item.event_seat_id, unit_price_cents=1, status=OrderItem.Status.VOID)


def test_order_creation_writes_audit_log(active_hold):
    order = checkout(active_hold.public_token, "buyer@x.io", None)
    log = AuditLog.objects.get(action="order.created")
    assert log.entity_type == "sales.order" and log.entity_id == str(order.pk)
    assert log.organization_id == order.organization_id and log.actor is None
    assert log.data["number"] == order.number and log.data["total_cents"] == order.total_cents
    checkout(active_hold.public_token, "buyer@x.io", None)  # replay writes no second entry
    assert AuditLog.objects.filter(action="order.created").count() == 1


def test_create_order_box_office_lines(e, seated, ga_section, org, user):
    es = EventSeat.objects.filter(event=e).order_by("id").first()
    order = create_order(e, "walkin@x.io", [(seated.id, es.id, 5000), (ga_section.id, None, 2000)], None,
                         channel=Order.Channel.BOX_OFFICE, payment_method=Order.PaymentMethod.CASH,
                         now=timezone.now(), cashier=user)
    assert order.channel == "box_office" and order.payment_method == "cash" and order.cashier_id == user.id
    assert order.hold_id is None and order.expires_at is None and order.items.count() == 2
    assert AuditLog.objects.get(action="order.created").actor_id == user.id
    with pytest.raises(ValueError):
        create_order(e, "walkin@x.io", [], None, channel=Order.Channel.BOX_OFFICE,
                     payment_method=Order.PaymentMethod.CASH, now=timezone.now())


def test_create_order_promo_rejection_raises(e, seated, active_hold):
    with pytest.raises(PromoRejected):
        create_order(e, "x@x.io", [(seated.id, None, 100)], "NOPE", channel=Order.Channel.ONLINE,
                     payment_method=Order.PaymentMethod.CARD, now=timezone.now())


def test_order_number_retries_on_collision(active_hold, e, monkeypatch):
    from apps.sales import checkout as mod
    Order.objects.create(organization=e.organization, event=e, number="TH-AAAAAAAA", buyer_email="z@x.io")
    numbers = iter(["TH-AAAAAAAA", "TH-AAAAAAAA", "TH-BBBBBBBB"])
    monkeypatch.setattr(mod, "_new_number", lambda: next(numbers))
    assert checkout(active_hold.public_token, "buyer@x.io", None).number == "TH-BBBBBBBB"
    monkeypatch.setattr(mod, "_new_number", lambda: "TH-AAAAAAAA")
    other = create_hold(e.id, "o@x.io", [EventSeat.objects.filter(event=e, status="available")
                                         .first().seat_id], [])
    with pytest.raises(IntegrityError):
        checkout(other.public_token, "o@x.io", None)


def test_checkout_is_throttled(active_hold, settings):
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK,
                               "DEFAULT_THROTTLE_RATES": {"holds": None, "orders": "2/min", "auth": None}}
    ip = {"REMOTE_ADDR": f"10.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}"}
    codes = [APIClient().post(url(active_hold.public_token), {"buyer_email": "buyer@x.io"}, format="json",
                              **ip).status_code for _ in range(3)]
    assert codes == [201, 201, 429]


@pytest.mark.django_db(transaction=True)
def test_parallel_checkouts_create_exactly_one_order(e, seats, promo):
    hold = create_hold(e.id, "buyer@x.io", [seats[0]], [])
    results = run_concurrently([lambda: checkout(hold.public_token, "buyer@x.io", "SAVE10")] * 10)
    assert len({o.number for o in results}) == 1
    assert Order.objects.count() == 1 and PromoReservation.objects.count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("attempt", range(5))
def test_checkout_vs_release_is_consistent(e, seats, promo, attempt):
    hold = create_hold(e.id, "buyer@x.io", [seats[0]], [])

    def do_checkout():
        try:
            return checkout(hold.public_token, "buyer@x.io", "SAVE10")
        except HoldNotActive:
            return None

    run_concurrently([do_checkout, lambda: release_hold(Hold.objects.get(pk=hold.pk))])
    hold.refresh_from_db()
    assert hold.status == Hold.Status.RELEASED
    assert not PromoReservation.objects.filter(status=PromoReservation.Status.ACTIVE).exists()
    assert not EventSeat.objects.filter(event=e).exclude(status=EventSeat.Status.AVAILABLE).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("attempt", range(5))
def test_release_vs_create_hold_on_same_seat_is_serialized(e, seats, attempt):
    """D-8.2: NO KEY UPDATE in release_hold still conflicts with claim_seats' FOR UPDATE."""
    first = create_hold(e.id, "first@x.io", [seats[0]], [])

    def grab():
        try:
            return create_hold(e.id, "second@x.io", [seats[0]], [])
        except SeatsUnavailable:
            return None

    run_concurrently([lambda: release_hold(Hold.objects.get(pk=first.pk)), grab])
    es = EventSeat.objects.get(event=e, seat_id=seats[0])
    active = list(Hold.objects.filter(status=Hold.Status.ACTIVE, items__event_seat=es))
    assert len(active) <= 1
    if active:
        assert es.status == EventSeat.Status.HELD and es.hold_id == active[0].id
        assert active[0].buyer_email == "second@x.io"
    else:
        assert es.status == EventSeat.Status.AVAILABLE and es.hold_id is None
