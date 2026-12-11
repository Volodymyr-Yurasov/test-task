"""Task 16: an owner of organization A never reaches organization B's objects by id (404, never 403/200), through
detail routes, nested sub-resources, actions and ids smuggled into request bodies; list endpoints leak nothing."""
import os

import pytest
from django.conf import settings

from apps.reports.exports import signed_download_url
from apps.tenancy.models import Role
from tests.factories import MembershipFactory

pytestmark = pytest.mark.django_db

# (method, url template over the foreign ids)
FOREIGN_ROUTES = [
    ("get", "/api/venues/{venue}/"), ("patch", "/api/venues/{venue}/"), ("delete", "/api/venues/{venue}/"),
    ("get", "/api/venues/{venue}/sections/"), ("post", "/api/venues/{venue}/sections/"),
    ("get", "/api/venues/{venue}/sections/{section}/"), ("patch", "/api/venues/{venue}/sections/{section}/"),
    ("put", "/api/venues/{venue}/sections/{section}/"), ("put", "/api/venues/{venue}/"),
    ("put", "/api/events/{event}/"), ("put", "/api/events/{event}/price-tiers/{tier}/"),
    ("put", "/api/promo-codes/{promo}/"), ("put", "/api/members/{member}/"),
    ("get", "/api/events/{event}/"), ("patch", "/api/events/{event}/"), ("delete", "/api/events/{event}/"),
    ("post", "/api/events/{event}/publish/"), ("post", "/api/events/{event}/start-sales/"),
    ("post", "/api/events/{event}/finish/"), ("post", "/api/events/{event}/cancel/"),
    ("get", "/api/events/{event}/price-tiers/"), ("post", "/api/events/{event}/price-tiers/"),
    ("get", "/api/events/{event}/price-tiers/{tier}/"), ("patch", "/api/events/{event}/price-tiers/{tier}/"),
    ("delete", "/api/events/{event}/price-tiers/{tier}/"),
    ("get", "/api/promo-codes/{promo}/"), ("patch", "/api/promo-codes/{promo}/"),
    ("delete", "/api/promo-codes/{promo}/"),
    ("get", "/api/orders/{order}/"), ("post", "/api/orders/{order}/refunds/"),
    ("get", "/api/boxoffice/shifts/{shift}/"), ("post", "/api/boxoffice/shifts/{shift}/close/"),
    ("get", "/api/boxoffice/shifts/{shift}/report/"),
    ("get", "/api/members/{member}/"), ("patch", "/api/members/{member}/"), ("delete", "/api/members/{member}/"),
    ("get", "/api/events/{event}/cancellation/"),
    ("get", "/api/reports/events/{event}/sales/"),
    ("get", "/api/reports/exports/{export}/"),
]


@pytest.mark.parametrize("method,url", FOREIGN_ROUTES, ids=[f"{m}-{u}" for m, u in FOREIGN_ROUTES])
def test_foreign_object_by_id_is_404_for_owner(method, url, ctx, foreign):
    ids = {k: v for k, v in vars(foreign).items() if k != "export_obj"}
    r = getattr(ctx.client(Role.OWNER), method)(url.format(**ids), {}, format="json")
    assert r.status_code == 404, (r.status_code, r.content)


@pytest.mark.parametrize("method,url", FOREIGN_ROUTES, ids=[f"{m}-{u}" for m, u in FOREIGN_ROUTES])
def test_positive_control_own_ids_are_not_404(method, url, ctx):
    """The same routes with this organization's own ids resolve (any status but 404), so a typo in a route or an
    id key cannot make the foreign sweep pass by accident."""
    r = getattr(ctx.client(Role.OWNER), method)(url.format(**ctx.own_ids), {}, format="json")
    assert r.status_code != 404, (r.status_code, r.content)


def test_foreign_ids_in_request_bodies_are_rejected(ctx, foreign):
    c = ctx.client(Role.OWNER)
    own_event = ctx.draft_event
    # a price tier for an own event but a foreign section
    r = c.post(f"/api/events/{own_event.id}/price-tiers/", {"section": foreign.section, "price_cents": 100,
               "valid_from": "2027-01-01T00:00:00Z"}, format="json")
    assert r.status_code in (400, 404), r.content
    # a promo restricted to a foreign event
    r = c.post("/api/promo-codes/", {**ctx.promo_payload, "events": [foreign.event]}, format="json")
    assert r.status_code == 400, r.content
    # a box-office sale of a foreign event
    body = {"event_id": foreign.event, "seat_ids": [], "general_admission": [], "payment_method": "cash"}
    assert c.post("/api/boxoffice/sales/", body, format="json").status_code in (400, 404)
    # an event on a foreign venue
    r = c.post("/api/events/", {"venue": foreign.venue, "name": "X", "starts_at": "2027-06-01T20:00:00Z"},
               format="json")
    assert r.status_code == 400, r.content


def test_list_endpoints_never_contain_foreign_rows(ctx, foreign):
    c = ctx.client(Role.OWNER)
    for url, key in [("/api/venues/", foreign.venue), ("/api/events/", foreign.event),
                     ("/api/promo-codes/", foreign.promo), ("/api/orders/", foreign.order),
                     ("/api/boxoffice/shifts/", foreign.shift), ("/api/members/", foreign.member)]:
        r = c.get(url)
        assert r.status_code == 200
        rows = r.data["results"] if isinstance(r.data, dict) and "results" in r.data else r.data
        assert key not in [row["id"] for row in rows], url
    assert c.get(f"/api/orders/?event={foreign.event}").data["results"] == []


def test_export_download_token_is_the_only_credential(ctx, foreign, api, request):
    """Download is anonymous by design (D-15.4): a valid signed token of ANY organization's finished job is a
    bearer credential, an org header grants nothing. Forged, tampered or unknown tokens are 404."""
    job = foreign.export_obj
    os.makedirs(os.path.join(settings.EXPORT_ROOT, "x"), exist_ok=True)
    path = os.path.join(settings.EXPORT_ROOT, "x", "y.csv")
    with open(path, "w") as fh:
        fh.write("a,b\n")
    request.addfinalizer(lambda: os.path.exists(path) and os.remove(path))
    token = signed_download_url(job).rstrip("/").rsplit("/", 1)[-1]
    anon = api()
    assert anon.get(f"/api/reports/exports/download/{token}/").status_code == 200
    assert anon.get(f"/api/reports/exports/download/{token}x/").status_code == 404
    assert anon.get("/api/reports/exports/download/not-a-token/").status_code == 404
    # the foreign job's id never resolves through the authenticated detail route of another org (see sweep)
    assert ctx.client(Role.OWNER).get(f"/api/reports/exports/{job.id}/").status_code == 404


def test_member_of_both_orgs_sees_only_the_header_org(ctx, foreign, other_org, api):
    m = MembershipFactory(organization=ctx.org, role=Role.OWNER)
    MembershipFactory(user=m.user, organization=other_org, role=Role.ANALYST)
    mine = api(m.user, org=ctx.org)
    assert mine.get(f"/api/orders/{foreign.order}/").status_code == 404
    theirs = api(m.user, org=other_org)
    assert theirs.get(f"/api/orders/{foreign.order}/").status_code == 200
    assert theirs.post(f"/api/orders/{foreign.order}/refunds/").status_code == 403  # analyst there
