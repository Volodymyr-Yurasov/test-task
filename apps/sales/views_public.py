"""Public (no tenant header, no login) hold endpoints. The organization comes from the event; a hold is
identified only by its unguessable `public_token` plus the buyer's email."""
import hmac

from django.conf import settings
from django.db.models import Prefetch
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import VerifiedBuyer, VerifiedBuyerRequired, buyer_email
from apps.catalog.models import Event
from apps.common.auth import ExpiringTokenAuthentication
from apps.common.throttles import HoldThrottle, HoldUserThrottle, OrderThrottle
from apps.payments.services import start_payment

from .checkout import checkout
from .holds import GARequest, create_hold, normalize_email, release_hold
from .models import Hold, HoldItem, Order


class GARequestSerializer(serializers.Serializer):
    section_id = serializers.IntegerField(min_value=1)
    quantity = serializers.IntegerField(min_value=1, max_value=100)


class HoldRequestSerializer(serializers.Serializer):
    buyer_email = serializers.EmailField(max_length=254, required=False)  # required unless buyers log in
    seat_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), required=False, default=list,
                                     max_length=100)
    general_admission = GARequestSerializer(many=True, required=False, default=list, max_length=100)


def serialize_hold(hold: Hold) -> dict:
    """Public representation: token, expiry and line items. No sequential hold/item/event-seat ids."""
    if "items" in getattr(hold, "_prefetched_objects_cache", {}):
        items = list(hold.items.all())
    else:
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


_HOLD_ITEM = inline_serializer("HoldItem", {
    "section_id": serializers.IntegerField(), "seat_id": serializers.IntegerField(allow_null=True),
    "row": serializers.CharField(allow_null=True), "number": serializers.IntegerField(allow_null=True),
    "quantity": serializers.IntegerField(), "unit_price_cents": serializers.IntegerField()}, many=True)
HoldResponseSerializer = inline_serializer("HoldResponse", {
    "token": serializers.UUIDField(), "status": serializers.ChoiceField(choices=Hold.Status.choices),
    "expires_at": serializers.DateTimeField(), "items": _HOLD_ITEM,
    "total_cents": serializers.IntegerField()})
_EMAIL_PARAM = OpenApiParameter("buyer_email", str, description="Buyer email (or send it in a JSON body)")


def _require_email(email: str | None) -> str:
    if not email:
        raise serializers.ValidationError({"buyer_email": ["This field is required."]})
    return email


class _PublicView(APIView):
    """Anonymous by default (no session/CSRF coupling). With `REQUIRE_VERIFIED_BUYER` the token is read and
    `VerifiedBuyerRequired` demands a buyer with a confirmed email."""

    authentication_classes = [ExpiringTokenAuthentication]
    permission_classes = [VerifiedBuyerRequired]
    throttle_classes = [HoldThrottle]

    def get_authenticators(self):
        return super().get_authenticators() if settings.REQUIRE_VERIFIED_BUYER else []


class PublicHoldCreateView(_PublicView):
    throttle_classes = [HoldThrottle, HoldUserThrottle]  # per account only when creating holds

    @extend_schema(request=HoldRequestSerializer, responses={201: HoldResponseSerializer},
                   summary="Hold seats / general admission (10 minutes)")
    def post(self, request, event_id: int):
        ser = HoldRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        email = _require_email(buyer_email(request, d.get("buyer_email")))
        hold = create_hold(event_id, email, d["seat_ids"],
                           [GARequest(**g) for g in d["general_admission"]])
        return Response(serialize_hold(hold), status=status.HTTP_201_CREATED)


class PublicHoldDetailView(_PublicView):
    def _find(self, request, token, *, require_visible: bool) -> Hold:
        body = request.data if isinstance(request.data, dict) else {}
        email = buyer_email(request, request.query_params.get("buyer_email") or body.get("buyer_email"))
        hold = Hold.objects.select_related("event").filter(public_token=token).first()
        if hold is None or not isinstance(email, str):
            raise NotFound()
        if not hmac.compare_digest(hold.buyer_email.encode(), normalize_email(email).encode()):
            raise NotFound()
        if require_visible and hold.event.status not in (Event.Status.ON_SALE, Event.Status.SOLD_OUT):
            raise NotFound()
        return hold

    @extend_schema(parameters=[_EMAIL_PARAM], responses={200: HoldResponseSerializer}, summary="Read a hold")
    def get(self, request, token):
        return Response(serialize_hold(self._find(request, token, require_visible=True)))

    @extend_schema(parameters=[_EMAIL_PARAM], request=None, responses={204: None}, summary="Release a hold")
    def delete(self, request, token):
        # Releasing is allowed whatever the event status (it only frees stock the buyer was holding).
        release_hold(self._find(request, token, require_visible=False))
        return Response(status=status.HTTP_204_NO_CONTENT)


class CheckoutRequestSerializer(serializers.Serializer):
    buyer_email = serializers.EmailField(max_length=254, required=False)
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

    @extend_schema(request=CheckoutRequestSerializer, summary="Turn a hold into an order and get the payment_url",
                   responses={201: inline_serializer("CheckoutResponse", {
                       "order_number": serializers.CharField(), "status": serializers.CharField(),
                       "expires_at": serializers.DateTimeField(allow_null=True),
                       "total_cents": serializers.IntegerField(),
                       "breakdown": serializers.DictField(child=serializers.IntegerField()),
                       "payment_url": serializers.URLField(allow_null=True)})})
    def post(self, request, token):
        ser = CheckoutRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        try:
            email = _require_email(buyer_email(request, ser.validated_data.get("buyer_email")))
            order = checkout(token, email, ser.validated_data["promo_code"] or None)
        except Hold.DoesNotExist:
            raise NotFound() from None
        # after the checkout transaction committed: the PSP call never runs inside it. PspError -> 503
        # `psp_unavailable` (the order stays; a replay of this request retries start_payment).
        payment = start_payment(order)
        return Response(serialize_order(order, payment.payment_url), status=status.HTTP_201_CREATED)


MyHoldSerializer = inline_serializer("MyHold", {
    "token": serializers.UUIDField(), "status": serializers.ChoiceField(choices=Hold.Status.choices),
    "expires_at": serializers.DateTimeField(), "items": _HOLD_ITEM, "total_cents": serializers.IntegerField(), "event_id": serializers.IntegerField(), "event_name": serializers.CharField(),
    "event_starts_at": serializers.DateTimeField()}, many=True)


class MyHoldsView(APIView):
    """`GET /api/public/holds/`: the logged-in verified buyer's holds, newest first (max 50). Active, unexpired
    holds only; `?all=1` also lists expired, released and converted ones. Always needs a buyer login."""
    authentication_classes = [ExpiringTokenAuthentication]
    permission_classes = [VerifiedBuyer]
    throttle_classes = [HoldThrottle]

    @extend_schema(parameters=[OpenApiParameter("all", bool, description="Include finished holds")],
                   responses={200: MyHoldSerializer}, summary="My holds")
    def get(self, request):
        qs = (Hold.objects.filter(buyer_email=normalize_email(request.user.email))
              .select_related("event")
              .prefetch_related(Prefetch("items", HoldItem.objects.select_related("event_seat__seat").order_by("id")))
              .order_by("-created_at", "-id"))
        if request.query_params.get("all") not in ("1", "true", "True"):
            qs = qs.filter(status=Hold.Status.ACTIVE, expires_at__gt=timezone.now())
        return Response([{**serialize_hold(h), "event_id": h.event_id, "event_name": h.event.name,
                          "event_starts_at": h.event.starts_at} for h in qs[:50]])
