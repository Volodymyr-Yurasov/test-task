from rest_framework import serializers

from apps.payments.models import Payment
from apps.sales.models import Order, OrderItem

from .models import EventCancellationJob, Refund

_BREAKDOWN = ["net_cents", "fee_cents", "vat_ticket_cents", "vat_fee_cents"]


class RefundSerializer(serializers.ModelSerializer):
    items = serializers.SerializerMethodField()
    created_by = serializers.SlugRelatedField(slug_field="username", read_only=True)

    class Meta:
        model = Refund
        fields = ["id", "order", "payment", "amount_cents", *_BREAKDOWN, "include_fee", "reason", "status",
                  "psp_refund_id", "error", "items", "created_by", "created_at"]
        read_only_fields = fields

    def get_items(self, refund) -> list[int]:
        return [ri.order_item_id for ri in refund.items.all()]


class RefundRequestSerializer(serializers.Serializer):
    item_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), required=False, allow_empty=False,
                                     max_length=500)

    def validate_item_ids(self, value):
        if len(set(value)) != len(value):
            raise serializers.ValidationError("Item ids must be unique.")
        return value


class OrderItemSerializer(serializers.ModelSerializer):
    seat = serializers.SerializerMethodField()

    class Meta:
        model = OrderItem
        fields = ["id", "section", "seat", "status", "unit_price_cents", "discount_cents", *_BREAKDOWN,
                  "total_cents"]
        read_only_fields = fields

    def get_seat(self, item) -> dict | None:
        if not item.event_seat_id:
            return None
        seat = item.event_seat.seat
        return {"id": seat.id, "row": seat.row, "number": seat.number}


class PaymentSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = Payment
        fields = ["id", "status", "amount_cents", "currency", "needs_refund", "psp_payment_id", "created_at"]
        read_only_fields = fields


class OrderListSerializer(serializers.ModelSerializer):
    class Meta:
        model = Order
        fields = ["id", "number", "event", "buyer_email", "status", "channel", "payment_method", "total_cents",
                  "cancel_reason", "created_at", "paid_at"]
        read_only_fields = fields


class OrderDetailSerializer(OrderListSerializer):
    items = OrderItemSerializer(many=True, read_only=True)
    payments = PaymentSummarySerializer(many=True, read_only=True)
    refunds = RefundSerializer(many=True, read_only=True)

    class Meta(OrderListSerializer.Meta):
        fields = [*OrderListSerializer.Meta.fields, "gross_cents", "discount_cents", *_BREAKDOWN, "promo",
                  "items", "payments", "refunds"]
        read_only_fields = fields


class EventCancellationJobSerializer(serializers.ModelSerializer):
    class Meta:
        model = EventCancellationJob
        fields = ["status", "total", "processed", "failed", "started_at", "finished_at"]
        read_only_fields = fields
