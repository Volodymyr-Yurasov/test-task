from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Upper

from apps.sales.pricing import PromoTerms
from apps.tenancy.models import TenantModel


class PromoCode(TenantModel):
    code = models.CharField(max_length=40)
    percent_off = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    amount_off_cents = models.BigIntegerField(null=True, blank=True)
    usage_limit = models.PositiveIntegerField()
    used_count = models.PositiveIntegerField(default=0)  # changed ONLY by redeem_promo (at payment)
    valid_from = models.DateTimeField()
    valid_until = models.DateTimeField(null=True, blank=True)
    min_order_cents = models.BigIntegerField(default=0)
    events = models.ManyToManyField("catalog.Event", blank=True, related_name="promo_codes")  # empty = all events

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(F("organization"), Upper("code"), name="uniq_promo_org_code_ci"),
            models.CheckConstraint(
                condition=(Q(percent_off__isnull=False, amount_off_cents__isnull=True)
                           | Q(percent_off__isnull=True, amount_off_cents__isnull=False)),
                name="promo_exactly_one_discount_kind"),
            models.CheckConstraint(condition=Q(used_count__lte=F("usage_limit")), name="promo_used_within_limit"),
            models.CheckConstraint(
                condition=Q(percent_off__isnull=True) | (Q(percent_off__gte=0) & Q(percent_off__lte=100)),
                name="promo_percent_in_range"),
            models.CheckConstraint(
                condition=Q(amount_off_cents__isnull=True) | Q(amount_off_cents__gte=0),
                name="promo_amount_non_negative"),
            models.CheckConstraint(condition=Q(min_order_cents__gte=0), name="promo_min_order_non_negative"),
        ]

    def terms(self) -> PromoTerms:
        return PromoTerms(percent_off=self.percent_off, amount_off_cents=self.amount_off_cents)


class PromoReservation(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active"
        REDEEMED = "redeemed"
        RELEASED = "released"

    promo = models.ForeignKey(PromoCode, on_delete=models.PROTECT, related_name="reservations")
    order = models.OneToOneField("sales.Order", on_delete=models.CASCADE, related_name="promo_reservation")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    expires_at = models.DateTimeField()

    class Meta:
        indexes = [models.Index(fields=["promo", "status", "expires_at"])]
