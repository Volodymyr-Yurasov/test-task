"""Declarative guard for endpoints that need a logged-in buyer with a confirmed email (like `RoleAllowed`)."""
from django.conf import settings
from rest_framework.decorators import permission_classes
from rest_framework.exceptions import NotAuthenticated, PermissionDenied
from rest_framework.permissions import BasePermission

from .services import is_verified_buyer


class EmailNotVerified(PermissionDenied):
    default_detail = "Confirm your email address first."
    default_code = "email_not_verified"


class VerifiedBuyerRequired(BasePermission):
    """Switch off (`REQUIRE_VERIFIED_BUYER`): allow. On: anonymous -> 401, anyone without a confirmed buyer
    email (unverified buyer, staff without a profile) -> 403 `email_not_verified`."""

    always = False  # True: enforce even when the switch is off (endpoints that only make sense for an account)

    def has_permission(self, request, view):
        if not (self.always or settings.REQUIRE_VERIFIED_BUYER):
            return True
        if request.user is None or not request.user.is_authenticated:
            raise NotAuthenticated()
        if not is_verified_buyer(request.user):
            raise EmailNotVerified()
        return True


class VerifiedBuyer(VerifiedBuyerRequired):
    """Same checks, regardless of `REQUIRE_VERIFIED_BUYER` (e.g. "my holds" needs to know who is asking)."""

    always = True


# For `@api_view` function views: place under `@api_view` (and set the authentication the view needs).
verified_buyer_required = permission_classes([VerifiedBuyerRequired])


def buyer_email(request, supplied: str | None) -> str | None:
    """The one place that decides whose email a public hold call acts for: the logged-in account when the switch
    is on (a supplied value is ignored, so a hold can only be read/checked out by its owner), else what the
    caller sent."""
    if settings.REQUIRE_VERIFIED_BUYER:
        return request.user.email
    return supplied
