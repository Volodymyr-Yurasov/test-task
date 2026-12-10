import pytest

from tests.factories import EventFactory, SectionFactory, VenueFactory


@pytest.fixture
def venue(org):
    return VenueFactory(organization=org)


@pytest.fixture
def section(venue):
    return SectionFactory(venue=venue)


@pytest.fixture
def event(venue):
    return EventFactory(venue=venue)


@pytest.fixture
def foreign_venue(other_org):
    return VenueFactory(organization=other_org)


@pytest.fixture
def foreign_event(foreign_venue):
    return EventFactory(venue=foreign_venue)


@pytest.fixture
def foreign_section(foreign_venue):
    return SectionFactory(venue=foreign_venue)
