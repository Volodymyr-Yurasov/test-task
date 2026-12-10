from datetime import datetime

from django.db import IntegrityError, transaction
from django.db.models import Q
from rest_framework.exceptions import ValidationError

from apps.common.audit import record
from apps.common.exceptions import Conflict

from .models import Event, PriceTier, Seat, Section

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"published", "cancelled"},
    "published": {"on_sale", "cancelled"},
    "on_sale": {"sold_out", "finished", "cancelled"},
    "sold_out": {"on_sale", "finished", "cancelled"},
}


class InvalidTransition(Conflict):
    default_code = "invalid_transition"
    default_detail = "This status change is not allowed."


class NoPriceTier(Exception):
    """No price tier covers (event, section, at)."""


MAX_SEATS_PER_SECTION = 50_000
DUPLICATE_SECTION_NAME = "A section with this name already exists in the venue."


@transaction.atomic
def create_section(venue, *, name: str, kind: str, capacity: int | None, rows: list[dict]) -> Section:
    """Create a section; for SEATED sections the seats are generated from `rows` with one bulk_create."""
    try:
        with transaction.atomic():  # savepoint: a lost race on (venue, name) becomes a 400, not a 500
            section = Section.objects.create(
                organization_id=venue.organization_id, venue=venue, name=name, kind=kind, capacity=capacity)
    except IntegrityError:
        raise ValidationError({"name": [DUPLICATE_SECTION_NAME]}) from None
    if kind == Section.Kind.SEATED:
        Seat.objects.bulk_create([
            Seat(organization_id=venue.organization_id, section=section, row=r["row"], number=n)
            for r in rows for n in range(1, r["seats"] + 1)
        ], batch_size=2000)
    return section


@transaction.atomic
def transition_event(event: Event, to: str, actor) -> Event:
    """Move `event` to status `to`; locks the row and validates against the locked (fresh) status."""
    locked = Event.objects.select_for_update().get(pk=event.pk)
    if to not in ALLOWED_TRANSITIONS.get(locked.status, set()):
        raise InvalidTransition(f"Cannot change event status from {locked.status} to {to}.")
    previous = locked.status
    locked.status = to
    locked.save(update_fields=["status"])
    if to in (Event.Status.PUBLISHED, Event.Status.ON_SALE):
        # Idempotent; on_sale also covers sections added to the venue after publishing.
        from apps.inventory.services import build_event_inventory  # late: avoids a catalog<->inventory cycle
        build_event_inventory(locked)
    elif to == Event.Status.CANCELLED:
        from apps.refunds import services as refund_services  # late: keeps catalog free of import cycles
        refund_services.start_event_cancellation(locked, actor)
    record("event.transitioned", locked, actor=actor, data={"from": previous, "to": to})
    event.status = locked.status
    return locked


def unit_price_at(event_id: int, section_id: int, at: datetime) -> int:
    """Price in cents of the tier with valid_from <= at < valid_until (null = open); latest valid_from wins.

    Callers must pass org-validated IDs: this lookup is not tenant-scoped.
    """
    tier = (
        PriceTier.objects.filter(event_id=event_id, section_id=section_id, valid_from__lte=at)
        .filter(Q(valid_until__isnull=True) | Q(valid_until__gt=at))
        .order_by("-valid_from", "-id")
        .first()
    )
    if tier is None:
        raise NoPriceTier(f"No price tier for event={event_id} section={section_id} at {at.isoformat()}")
    return tier.price_cents


def _check_no_overlap(event: Event, section, valid_from, valid_until, exclude_pk=None) -> None:
    """Windows are half-open [from, until); until=None is open-ended. Caller holds the event row lock."""
    qs = PriceTier.objects.filter(event=event, section=section)
    if exclude_pk is not None:
        qs = qs.exclude(pk=exclude_pk)
    qs = qs.filter(Q(valid_until__isnull=True) | Q(valid_until__gt=valid_from))
    if valid_until is not None:
        qs = qs.filter(valid_from__lt=valid_until)
    if qs.exists():
        raise ValidationError({"valid_from": ["Price tier window overlaps an existing tier for this section."]})


def _lock_event(event: Event) -> None:
    # Serializes tier writes per event so two concurrent creates cannot both pass the overlap check.
    Event.objects.select_for_update().only("id").get(pk=event.pk)


@transaction.atomic
def create_price_tier(event: Event, *, section, price_cents: int, valid_from, valid_until=None, actor) -> PriceTier:
    _lock_event(event)
    _check_no_overlap(event, section, valid_from, valid_until)
    tier = PriceTier.objects.create(
        organization_id=event.organization_id, event=event, section=section,
        price_cents=price_cents, valid_from=valid_from, valid_until=valid_until)
    record("price_tier.created", tier, actor=actor, data={
        "event": event.pk, "section": section.pk, "price_cents": price_cents,
        "valid_from": valid_from.isoformat(), "valid_until": valid_until.isoformat() if valid_until else None})
    return tier


@transaction.atomic
def update_price_tier(tier: PriceTier, changes: dict, *, actor) -> PriceTier:
    _lock_event(tier.event)
    tier = PriceTier.objects.select_for_update().get(pk=tier.pk)
    new = {f: changes.get(f, getattr(tier, f)) for f in ("section", "price_cents", "valid_from", "valid_until")}
    _check_no_overlap(tier.event, new["section"], new["valid_from"], new["valid_until"], exclude_pk=tier.pk)
    diff = {}
    for field, value in new.items():
        old = getattr(tier, field)
        if old != value:
            as_json = (lambda v: v.pk if field == "section" else v.isoformat() if hasattr(v, "isoformat") else v)
            diff[field] = {"from": as_json(old) if old is not None else None,
                           "to": as_json(value) if value is not None else None}
            setattr(tier, field, value)
    if diff:
        tier.save()
        record("price_tier.updated", tier, actor=actor, data=diff)
    return tier


@transaction.atomic
def delete_price_tier(tier: PriceTier, *, actor) -> None:
    _lock_event(tier.event)
    data = {"event": tier.event_id, "section": tier.section_id, "price_cents": tier.price_cents,
            "valid_from": tier.valid_from.isoformat(),
            "valid_until": tier.valid_until.isoformat() if tier.valid_until else None}
    record("price_tier.deleted", tier, actor=actor, data=data)  # before delete: pk is still set
    tier.delete()


@transaction.atomic
def delete_event(event: Event, *, actor) -> None:
    """Only drafts may be deleted; anything published must be cancelled (refund flow) instead."""
    locked = Event.objects.select_for_update().get(pk=event.pk)
    if locked.status != Event.Status.DRAFT:
        raise Conflict("Only draft events can be deleted; cancel the event instead.")
    record("event.deleted", locked, actor=actor, data={"name": locked.name, "venue": locked.venue_id})
    locked.delete()
