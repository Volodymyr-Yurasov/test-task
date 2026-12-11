from rest_framework import mixins, status, viewsets
from rest_framework.response import Response

from . import services
from .models import Membership
from .permissions import TenantViewMixin
from .serializers import MembershipSerializer


class MembershipViewSet(
    TenantViewMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    tenant_model = Membership
    required_action = "manage_members"
    serializer_class = MembershipSerializer
    http_method_names = ["get", "post", "patch", "put", "delete", "head", "options"]

    def get_queryset(self):
        return super().get_queryset().select_related("user")

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        membership = services.add_member(
            request.organization,
            user=serializer.validated_data["user"],
            role=serializer.validated_data["role"],
            actor=request.user,
        )
        # Only what the caller supplied (email, role) plus our own row: no user id / username echoed.
        data = {"id": membership.id, "user_email": membership.user.email, "role": membership.role,
                "created_at": self.get_serializer(membership).data["created_at"]}
        return Response(data, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        membership = self.get_object()
        # `user` is immutable after creation; organization is never writable.
        serializer = self.get_serializer(membership, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        role = serializer.validated_data.get("role", membership.role)
        membership = services.change_role(membership, role, actor=request.user)
        return Response(self.get_serializer(membership).data)

    def perform_destroy(self, instance):
        services.remove_member(instance, actor=self.request.user)
