from datetime import datetime, timedelta, timezone

import pytest
from django.db import OperationalError
from rest_framework.test import APIClient

from apps.catalog.models import PriceTier
from apps.catalog.services import NoPriceTier
from apps.inventory.exceptions import CapacityExceeded, SeatsUnavailable
from apps.inventory.models import EventSeat
from apps.sales import holds as holds_mod
from apps.sales.exceptions import EventNotOnSale, HoldLimitExceeded, InvalidHoldRequest
from apps.sales.holds import GARequest, HOLD_TTL, create_hold, normalize_email, release_hold
from apps.sales.models import Hold, HoldItem

NOW = datetime(2027, 3, 1, 12, 0, tzinfo=timezone.utc)
pytestmark = pytest.mark.django_db


def states(ev):
    return {es.seat_id: es.status for es in EventSeat.objects.filter(event=ev)}


def test_normalize_email():
    assert normalize_email("  Foo@Bar.IO ") == "foo@bar.io"


def test_create_hold_marks_seats_and_snapshots_prices(e, seats, ga_section):
    h = create_hold(e.id, " Buyer@X.io ", seats[:2], [GARequest(ga_section.id, 3)], now=NOW)
    assert h.status == Hold.Status.ACTIVE and h.buyer_email == "buyer@x.io"
    assert h.expires_at == NOW + HOLD_TTL and h.organization_id == e.organization_id
    es = list(EventSeat.objects.filter(event=e, status=EventSeat.Status.HELD))
    assert len(es) == 2
    assert all(x.hold_id == h.id and x.held_until == h.expires_at for x in es)
    items = list(h.items.all())
    assert len(items) == 3
    seat_items = [i for i in items if i.event_seat_id]
    assert len(seat_items) == 2 and all(i.quantity == 1 and i.unit_price_cents == 5000 for i in seat_items)
    ga_item = next(i for i in items if not i.event_seat_id)
    assert ga_item.quantity == 3 and ga_item.unit_price_cents == 2000 and ga_item.section_id == ga_section.id
    assert all(i.organization_id == e.organization_id for i in items)


def test_hold_is_all_or_nothing(e, seats):
    create_hold(e.id, "a@x.io", [seats[1]], [], now=NOW)
    before = states(e)
    with pytest.raises(SeatsUnavailable):
        create_hold(e.id, "b@x.io", [seats[0], seats[1]], [], now=NOW)
    assert states(e) == before and Hold.objects.count() == 1


def test_ga_failure_rolls_back_seats(e, seats, ga_section):
    create_hold(e.id, "a@x.io", [seats[0]], [GARequest(ga_section.id, 4)], now=NOW)
    with pytest.raises(CapacityExceeded):
        create_hold(e.id, "b@x.io", [seats[1]], [GARequest(ga_section.id, 7)], now=NOW)
    assert states(e)[seats[1]] == "available"
    assert Hold.objects.count() == 1


def test_duplicate_seat_ids_rejected(e, seats):
    with pytest.raises(InvalidHoldRequest):
        create_hold(e.id, "a@x.io", [seats[0], seats[0]], [], now=NOW)
    assert not EventSeat.objects.filter(event=e).exclude(status="available").exists()


def test_seat_from_other_venue_rejected(e, foreign_seat):
    with pytest.raises(InvalidHoldRequest):
        create_hold(e.id, "a@x.io", [foreign_seat], [], now=NOW)


def test_unknown_seat_id_rejected(e):
    with pytest.raises(InvalidHoldRequest):
        create_hold(e.id, "a@x.io", [10**9], [], now=NOW)


def test_ga_request_for_seated_section_rejected(e, seated):
    with pytest.raises(InvalidHoldRequest):
        create_hold(e.id, "a@x.io", [], [GARequest(seated.id, 1)], now=NOW)


def test_duplicate_ga_section_rejected(e, ga_section):
    with pytest.raises(InvalidHoldRequest):
        create_hold(e.id, "a@x.io", [], [GARequest(ga_section.id, 1), GARequest(ga_section.id, 1)], now=NOW)


@pytest.mark.parametrize("qty", [0, -1])
def test_non_positive_quantity_rejected(e, ga_section, qty):
    with pytest.raises(InvalidHoldRequest):
        create_hold(e.id, "a@x.io", [], [GARequest(ga_section.id, qty)], now=NOW)


def test_empty_request_and_bad_email_rejected(e, seats):
    with pytest.raises(InvalidHoldRequest):
        create_hold(e.id, "a@x.io", [], [], now=NOW)
    with pytest.raises(InvalidHoldRequest):
        create_hold(e.id, "not-an-email", [seats[0]], [], now=NOW)


def test_more_than_8_tickets_rejected(e, seats, ga_section):
    with pytest.raises(InvalidHoldRequest):
        create_hold(e.id, "a@x.io", seats[:7], [GARequest(ga_section.id, 2)], now=NOW)
    assert create_hold(e.id, "a@x.io", seats[:7], [GARequest(ga_section.id, 1)], now=NOW)  # exactly 8 is fine


def test_hold_not_allowed_unless_on_sale(published_event, seats):
    with pytest.raises(EventNotOnSale):
        create_hold(published_event.id, "a@x.io", seats[:1], [], now=NOW)
    assert Hold.objects.count() == 0


def test_missing_price_tier_is_rolled_back(e, seats, ga_section):
    PriceTier.objects.filter(event=e, section=ga_section).delete()
    with pytest.raises(NoPriceTier):
        create_hold(e.id, "a@x.io", [seats[0]], [GARequest(ga_section.id, 1)], now=NOW)
    assert Hold.objects.count() == 0 and not EventSeat.objects.filter(event=e, status="held").exists()


def test_price_snapshot_taken_at_hold_time(e, seats, seated):
    h = create_hold(e.id, "a@x.io", seats[:1], [], now=NOW)
    PriceTier.objects.filter(event=e, section=seated).update(price_cents=9999)
    assert HoldItem.objects.get(hold=h).unit_price_cents == 5000


def test_one_active_hold_per_buyer_and_event(e, seats):
    create_hold(e.id, "a@x.io", seats[:1], [], now=NOW)
    with pytest.raises(HoldLimitExceeded):
        create_hold(e.id, "A@X.io", seats[1:2], [], now=NOW + timedelta(minutes=1))
    # after expiry the buyer may hold again
    assert create_hold(e.id, "a@x.io", seats[1:2], [], now=NOW + HOLD_TTL)


def test_released_hold_does_not_count_against_buyer_limit(e, seats):
    h = create_hold(e.id, "a@x.io", seats[:1], [], now=NOW)
    release_hold(h)
    assert create_hold(e.id, "a@x.io", seats[:1], [], now=NOW)


def test_expired_hold_seats_can_be_taken_by_someone_else(e, seats):
    old = create_hold(e.id, "a@x.io", seats[:1], [], now=NOW)
    new = create_hold(e.id, "b@x.io", seats[:1], [], now=NOW + HOLD_TTL)
    es = EventSeat.objects.get(event=e, seat_id=seats[0])
    assert es.hold_id == new.id and es.held_until == new.expires_at
    release_hold(old)  # a late release of the OLD hold must not clobber the new one
    es.refresh_from_db()
    assert es.status == "held" and es.hold_id == new.id


def test_release_hold_clears_seats_and_status(e, seats, ga_section):
    h = create_hold(e.id, "a@x.io", seats[:2], [GARequest(ga_section.id, 6)], now=NOW)
    release_hold(h)
    h.refresh_from_db()
    assert h.status == Hold.Status.RELEASED
    assert not EventSeat.objects.filter(event=e).exclude(status="available").exists()
    assert not EventSeat.objects.filter(event=e, hold__isnull=False).exists()
    assert not EventSeat.objects.filter(event=e, held_until__isnull=False).exists()
    assert create_hold(e.id, "b@x.io", seats[:2], [GARequest(ga_section.id, 6)], now=NOW)  # all capacity back


def test_release_hold_custom_status_and_idempotent(e, seats):
    h = create_hold(e.id, "a@x.io", seats[:1], [], now=NOW)
    release_hold(h, Hold.Status.EXPIRED)
    release_hold(h)  # second call is a no-op: status stays EXPIRED
    h.refresh_from_db()
    assert h.status == Hold.Status.EXPIRED


@pytest.mark.django_db(transaction=True)
def test_deadlock_is_retried_once(e, seats, monkeypatch):
    real = holds_mod._create_hold_once
    calls = []

    def flaky(*a, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise _deadlock()
        return real(*a, **kw)

    monkeypatch.setattr(holds_mod, "_create_hold_once", flaky)
    assert create_hold(e.id, "a@x.io", seats[:1], [], now=NOW)
    assert len(calls) == 2


@pytest.mark.django_db(transaction=True)
def test_second_deadlock_becomes_409(e, seats, monkeypatch):
    def always(*a, **kw):
        raise _deadlock()

    monkeypatch.setattr(holds_mod, "_create_hold_once", always)
    client = APIClient()
    r = client.post(f"/api/public/events/{e.id}/holds/", {"buyer_email": "a@x.io", "seat_ids": seats[:1]},
                    format="json")
    assert r.status_code == 409 and r.json()["code"] == "hold_contention"


def test_non_deadlock_operational_error_propagates(e, seats, monkeypatch):
    def boom(*a, **kw):
        raise OperationalError("other")

    monkeypatch.setattr(holds_mod, "_create_hold_once", boom)
    with pytest.raises(OperationalError):
        create_hold(e.id, "a@x.io", seats[:1], [], now=NOW)


def _deadlock():
    err = OperationalError("deadlock detected")
    cause = Exception("deadlock")
    cause.sqlstate = "40P01"
    err.__cause__ = cause
    return err


# ---------------------------------------------------------------- HTTP API

def url(e):
    return f"/api/public/events/{e.id}/holds/"


def test_post_hold_returns_token_and_no_internal_ids(e, seats, ga_section):
    r = APIClient().post(url(e), {"buyer_email": "a@x.io", "seat_ids": seats[:2],
                                  "general_admission": [{"section_id": ga_section.id, "quantity": 2}]},
                         format="json")
    assert r.status_code == 201
    body = r.json()
    hold = Hold.objects.get()
    assert body["token"] == str(hold.public_token) and body["expires_at"]
    assert len(body["items"]) == 3
    flat = str(body)
    for banned in ("event_seat", "organization", f"'id': {hold.id}"):
        assert banned not in flat
    assert all("unit_price_cents" in i and "quantity" in i for i in body["items"])


def test_post_requires_no_auth_or_tenant_header(e, seats):
    r = APIClient().post(url(e), {"buyer_email": "a@x.io", "seat_ids": seats[:1]}, format="json")
    assert r.status_code == 201


@pytest.mark.parametrize("body", [
    {}, {"buyer_email": "bad", "seat_ids": [1]}, {"buyer_email": "a@x.io"},
    {"buyer_email": "a@x.io", "seat_ids": "nope"}, {"buyer_email": "a@x.io", "seat_ids": [1, 1]},
    {"buyer_email": "a@x.io", "general_admission": [{"section_id": 1, "quantity": 0}]},
])
def test_post_bad_body_is_400(e, body):
    assert APIClient().post(url(e), body, format="json").status_code == 400


def test_post_on_draft_event_is_404_like_unknown(e, seats):
    type(e).objects.filter(pk=e.pk).update(status="draft")
    r = APIClient().post(url(e), {"buyer_email": "a@x.io", "seat_ids": seats[:1]}, format="json")
    unknown = APIClient().post("/api/public/events/999999/holds/", {"buyer_email": "a@x.io", "seat_ids": seats[:1]},
                               format="json")
    assert r.status_code == 404 and r.json() == unknown.json()


@pytest.mark.parametrize("st", ["sold_out", "finished", "cancelled"])
def test_post_on_other_non_on_sale_statuses_is_409(e, seats, st):
    type(e).objects.filter(pk=e.pk).update(status=st)
    r = APIClient().post(url(e), {"buyer_email": "a@x.io", "seat_ids": seats[:1]}, format="json")
    assert r.status_code == 409 and r.json()["code"] == "event_not_on_sale"


def test_get_hold_allowed_when_sold_out(e, seats):
    t = _make_hold(e, seats)
    type(e).objects.filter(pk=e.pk).update(status="sold_out")
    assert APIClient().get(f"/api/public/holds/{t}/", {"buyer_email": "a@x.io"}).status_code == 200


def test_price_error_raises_before_any_write(e, seats, ga_section, monkeypatch):
    from apps.sales import holds as h
    writes = []
    monkeypatch.setattr(h.Hold.objects, "create", lambda *a, **k: writes.append(1))
    PriceTier.objects.filter(event=e, section=ga_section).delete()
    with pytest.raises(NoPriceTier):
        create_hold(e.id, "a@x.io", seats[:1], [GARequest(ga_section.id, 1)], now=NOW)
    assert writes == []


def test_post_non_on_sale_409_and_unknown_404(e, published_event, seats):
    c = APIClient()
    assert c.post("/api/public/events/999999/holds/", {"buyer_email": "a@x.io", "seat_ids": [1]},
                  format="json").status_code == 404
    r = c.post(url(published_event), {"buyer_email": "a@x.io", "seat_ids": seats[:1]}, format="json")
    assert r.status_code == 409 and r.json()["code"] == "event_not_on_sale"


def test_post_conflict_codes(e, seats, ga_section, foreign_seat):
    c = APIClient()
    assert c.post(url(e), {"buyer_email": "a@x.io", "seat_ids": [foreign_seat]}, format="json").status_code == 400
    c.post(url(e), {"buyer_email": "a@x.io", "seat_ids": seats[:1]}, format="json")
    r = c.post(url(e), {"buyer_email": "b@x.io", "seat_ids": seats[:1]}, format="json")
    assert r.status_code == 409 and r.json()["code"] == "seats_unavailable"
    r = c.post(url(e), {"buyer_email": "a@x.io", "seat_ids": seats[1:2]}, format="json")
    assert r.status_code == 409 and r.json()["code"] == "hold_limit_exceeded"
    r = c.post(url(e), {"buyer_email": "c@x.io", "general_admission": [{"section_id": ga_section.id, "quantity": 8}]},
               format="json")
    r = c.post(url(e), {"buyer_email": "d@x.io", "general_admission": [{"section_id": ga_section.id, "quantity": 8}]},
               format="json")
    assert r.status_code == 409 and r.json()["code"] == "capacity_exceeded"


def test_missing_price_tier_is_409_not_500(e, seats, ga_section):
    PriceTier.objects.filter(event=e, section=ga_section).delete()
    r = APIClient().post(url(e), {"buyer_email": "a@x.io",
                                  "general_admission": [{"section_id": ga_section.id, "quantity": 1}]}, format="json")
    assert r.status_code == 409 and r.json()["code"] == "no_price_tier"


def _make_hold(e, seats, email="a@x.io"):
    r = APIClient().post(url(e), {"buyer_email": email, "seat_ids": seats[:2]}, format="json")
    return r.json()["token"]


def test_get_hold_requires_matching_email(e, seats):
    t = _make_hold(e, seats)
    c = APIClient()
    r = c.get(f"/api/public/holds/{t}/", {"buyer_email": " A@x.io "})
    assert r.status_code == 200 and r.json()["token"] == t and r.json()["status"] == "active"
    assert c.get(f"/api/public/holds/{t}/", {"buyer_email": "other@x.io"}).status_code == 404
    assert c.get(f"/api/public/holds/{t}/").status_code == 404
    assert c.get("/api/public/holds/00000000-0000-0000-0000-000000000000/", {"buyer_email": "a@x.io"}).status_code == 404


def test_get_hold_on_non_on_sale_event_is_404(e, seats):
    t = _make_hold(e, seats)
    type(e).objects.filter(pk=e.pk).update(status="finished")
    assert APIClient().get(f"/api/public/holds/{t}/", {"buyer_email": "a@x.io"}).status_code == 404


def test_get_expired_hold_reports_expired(e, seats):
    t = _make_hold(e, seats)
    Hold.objects.update(expires_at=datetime(2001, 1, 1, tzinfo=timezone.utc))
    r = APIClient().get(f"/api/public/holds/{t}/", {"buyer_email": "a@x.io"})
    assert r.status_code == 200 and r.json()["status"] == "expired"


def test_delete_hold_needs_email_and_releases(e, seats):
    t = _make_hold(e, seats)
    c = APIClient()
    assert c.delete(f"/api/public/holds/{t}/", {"buyer_email": "x@x.io"}, format="json").status_code == 404
    assert c.delete(f"/api/public/holds/{t}/").status_code == 404
    assert Hold.objects.get().status == "active"
    assert c.delete(f"/api/public/holds/{t}/", {"buyer_email": "a@X.io"}, format="json").status_code == 204
    assert Hold.objects.get().status == "released"
    assert not EventSeat.objects.filter(event=e, status="held").exists()
    assert c.delete(f"/api/public/holds/{t}/?buyer_email=a@x.io").status_code == 204  # query param, idempotent


# ---------------------------------------------------------------- throttling

def _ip():
    import uuid
    return {"REMOTE_ADDR": f"10.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}"}


def _rates(settings, **rates):
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK, "DEFAULT_THROTTLE_RATES": rates}


def test_hold_endpoint_is_throttled(e, seats, settings):
    _rates(settings, holds="2/min", orders=None, auth=None)
    ip = _ip()
    c = APIClient()
    codes = [c.post(url(e), {"buyer_email": f"t{i}@x.io", "seat_ids": [seats[i]]}, format="json", **ip).status_code
             for i in range(3)]
    assert codes == [201, 201, 429]
    # another client address is unaffected
    assert c.post(url(e), {"buyer_email": "z@x.io", "seat_ids": [seats[5]]}, format="json", **_ip()).status_code == 201


def test_hold_get_and_delete_are_throttled_too(e, seats, settings):
    t = _make_hold(e, seats)
    _rates(settings, holds="2/min", orders=None, auth=None)
    ip, c = _ip(), APIClient()
    codes = [c.get(f"/api/public/holds/{t}/", {"buyer_email": "a@x.io"}, **ip).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    ip2 = _ip()
    codes = [c.delete(f"/api/public/holds/{t}/", {"buyer_email": "a@x.io"}, format="json", **ip2).status_code
             for _ in range(3)]
    assert codes == [204, 204, 429]


def test_spoofed_x_forwarded_for_does_not_bypass_hold_throttle(e, seats, settings):
    _rates(settings, holds="2/min", orders=None, auth=None)
    ip, c = _ip(), APIClient()
    codes = [c.post(url(e), {"buyer_email": f"t{i}@x.io", "seat_ids": [seats[i]]}, format="json",
                    HTTP_X_FORWARDED_FOR=f"203.0.113.{i + 1}", **ip).status_code for i in range(3)]
    assert codes == [201, 201, 429]


def test_spoofed_x_forwarded_for_does_not_bypass_token_throttle(user, settings):
    _rates(settings, holds=None, orders=None, auth="2/min")
    ip, c = _ip(), APIClient()
    codes = [c.post("/api/auth/token/", {"username": user.username, "password": "bad"}, format="json",
                    HTTP_X_FORWARDED_FOR=f"203.0.113.{i + 1}", **ip).status_code for i in range(3)]
    assert codes == [400, 400, 429]


def test_token_endpoint_is_throttled(user, settings):
    _rates(settings, holds=None, orders=None, auth="2/min")
    ip, c = _ip(), APIClient()
    codes = [c.post("/api/auth/token/", {"username": user.username, "password": "bad"}, format="json", **ip).status_code
             for _ in range(3)]
    assert codes == [400, 400, 429]


def test_login_endpoint_is_throttled(user, settings):
    _rates(settings, holds=None, orders=None, auth="2/min")
    ip, c = _ip(), APIClient()
    codes = [c.post("/api-auth/login/", {"username": user.username, "password": "bad"}, **ip).status_code
             for _ in range(3)]
    assert codes[:2] == [200, 200] and codes[2] == 429
    assert c.get("/api-auth/login/", **ip).status_code == 200  # the login page itself is not counted


@pytest.mark.django_db(transaction=True)
def test_deadlock_retry_recomputes_now(e, seats, monkeypatch):
    real, seen = holds_mod._create_hold_once, []

    def flaky(eid, email, sids, ga, now):
        seen.append(now)
        if len(seen) == 1:
            raise _deadlock()
        return real(eid, email, sids, ga, now)

    ticks = iter(NOW + timedelta(seconds=i) for i in range(1, 10))
    monkeypatch.setattr(holds_mod.timezone, "now", lambda: next(ticks))
    monkeypatch.setattr(holds_mod, "_create_hold_once", flaky)
    create_hold(e.id, "a@x.io", seats[:1], [])
    assert seen == [NOW + timedelta(seconds=1), NOW + timedelta(seconds=2)]


def test_admin_login_is_throttled(user, settings):
    _rates(settings, holds=None, orders=None, auth="2/min")
    ip, c = _ip(), APIClient()
    codes = [c.post("/admin/login/", {"username": user.username, "password": "bad"}, **ip).status_code
             for _ in range(3)]
    assert codes[:2] == [200, 200] and codes[2] == 429
    assert c.get("/admin/login/", **ip).status_code == 200


def test_create_hold_service_raises_event_not_visible_for_draft_and_unknown(e, seats):
    from apps.sales.exceptions import EventNotVisible
    from apps.sales.holds import create_hold

    type(e).objects.filter(pk=e.pk).update(status="draft")
    for event_id in (e.id, 999_999_999):  # draft, unknown
        with pytest.raises(EventNotVisible):
            create_hold(event_id, "a@x.io", seats[:1], [])
