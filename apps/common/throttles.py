"""Per-IP rate limits. Rates come from settings (env) and counters live in the Redis cache, so they are
shared by every worker. Rates are read at call time so tests can override `DEFAULT_THROTTLE_RATES`."""
import time

from django.contrib.auth.views import LoginView
from django.db import transaction
from django.http import HttpResponse
from rest_framework.authtoken.models import Token
from rest_framework.authtoken.views import ObtainAuthToken
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.throttling import SimpleRateThrottle

from .auth import token_is_expired


class _ScopeThrottle(SimpleRateThrottle):
    scope = ""

    def timer(self):  # looked up at call time (a `timer = time.time` class attribute leaks a frozen clock)
        return time.time()

    def get_rate(self):
        return api_settings.DEFAULT_THROTTLE_RATES.get(self.scope)  # None disables the limit

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class HoldThrottle(_ScopeThrottle):
    scope = "holds"


class OrderThrottle(_ScopeThrottle):
    scope = "orders"


class AuthThrottle(_ScopeThrottle):
    scope = "auth"


class ExportThrottle(_ScopeThrottle):
    """CSV export requests: per authenticated user (falls back to the client IP)."""

    scope = "exports"

    def get_cache_key(self, request, view):
        user = getattr(request, "user", None)
        ident = f"user-{user.pk}" if user is not None and user.is_authenticated else self.get_ident(request)
        return self.cache_format % {"scope": self.scope, "ident": ident}


class RegisterThrottle(_ScopeThrottle):
    scope = "register"


class VerifyThrottle(_ScopeThrottle):
    scope = "verify"


class ResendIpThrottle(_ScopeThrottle):
    scope = "resend_ip"


class ResendEmailThrottle(_ScopeThrottle):
    """Confirmation resend: per (normalized) email in the body, so one mailbox cannot be flooded from many IPs."""

    scope = "resend"

    def get_cache_key(self, request, view):
        email = request.data.get("email") if isinstance(request.data, dict) else None
        if not isinstance(email, str) or not email.strip():
            return None
        return self.cache_format % {"scope": self.scope, "ident": email.strip().lower()}


class HoldUserThrottle(_ScopeThrottle):
    """Holds per logged-in account (anonymous requests are only counted by the per-IP `HoldThrottle`)."""

    scope = "holds_user"

    def get_cache_key(self, request, view):
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return None
        return self.cache_format % {"scope": self.scope, "ident": f"user-{user.pk}"}


class ThrottledObtainAuthToken(ObtainAuthToken):
    """`POST /api/auth/token/` with a brute-force limit. An expired token is replaced (new key, new `created`)."""

    throttle_classes = [AuthThrottle]

    def post(self, request, *args, **kwargs):
        serializer = self.serializer_class(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        user = serializer.validated_data["user"]
        with transaction.atomic():  # the user row lock serializes parallel logins (Token.user is one-to-one)
            type(user).objects.select_for_update().get(pk=user.pk)
            token = Token.objects.filter(user=user).first()
            if token is not None and token_is_expired(token):
                token.delete()
                token = None
            if token is None:
                token = Token.objects.create(user=user)
        return Response({"token": token.key})


class ThrottledLoginView(LoginView):
    """`/api-auth/login/` (browsable API login); only POST attempts are counted."""

    def post(self, request, *args, **kwargs):
        if not AuthThrottle().allow_request(request, self):
            return HttpResponse("Too many login attempts. Try again later.", status=429, content_type="text/plain")
        return super().post(request, *args, **kwargs)


def throttled_admin_login(request, *args, **kwargs):
    """`/admin/login/` with the same per-IP limit as the API login; only POST attempts are counted."""
    from django.contrib import admin

    if request.method == "POST" and not AuthThrottle().allow_request(request, None):
        return HttpResponse("Too many login attempts. Try again later.", status=429, content_type="text/plain")
    return admin.site.login(request, *args, **kwargs)
