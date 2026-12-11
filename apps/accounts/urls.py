from django.urls import path

from .views import MeView, RegisterView, ResendView, VerifyView

urlpatterns = [
    path("register/", RegisterView.as_view(), name="buyer-register"),
    path("verify/<str:token>/", VerifyView.as_view(), name="buyer-verify"),
    path("resend-verification/", ResendView.as_view(), name="buyer-resend"),
    path("me/", MeView.as_view(), name="buyer-me"),
]
