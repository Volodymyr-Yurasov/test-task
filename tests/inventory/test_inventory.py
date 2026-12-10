from datetime import timedelta

import pytest
from django.db import IntegrityError, transaction
from django.db.models import F

from apps.catalog.models import Event
from apps.catalog.services import InvalidTransition, create_section, transition_event
from apps.inventory.exceptions import CapacityExceeded, InventoryStateError, SeatsUnavailable
from apps.inventory.models import EventSeat, EventSection
from apps.inventory.services import (
    adjust_sold_count, build_event_inventory, claim_general_admission, claim_seats, mark_sold, release_sold, release_sold_seat)
from apps.sales.models import Hold, HoldItem
from tests.factories import EventFactory, UserFactory

pytestmark = pytest.mark.django_db


def make_hold(event, *, status="active", expires_at=None):
    return Hold.objects.create(organization_id=event.organization_id, event=event, buyer_email="b@example.com",
                               status=status, expires_at=expires_at)


def seat_ids(event, section):
    return list(EventSeat.objects.filter(event=event, section=section).values_list("seat_id", flat=True))


def test_build_inventory_counts_and_idempotent(event, seated, ga_section):
    build_event_inventory(event)
    build_event_inventory(event)
    assert EventSeat.objects.filter(event=event).count() == 5
    secs = {es.section_id: es.capacity for es in EventSection.objects.filter(event=event)}
    assert secs == {seated.id: 5, ga_section.id: 10}


def test_inventory_is_org_scoped(event, org):
    assert {es.organization_id for es in EventSeat.objects.filter(event=event)} == {org.id}


def test_publish_builds_inventory(venue, seated, ga_section):
    e = EventFactory(venue=venue)
    transition_event(e, "published", UserFactory())
    assert EventSeat.objects.filter(event=e).count() == 5
    assert EventSection.objects.filter(event=e).count() == 2


def test_start_sales_builds_inventory_for_new_section(venue, seated):
    e = EventFactory(venue=venue)
    transition_event(e, "published", UserFactory())
    new = create_section(venue, name="Balcony", kind="seated", capacity=None, rows=[{"row": "B", "seats": 3}])
    transition_event(e, "on_sale", UserFactory())
    assert EventSeat.objects.filter(event=e).count() == 8
    assert EventSection.objects.get(event=e, section=new).capacity == 3
    assert EventSeat.objects.filter(event=e, status="available").count() == 8


def test_failed_transition_does_not_build(venue, seated):
    e = EventFactory(venue=venue, status=Event.Status.FINISHED)
    with pytest.raises(InvalidTransition):
        transition_event(e, "published", UserFactory())
    assert not EventSeat.objects.filter(event=e).exists()


def test_claim_seats_ok_does_not_mutate(event, seated, now):
    ids = seat_ids(event, seated)[:2]
    with transaction.atomic():
        got = claim_seats(event, ids, now)
    assert sorted(g.seat_id for g in got) == sorted(ids)
    assert EventSeat.objects.filter(event=event, status="available").count() == 5


def test_expired_hold_counts_as_free(event, seated, now):
    sid = seat_ids(event, seated)[0]
    h = make_hold(event, expires_at=now - timedelta(seconds=1))
    EventSeat.objects.filter(event=event, seat_id=sid).update(status="held", hold=h, held_until=now)
    with transaction.atomic():
        assert claim_seats(event, [sid], now)


def test_live_hold_blocks_unless_ignored(event, seated, now):
    sid = seat_ids(event, seated)[0]
    h = make_hold(event, expires_at=now + timedelta(minutes=5))
    EventSeat.objects.filter(event=event, seat_id=sid).update(
        status="held", hold=h, held_until=now + timedelta(minutes=5))
    with transaction.atomic(), pytest.raises(SeatsUnavailable) as ei:
        claim_seats(event, [sid], now)
    assert ei.value.seat_ids == [sid]
    with transaction.atomic():
        assert claim_seats(event, [sid], now, ignore_hold_id=h.id)


def test_sold_seat_unavailable(event, seated, now):
    sid = seat_ids(event, seated)[0]
    EventSeat.objects.filter(event=event, seat_id=sid).update(status="sold")
    with transaction.atomic(), pytest.raises(SeatsUnavailable):
        claim_seats(event, [sid], now)


def test_unknown_seat_id_is_unavailable(event, now):
    with transaction.atomic(), pytest.raises(SeatsUnavailable) as ei:
        claim_seats(event, [999999], now)
    assert ei.value.seat_ids == [999999]


def test_seat_of_another_event_is_unavailable(event, seated, venue, now):
    other = EventFactory(venue=venue, status="on_sale")
    build_event_inventory(other)
    sid = seat_ids(event, seated)[0]
    EventSeat.objects.filter(event=event, seat_id=sid).delete()
    with transaction.atomic(), pytest.raises(SeatsUnavailable):
        claim_seats(event, [sid], now)  # exists for `other` only


def test_mixed_request_reports_only_bad_ids(event, seated, now):
    a, b = seat_ids(event, seated)[:2]
    EventSeat.objects.filter(event=event, seat_id=b).update(status="sold")
    with transaction.atomic(), pytest.raises(SeatsUnavailable) as ei:
        claim_seats(event, [a, b, 424242], now)
    assert ei.value.seat_ids == sorted([b, 424242])


def test_db_rejects_oversold_ga(event, ga_section):
    es = EventSection.objects.get(event=event, section=ga_section)
    with pytest.raises(IntegrityError), transaction.atomic():
        EventSection.objects.filter(pk=es.pk).update(sold_count=F("capacity") + 1)


def test_ga_free_counts_active_holds(event, ga_section, now):
    with transaction.atomic():
        claim_general_admission(event, ga_section.id, 10, now)
    live = make_hold(event, expires_at=now + timedelta(minutes=5))
    HoldItem.objects.create(organization_id=event.organization_id, hold=live, section=ga_section,
                            quantity=4, unit_price_cents=100)
    dead = make_hold(event, expires_at=now - timedelta(minutes=1))
    HoldItem.objects.create(organization_id=event.organization_id, hold=dead, section=ga_section,
                            quantity=3, unit_price_cents=100)
    released = make_hold(event, status="released", expires_at=now + timedelta(minutes=5))
    HoldItem.objects.create(organization_id=event.organization_id, hold=released, section=ga_section,
                            quantity=2, unit_price_cents=100)
    with transaction.atomic():
        claim_general_admission(event, ga_section.id, 6, now)
    with transaction.atomic(), pytest.raises(CapacityExceeded) as ei:
        claim_general_admission(event, ga_section.id, 7, now)
    assert ei.value.available == 6 and ei.value.section_id == ga_section.id
    with transaction.atomic():  # the caller's own hold is excluded (re-hold / extend)
        claim_general_admission(event, ga_section.id, 10, now, ignore_hold_id=live.id)


def test_ga_counts_sold_and_single_aggregate_query(event, ga_section, now, django_assert_num_queries):
    es = EventSection.objects.get(event=event, section=ga_section)
    adjust_sold_count(es, 7)
    assert es.sold_count == 7
    with transaction.atomic(), pytest.raises(CapacityExceeded) as ei:
        claim_general_admission(event, ga_section.id, 4, now)
    assert ei.value.available == 3
    with django_assert_num_queries(4):  # savepoint, lock, one aggregate, release savepoint
        with transaction.atomic():
            claim_general_admission(event, ga_section.id, 1, now)


def test_mark_sold_and_release(event, seated, now):
    ids = seat_ids(event, seated)[:2]
    with transaction.atomic():
        locked = claim_seats(event, ids, now)
        mark_sold(locked, [])
    assert EventSeat.objects.filter(event=event, status="sold").count() == 2
    assert EventSection.objects.get(event=event, section=seated).sold_count == 2
    with transaction.atomic():
        release_sold_seat(EventSeat.objects.get(event=event, seat_id=ids[0]))
    assert EventSection.objects.get(event=event, section=seated).sold_count == 1
    assert EventSeat.objects.get(event=event, seat_id=ids[0]).status == "available"


def test_conflicts_map_to_409_with_details():
    from apps.common.exceptions import api_exception_handler
    r = api_exception_handler(SeatsUnavailable([3, 1]), {})
    assert r.status_code == 409 and r.data["seat_ids"] == [1, 3]
    r = api_exception_handler(CapacityExceeded(5, 2), {})
    assert r.status_code == 409 and r.data["available"] == 2 and r.data["section_id"] == 5


def test_mark_sold_twice_raises_and_count_stays(event, seated, now):
    ids = seat_ids(event, seated)[:2]
    with transaction.atomic():
        mark_sold(claim_seats(event, ids, now))
    seats = list(EventSeat.objects.filter(event=event, seat_id__in=ids))
    with pytest.raises(InventoryStateError), transaction.atomic():
        mark_sold(seats)
    assert EventSection.objects.get(event=event, section=seated).sold_count == 2


def test_mark_sold_partial_failure_rolls_back(event, seated, now):
    a, b = seat_ids(event, seated)[:2]
    EventSeat.objects.filter(event=event, seat_id=b).update(status="sold")
    seats = list(EventSeat.objects.filter(event=event, seat_id__in=[a, b]))
    with pytest.raises(InventoryStateError), transaction.atomic():
        mark_sold(seats)
    assert EventSeat.objects.get(event=event, seat_id=a).status == "available"
    assert EventSection.objects.get(event=event, section=seated).sold_count == 0


def test_release_of_non_sold_seat_is_noop(event, seated):
    es = EventSeat.objects.filter(event=event, section=seated).first()
    with transaction.atomic():
        assert release_sold_seat(es) is False
    assert EventSection.objects.get(event=event, section=seated).sold_count == 0


def test_argument_validation(event, seated, ga_section, now):
    with transaction.atomic():
        with pytest.raises(ValueError):
            claim_seats(event, [], now)
        with pytest.raises(ValueError):
            claim_general_admission(event, ga_section.id, 0, now)
        with pytest.raises(ValueError):
            claim_general_admission(event, ga_section.id, -1, now)
        with pytest.raises(ValueError):
            claim_general_admission(event, seated.id, 1, now)


def test_mark_sold_error_leaves_no_partial_state_even_if_caught(event, seated, now):
    a, b = seat_ids(event, seated)[:2]
    EventSeat.objects.filter(event=event, seat_id=b).update(status="sold")
    seats = list(EventSeat.objects.filter(event=event, seat_id__in=[a, b]))
    with transaction.atomic():
        with pytest.raises(InventoryStateError):
            mark_sold(seats)
    assert EventSeat.objects.get(event=event, seat_id=a).status == "available"
    assert EventSection.objects.get(event=event, section=seated).sold_count == 0


def _sell(event, section, n, now):
    ids = seat_ids(event, section)[:n]
    with transaction.atomic():
        mark_sold(claim_seats(event, ids, now))
    return ids


def test_release_sold_seats_and_ga(event, seated, ga_section, now):
    ids = _sell(event, seated, 3, now)
    ga = EventSection.objects.get(event=event, section=ga_section)
    adjust_sold_count(ga, 4)
    with transaction.atomic():
        assert release_sold(event, ids[:2], {ga_section.id: 3}) == 2
    assert EventSection.objects.get(event=event, section=seated).sold_count == 1
    assert EventSection.objects.get(pk=ga.pk).sold_count == 1
    assert EventSeat.objects.filter(event=event, status="sold").count() == 1
    with transaction.atomic():  # second call: seats already released, nothing more to free
        assert release_sold(event, ids[:2], {}) == 0
    assert EventSection.objects.get(event=event, section=seated).sold_count == 1


def test_release_sold_ignores_other_events_seats(event, seated, venue, now):
    other = EventFactory(venue=venue, status="on_sale")
    build_event_inventory(other)
    ids = _sell(event, seated, 1, now)
    other_seat = EventSeat.objects.filter(event=other, section=seated).exclude(seat_id=ids[0]).first()
    with transaction.atomic():
        mark_sold(claim_seats(other, [other_seat.seat_id], now))
    # the seat id of `event` is also an id in `other`'s inventory; but a seat sold only in `other`
    # must not be freed through `event`
    with pytest.raises(ValueError), transaction.atomic():
        release_sold(event, [other_seat.seat_id, 999999], {})
    other_seat.refresh_from_db()
    assert other_seat.status == "sold"
    with transaction.atomic():
        assert release_sold(event, ids, {}) == 1
    assert EventSeat.objects.get(event=other, seat_id=other_seat.seat_id).status == "sold"
    assert EventSection.objects.get(event=other, section=seated).sold_count == 1


def test_release_sold_rejects_bad_input(event, seated, ga_section, now):
    ids = _sell(event, seated, 1, now)
    for args in [
        ([ids[0], ids[0]], {}),                      # duplicate seat id
        ([], {999999: 1}),                           # unknown section
        ([], {seated.id: 1}),                        # seated section is not GA
        ([], {ga_section.id: 0}),                    # quantity <= 0
        ([], {ga_section.id: -2}),
    ]:
        with pytest.raises(ValueError), transaction.atomic():
            release_sold(event, *args)
    assert EventSeat.objects.get(event=event, seat_id=ids[0]).status == "sold"
    assert EventSection.objects.get(event=event, section=seated).sold_count == 1
