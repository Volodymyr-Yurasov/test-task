from django.db import models
from django.db.models import Q

from apps.tenancy.models import TenantModel


class Payment(TenantModel):
    """One PSP checkout session for an order. At most one CREATED (live) payment per order."""

    class Status(models.TextChoices):
        CREATED = "created"
        SUCCEEDED = "succeeded"
        FAILED = "failed"

    order = models.ForeignKey("sales.Order", on_delete=models.PROTECT, related_name="payments")
    psp_session_id = models.CharField(max_length=64, unique=True)
    psp_payment_id = models.CharField(max_length=64, null=True, blank=True, unique=True)
    payment_url = models.URLField(max_length=500)
    amount_cents = models.BigIntegerField()
    currency = models.CharField(max_length=3)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.CREATED)
    # SUCCEEDED but the order was already paid by another payment (or is no longer payable): the money must go
    # back. Task 12 refunds flagged payments.
    needs_refund = models.BooleanField(default=False)
    last_event_at = models.DateTimeField(null=True, blank=True)  # newest PSP `created` seen (informational)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["order"], condition=Q(status="created"), name="one_live_payment_per_order"),
            models.CheckConstraint(condition=Q(amount_cents__gt=0), name="payment_amount_positive"),
        ]


class WebhookEvent(models.Model):
    """Every verified PSP event, once (unique event id = dedupe key), with what we did with it.
    Not tenant-scoped: the organization is unknown until the session is matched."""

    psp_event_id = models.CharField(max_length=64, unique=True)
    type = models.CharField(max_length=40)
    payload = models.JSONField()
    received_at = models.DateTimeField(auto_now_add=True)
    outcome = models.CharField(max_length=32, blank=True, default="")

    class Meta:
        ordering = ["id"]
