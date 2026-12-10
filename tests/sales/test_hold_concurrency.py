"""MANDATORY: real threads, real HTTP stack, real Postgres row locks."""
import pytest
from rest_framework.test import APIClient

from apps.inventory.models import EventSeat
from apps.sales.models import Hold, HoldItem
from tests.concurrency import run_concurrently


@pytest.mark.django_db(transaction=True)
def test_50_parallel_requests_for_same_2_seats_give_exactly_one_hold(e, seats):
    target = seats[:2]

    def attempt(i):
        return lambda: APIClient().post(
            f"/api/public/events/{e.id}/holds/",
            {"buyer_email": f"b{i}@x.io", "seat_ids": target}, format="json").status_code

    codes = run_concurrently([attempt(i) for i in range(50)])
    assert codes.count(201) == 1 and codes.count(409) == 49, codes
    assert EventSeat.objects.filter(event=e, status=EventSeat.Status.HELD).count() == 2
    assert Hold.objects.filter(event=e).count() == 1
    assert HoldItem.objects.filter(hold__event=e).count() == 2


@pytest.mark.django_db(transaction=True)
def test_parallel_fan_zone_holds_never_exceed_capacity(e, ga_section):
    def attempt(i):
        return lambda: APIClient().post(
            f"/api/public/events/{e.id}/holds/",
            {"buyer_email": f"b{i}@x.io", "general_admission": [{"section_id": ga_section.id, "quantity": 1}]},
            format="json").status_code

    codes = run_concurrently([attempt(i) for i in range(40)])
    assert codes.count(201) == 10 and codes.count(409) == 30, codes
    total = sum(i.quantity for i in HoldItem.objects.filter(hold__event=e, hold__status="active"))
    assert total == 10


@pytest.mark.django_db(transaction=True)
def test_same_buyer_parallel_requests_get_one_hold(e, seats):
    def attempt(i):
        return lambda: APIClient().post(
            f"/api/public/events/{e.id}/holds/",
            {"buyer_email": "Same@X.io" if i % 2 else " same@x.io ", "seat_ids": [seats[i]]},
            format="json").status_code

    codes = run_concurrently([attempt(i) for i in range(10)])
    assert codes.count(201) == 1 and codes.count(409) == 9, codes
    assert Hold.objects.filter(event=e).count() == 1


@pytest.mark.django_db(transaction=True)
def test_mixed_seat_and_ga_requests_do_not_deadlock_or_oversell(e, seats, ga_section):
    def attempt(i):
        return lambda: APIClient().post(
            f"/api/public/events/{e.id}/holds/",
            {"buyer_email": f"m{i}@x.io", "seat_ids": [seats[i % 3], seats[(i + 1) % 3]],
             "general_admission": [{"section_id": ga_section.id, "quantity": 2}]},
            format="json").status_code

    codes = run_concurrently([attempt(i) for i in range(20)])
    assert set(codes) <= {201, 409}
    assert codes.count(201) == 1  # every pair of the 3 seats overlaps, so exactly one wins
    held = EventSeat.objects.filter(event=e, status=EventSeat.Status.HELD)
    assert held.count() == 2 * codes.count(201)
