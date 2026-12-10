from django.contrib import admin
from django.http import HttpResponse
from django.urls import include, path
from django.views.generic import RedirectView
from rest_framework.authtoken.views import obtain_auth_token


def healthz(request):
    return HttpResponse('{"status":"ok"}', content_type="application/json")


urlpatterns = [
    path("healthz", healthz),
    path("admin/", admin.site.urls),
    path("api/auth/token/", obtain_auth_token),
    path("api/", include("config.api_urls")),
    path("api-auth/", include("rest_framework.urls")),
    path("", RedirectView.as_view(url="/api/", permanent=False)),
]
