import pytest

from apps.catalog.models import PriceTier
from tests.factories import EventFactory, MembershipFactory, SectionFactory, VenueFactory
from tests.tenancy.test_concurrency import run_concurrently

pytestmark = pytest.mark.django_db(transaction=True)


def test_concurrent_overlapping_tiers_yield_one_row(org, api):
    from apps.tenancy.models import Role
    venue = VenueFactory(organization=org)
    event = EventFactory(venue=venue)
    section = SectionFactory(venue=venue)
    clients = [api(MembershipFactory(organization=org, role=Role.MANAGER).user, org=org) for _ in range(2)]
    url = f"/api/events/{event.id}/price-tiers/"
    windows = [("2027-01-01T00:00:00Z", "2027-03-01T00:00:00Z"), ("2027-02-01T00:00:00Z", "2027-04-01T00:00:00Z")]
    codes = run_concurrently([
        (lambda c=c, w=w: c.post(url, {"section": section.id, "price_cents": 100,
                                       "valid_from": w[0], "valid_until": w[1]}, format="json").status_code)
        for c, w in zip(clients, windows)])
    assert sorted(codes) == [201, 400]
    assert PriceTier.objects.filter(event=event, section=section).count() == 1
