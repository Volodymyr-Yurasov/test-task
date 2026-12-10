from django.db import models
from django.db.models import F, Q

from apps.tenancy.models import TenantModel


class EventSeat(TenantModel):
    class Status(models.TextChoices):
        AVAILABLE = "available"
        HELD = "held"
        SOLD = "sold"

    event = models.ForeignKey("catalog.Event", on_delete=models.CASCADE, related_name="event_seats")
    seat = models.ForeignKey("catalog.Seat", on_delete=models.PROTECT, related_name="event_seats")
    section = models.ForeignKey("catalog.Section", on_delete=models.PROTECT, related_name="event_seats")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.AVAILABLE)
    hold = models.ForeignKey("sales.Hold", null=True, blank=True, on_delete=models.SET_NULL, related_name="event_seats")
    held_until = models.DateTimeField(null=True, blank=True)
    order_item = models.ForeignKey("sales.OrderItem", null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="event_seats")

    class Meta:
        ordering = ["id"]
        constraints = [models.UniqueConstraint(fields=["event", "seat"], name="uniq_event_seat")]
        indexes = [models.Index(fields=["event", "section", "status"])]


class EventSection(TenantModel):
    event = models.ForeignKey("catalog.Event", on_delete=models.CASCADE, related_name="event_sections")
    section = models.ForeignKey("catalog.Section", on_delete=models.PROTECT, related_name="event_sections")
    capacity = models.PositiveIntegerField()
    sold_count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["event", "section"], name="uniq_event_section"),
            models.CheckConstraint(
                condition=Q(sold_count__lte=F("capacity")) & Q(sold_count__gte=0),
                name="event_section_sold_within_capacity"),
        ]
