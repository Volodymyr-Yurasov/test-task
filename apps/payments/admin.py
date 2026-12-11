from django.contrib import admin

from apps.common.admin import ReadOnlyAdminMixin, money

from .models import Payment, WebhookEvent


@admin.register(Payment)
class PaymentAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("id", "order_number", "status", "amount", "needs_refund", "created_at")
    list_select_related = ("order",)
    list_filter = ("status", "needs_refund")
    search_fields = ("order__number", "=psp_payment_id", "=psp_session_id")
    show_full_result_count = False
    ordering = ("-id",)

    @admin.display(description="order", ordering="order__number")
    def order_number(self, payment):
        return payment.order.number

    @admin.display(description="amount (EUR)", ordering="amount_cents")
    def amount(self, payment):
        return money(payment.amount_cents)


@admin.register(WebhookEvent)
class WebhookEventAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("id", "psp_event_id", "type", "outcome", "received_at")
    list_filter = ("type", "outcome")
    search_fields = ("=psp_event_id",)
    show_full_result_count = False
    ordering = ("-id",)
