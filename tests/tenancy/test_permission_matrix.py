"""Task 16: every role x every back-office action (the spec's permission table) and the 401 for anonymous callers."""
import pytest
from rest_framework.test import APIClient

from apps.boxoffice.models import CashierShift  # noqa: F401
from apps.catalog.models import Venue
from apps.promos.models import PromoCode
from apps.refunds.models import Refund
from apps.reports.models import ExportJob
from apps.sales.models import Order
from apps.tenancy.models import Membership, Role

pytestmark = pytest.mark.django_db

R = Role
OWNER_MANAGER = {R.OWNER, R.MANAGER}

# action -> (callable(client, ctx) -> response, roles that may do it). Manager refund limit: 50 000 cents.
CASES = {
    "venues_crud": (lambda c, x: c.post("/api/venues/", {"name": "V"}, format="json"), OWNER_MANAGER),
    "venues_list": (lambda c, x: c.get("/api/venues/"), OWNER_MANAGER),
    "publish_event": (lambda c, x: c.post(f"/api/events/{x.draft_event.id}/publish/"), OWNER_MANAGER),
    "cancel_event": (lambda c, x: c.post(f"/api/events/{x.draft_event.id}/cancel/"), OWNER_MANAGER),
    "create_promo": (lambda c, x: c.post("/api/promo-codes/", x.promo_payload, format="json"), OWNER_MANAGER),
    "box_office_sale": (lambda c, x: c.post("/api/boxoffice/sales/", x.sale_payload(c), format="json"),
                        {R.OWNER, R.MANAGER, R.BOX_OFFICE}),
    "shifts_list": (lambda c, x: c.get("/api/boxoffice/shifts/"), {R.OWNER, R.MANAGER, R.BOX_OFFICE}),
    "refund_small": (lambda c, x: c.post(f"/api/orders/{x.order_300eur.id}/refunds/"), OWNER_MANAGER),
    "refund_large": (lambda c, x: c.post(f"/api/orders/{x.order_600eur.id}/refunds/"), {R.OWNER}),
    "orders_list": (lambda c, x: c.get("/api/orders/"), {R.OWNER, R.MANAGER, R.ANALYST}),
    "orders_detail": (lambda c, x: c.get(f"/api/orders/{x.order_300eur.id}/"), {R.OWNER, R.MANAGER, R.ANALYST}),
    "reports": (lambda c, x: c.get(f"/api/reports/events/{x.event.id}/sales/"), {R.OWNER, R.MANAGER, R.ANALYST}),
    "export_create": (lambda c, x: c.post("/api/reports/exports/", {}, format="json"),
                      {R.OWNER, R.MANAGER, R.ANALYST}),
    "cancellation_progress": (lambda c, x: c.get(f"/api/events/{x.event.id}/cancellation/"),
                              {R.OWNER, R.MANAGER, R.ANALYST}),
    "members_list": (lambda c, x: c.get("/api/members/"), {R.OWNER}),
    "manage_members": (lambda c, x: c.post("/api/members/", x.member_payload, format="json"), {R.OWNER}),
}


def _status(event, expected):
    def check(x):
        event.refresh_from_db()
        return event.status == expected
    return check


# action -> predicate(ctx) that is True once the write has really happened (reads have none)
EFFECTS = {
    "venues_crud": lambda x: Venue.objects.filter(organization=x.org, name="V").exists(),
    "publish_event": lambda x: _status(x.draft_event, "published")(x),
    "cancel_event": lambda x: _status(x.draft_event, "cancelled")(x),
    "create_promo": lambda x: PromoCode.objects.filter(organization=x.org, code="NEWPROMO").exists(),
    "box_office_sale": lambda x: Order.objects.filter(organization=x.org, channel="box_office",
                                                      buyer_email="w@x.io").exists(),
    "refund_small": lambda x: Refund.objects.filter(order=x.order_300eur).exists(),
    "refund_large": lambda x: Refund.objects.filter(order=x.order_600eur).exists(),
    "export_create": lambda x: ExportJob.objects.filter(organization=x.org).exclude(pk=x.own_ids["export"]).exists(),
    "manage_members": lambda x: Membership.objects.filter(organization=x.org,
                                                          user__email=x.member_payload["email"]).exists(),
}
ROLES = [R.OWNER, R.MANAGER, R.BOX_OFFICE, R.ANALYST]


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("action", CASES)
def test_permission_matrix(role, action, ctx):
    call, allowed = CASES[action]
    r = call(ctx.client(role), ctx)
    effect = EFFECTS.get(action)
    if role in allowed:
        assert 200 <= r.status_code < 300, (r.status_code, r.content)
        assert effect is None or effect(ctx), "allowed write left no trace"
    else:
        assert r.status_code == 403, (r.status_code, r.content)
        assert effect is None or not effect(ctx), "forbidden write still happened"


@pytest.mark.parametrize("action", CASES)
def test_anonymous_is_401(action, ctx):
    r = CASES[action][0](APIClient(), ctx)
    assert r.status_code == 401, (r.status_code, r.content)


@pytest.mark.parametrize("action", CASES)
def test_non_member_is_404_not_403(action, ctx, api, other_org):
    from tests.factories import MembershipFactory

    outsider = MembershipFactory(organization=other_org, role=Role.OWNER).user
    client = api(outsider, org=ctx.org)  # header names an organization the user does not belong to
    assert CASES[action][0](client, ctx).status_code == 404
