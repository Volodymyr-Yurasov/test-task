from rest_framework import serializers

from apps.sales.models import Order, OrderItem
from apps.sales.views_public import GARequestSerializer

from .models import CashierShift
from .services import PAYMENT_METHODS


class CashierShiftSerializer(serializers.ModelSerializer):
    cashier_username = serializers.CharField(source="cashier.username", read_only=True)

    class Meta:
        model = CashierShift
        fields = ["id", "cashier", "cashier_username", "opened_at", "closed_at"]
        read_only_fields = fields


class SaleRequestSerializer(serializers.Serializer):
    event_id = serializers.IntegerField(min_value=1)
    seat_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), required=False, default=list,
                                     max_length=100)
    general_admission = GARequestSerializer(many=True, required=False, default=list, max_length=100)
    payment_method = serializers.ChoiceField(choices=[str(m) for m in PAYMENT_METHODS])
    buyer_email = serializers.EmailField(max_length=254, required=False, allow_blank=True, default="")


class SaleItemSerializer(serializers.ModelSerializer):
    seat_id = serializers.IntegerField(source="event_seat.seat_id", read_only=True, default=None)

    class Meta:
        model = OrderItem
        fields = ["id", "section", "seat_id", "status", "unit_price_cents", "total_cents"]
        read_only_fields = fields


class SaleSerializer(serializers.ModelSerializer):
    items = SaleItemSerializer(many=True, read_only=True)

    class Meta:
        model = Order
        fields = ["id", "number", "status", "channel", "payment_method", "event", "shift", "cashier", "buyer_email",
                  "paid_at", "gross_cents", "net_cents", "fee_cents", "vat_ticket_cents", "vat_fee_cents",
                  "total_cents", "items"]
        read_only_fields = fields
