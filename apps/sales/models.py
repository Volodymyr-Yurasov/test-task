import uuid

from django.conf import settings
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


class Order(TenantModel):
    class Status(models.TextChoices):
        PENDING_PAYMENT = "pending_payment"
        PAID = "paid"
        PARTIALLY_REFUNDED = "partially_refunded"
        REFUNDED = "refunded"
        EXPIRED = "expired"
        CANCELLED = "cancelled"

    class Channel(models.TextChoices):
        ONLINE = "online"
        BOX_OFFICE = "box_office"

    class PaymentMethod(models.TextChoices):
        CARD = "card"
        CASH = "cash"
        CARD_TERMINAL = "card_terminal"

    event = models.ForeignKey("catalog.Event", on_delete=models.PROTECT, related_name="orders")
    number = models.CharField(max_length=16, unique=True)  # "TH-XXXXXXXX"
    buyer_email = models.EmailField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING_PAYMENT)
    channel = models.CharField(max_length=12, choices=Channel.choices, default=Channel.ONLINE)
    payment_method = models.CharField(max_length=14, choices=PaymentMethod.choices, default=PaymentMethod.CARD)
    hold = models.ForeignKey(Hold, null=True, blank=True, on_delete=models.PROTECT, related_name="orders")
    promo = models.ForeignKey("promos.PromoCode", null=True, blank=True, on_delete=models.PROTECT,
                              related_name="orders")
    cashier = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                related_name="+")
    shift = models.ForeignKey("boxoffice.CashierShift", null=True, blank=True, on_delete=models.PROTECT,
                              related_name="orders")  # box-office orders only
    expires_at = models.DateTimeField(null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    tickets_sent_at = models.DateTimeField(null=True, blank=True)  # set once by `send_tickets` (idempotency)
    cancel_reason = models.CharField(max_length=200, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    gross_cents = models.BigIntegerField(default=0)
    discount_cents = models.BigIntegerField(default=0)
    net_cents = models.BigIntegerField(default=0)
    fee_cents = models.BigIntegerField(default=0)
    vat_ticket_cents = models.BigIntegerField(default=0)
    vat_fee_cents = models.BigIntegerField(default=0)
    total_cents = models.BigIntegerField(default=0)

    class Meta:
        ordering = ["id"]
        indexes = [
            models.Index(fields=["organization", "created_at"]),
            models.Index(fields=["event", "status"]),
            models.Index(fields=["buyer_email"]),
        ]


class OrderItem(TenantModel):
    class Status(models.TextChoices):
        PENDING = "pending"
        SOLD = "sold"
        REFUNDED = "refunded"
        VOID = "void"

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    section = models.ForeignKey("catalog.Section", on_delete=models.PROTECT, related_name="+")
    event_seat = models.ForeignKey("inventory.EventSeat", null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="order_items")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    unit_price_cents = models.BigIntegerField()
    discount_cents = models.BigIntegerField(default=0)
    net_cents = models.BigIntegerField(default=0)
    fee_cents = models.BigIntegerField(default=0)
    vat_ticket_cents = models.BigIntegerField(default=0)
    vat_fee_cents = models.BigIntegerField(default=0)
    total_cents = models.BigIntegerField(default=0)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["event_seat"], condition=Q(status="sold"),
                                    name="one_sold_item_per_seat"),
        ]
