"""Shared admin helpers (support team tooling; organizers never use the Django admin)."""
from typing import TYPE_CHECKING

from django.contrib import admin

if TYPE_CHECKING:
    # Editor-only base so IDEs resolve ModelAdmin methods on the mixin; at runtime the base stays `object`.
    from django.contrib.admin import ModelAdmin as _AdminBase
else:
    _AdminBase = object


class ReadOnlyAdminMixin(_AdminBase):
    """Support looks, never edits or deletes: every column is read-only, no add, no delete. Admin *actions* are
    the only way to change state, and they go through the domain services/tasks."""

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in self.model._meta.fields] + list(super().get_readonly_fields(request, obj))

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


def money(cents: int | None) -> str:
    """12345 -> '123.45' (EUR); None -> '-'."""
    if cents is None:
        return "-"
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs(cents) // 100}.{abs(cents) % 100:02d}"


admin.site.site_header = "TicketHub support"
