from django.contrib import admin, messages

from apps.common import audit
from apps.common.admin import ReadOnlyAdminMixin, money
from apps.payments.models import Payment

from .models import Order, OrderItem
from .tasks import send_tickets


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    can_delete = False
    fields = ("id", "section", "seat", "status", "unit_price_cents", "discount_cents", "net_cents", "fee_cents",
              "vat_ticket_cents", "vat_fee_cents", "total_cents")
    readonly_fields = fields

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("section", "event_seat__seat")

    def has_add_permission(self, request, obj=None):
        return False

    @admin.display(description="seat")
    def seat(self, item):
        if item.event_seat_id:
            return f"{item.event_seat.seat.row}-{item.event_seat.seat.number}"
        return "general admission"


class PaymentInline(admin.TabularInline):
    model = Payment
    extra = 0
    can_delete = False
    fields = ("id", "status", "psp_session_id", "psp_payment_id", "amount_cents", "needs_refund", "created_at")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Order)
class OrderAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("number", "email", "event_name", "status", "total", "created")
    list_select_related = ("event", "organization")
    list_filter = ("status", ("event", admin.RelatedOnlyFieldListFilter))
    search_fields = ("number", "=buyer_email", "=payments__psp_payment_id", "=payments__psp_session_id")
    show_full_result_count = False
    ordering = ("-id",)
    inlines = [OrderItemInline, PaymentInline]
    actions = ["resend_tickets"]
    # ReadOnlyAdminMixin makes every column read-only (money, status, paid_at, event, organization, ...).

    @admin.display(description="email", ordering="buyer_email")
    def email(self, order):
        return order.buyer_email

    @admin.display(description="event", ordering="event__name")
    def event_name(self, order):
        return order.event.name

    @admin.display(description="total (EUR)", ordering="total_cents")
    def total(self, order):
        return money(order.total_cents)

    @admin.display(description="created", ordering="created_at")
    def created(self, order):
        return order.created_at

    @admin.action(description="Resend tickets by email (paid orders)", permissions=["change"])
    def resend_tickets(self, request, queryset):
        # send_tickets is idempotent via `tickets_sent_at`; a resend is explicit, so clear the mark first.
        ids = list(queryset.filter(status=Order.Status.PAID).values_list("id", flat=True))
        Order.objects.filter(pk__in=ids).update(tickets_sent_at=None)
        for order in queryset.filter(pk__in=ids):
            audit.record("order.tickets_resent", order, actor=request.user)
            send_tickets.delay(order.pk)
        self.message_user(request, f"Tickets queued for {len(ids)} order(s).", messages.SUCCESS)
