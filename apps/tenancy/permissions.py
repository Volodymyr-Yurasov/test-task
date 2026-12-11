import functools
from typing import TYPE_CHECKING

from django.http import Http404
from rest_framework.exceptions import NotFound
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.views import APIView

from .models import ACTIONS, Membership

if TYPE_CHECKING:
    # Editor/type-checker only: lets IDEs resolve DRF view methods (perform_authentication,
    # get_object, request, ...) on the mixin. At runtime the mixin's base stays `object`.
    from rest_framework.generics import GenericAPIView as _ViewBase
else:
    _ViewBase = object


class RoleAllowed(BasePermission):
    """403 when the member's role may not perform the view's required action.

    Safe to reveal: the requester is a member, so the organization is already known to them.
    Fails closed when the view maps no action for the current method/action.
    """

    def has_permission(self, request, view):
        action = view.get_required_action(request)
        membership = getattr(request, "membership", None)
        if action is None or membership is None:
            return False
        return membership.role in ACTIONS[action]


def _schema_safe(get_queryset):
    """drf-spectacular builds the schema without a request (`swagger_fake_view`): serve an empty queryset."""

    @functools.wraps(get_queryset)
    def wrapper(self):
        if getattr(self, "swagger_fake_view", False):
            return self.tenant_model.objects.none()
        return get_queryset(self)

    return wrapper


class TenantViewMixin(_ViewBase):
    """Resolves the tenant from `X-Organization` and scopes the queryset to it.

    `tenant_model`: TenantModel subclass served by the view.
    `required_action`: key of ACTIONS, or a dict keyed by DRF action name or HTTP method
    (lower case, e.g. {"list": "reports", "post": "manage_catalog"}).
    """

    tenant_model = None
    required_action: str | dict[str, str] | None = None

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        mro = cls.__mro__
        if APIView in mro and mro.index(TenantViewMixin) > mro.index(APIView):
            raise TypeError(f"{cls.__name__}: TenantViewMixin must come before the DRF view base classes")
        own = cls.__dict__.get("get_queryset")
        if own is not None:  # OpenAPI generation has no request/tenant: overrides get an empty queryset there
            cls.get_queryset = _schema_safe(own)
        required = cls.required_action
        values = required.values() if isinstance(required, dict) else ([required] if required else [])
        for value in values:
            if value not in ACTIONS:
                raise TypeError(f"{cls.__name__}: unknown required_action {value!r}")

    def get_permissions(self):
        # Always enforced first, whatever `permission_classes` a subclass sets.
        return [IsAuthenticated(), RoleAllowed(), *super().get_permissions()]

    def resolve_tenant(self, request):
        slug = request.headers.get("X-Organization")
        if not slug:
            raise NotFound()
        try:
            membership = Membership.objects.select_related("organization").get(
                user=request.user, organization__slug=slug)
        except Membership.DoesNotExist:
            raise NotFound() from None
        request.membership = membership
        request.organization = membership.organization

    def initial(self, request, *args, **kwargs):
        self.perform_authentication(request)
        if request.user and request.user.is_authenticated:
            self.resolve_tenant(request)
        super().initial(request, *args, **kwargs)

    def get_required_action(self, request) -> str | None:
        required = self.required_action
        if not isinstance(required, dict):
            return required
        return required.get(getattr(self, "action", None) or "") or required.get(request.method.lower())

    @_schema_safe
    def get_queryset(self):
        return self.tenant_model.objects.for_org(self.request.organization)

    def get_object(self):
        try:
            return super().get_object()
        except Http404:
            raise NotFound() from None
