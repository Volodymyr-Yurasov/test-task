from datetime import timedelta

import pytest
from django.db import transaction

from apps.inventory.exceptions import CapacityExceeded, SeatsUnavailable
from apps.inventory.models import EventSeat, EventSection
from apps.inventory.services import claim_general_admission, claim_seats
from apps.sales.models import Hold, HoldItem
from tests.concurrency import run_concurrently

pytestmark = pytest.mark.django_db(transaction=True)


def test_20_threads_claim_same_two_seats_exactly_one_wins(event, seated, now):
    ids = list(EventSeat.objects.filter(event=event, section=seated).values_list("seat_id", flat=True))[:2]

    def attempt():
        try:
            with transaction.atomic():
                locked = claim_seats(event, ids, now)
                hold = Hold.objects.create(
                    organization_id=event.organization_id, event=event, buyer_email="x@example.com",
                    expires_at=now + timedelta(minutes=10))
                EventSeat.objects.filter(pk__in=[s.pk for s in locked]).update(
                    status="held", hold=hold, held_until=hold.expires_at)
            return "ok"
        except SeatsUnavailable:
            return "unavailable"

    results = run_concurrently([attempt] * 20)
    assert results.count("ok") == 1 and results.count("unavailable") == 19
    assert EventSeat.objects.filter(event=event, status="held").count() == 2
    assert Hold.objects.filter(event=event).count() == 1


def test_30_threads_ga_capacity_10_exactly_ten_win(event, ga_section, now):
    assert EventSection.objects.get(event=event, section=ga_section).capacity == 10

    def attempt():
        try:
            with transaction.atomic():
                claim_general_admission(event, ga_section.id, 1, now)
                hold = Hold.objects.create(
                    organization_id=event.organization_id, event=event, buyer_email="x@example.com",
                    expires_at=now + timedelta(minutes=10))
                HoldItem.objects.create(organization_id=event.organization_id, hold=hold, section=ga_section,
                                        quantity=1, unit_price_cents=1000)
            return "ok"
        except CapacityExceeded:
            return "full"

    results = run_concurrently([attempt] * 30)
    assert results.count("ok") == 10 and results.count("full") == 20
    assert HoldItem.objects.filter(section=ga_section).count() == 10


def test_claims_refuse_to_run_outside_atomic(event, seated, ga_section, now):
    # transaction=True: autocommit, so there is no enclosing atomic block
    with pytest.raises(RuntimeError):
        claim_seats(event, [1], now)
    with pytest.raises(RuntimeError):
        claim_general_admission(event, ga_section.id, 1, now)
