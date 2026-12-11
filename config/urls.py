from django.contrib import admin
from django.http import HttpResponse
from django.urls import include, path
from django.views.generic import RedirectView
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from apps.common.auth_views import LogoutView
from apps.common.throttles import ThrottledLoginView, ThrottledObtainAuthToken, throttled_admin_login


def healthz(request):
    return HttpResponse('{"status":"ok"}', content_type="application/json")


urlpatterns = [
    path("healthz", healthz),
    path("admin/login/", throttled_admin_login),
    path("admin/", admin.site.urls),
    path("api/auth/token/", ThrottledObtainAuthToken.as_view()),
    path("api/auth/logout/", LogoutView.as_view()),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="docs"),
    path("api/", include("config.api_urls")),
    path("api-auth/login/", ThrottledLoginView.as_view(template_name="rest_framework/login.html"), name="login"),
    path("api-auth/", include("rest_framework.urls")),
    path("", RedirectView.as_view(url="/api/", permanent=False)),
]
