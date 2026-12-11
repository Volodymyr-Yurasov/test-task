"""Per-IP rate limits. Rates come from settings (env) and counters live in the Redis cache, so they are
shared by every worker. Rates are read at call time so tests can override `DEFAULT_THROTTLE_RATES`."""
from django.contrib.auth.views import LoginView
from django.http import HttpResponse
from rest_framework.authtoken.views import ObtainAuthToken
from rest_framework.settings import api_settings
from rest_framework.throttling import SimpleRateThrottle


class _ScopeThrottle(SimpleRateThrottle):
    scope = ""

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


class ThrottledObtainAuthToken(ObtainAuthToken):
    """`POST /api/auth/token/` with a brute-force limit."""

    throttle_classes = [AuthThrottle]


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
