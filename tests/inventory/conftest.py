from datetime import datetime, timedelta, timezone

import pytest

from apps.catalog.models import Section
from apps.catalog.services import create_section
from apps.inventory.services import build_event_inventory
from tests.factories import EventFactory, VenueFactory


@pytest.fixture
def now():
    return datetime(2027, 3, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def later(now):
    return now + timedelta(minutes=10)


@pytest.fixture
def venue(org):
    return VenueFactory(organization=org)


@pytest.fixture
def seated(venue):
    return create_section(venue, name="Stalls", kind=Section.Kind.SEATED, capacity=None,
                          rows=[{"row": "A", "seats": 5}])


@pytest.fixture
def ga_section(venue):
    return create_section(venue, name="Floor", kind=Section.Kind.GENERAL, capacity=10, rows=[])


@pytest.fixture
def event(venue, seated, ga_section):
    e = EventFactory(venue=venue, status="on_sale")
    build_event_inventory(e)
    return e
