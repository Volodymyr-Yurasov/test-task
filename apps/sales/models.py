import uuid

from django.db import models
from django.db.models import Q

from apps.tenancy.models import TenantModel


class Hold(TenantModel):
    class Status(models.TextChoices):
        ACTIVE = "active"
        CONVERTED = "converted"
        EXPIRED = "expired"
        RELEASED = "released"

    event = models.ForeignKey("catalog.Event", on_delete=models.PROTECT, related_name="holds")
    public_token = models.UUIDField(unique=True, default=uuid.uuid4, editable=False)
    buyer_email = models.EmailField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
        indexes = [
            models.Index(fields=["event", "status", "expires_at"]),
            models.Index(fields=["event", "buyer_email", "status"]),
        ]


class HoldItem(TenantModel):
    hold = models.ForeignKey(Hold, on_delete=models.CASCADE, related_name="items")
    section = models.ForeignKey("catalog.Section", on_delete=models.PROTECT, related_name="+")
    event_seat = models.ForeignKey("inventory.EventSeat", null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="hold_items")
    quantity = models.PositiveIntegerField()
    unit_price_cents = models.BigIntegerField()

    class Meta:
        ordering = ["id"]
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gte=1), name="hold_item_quantity_positive"),
            models.CheckConstraint(condition=Q(unit_price_cents__gte=0), name="hold_item_price_non_negative"),
        ]
