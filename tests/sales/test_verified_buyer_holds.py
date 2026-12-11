import uuid

import pytest
from rest_framework.test import APIClient

from apps.sales.models import Hold

pytestmark = pytest.mark.usefixtures("require_buyer")


def url(e):
    return f"/api/public/events/{e.id}/holds/"


def _hold(client, e, seats, **extra):
    return client.post(url(e), {"seat_ids": seats[:2], **extra}, format="json")


def test_anonymous_hold_401_when_required(e, seats):
    r = _hold(APIClient(), e, seats, buyer_email="a@x.io")
    assert r.status_code == 401 and r["WWW-Authenticate"].startswith("Token")
    assert not Hold.objects.exists()


def test_unverified_buyer_403_email_not_verified(api_unverified_buyer, e, seats):
    r = _hold(api_unverified_buyer, e, seats)
    assert r.status_code == 403 and r.json()["code"] == "email_not_verified"


def test_staff_user_without_profile_403(api_owner, e, seats):
    r = _hold(api_owner, e, seats)
    assert r.status_code == 403 and r.json()["code"] == "email_not_verified"


def test_verified_buyer_hold_uses_account_email(api_buyer, e, seats):
    r = _hold(api_buyer, e, seats, buyer_email="x@y.io")
    assert r.status_code == 201
    assert Hold.objects.get().buyer_email == "buyer@x.io"


def test_hold_detail_release_and_checkout_by_owner_without_email(api_buyer, e, seats):
    t = _hold(api_buyer, e, seats).json()["token"]
    assert api_buyer.get(f"/api/public/holds/{t}/").status_code == 200
    r = api_buyer.post(f"/api/public/holds/{t}/checkout/", {}, format="json")
    assert r.status_code == 201 and r.json()["payment_url"]
    assert api_buyer.delete(f"/api/public/holds/{t}/").status_code == 204


def test_other_buyer_cannot_see_or_checkout_hold_404(api_buyer, api_buyer2, e, seats):
    t = _hold(api_buyer, e, seats).json()["token"]
    unknown = uuid.uuid4()
    for method, path in (("get", f"/api/public/holds/{t}/"), ("delete", f"/api/public/holds/{t}/"),
                         ("post", f"/api/public/holds/{t}/checkout/")):
        # even when the other buyer sends the owner's email in the body, the account wins
        r = getattr(api_buyer2, method)(path, {"buyer_email": "buyer@x.io"}, format="json")
        assert r.status_code == 404
    assert api_buyer2.get(f"/api/public/holds/{unknown}/").status_code == 404
    assert Hold.objects.get().status == "active"


def test_anonymous_cannot_read_hold_when_required(api_buyer, e, seats):
    t = _hold(api_buyer, e, seats).json()["token"]
    assert APIClient().get(f"/api/public/holds/{t}/", {"buyer_email": "buyer@x.io"}).status_code == 401


def test_one_active_hold_per_account_per_event(api_buyer, e, seats):
    assert _hold(api_buyer, e, seats).status_code == 201
    r = api_buyer.post(url(e), {"seat_ids": seats[4:5]}, format="json")
    assert r.status_code == 409 and r.json()["code"] == "hold_limit_exceeded"


def test_hold_user_throttle_10_per_min_only_for_creating(api_buyer, e, seats, settings):
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK, "DEFAULT_THROTTLE_RATES": {"holds_user": "10/min"}}
    for _ in range(12):  # reading is not counted per account
        assert api_buyer.get(f"/api/public/holds/{uuid.uuid4()}/").status_code == 404
    codes = [api_buyer.post(url(e), {"seat_ids": []}, format="json").status_code for _ in range(11)]
    assert codes == [400] * 10 + [429]


def test_switch_off_keeps_anonymous_flow(e, seats, settings):
    settings.REQUIRE_VERIFIED_BUYER = False
    c = APIClient()
    r = c.post(url(e), {"buyer_email": "A@x.io", "seat_ids": seats[:1]}, format="json")
    assert r.status_code == 201
    assert Hold.objects.get().buyer_email == "a@x.io"
    assert c.post(url(e), {"seat_ids": seats[1:2]}, format="json").status_code == 400  # email still required
