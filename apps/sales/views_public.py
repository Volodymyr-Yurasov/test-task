"""Public (no tenant header, no login) hold endpoints. The organization comes from the event; a hold is
identified only by its unguessable `public_token` plus the buyer's email."""
import hmac

from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.catalog.models import Event
from apps.common.throttles import HoldThrottle, OrderThrottle
from apps.payments.services import start_payment

from .checkout import checkout
from .holds import GARequest, create_hold, normalize_email, release_hold
from .models import Hold, Order


class GARequestSerializer(serializers.Serializer):
    section_id = serializers.IntegerField(min_value=1)
    quantity = serializers.IntegerField(min_value=1, max_value=100)


class HoldRequestSerializer(serializers.Serializer):
    buyer_email = serializers.EmailField(max_length=254)
    seat_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), required=False, default=list,
                                     max_length=100)
    general_admission = GARequestSerializer(many=True, required=False, default=list, max_length=100)


def serialize_hold(hold: Hold) -> dict:
    """Public representation: token, expiry and line items. No sequential hold/item/event-seat ids."""
    items = hold.items.select_related("event_seat__seat").order_by("id")
    effective = hold.status
    if effective == Hold.Status.ACTIVE and hold.expires_at <= timezone.now():
        effective = Hold.Status.EXPIRED
    return {
        "token": str(hold.public_token),
        "status": effective,
        "expires_at": hold.expires_at,
        "items": [{
            "section_id": i.section_id,
            "seat_id": i.event_seat.seat_id if i.event_seat_id else None,
            "row": i.event_seat.seat.row if i.event_seat_id else None,
            "number": i.event_seat.seat.number if i.event_seat_id else None,
            "quantity": i.quantity,
            "unit_price_cents": i.unit_price_cents,
        } for i in items],
        "total_cents": sum(i.quantity * i.unit_price_cents for i in items),
    }


class _PublicView(APIView):
    authentication_classes: list = []  # anonymous: no session/CSRF coupling
    permission_classes = [AllowAny]
    throttle_classes = [HoldThrottle]


class PublicHoldCreateView(_PublicView):
    def post(self, request, event_id: int):
        ser = HoldRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        try:
            hold = create_hold(event_id, d["buyer_email"], d["seat_ids"],
                               [GARequest(**g) for g in d["general_admission"]])
        except Event.DoesNotExist:
            raise NotFound() from None
        return Response(serialize_hold(hold), status=status.HTTP_201_CREATED)


class PublicHoldDetailView(_PublicView):
    def _find(self, request, token, *, require_visible: bool) -> Hold:
        body = request.data if isinstance(request.data, dict) else {}
        email = request.query_params.get("buyer_email") or body.get("buyer_email")
        hold = Hold.objects.select_related("event").filter(public_token=token).first()
        if hold is None or not isinstance(email, str):
            raise NotFound()
        if not hmac.compare_digest(hold.buyer_email.encode(), normalize_email(email).encode()):
            raise NotFound()
        if require_visible and hold.event.status not in (Event.Status.ON_SALE, Event.Status.SOLD_OUT):
            raise NotFound()
        return hold

    def get(self, request, token):
        return Response(serialize_hold(self._find(request, token, require_visible=True)))

    def delete(self, request, token):
        # Releasing is allowed whatever the event status (it only frees stock the buyer was holding).
        release_hold(self._find(request, token, require_visible=False))
        return Response(status=status.HTTP_204_NO_CONTENT)


class CheckoutRequestSerializer(serializers.Serializer):
    buyer_email = serializers.EmailField(max_length=254)
    promo_code = serializers.CharField(max_length=32, required=False, allow_blank=True, allow_null=True,
                                       default=None)


def serialize_order(order: Order, payment_url: str | None = None) -> dict:
    return {
        "order_number": order.number,
        "status": order.status,
        "expires_at": order.expires_at,
        "total_cents": order.total_cents,
        "breakdown": {f: getattr(order, f) for f in (
            "gross_cents", "discount_cents", "net_cents", "fee_cents", "vat_ticket_cents", "vat_fee_cents",
            "total_cents")},
        "payment_url": payment_url,
    }


class PublicCheckoutView(_PublicView):
    throttle_classes = [OrderThrottle]

    def post(self, request, token):
        ser = CheckoutRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        try:
            order = checkout(token, ser.validated_data["buyer_email"], ser.validated_data["promo_code"] or None)
        except Hold.DoesNotExist:
            raise NotFound() from None
        # after the checkout transaction committed: the PSP call never runs inside it. PspError -> 503
        # `psp_unavailable` (the order stays; a replay of this request retries start_payment).
        payment = start_payment(order)
        return Response(serialize_order(order, payment.payment_url), status=status.HTTP_201_CREATED)
