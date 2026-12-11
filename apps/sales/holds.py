"""Hold service: atomic, all-or-nothing creation of short-lived seat/ticket reservations.

Lock order (never change it, see `apps.inventory.services`):
  event row FOR SHARE -> per-buyer advisory xact lock -> ONE claim_seats call for all seats
  -> claim_general_admission per GA section in ascending section id.
"""
from dataclasses import dataclass
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import OperationalError, connection, transaction
from django.utils import timezone

from apps.catalog.models import Event, Seat, Section
from apps.catalog.services import unit_price_at
from apps.inventory.models import EventSeat
from apps.inventory.services import claim_general_admission, claim_seats

from .exceptions import EventNotOnSale, EventNotVisible, HoldContention, HoldLimitExceeded, InvalidHoldRequest
from .models import Hold, HoldItem, Order

HOLD_TTL = timedelta(minutes=10)
MAX_SEATS_PER_HOLD = 8
DEADLOCK_SQLSTATE = "40P01"
CANCEL_HOLD_RELEASED = "hold_released"  # pending order of a hold the buyer released
CANCEL_EVENT_CANCELLED = "event_cancelled"  # pending order of an event that was cancelled (Task 13)


@dataclass
class GARequest:
    section_id: int
    quantity: int


def normalize_email(s: str) -> str:
    return s.strip().lower()


def is_deadlock(exc: OperationalError) -> bool:
    return getattr(exc.__cause__, "sqlstate", None) == DEADLOCK_SQLSTATE


def _validate_request(email: str, seat_ids: list[int], ga: list[GARequest]) -> None:
    try:
        validate_email(email)
    except ValidationError:
        raise InvalidHoldRequest("A valid buyer email is required.") from None
    validate_tickets(seat_ids, ga)


def validate_tickets(seat_ids: list[int], ga: list[GARequest]) -> None:
    """Shape rules shared by online holds and box-office sales (InvalidHoldRequest, 400)."""
    if len(set(seat_ids)) != len(seat_ids):
        raise InvalidHoldRequest("Duplicate seat ids.")
    if len({g.section_id for g in ga}) != len(ga):
        raise InvalidHoldRequest("Duplicate general admission section.")
    if any(not isinstance(g.quantity, int) or g.quantity < 1 for g in ga):
        raise InvalidHoldRequest("Quantities must be at least 1.")
    total = len(seat_ids) + sum(g.quantity for g in ga)
    if not 1 <= total <= MAX_SEATS_PER_HOLD:
        raise InvalidHoldRequest(f"A hold must contain between 1 and {MAX_SEATS_PER_HOLD} tickets.")


def create_hold(event_id: int, buyer_email: str, seat_ids: list[int], general_admission: list[GARequest],
                now=None) -> Hold:
    """Atomically hold seats and/or fan-zone tickets for one buyer. All-or-nothing.

    Raises InvalidHoldRequest, EventNotVisible, EventNotOnSale, HoldLimitExceeded, SeatsUnavailable,
    CapacityExceeded, NoPriceTier, HoldContention. A Postgres deadlock is retried once, then HoldContention.
    """
    email = normalize_email(buyer_email)
    seat_ids, ga = list(seat_ids), list(general_admission)
    _validate_request(email, seat_ids, ga)
    caller_now = now
    try:
        return _create_hold_once(event_id, email, seat_ids, ga, caller_now or timezone.now())
    except OperationalError as exc:
        if not is_deadlock(exc) or connection.in_atomic_block:  # inside an outer transaction a retry is unsafe
            raise
    try:
        return _create_hold_once(event_id, email, seat_ids, ga, caller_now or timezone.now())
    except OperationalError as exc:
        if is_deadlock(exc):
            raise HoldContention("Too many concurrent requests; please retry.") from exc
        raise


def _create_hold_once(event_id: int, email: str, seat_ids: list[int], ga: list[GARequest], now) -> Hold:
    with transaction.atomic():
        with connection.cursor() as cur:
            # FOR SHARE: holds run in parallel, but block a concurrent status transition (FOR UPDATE).
            cur.execute("SELECT status FROM catalog_event WHERE id = %s FOR SHARE", [event_id])
            row = cur.fetchone()
        if row is None:
            raise EventNotVisible(event_id)
        if row[0] == Event.Status.DRAFT:  # drafts are invisible to the public, like unknown ids
            raise EventNotVisible(event_id)
        if row[0] != Event.Status.ON_SALE:
            raise EventNotOnSale("The event is not on sale.")
        event = Event.objects.get(pk=event_id)
        validate_against_event(event, seat_ids, ga)

        with connection.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [f"hold:{event_id}:{email}"])
        if Hold.objects.filter(event=event, buyer_email=email, status=Hold.Status.ACTIVE,
                               expires_at__gt=now).exists():
            raise HoldLimitExceeded("You already have an active hold for this event.")

        locked = claim_seats(event, seat_ids, now) if seat_ids else []
        for g in sorted(ga, key=lambda g: g.section_id):
            claim_general_admission(event, g.section_id, g.quantity, now)

        prices: dict[int, int] = {}

        def price(section_id: int) -> int:
            if section_id not in prices:
                prices[section_id] = unit_price_at(event.id, section_id, now)
            return prices[section_id]

        for es in locked:  # price everything first: NoPriceTier must raise before any write
            price(es.section_id)
        for g in ga:
            price(g.section_id)

        hold = Hold.objects.create(organization_id=event.organization_id, event=event, buyer_email=email,
                                   expires_at=now + HOLD_TTL)
        EventSeat.objects.filter(pk__in=[es.pk for es in locked]).update(
            status=EventSeat.Status.HELD, hold=hold, held_until=hold.expires_at)
        items = [HoldItem(organization_id=event.organization_id, hold=hold, section_id=es.section_id,
                          event_seat=es, quantity=1, unit_price_cents=price(es.section_id)) for es in locked]
        items += [HoldItem(organization_id=event.organization_id, hold=hold, section_id=g.section_id,
                           quantity=g.quantity, unit_price_cents=price(g.section_id))
                  for g in sorted(ga, key=lambda g: g.section_id)]
        HoldItem.objects.bulk_create(items)
        return hold


def validate_against_event(event: Event, seat_ids: list[int], ga: list[GARequest]) -> None:
    """Seats must be in the event venue's seated sections, GA sections must be its general sections (400)."""
    if seat_ids:
        n = Seat.objects.filter(id__in=seat_ids, section__venue_id=event.venue_id,
                                section__kind=Section.Kind.SEATED).count()
        if n != len(seat_ids):
            raise InvalidHoldRequest("Some seats do not belong to this event's seated sections.")
    if ga:
        n = Section.objects.filter(venue_id=event.venue_id, kind=Section.Kind.GENERAL,
                                   id__in=[g.section_id for g in ga]).count()
        if n != len(ga):
            raise InvalidHoldRequest("Some sections are not general admission sections of this event.")


def release_hold(hold: Hold, status: str = Hold.Status.RELEASED) -> None:
    """Release (or expire) a hold: set its status and free the EventSeats still pointing at it.

    Idempotent: a hold that is no longer ACTIVE keeps its status. Seats are only freed when they still
    point at THIS hold (`hold_id = hold.id AND status = HELD`), so a newer hold on the same seat survives.
    Lock order (D-11.1): the hold's PENDING_PAYMENT Order rows, then EventSeat rows (id order), then the Hold.
    A buyer release (status RELEASED) also cancels those orders (`cancel_reason="hold_released"`) so no new PSP
    session is opened for them; a payment already in flight still finalizes through the late path (D-11.7).
    Expiry (status EXPIRED) leaves orders to `expire_due_holds`.
    """
    with transaction.atomic():
        order_ids = []
        if status == Hold.Status.RELEASED:
            order_ids = list(Order.objects.select_for_update().filter(
                hold_id=hold.pk, status=Order.Status.PENDING_PAYMENT).order_by("id").values_list("id", flat=True))
        # FOR NO KEY UPDATE: still serializes seat writers, but does not conflict with the FOR KEY SHARE that a
        # concurrent checkout's OrderItem FK check takes on these seats (that was a deadlock: seats->hold here,
        # hold->seat via FK there).
        list(EventSeat.objects.select_for_update(no_key=True).filter(hold_id=hold.pk, status=EventSeat.Status.HELD)
             .order_by("id").values_list("id", flat=True))
        EventSeat.objects.filter(hold_id=hold.pk, status=EventSeat.Status.HELD).update(
            status=EventSeat.Status.AVAILABLE, hold=None, held_until=None)
        changed = Hold.objects.filter(pk=hold.pk, status=Hold.Status.ACTIVE).update(status=status)
        if changed:  # a CONVERTED hold keeps its reservation: it is redeemed at payment
            from apps.promos.services import release_promos_for_holds  # lazy: promos imports sales models

            release_promos_for_holds([hold.pk])
            Order.objects.filter(pk__in=order_ids, status=Order.Status.PENDING_PAYMENT).update(
                status=Order.Status.CANCELLED, cancel_reason=CANCEL_HOLD_RELEASED)
    hold.refresh_from_db(fields=["status"])


def expire_due_holds(now=None, batch: int = 500) -> int:
    """Expire ACTIVE holds whose `expires_at <= now`, in batches. Returns the number expired.

    Per batch (one transaction), in the canonical lock order (D-11.1): the holds' PENDING_PAYMENT Order rows
    (id order), then EventSeat rows (id order), then the Hold rows with `FOR UPDATE SKIP LOCKED` (a hold another
    worker or a checkout is handling is left alone). `release_hold` then frees only the EventSeats still
    pointing at that hold, and the pending orders of the holds actually expired become EXPIRED (guarded UPDATE).
    Orders come first because `finalize_paid_order` locks Order -> seats -> Hold.
    """
    now = now or timezone.now()
    attempted: set[int] = set()
    expired = 0
    while True:
        with transaction.atomic():
            ids = list(Hold.objects.filter(status=Hold.Status.ACTIVE, expires_at__lte=now)
                       .exclude(pk__in=attempted).order_by("id").values_list("id", flat=True)[:batch])
            if not ids:
                return expired
            attempted.update(ids)
            order_ids = list(Order.objects.select_for_update().filter(
                hold_id__in=ids, status=Order.Status.PENDING_PAYMENT).order_by("id").values_list("id", flat=True))
            list(EventSeat.objects.select_for_update(no_key=True).filter(hold_id__in=ids,
                                                                         status=EventSeat.Status.HELD)
                 .order_by("id").values_list("id", flat=True))
            locked = list(Hold.objects.select_for_update(skip_locked=True)
                          .filter(pk__in=ids, status=Hold.Status.ACTIVE, expires_at__lte=now).order_by("id"))
            for hold in locked:
                release_hold(hold, Hold.Status.EXPIRED)
            Order.objects.filter(pk__in=order_ids, hold_id__in=[h.pk for h in locked],
                                 status=Order.Status.PENDING_PAYMENT).update(status=Order.Status.EXPIRED)
            expired += len(locked)
