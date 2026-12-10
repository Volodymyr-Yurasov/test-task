from datetime import timedelta

import pytest

from apps.promos.models import PromoCode, PromoReservation
from apps.promos.services import PromoRejected, redeem_promo, release_promo, reserve_promo
from apps.sales.holds import expire_due_holds, release_hold
from apps.sales.models import Hold
from tests.factories import EventFactory, OrganizationFactory, VenueFactory
from tests.promos.conftest import NOW

pytestmark = pytest.mark.django_db
R = PromoReservation.Status
J = {"format": "json"}


def test_reserve_ok_creates_active_reservation(org, e, make_promo, make_order):
    p = make_promo()
    o = make_order()
    assert reserve_promo(org, e, "save10", 10_000, o, NOW) == p
    r = o.promo_reservation
    assert r.status == R.ACTIVE and r.promo == p
    p.refresh_from_db()
    assert p.used_count == 0  # counted at payment only


@pytest.mark.parametrize("reason", ["not_found", "expired", "not_for_event", "below_minimum", "exhausted"])
def test_promo_rejections(reason, org, e, make_promo, make_order, venue):
    code, gross = "SAVE10", 10_000
    if reason == "not_found":
        code = "NOPE"
        make_promo()
    elif reason == "expired":
        make_promo(valid_until=NOW - timedelta(seconds=1))
    elif reason == "not_for_event":
        p = make_promo()
        p.events.add(EventFactory(venue=venue))
    elif reason == "below_minimum":
        make_promo(min_order_cents=10_001)
    else:
        make_promo(usage_limit=1, used_count=1)
    with pytest.raises(PromoRejected) as ei:
        reserve_promo(org, e, code, gross, make_order(), NOW)
    assert ei.value.reason == reason
    assert not PromoReservation.objects.exists()


def test_not_yet_valid_is_expired(org, e, make_promo, make_order):
    make_promo(valid_from=NOW + timedelta(hours=1))
    with pytest.raises(PromoRejected) as ei:
        reserve_promo(org, e, "SAVE10", 100, make_order(), NOW)
    assert ei.value.reason == "expired"


def test_event_restriction_allows_listed_event(org, e, make_promo, make_order):
    make_promo().events.add(e)
    reserve_promo(org, e, "SAVE10", 100, make_order(), NOW)


def test_code_lookup_is_case_insensitive_and_tenant_scoped(org, other_org, e, make_promo, make_order):
    make_promo(code="Summer")
    reserve_promo(org, e, "sUMMER", 100, make_order(), NOW)
    from apps.sales.models import Order
    o_event = EventFactory(venue=VenueFactory(organization=other_org))
    o_order = Order.objects.create(organization=other_org, event=o_event, number="TH-99999999", buyer_email="z@x.io")
    with pytest.raises(PromoRejected) as ei:
        reserve_promo(other_org, o_event, "Summer", 100, o_order, NOW)
    assert ei.value.reason == "not_found"
    # the same code can exist in another organization, but not twice (case-insensitively) in one
    PromoCode.objects.create(organization=other_org, code="SUMMER", percent_off="5", usage_limit=1, valid_from=NOW)
    with pytest.raises(Exception):
        make_promo(code="SUMMER")


def test_expired_reservation_frees_slot(org, e, make_promo, make_order, make_hold):
    make_promo(usage_limit=1)
    h1 = make_hold()
    reserve_promo(org, e, "SAVE10", 100, make_order(h1), NOW)
    with pytest.raises(PromoRejected):
        reserve_promo(org, e, "SAVE10", 100, make_order(), NOW)
    later = h1.expires_at + timedelta(seconds=1)  # reservation lapsed, beat has not run
    reserve_promo(org, e, "SAVE10", 100, make_order(), later)


@pytest.mark.parametrize("how", ["delete", "beat"])
def test_hold_release_frees_the_promo_slot(how, org, e, make_promo, make_order, make_hold):
    make_promo(usage_limit=1)
    h = make_hold()
    o = make_order(h)
    reserve_promo(org, e, "SAVE10", 100, o, NOW)
    if how == "delete":
        release_hold(h)
    else:
        assert expire_due_holds(h.expires_at) == 1
    o.promo_reservation.refresh_from_db()
    assert o.promo_reservation.status == R.RELEASED
    reserve_promo(org, e, "SAVE10", 100, make_order(), NOW)


def test_dead_hold_without_release_does_not_count(org, e, make_promo, make_order, make_hold):
    """Lazy expiry: hold marked EXPIRED/RELEASED by some path that skipped release_promo."""
    make_promo(usage_limit=1)
    h = make_hold()
    reserve_promo(org, e, "SAVE10", 100, make_order(h), NOW)
    Hold.objects.filter(pk=h.pk).update(status=Hold.Status.RELEASED)
    reserve_promo(org, e, "SAVE10", 100, make_order(), NOW)


def test_converted_hold_still_counts(org, e, make_promo, make_order, make_hold):
    make_promo(usage_limit=1)
    h = make_hold()
    reserve_promo(org, e, "SAVE10", 100, make_order(h), NOW)
    Hold.objects.filter(pk=h.pk).update(status=Hold.Status.CONVERTED)
    with pytest.raises(PromoRejected):
        reserve_promo(org, e, "SAVE10", 100, make_order(), NOW)


def test_redeem_increments_once_and_is_idempotent(org, e, make_promo, make_order):
    p = make_promo()
    o = make_order()
    reserve_promo(org, e, "SAVE10", 100, o, NOW)
    assert redeem_promo(o, NOW) and redeem_promo(o, NOW)
    p.refresh_from_db()
    assert p.used_count == 1 and PromoReservation.objects.get(order=o).status == R.REDEEMED


def test_redeem_without_reservation_is_false(make_order):
    assert redeem_promo(make_order(), NOW) is False


def test_late_redeem_after_expiry_succeeds_only_while_capacity_free(org, e, make_promo, make_order, make_hold):
    p = make_promo(usage_limit=1)
    h = make_hold()
    o1 = make_order(h)
    reserve_promo(org, e, "SAVE10", 100, o1, NOW)
    late = h.expires_at + timedelta(minutes=1)
    o2 = make_order()
    reserve_promo(org, e, "SAVE10", 100, o2, late)  # o1's slot lapsed, o2 takes it
    assert redeem_promo(o1, late) is False  # exhausted by o2's live reservation
    assert redeem_promo(o2, late) is True
    p.refresh_from_db()
    assert p.used_count == 1

    p2 = make_promo(code="B", usage_limit=1)
    o3 = make_order()
    reserve_promo(org, e, "B", 100, o3, NOW)
    release_promo(o3)
    assert redeem_promo(o3, NOW) is True  # released, but capacity is free
    p2.refresh_from_db()
    assert p2.used_count == 1


def test_release_promo_does_not_touch_redeemed(org, e, make_promo, make_order):
    o = make_order()
    make_promo()
    reserve_promo(org, e, "SAVE10", 100, o, NOW)
    redeem_promo(o, NOW)
    release_promo(o)
    assert o.promo_reservation.__class__.objects.get(order=o).status == R.REDEEMED


def test_db_constraints(org, make_promo):
    from django.db import IntegrityError, transaction
    for kw in (dict(amount_off_cents=5), dict(percent_off=None), dict(usage_limit=1, used_count=2),
               dict(percent_off="101")):
        with pytest.raises(IntegrityError), transaction.atomic():
            make_promo(code=f"X{len(str(kw))}{kw.get('usage_limit', '')}", **kw)


# ---- API ----
def _payload(**kw):
    return {"code": "WELCOME", "percent_off": "15.00", "usage_limit": 10, "valid_from": "2027-01-01T00:00Z", **kw}


def test_api_crud_and_used_count_read_only(api_manager, org, e):
    r = api_manager.post("/api/promo-codes/", _payload(events=[e.id], used_count=7), **J)
    assert r.status_code == 201, r.content
    body = r.json()
    assert body["used_count"] == 0 and body["events"] == [e.id] and body["amount_off_cents"] is None
    pid = body["id"]
    assert PromoCode.objects.get(pk=pid).organization == org
    assert api_manager.get("/api/promo-codes/").json()["results"][0]["id"] == pid
    r = api_manager.patch(f"/api/promo-codes/{pid}/", {"usage_limit": 20, "events": []}, **J)
    assert r.status_code == 200 and r.json()["usage_limit"] == 20 and r.json()["events"] == []
    assert api_manager.delete(f"/api/promo-codes/{pid}/").status_code == 204


@pytest.mark.parametrize("extra", [
    {"amount_off_cents": 500},                       # both kinds
    {"percent_off": None},                            # neither
    {"percent_off": "100.01"},
    {"percent_off": "-1"},
    {"valid_until": "2026-12-31T00:00Z"},             # before valid_from
    {"usage_limit": 0},
    {"min_order_cents": -1},
])
def test_api_validation(api_manager, extra):
    assert api_manager.post("/api/promo-codes/", _payload(**extra), **J).status_code == 400


def test_api_duplicate_code_case_insensitive(api_manager, make_promo):
    make_promo(code="Welcome")
    r = api_manager.post("/api/promo-codes/", _payload(code="WELCOME"), **J)
    assert r.status_code == 400 and "code" in r.json()


def test_api_cannot_lower_limit_below_used(api_manager, make_promo):
    p = make_promo(usage_limit=5, used_count=3)
    assert api_manager.patch(f"/api/promo-codes/{p.id}/", {"usage_limit": 2}, **J).status_code == 400


def test_api_foreign_event_rejected_and_foreign_promo_404(api_manager, other_org):
    foreign = EventFactory(venue=VenueFactory(organization=other_org))
    assert api_manager.post("/api/promo-codes/", _payload(events=[foreign.id]), **J).status_code == 400
    fp = PromoCode.objects.create(organization=other_org, code="F", percent_off="5", usage_limit=1, valid_from=NOW)
    assert api_manager.get(f"/api/promo-codes/{fp.id}/").status_code == 404
    assert api_manager.get("/api/promo-codes/").json()["results"] == []


@pytest.mark.parametrize("client", ["api_box_office", "api_analyst"])
def test_api_requires_manage_promos(request, client):
    c = request.getfixturevalue(client)
    assert c.get("/api/promo-codes/").status_code == 403
    assert c.post("/api/promo-codes/", _payload(), **J).status_code == 403


def test_api_delete_promo_with_orders_is_409(api_manager, org, e, make_promo, make_order):
    p = make_promo()
    o = make_order()
    reserve_promo(org, e, "SAVE10", 100, o, NOW)
    type(o).objects.filter(pk=o.pk).update(promo=p)
    assert api_manager.delete(f"/api/promo-codes/{p.id}/").status_code == 409


def test_dead_hold_reservation_cannot_redeem_after_slot_reused(org, e, make_promo, make_order, make_hold):
    p = make_promo(usage_limit=1)
    h = make_hold()
    o1, o2 = make_order(h), make_order()
    reserve_promo(org, e, "SAVE10", 100, o1, NOW)
    Hold.objects.filter(pk=h.pk).update(status=Hold.Status.RELEASED)  # dead, release skipped
    reserve_promo(org, e, "SAVE10", 100, o2, NOW)
    assert redeem_promo(o2, NOW) is True
    assert redeem_promo(o1, NOW) is False
    p.refresh_from_db()
    assert p.used_count == 1


def test_redeem_false_when_limit_already_reached(org, e, make_promo, make_order):
    p = make_promo(usage_limit=1)
    o = make_order()
    reserve_promo(org, e, "SAVE10", 100, o, NOW)
    PromoCode.objects.filter(pk=p.pk).update(used_count=1)
    assert redeem_promo(o, NOW) is False


def test_reservation_expiry_is_min_of_order_and_hold(org, e, make_promo, make_order, make_hold):
    make_promo()
    h = make_hold()
    o = make_order(h)
    o.expires_at = h.expires_at - timedelta(minutes=3)
    reserve_promo(org, e, "SAVE10", 100, o, NOW)
    assert PromoReservation.objects.get(order=o).expires_at == o.expires_at


def test_reserve_rejects_cross_org(other_org, e, make_promo, make_order):
    make_promo()
    with pytest.raises(ValueError):
        reserve_promo(other_org, e, "SAVE10", 100, make_order(), NOW)


def test_release_hold_releases_only_that_holds_reservations(org, e, make_promo, make_order, make_hold):
    make_promo()
    h1, h2 = make_hold(), make_hold()
    o1, o2 = make_order(h1), make_order(h2)
    for o in (o1, o2):
        reserve_promo(org, e, "SAVE10", 100, o, NOW)
    release_hold(h1)
    assert PromoReservation.objects.get(order=o1).status == R.RELEASED
    assert PromoReservation.objects.get(order=o2).status == R.ACTIVE


@pytest.mark.parametrize("code", ["ab", "WÉLCOME", "bad code!", "ǆǆǆ", "x" * 33])
def test_api_code_format(api_manager, code):
    assert api_manager.post("/api/promo-codes/", _payload(code=code), **J).status_code == 400


def test_api_limit_cannot_drop_below_live_reservations(api_manager, org, e, make_promo, make_order, freezer):
    freezer.move_to(NOW)  # the view judges liveness with the wall clock
    p = make_promo(usage_limit=3)
    for _ in range(2):
        reserve_promo(org, e, "SAVE10", 100, make_order(), NOW)
    assert api_manager.patch(f"/api/promo-codes/{p.id}/", {"usage_limit": 1}, **J).status_code == 400
    assert api_manager.patch(f"/api/promo-codes/{p.id}/", {"usage_limit": 2}, **J).status_code == 200
