from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from apps.tenancy.models import TenantModel


class CashierShift(TenantModel):
    """A cashier's working session at the box office. Sales need the cashier's open shift; the shift report sums
    its orders. At most one open shift per cashier and organization (partial unique index)."""

    cashier = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    opened_at = models.DateTimeField(default=timezone.now)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["cashier", "organization"], condition=Q(closed_at__isnull=True),
                                    name="one_open_shift_per_cashier"),
        ]
