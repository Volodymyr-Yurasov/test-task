from django.db import models
from django.db.models import Q

from apps.tenancy.models import TenantModel


class Venue(TenantModel):
    name = models.CharField(max_length=200)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return self.name


class Section(TenantModel):
    class Kind(models.TextChoices):
        SEATED = "seated"
        GENERAL = "general"

    venue = models.ForeignKey(Venue, on_delete=models.CASCADE, related_name="sections")
    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    capacity = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["venue", "name"], name="uniq_section_name_per_venue"),
            # General admission needs a positive capacity; seated sections count their Seat rows.
            models.CheckConstraint(
                condition=Q(kind="seated", capacity__isnull=True) | Q(kind="general", capacity__isnull=False, capacity__gt=0),
                name="section_capacity_matches_kind",
            ),
        ]

    def __str__(self):
        return f"{self.venue_id}/{self.name}"


class Seat(TenantModel):
    section = models.ForeignKey(Section, on_delete=models.CASCADE, related_name="seats")
    row = models.CharField(max_length=20)
    number = models.PositiveIntegerField()

    class Meta:
        ordering = ["section_id", "row", "number"]
        constraints = [models.UniqueConstraint(fields=["section", "row", "number"], name="uniq_seat_in_section")]


class Event(TenantModel):
    class Status(models.TextChoices):
        DRAFT = "draft"
        PUBLISHED = "published"
        ON_SALE = "on_sale"
        SOLD_OUT = "sold_out"
        FINISHED = "finished"
        CANCELLED = "cancelled"

    venue = models.ForeignKey(Venue, on_delete=models.PROTECT, related_name="events")
    name = models.CharField(max_length=200)
    starts_at = models.DateTimeField()
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)

    class Meta:
        ordering = ["id"]


class PriceTier(TenantModel):
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="price_tiers")
    section = models.ForeignKey(Section, on_delete=models.PROTECT, related_name="price_tiers")
    price_cents = models.BigIntegerField()
    valid_from = models.DateTimeField()
    valid_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["valid_from", "id"]
        indexes = [models.Index(fields=["event", "section", "valid_from"])]
        constraints = [
            models.CheckConstraint(condition=Q(price_cents__gte=0), name="price_tier_price_non_negative"),
            models.CheckConstraint(
                condition=Q(valid_until__isnull=True) | Q(valid_until__gt=models.F("valid_from")),
                name="price_tier_window_ordered",
            ),
        ]
