"""Inventory locking primitives. Every sale path (holds, box office, payments) goes through these.

Lock order:
(1) EventSeat rows - exactly ONE `claim_seats` call per transaction covering all seats, id order
(2) GA EventSection rows - `claim_general_admission`, one call per section, in ascending section id
(3) seated EventSection rows - UPDATEs inside `mark_sold` / release, ascending section id. A section is either GA or seated, so the sets never overlap. Deadlocks cannot cause a double sale (Postgres aborts one transaction), but they turn into errors.
"""
from collections.abc import Iterable

from django.db import connection, transaction
from django.db.models import Count, F, Sum

from apps.catalog.models import Event, Seat, Section

from .exceptions import CapacityExceeded, InventoryStateError, SeatsUnavailable
from .models import EventSeat, EventSection

BATCH = 2000


def build_event_inventory(event: Event) -> None:
    """Create one EventSection per venue section and one EventSeat per seat. Idempotent.

    Sections/seats already present are left untouched (ignore_conflicts), so it is also safe to call
    again after sections were added to the venue.
    """
    org_id = event.organization_id
    sections = list(Section.objects.filter(venue_id=event.venue_id).annotate(n_seats=Count("seats")))
    EventSection.objects.bulk_create(
        [EventSection(organization_id=org_id, event=event, section=s,
                      capacity=s.n_seats if s.kind == Section.Kind.SEATED else s.capacity)
         for s in sections],
        batch_size=BATCH, ignore_conflicts=True)
    seats = Seat.objects.filter(section__venue_id=event.venue_id).values_list("id", "section_id")
    EventSeat.objects.bulk_create(
        (EventSeat(organization_id=org_id, event=event, seat_id=seat_id, section_id=section_id)
         for seat_id, section_id in seats.iterator(chunk_size=BATCH)),
        batch_size=BATCH, ignore_conflicts=True)


def _require_atomic() -> None:
    if not connection.in_atomic_block:
        raise RuntimeError("inventory claims must run inside transaction.atomic()")


def claim_seats(event: Event, seat_ids: list[int], now, *, ignore_hold_id: int | None = None) -> list[EventSeat]:
    """Lock the requested seats (FOR UPDATE, ordered by id) and verify they are free.

    MUST be called inside ``transaction.atomic()`` (RuntimeError otherwise): the row locks live until the
    caller's transaction ends, and the caller must set the new status before committing. This function
    does not mutate anything. A seat is free when AVAILABLE, HELD with ``held_until <= now``, or HELD by
    ``ignore_hold_id``. Unknown seat ids (not part of this event) count as unavailable.
    Raises SeatsUnavailable(ids).
    """
    _require_atomic()
    if not seat_ids:
        raise ValueError("claim_seats needs at least one seat id")
    wanted = set(seat_ids)
    locked = list(
        EventSeat.objects.select_for_update().filter(event=event, seat_id__in=wanted).order_by("id"))
    found = {es.seat_id for es in locked}
    unavailable = set(wanted - found)
    for es in locked:
        if not _is_free(es, now, ignore_hold_id):
            unavailable.add(es.seat_id)
    if unavailable:
        raise SeatsUnavailable(unavailable)
    return locked


def _is_free(es: EventSeat, now, ignore_hold_id) -> bool:
    if es.status == EventSeat.Status.AVAILABLE:
        return True
    if es.status == EventSeat.Status.HELD:
        if ignore_hold_id is not None and es.hold_id == ignore_hold_id:
            return True
        return es.held_until is not None and es.held_until <= now
    return False


def claim_general_admission(event: Event, section_id: int, quantity: int, now, *,
                            ignore_hold_id: int | None = None) -> EventSection:
    """Lock the EventSection row and check ``quantity`` tickets are available.

    MUST be called inside ``transaction.atomic()``. free = capacity - sold_count - sum(quantity of
    ACTIVE, unexpired hold items in this section, excluding ``ignore_hold_id``). The holds aggregate is
    computed after the lock is taken, so concurrent claimers are serialized and see each other's holds.
    Raises CapacityExceeded(section_id, free). Does not mutate.
    """
    _require_atomic()
    if quantity <= 0:
        raise ValueError("quantity must be positive")
    from apps.sales.models import Hold, HoldItem  # late: inventory <-> sales are mutually dependent

    try:
        es = EventSection.objects.select_for_update(of=("self",)).select_related("section").get(event=event, section_id=section_id)
    except EventSection.DoesNotExist:
        raise CapacityExceeded(section_id, 0) from None
    if es.section.kind != Section.Kind.GENERAL:
        raise ValueError(f"section {section_id} is not general admission")
    items = HoldItem.objects.filter(
        hold__event=event, section_id=section_id, hold__status=Hold.Status.ACTIVE, hold__expires_at__gt=now)
    if ignore_hold_id is not None:
        items = items.exclude(hold_id=ignore_hold_id)
    held = items.aggregate(total=Sum("quantity"))["total"] or 0
    free = es.capacity - es.sold_count - held
    if quantity > free:
        raise CapacityExceeded(section_id, free)
    return es


def _bump_sections(deltas: dict[tuple[int, int], int]) -> None:
    for (event_id, section_id), n in sorted(deltas.items(), key=lambda kv: kv[0][1]):  # section id order
        EventSection.objects.filter(event_id=event_id, section_id=section_id).update(sold_count=F("sold_count") + n)


def mark_sold(event_seats: Iterable[EventSeat], order_items=None) -> None:
    """Flip already-locked seats (from claim_seats) AVAILABLE/HELD -> SOLD, clear the hold, bump sold_count.

    Call inside the transaction that holds the claim_seats locks. Raises InventoryStateError (409) if any
    seat was not AVAILABLE/HELD (e.g. already SOLD); the exception must propagate so the caller's
    transaction rolls back (nothing is partially applied: counts are bumped only after the check).
    ``order_items`` is reserved for Task 7/8 (see hand-off notes) and unused.
    """
    _require_atomic()
    seats = list(event_seats)
    if not seats:
        return
    with transaction.atomic():  # savepoint: a raised InventoryStateError never leaves a partial update
        n = EventSeat.objects.filter(
            pk__in=[s.pk for s in seats], status__in=[EventSeat.Status.AVAILABLE, EventSeat.Status.HELD]
        ).update(status=EventSeat.Status.SOLD, hold=None, held_until=None)
        if n != len(seats):
            raise InventoryStateError(f"{len(seats) - n} seat(s) were not available to sell.")
        per_section: dict[tuple[int, int], int] = {}
        for s in seats:
            key = (s.event_id, s.section_id)
            per_section[key] = per_section.get(key, 0) + 1
        _bump_sections(per_section)
    for s in seats:
        s.status, s.hold_id, s.held_until = EventSeat.Status.SOLD, None, None


def release_sold_seat(event_seat: EventSeat) -> bool:
    """Return one SOLD seat to AVAILABLE (refund) and decrement sold_count. True if it changed.

    Caller contract: hold the seat's row lock and have verified IN THE SAME TRANSACTION that the ticket /
    order item being refunded is still valid and unrefunded; this function cannot know who owns the sale
    (Task 7/8 adds an order_item filter). Only a SOLD row is touched; otherwise returns False.
    For several seats use `release_sold`, which respects the lock order.
    """
    _require_atomic()
    if EventSeat.objects.filter(pk=event_seat.pk, status=EventSeat.Status.SOLD).update(
            status=EventSeat.Status.AVAILABLE, hold=None, held_until=None) != 1:
        return False
    _bump_sections({(event_seat.event_id, event_seat.section_id): -1})
    event_seat.status, event_seat.hold_id, event_seat.held_until = EventSeat.Status.AVAILABLE, None, None
    return True


def release_sold(event: Event, seat_ids: list[int], ga_quantities: dict[int, int], *,
                 order_item_ids: Iterable[int] | None = None) -> int:
    """Refund helper that follows the lock order. Returns the number of seats released.

    Identifiers mirror the claim functions: ``seat_ids`` are catalog Seat ids (as in `claim_seats`),
    ``ga_quantities`` maps catalog section id -> tickets to give back (as in `claim_general_admission`).
    Everything is scoped to ``event``. ValueError (nothing changed) on duplicate/unknown seat ids, unknown or
    non-GA section keys, or quantity <= 0.
    Locks all seats first (one query, id order), then the GA EventSection rows (one query, ascending
    section id) and decrements them, then the seated-section decrements for the seats actually released
    (ascending section id). Only rows still SOLD under the lock are released.
    Caller contract as `release_sold_seat`: order item verified unrefunded in this transaction.
    With ``order_item_ids`` only seats sold to one of those order items are released (and their `order_item` link
    is cleared), so a refund can never free a seat that was resold to someone else.
    """
    _require_atomic()
    if len(set(seat_ids)) != len(seat_ids):
        raise ValueError("duplicate seat ids")
    if any(q <= 0 for q in ga_quantities.values()):
        raise ValueError("GA quantities must be positive")
    seats = list(EventSeat.objects.select_for_update().filter(event=event, seat_id__in=seat_ids).order_by("id"))
    if len(seats) != len(seat_ids):
        raise ValueError("unknown seat id for this event")
    ga_sections = list(EventSection.objects.select_for_update(of=("self",)).filter(
        event=event, section_id__in=ga_quantities, section__kind=Section.Kind.GENERAL).order_by("section_id"))
    if len(ga_sections) != len(ga_quantities):
        raise ValueError("unknown or non-general section for this event")

    owners = set(order_item_ids) if order_item_ids is not None else None
    sold = [es for es in seats if es.status == EventSeat.Status.SOLD
            and (owners is None or es.order_item_id in owners)]
    if sold:
        EventSeat.objects.filter(pk__in=[es.pk for es in sold]).update(
            status=EventSeat.Status.AVAILABLE, hold=None, held_until=None, order_item=None)
    for sec in ga_sections:  # ascending section id
        EventSection.objects.filter(pk=sec.pk).update(sold_count=F("sold_count") - ga_quantities[sec.section_id])
    per_section: dict[tuple[int, int], int] = {}
    for es in sold:
        key = (es.event_id, es.section_id)
        per_section[key] = per_section.get(key, 0) - 1
    _bump_sections(per_section)
    return len(sold)


def adjust_sold_count(event_section: EventSection, delta: int) -> None:
    """Atomically add ``delta`` to sold_count (single UPDATE; the DB CHECK rejects <0 or >capacity)."""
    EventSection.objects.filter(pk=event_section.pk).update(sold_count=F("sold_count") + delta)
    event_section.refresh_from_db(fields=["sold_count"])


def unsold_count(event: Event) -> int:
    """Tickets not yet sold across all sections (held ones count as unsold: a hold may still lapse)."""
    agg = EventSection.objects.filter(event=event).aggregate(cap=Sum("capacity"), sold=Sum("sold_count"))
    return (agg["cap"] or 0) - (agg["sold"] or 0)


def mark_sold_out_if_exhausted(event_id: int) -> bool:
    """on_sale -> sold_out when nothing is left. Runs in its OWN short transaction, after the sale committed:
    the Event row (FOR UPDATE) is taken first, then the count is re-read, so the decision is made under the lock.
    Never call it inside a sale transaction (that would take seats before the Event row: deadlock with
    create_hold, which takes the Event FOR SHARE before seats). True if the status changed."""
    from apps.catalog.services import transition_event  # late: catalog imports inventory lazily too

    with transaction.atomic():
        event = Event.objects.select_for_update().get(pk=event_id)
        if event.status != Event.Status.ON_SALE or unsold_count(event) > 0:
            return False
        transition_event(event, Event.Status.SOLD_OUT, None)
        return True


def reopen_if_available(event_id: int) -> bool:
    """sold_out -> on_sale when a refund gave tickets back. Same pattern as `mark_sold_out_if_exhausted`: its OWN
    transaction after the refund committed, Event row FOR UPDATE first, then the re-count. True if it changed."""
    from apps.catalog.services import transition_event  # late: catalog imports inventory lazily too

    with transaction.atomic():
        event = Event.objects.select_for_update().get(pk=event_id)
        if event.status != Event.Status.SOLD_OUT or unsold_count(event) <= 0:
            return False
        transition_event(event, Event.Status.ON_SALE, None)
        return True
