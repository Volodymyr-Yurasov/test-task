from django.contrib import admin
from django.http import HttpResponse
from django.urls import include, path
from django.views.generic import RedirectView

from apps.common.throttles import ThrottledLoginView, ThrottledObtainAuthToken


def healthz(request):
    return HttpResponse('{"status":"ok"}', content_type="application/json")


urlpatterns = [
    path("healthz", healthz),
    path("admin/", admin.site.urls),
    path("api/auth/token/", ThrottledObtainAuthToken.as_view()),
    path("api/", include("config.api_urls")),
    path("api-auth/login/", ThrottledLoginView.as_view(template_name="rest_framework/login.html"), name="login"),
    path("api-auth/", include("rest_framework.urls")),
    path("", RedirectView.as_view(url="/api/", permanent=False)),
]
