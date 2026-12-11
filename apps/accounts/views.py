from django.core.exceptions import ValidationError as DjangoValidationError
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.auth import ExpiringTokenAuthentication
from apps.common.throttles import RegisterThrottle, ResendEmailThrottle, ResendIpThrottle, VerifyThrottle

from . import services
from .serializers import EmailSerializer, RegisterSerializer

_STATE = inline_serializer("BuyerState", {"email": serializers.EmailField(), "verified": serializers.BooleanField()})


class _Anonymous(APIView):
    authentication_classes: list = []
    permission_classes = [AllowAny]


class RegisterView(_Anonymous):
    throttle_classes = [RegisterThrottle]

    @extend_schema(request=RegisterSerializer, responses={201: _STATE}, summary="Sign up as a buyer")
    def post(self, request):
        ser = RegisterSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        try:
            services.register_buyer(ser.validated_data["email"], ser.validated_data["password"])
        except DjangoValidationError as exc:
            raise ValidationError({"password": list(exc.messages)}) from None
        return Response({"email": services.normalize_email(ser.validated_data["email"]), "verified": False},
                        status=status.HTTP_201_CREATED)


class VerifyView(_Anonymous):
    throttle_classes = [VerifyThrottle]

    @extend_schema(responses={200: inline_serializer("Verified", {"verified": serializers.BooleanField()})},
                   summary="Confirm the email from the link")
    def get(self, request, token):
        try:
            services.verify_token(token)
        except services.InvalidVerifyLink:
            raise ValidationError({"detail": "The link is invalid or expired."}, code="invalid_link") from None
        return Response({"verified": True})


class ResendView(_Anonymous):
    throttle_classes = [ResendEmailThrottle, ResendIpThrottle]

    @extend_schema(request=EmailSerializer, responses={202: None}, summary="Send the confirmation link again")
    def post(self, request):
        ser = EmailSerializer(data=request.data)
        if ser.is_valid():  # always 202: never reveal whether the email is registered
            services.resend_verification(ser.validated_data["email"])
        return Response(status=status.HTTP_202_ACCEPTED)


class MeView(APIView):
    authentication_classes = [ExpiringTokenAuthentication]
    permission_classes = [IsAuthenticated]

    @extend_schema(responses={200: _STATE}, summary="Current buyer")
    def get(self, request):
        return Response({"email": request.user.email, "verified": services.is_verified_buyer(request.user)})
