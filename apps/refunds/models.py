from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.tenancy.models import TenantModel

MANAGER_REFUND_LIMIT_CENTS = 50_000


class Refund(TenantModel):
    """Money going back to the buyer through the PSP, always against ONE succeeded Payment.

    Two shapes: item refunds (`items` set; amount = sum of the items' per-line breakdown) and payment-level refunds
    (no items; the whole `payment.amount_cents` of a late or duplicate payment)."""

    class Reason(models.TextChoices):
        CUSTOMER = "customer"
        EVENT_CANCELLED = "event_cancelled"
        LATE_PAYMENT = "late_payment"
        DUPLICATE_CHARGE = "duplicate_charge"

    class Status(models.TextChoices):
        PENDING = "pending"
        SUCCEEDED = "succeeded"
        FAILED = "failed"

    order = models.ForeignKey("sales.Order", on_delete=models.PROTECT, related_name="refunds")
    # null only for future offline (box office cash) orders; every refund so far goes through a PSP payment
    payment = models.ForeignKey("payments.Payment", null=True, blank=True, on_delete=models.PROTECT,
                                related_name="refunds")
    amount_cents = models.BigIntegerField()
    net_cents = models.BigIntegerField(default=0)
    vat_ticket_cents = models.BigIntegerField(default=0)
    fee_cents = models.BigIntegerField(default=0)
    vat_fee_cents = models.BigIntegerField(default=0)
    include_fee = models.BooleanField(default=False)
    reason = models.CharField(max_length=20, choices=Reason.choices)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    idempotency_key = models.CharField(max_length=128, unique=True)
    psp_refund_id = models.CharField(max_length=64, null=True, blank=True)
    error = models.CharField(max_length=500, blank=True, default="")
    # FAILED because the PSP answered 4xx: no money moved, so it no longer counts against the payment. A FAILED
    # refund after exhausted transient retries keeps counting (the PSP may have processed it).
    rejected = models.BooleanField(default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.CheckConstraint(condition=Q(amount_cents__gt=0), name="refund_amount_positive"),
        ]
        indexes = [models.Index(fields=["status", "created_at"])]


class RefundItem(TenantModel):
    refund = models.ForeignKey(Refund, on_delete=models.CASCADE, related_name="items")
    order_item = models.OneToOneField("sales.OrderItem", on_delete=models.PROTECT, related_name="refund_item")

    class Meta:
        ordering = ["id"]


class EventCancellationJob(TenantModel):
    """Progress of the mass refund of a cancelled event (one per event). Created inside the `-> cancelled`
    transition; the work runs in `refunds.refund_cancelled_event` after commit."""

    class Status(models.TextChoices):
        RUNNING = "running"
        DONE = "done"
        DONE_WITH_ERRORS = "done_with_errors"

    event = models.OneToOneField("catalog.Event", on_delete=models.PROTECT, related_name="cancellation_job")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.RUNNING)
    total = models.PositiveIntegerField(default=0)
    processed = models.PositiveIntegerField(default=0)
    failed = models.PositiveIntegerField(default=0)
    # the newest run owns the counters; an older, superseded run stops at its next order (stale re-enqueue)
    run_id = models.UUIDField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["id"]
        indexes = [models.Index(fields=["status", "updated_at"])]
