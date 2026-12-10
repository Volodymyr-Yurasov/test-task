from datetime import datetime, timezone

import pytest

from apps.catalog.models import Section
from apps.catalog.services import create_section
from apps.inventory.models import EventSeat
from apps.inventory.services import build_event_inventory
from tests.factories import EventFactory, PriceTierFactory, VenueFactory

EARLY = datetime(2000, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def venue(org):
    return VenueFactory(organization=org)


@pytest.fixture
def seated(venue):
    return create_section(venue, name="Stalls", kind=Section.Kind.SEATED, capacity=None,
                          rows=[{"row": "A", "seats": 10}])


@pytest.fixture
def ga_section(venue):
    return create_section(venue, name="Floor", kind=Section.Kind.GENERAL, capacity=10, rows=[])


def _make_event(venue, status, *sections):
    e = EventFactory(venue=venue, status=status)
    for s in sections:
        PriceTierFactory(event=e, section=s, price_cents=5000 if s.kind == "seated" else 2000, valid_from=EARLY)
    build_event_inventory(e)
    return e


@pytest.fixture
def e(venue, seated, ga_section):
    return _make_event(venue, "on_sale", seated, ga_section)


@pytest.fixture
def published_event(venue, seated, ga_section):
    return _make_event(venue, "published", seated, ga_section)


@pytest.fixture
def seats(e, seated):
    """Catalog Seat ids of the seated section, in order."""
    return list(seated.seats.order_by("id").values_list("id", flat=True))


@pytest.fixture
def foreign_seat(org):
    other_venue = VenueFactory(organization=org)
    s = create_section(other_venue, name="Other", kind=Section.Kind.SEATED, capacity=None,
                       rows=[{"row": "Z", "seats": 1}])
    return s.seats.get().id


@pytest.fixture
def held_count():
    return lambda ev: EventSeat.objects.filter(event=ev, status=EventSeat.Status.HELD).count()
