from django.db.models import Prefetch
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from apps.sales.holds import normalize_email
from apps.sales.models import Order, OrderItem
from apps.tenancy.permissions import TenantViewMixin

from . import services
from .models import Refund
from .serializers import OrderDetailSerializer, OrderListSerializer, RefundRequestSerializer, RefundSerializer


class OrderViewSet(TenantViewMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Back-office orders: list/detail (`reports`), refunds (`refund`). Tenant-scoped (foreign ids are 404)."""

    tenant_model = Order
    required_action = {"list": "reports", "retrieve": "reports", "refunds": "refund"}

    def get_serializer_class(self):
        if self.action == "list":
            return OrderListSerializer
        if self.action == "refunds":
            return RefundRequestSerializer
        return OrderDetailSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        if self.action == "list":
            params = self.request.query_params
            if value := params.get("status"):
                qs = qs.filter(status=value)
            if (value := params.get("event")) and value.isdigit():
                qs = qs.filter(event_id=int(value))
            elif value:
                qs = qs.none()
            if value := params.get("buyer_email"):
                qs = qs.filter(buyer_email=normalize_email(value))
            return qs.order_by("-created_at", "-id")
        if self.action == "retrieve":
            return qs.prefetch_related(
                Prefetch("items", queryset=OrderItem.objects.select_related("event_seat__seat").order_by("id")),
                "payments",
                Prefetch("refunds", queryset=Refund.objects.select_related("created_by").prefetch_related("items")),
            )
        return qs

    @action(detail=True, methods=["post"], url_path="refunds")
    def refunds(self, request, pk=None):
        """Body `{item_ids?: [..]}`; no item_ids = refund every sold item. Optional `Idempotency-Key` header:
        the same key on the same order returns the original refund."""
        order = self.get_object()
        body = RefundRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        client_key = request.headers.get("Idempotency-Key", "").strip()
        if len(client_key) > 80:
            raise ValidationError({"Idempotency-Key": ["At most 80 characters."]})
        key = f"api:{order.pk}:{client_key}" if client_key else None
        refund = services.refund_items(order, body.validated_data.get("item_ids"), request.user,
                                       Refund.Reason.CUSTOMER, idempotency_key=key)
        refund = Refund.objects.select_related("created_by").prefetch_related("items").get(pk=refund.pk)
        return Response(RefundSerializer(refund).data, status=status.HTTP_201_CREATED)
