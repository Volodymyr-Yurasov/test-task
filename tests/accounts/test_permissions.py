import pytest
from django.contrib.auth.models import AnonymousUser
from rest_framework.decorators import api_view
from rest_framework.exceptions import NotAuthenticated, PermissionDenied
from rest_framework.response import Response
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate

from apps.accounts.permissions import VerifiedBuyerRequired, verified_buyer_required

pytestmark = pytest.mark.django_db


def _req(user):
    r = APIRequestFactory().get("/")
    r.user = user
    return r


def test_off_allows_everyone(api_unverified_buyer):
    perm = VerifiedBuyerRequired()
    assert perm.has_permission(_req(AnonymousUser()), None)
    assert perm.has_permission(_req(api_unverified_buyer.user), None)


def test_on_anonymous_is_not_authenticated(require_buyer):
    with pytest.raises(NotAuthenticated):
        VerifiedBuyerRequired().has_permission(_req(AnonymousUser()), None)


def test_on_unverified_is_denied_with_code(require_buyer, api_unverified_buyer, user):
    for u in (api_unverified_buyer.user, user):  # a buyer without a confirmed email, a user without a profile
        with pytest.raises(PermissionDenied) as exc:
            VerifiedBuyerRequired().has_permission(_req(u), None)
        assert exc.value.get_codes() == "email_not_verified"


def test_on_verified_is_allowed(require_buyer, api_buyer):
    assert VerifiedBuyerRequired().has_permission(_req(api_buyer.user), None)


@api_view(["GET"])
@verified_buyer_required
def _probe(request):
    return Response({"ok": True})


def test_decorator_reuses_the_permission(require_buyer, api_buyer, api_unverified_buyer):
    rf = APIRequestFactory()
    assert _probe(rf.get("/")).status_code in (401, 403)
    r = rf.get("/")
    force_authenticate(r, user=api_unverified_buyer.user)
    resp = _probe(r)
    assert resp.status_code == 403 and resp.data["code"] == "email_not_verified"
    r = rf.get("/")
    force_authenticate(r, user=api_buyer.user)
    assert _probe(r).status_code == 200


def test_verified_buyer_enforced_with_switch_off(settings, rf):
    from django.contrib.auth.models import AnonymousUser
    from rest_framework.exceptions import NotAuthenticated

    from apps.accounts.permissions import VerifiedBuyer, VerifiedBuyerRequired
    settings.REQUIRE_VERIFIED_BUYER = False
    req = rf.get("/")
    req.user = AnonymousUser()
    assert VerifiedBuyerRequired().has_permission(req, None) is True
    with pytest.raises(NotAuthenticated):
        VerifiedBuyer().has_permission(req, None)
