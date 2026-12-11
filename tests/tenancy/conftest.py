"""Shared context for the permission matrix and the cross-tenant sweep."""
from types import SimpleNamespace

import pytest

from apps.boxoffice.models import CashierShift
from apps.boxoffice.services import open_shift
from apps.inventory.models import EventSection
from apps.promos.models import PromoCode
from apps.refunds.models import EventCancellationJob
from apps.reports.models import ExportJob
from apps.tenancy.models import Membership, Role
from tests.factories import (EventFactory, MembershipFactory, OrganizationFactory, PriceTierFactory, SectionFactory,
                             UserFactory, VenueFactory)
from tests.reports.conftest import LINE, make_order, refund_items
from tests.sales.conftest import *  # noqa: F401,F403  (org, venue, seated, ga_section, e, seats, ...)


def _box_office_order(event, section, n):
    """A PAID box-office order of `n` GA lines of 10 500 cents (offline refund: no PSP payment needed)."""
    order, items = make_order(event, section, n, LINE, channel="box_office")
    EventSection.objects.filter(event=event, section=section).update(sold_count=n)
    return order, items


@pytest.fixture
def ctx(api, org, other_org, e, ga_section, venue, seats):
    from django.utils import timezone

    def client(role):
        m = MembershipFactory(organization=org, role=role)
        c = api(m.user, org=org)
        c.user, c.membership = m.user, m
        if role != Role.ANALYST:
            open_shift(org, m.user)  # the box-office sale needs the caller's own open shift
        return c

    small, _ = _box_office_order(e, ga_section, 3)   # refund 29 700 cents (<= manager limit 50 000)
    large, _ = _box_office_order(e, ga_section, 6)   # refund 59 400 cents (> manager limit)
    EventSection.objects.filter(event=e, section=ga_section).update(sold_count=9)

    draft = EventFactory(venue=venue)
    PriceTierFactory(event=draft, section=ga_section)
    EventCancellationJob.objects.create(organization=org, event=e)
    other_member = MembershipFactory(organization=org, role=Role.ANALYST)
    own_tier = PriceTierFactory(event=e, section=ga_section, valid_from=timezone.now().replace(year=2030))
    own_promo = PromoCode.objects.create(organization=org, code="OWN", percent_off="5", usage_limit=1,
                                         valid_from=timezone.now())
    own_shift = open_shift(org, UserFactory())
    own_export = ExportJob.objects.create(organization=org)

    x = SimpleNamespace(
        client=client, event=e, draft_event=draft, order_300eur=small, order_600eur=large,
        member_target=other_member, org=org,
        promo_payload={"code": "NEWPROMO", "percent_off": "10", "usage_limit": 3,
                       "valid_from": (timezone.now()).isoformat()},
        member_payload={"email": UserFactory().email, "role": Role.ANALYST},
    )
    # the same keys as `foreign`, but this organization's own objects (positive control of the sweep)
    x.own_ids = dict(venue=venue.id, section=ga_section.id, event=e.id, tier=own_tier.id, promo=own_promo.id,
                     order=small.id, shift=own_shift.id, member=other_member.id, export=own_export.id)
    x.sale_payload = lambda c: {"event_id": e.id, "seat_ids": [], "general_admission": [], "payment_method": "cash",
                                "buyer_email": "w@x.io"} | {"general_admission": [
                                    {"section_id": ga_section.id, "quantity": 1}]}
    return x


@pytest.fixture
def foreign(other_org, db):
    """One of everything in a second organization; ids the first org must never reach."""
    org = other_org
    venue = VenueFactory(organization=org)
    section = SectionFactory(venue=venue, organization=org)
    event = EventFactory(venue=venue)
    tier = PriceTierFactory(event=event, section=section)
    promo = PromoCode.objects.create(organization=org, code="FOREIGN", percent_off="5", usage_limit=1,
                                     valid_from=event.starts_at)
    order, items = make_order(event, section, 2)
    refund = refund_items(order, items[:1])
    cashier = UserFactory()
    MembershipFactory(user=cashier, organization=org, role=Role.BOX_OFFICE)
    shift = open_shift(org, cashier)
    export = ExportJob.objects.create(organization=org, status=ExportJob.Status.DONE, file_path="x/y.csv")
    EventCancellationJob.objects.create(organization=org, event=event)
    member = Membership.objects.filter(organization=org).first()
    return SimpleNamespace(venue=venue.id, section=section.id, event=event.id, tier=tier.id, promo=promo.id,
                           order=order.id, refund=refund.id, shift=shift.id, export=export.id, member=member.id,
                           export_obj=export)
