from datetime import timedelta

import pytest
from django.conf import settings

from apps.inventory.models import EventSeat
from apps.sales.exceptions import HoldLimitExceeded
from apps.sales.holds import GARequest, create_hold, expire_due_holds
from apps.sales.models import Hold
from apps.sales.tasks import expire_holds

pytestmark = pytest.mark.django_db
LATE = timedelta(minutes=10, seconds=1)


def seat_state(ev, seat_id):
    return EventSeat.objects.get(event=ev, seat_id=seat_id)


def test_expired_hold_does_not_block_without_beat(e, seats, freezer):  # read-side expiry
    create_hold(e.id, "a@x.io", [seats[0]], [])
    freezer.tick(LATE)
    assert create_hold(e.id, "b@x.io", [seats[0]], [])  # succeeds, beat never ran


def test_expire_due_holds_frees_seats(e, seats, freezer):
    h = create_hold(e.id, "a@x.io", [seats[0]], [])
    assert expire_due_holds() == 0  # not due yet
    freezer.tick(LATE)
    assert expire_due_holds() == 1
    h.refresh_from_db()
    es = seat_state(e, seats[0])
    assert h.status == Hold.Status.EXPIRED
    assert es.status == EventSeat.Status.AVAILABLE and es.hold_id is None and es.held_until is None
    assert expire_due_holds() == 0  # idempotent


def test_second_active_hold_same_event_rejected_case_insensitive(e, seats):
    create_hold(e.id, " Ann@X.com", [seats[0]], [])
    with pytest.raises(HoldLimitExceeded):
        create_hold(e.id, "ann@x.com", [seats[1]], [])


def test_new_hold_allowed_after_previous_expired(e, seats, freezer):
    create_hold(e.id, "ann@x.com", [seats[0]], [])
    freezer.tick(LATE)
    assert create_hold(e.id, "ANN@x.com", [seats[1]], [])
    expire_due_holds()  # sweeping later must not break the new hold
    assert Hold.objects.filter(status=Hold.Status.ACTIVE).count() == 1


def test_expiry_does_not_touch_seat_rebooked_by_newer_hold(e, seats, freezer):
    a = create_hold(e.id, "a@x.io", [seats[0]], [])
    freezer.tick(LATE)
    b = create_hold(e.id, "b@x.io", [seats[0]], [])  # A expired lazily, B takes the seat
    assert expire_due_holds() == 1
    a.refresh_from_db()
    es = seat_state(e, seats[0])
    assert a.status == Hold.Status.EXPIRED
    assert es.status == EventSeat.Status.HELD and es.hold_id == b.id


def test_expire_due_holds_batches_and_frees_ga_capacity(e, seats, ga_section, freezer):
    for i in range(5):
        create_hold(e.id, f"u{i}@x.io", [seats[i]], [GARequest(ga_section.id, 2)])
    freezer.tick(LATE)
    assert expire_due_holds(batch=2) == 5
    assert not EventSeat.objects.filter(event=e, status=EventSeat.Status.HELD).exists()
    assert not Hold.objects.filter(status=Hold.Status.ACTIVE).exists()
    assert create_hold(e.id, "new@x.io", [], [GARequest(ga_section.id, 8)])


def test_celery_task_and_beat_schedule(e, seats, freezer):
    create_hold(e.id, "a@x.io", [seats[0]], [])
    freezer.tick(LATE)
    assert expire_holds() == 1
    entry = settings.CELERY_BEAT_SCHEDULE["expire-holds"]
    assert entry["task"] == "sales.expire_holds" and entry["schedule"] == 30.0
    from config.celery import app
    assert "sales.expire_holds" in app.tasks
