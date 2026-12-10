import factory
from django.contrib.auth import get_user_model

from apps.tenancy.models import Membership, Organization, Role


class UserFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = get_user_model()

    username = factory.Sequence(lambda n: f"user{n}")
    email = factory.LazyAttribute(lambda o: f"{o.username}@example.com")


class OrganizationFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Organization

    slug = factory.Sequence(lambda n: f"org-{n}")
    name = factory.Sequence(lambda n: f"Organization {n}")


class MembershipFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Membership

    user = factory.SubFactory(UserFactory)
    organization = factory.SubFactory(OrganizationFactory)
    role = Role.MANAGER


# --- catalog (Task 2) ---
from datetime import datetime, timezone as _tz  # noqa: E402

from apps.catalog.models import Event, PriceTier, Section, Seat, Venue  # noqa: E402


class VenueFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Venue

    organization = factory.SubFactory(OrganizationFactory)
    name = factory.Sequence(lambda n: f"Venue {n}")


class SectionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Section

    venue = factory.SubFactory(VenueFactory)
    organization = factory.SelfAttribute("venue.organization")
    name = factory.Sequence(lambda n: f"Section {n}")
    kind = Section.Kind.GENERAL
    capacity = 100


class SeatFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Seat

    section = factory.SubFactory(SectionFactory, kind=Section.Kind.SEATED, capacity=None)
    organization = factory.SelfAttribute("section.organization")
    row = "A"
    number = factory.Sequence(lambda n: n + 1)


class EventFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Event

    venue = factory.SubFactory(VenueFactory)
    organization = factory.SelfAttribute("venue.organization")
    name = factory.Sequence(lambda n: f"Event {n}")
    starts_at = datetime(2027, 6, 1, 20, 0, tzinfo=_tz.utc)
    status = Event.Status.DRAFT


class PriceTierFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = PriceTier

    event = factory.SubFactory(EventFactory)
    organization = factory.SelfAttribute("event.organization")
    section = factory.SubFactory(
        SectionFactory, venue=factory.SelfAttribute("..event.venue"),
        organization=factory.SelfAttribute("..event.organization"))
    price_cents = 5000
    valid_from = datetime(2027, 1, 1, tzinfo=_tz.utc)
    valid_until = None
