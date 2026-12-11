from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.response import Response

from apps.catalog.models import Event
from apps.sales.holds import GARequest
from apps.sales.models import Order
from apps.tenancy.models import Role
from apps.tenancy.permissions import TenantViewMixin

from . import services
from .models import CashierShift
from .serializers import CashierShiftSerializer, SaleRequestSerializer, SaleSerializer


class CashierShiftViewSet(TenantViewMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin,
                          viewsets.GenericViewSet):
    """`/api/boxoffice/shifts/` (`box_office_sale`): POST opens the caller's shift; `<id>/close/`, `<id>/report/`.
    A box_office member sees only their own shifts (others are 404); owners and managers see every shift."""

    tenant_model = CashierShift
    required_action = "box_office_sale"
    serializer_class = CashierShiftSerializer

    def get_queryset(self):
        qs = super().get_queryset().select_related("cashier")
        if self.request.membership.role == Role.BOX_OFFICE:
            qs = qs.filter(cashier=self.request.user)
        return qs.order_by("-opened_at", "-id")

    def create(self, request):
        shift = services.open_shift(request.organization, request.user)
        return Response(self.get_serializer(shift).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"])
    def close(self, request, pk=None):
        shift = services.close_shift(self.get_object(), request.user)
        return Response({**self.get_serializer(shift).data, "report": services.shift_report(shift)})

    @action(detail=True, methods=["get"])
    def report(self, request, pk=None):
        return Response(services.shift_report(self.get_object()))


class SaleViewSet(TenantViewMixin, viewsets.GenericViewSet):
    """`POST /api/boxoffice/sales/` (`box_office_sale`): sell on the caller's open shift (409 `shift_not_open`
    without one). Body `{event_id, seat_ids?, general_admission?, payment_method: cash|card_terminal,
    buyer_email?}` -> 201 PAID order. Unknown or foreign event -> 404."""

    tenant_model = Order
    required_action = "box_office_sale"
    serializer_class = SaleRequestSerializer

    def create(self, request):
        body = SaleRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        shift = services.open_shift_of(request.organization, request.user)
        try:
            order = services.sell(shift, data["event_id"], data["seat_ids"],
                                  [GARequest(g["section_id"], g["quantity"]) for g in data["general_admission"]],
                                  data["payment_method"], data["buyer_email"])
        except Event.DoesNotExist:
            raise NotFound() from None
        order = Order.objects.prefetch_related("items__event_seat").get(pk=order.pk)
        return Response(SaleSerializer(order).data, status=status.HTTP_201_CREATED)
