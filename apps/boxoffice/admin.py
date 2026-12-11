from django.contrib import admin

from apps.common.admin import ReadOnlyAdminMixin

from .models import CashierShift


@admin.register(CashierShift)
class CashierShiftAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("id", "organization", "cashier", "opened_at", "closed_at")
    list_select_related = ("organization", "cashier")
    list_filter = (("closed_at", admin.EmptyFieldListFilter),)
    show_full_result_count = False
    ordering = ("-id",)
