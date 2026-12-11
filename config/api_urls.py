"""The single API router. Every app's viewsets are registered here (mounted once at /api/)."""
from django.urls import include, path
from rest_framework.permissions import AllowAny
from rest_framework.routers import APIRootView, DefaultRouter

from apps.boxoffice.views import CashierShiftViewSet, SaleViewSet
from apps.catalog.views import EventViewSet, PriceTierViewSet, SectionViewSet, VenueViewSet
from apps.payments.views import psp_webhook
from apps.promos.views import PromoCodeViewSet
from apps.refunds.views import EventCancellationView, OrderViewSet
from apps.sales.views_public import MyHoldsView, PublicCheckoutView, PublicHoldCreateView, PublicHoldDetailView
from apps.tenancy.views import MembershipViewSet


class PublicAPIRootView(APIRootView):
    """Only lists URLs; every endpoint behind it still enforces auth and tenancy."""

    permission_classes = [AllowAny]


class TicketHubRouter(DefaultRouter):
    APIRootView = PublicAPIRootView


router = TicketHubRouter()
router.register("members", MembershipViewSet, basename="member")
router.register("venues", VenueViewSet, basename="venue")
router.register(r"venues/(?P<venue_pk>[^/.]+)/sections", SectionViewSet, basename="venue-section")
router.register("promo-codes", PromoCodeViewSet, basename="promo-code")
router.register("events", EventViewSet, basename="event")
router.register("orders", OrderViewSet, basename="order")
router.register("boxoffice/shifts", CashierShiftViewSet, basename="boxoffice-shift")
router.register("boxoffice/sales", SaleViewSet, basename="boxoffice-sale")
router.register(r"events/(?P<event_pk>[^/.]+)/price-tiers", PriceTierViewSet, basename="event-price-tier")

urlpatterns = router.urls + [
    path("events/<int:event_pk>/cancellation/", EventCancellationView.as_view(), name="event-cancellation"),
    path("reports/", include("apps.reports.urls")),
    path("public/auth/", include("apps.accounts.urls")),
    # Public (anonymous, no X-Organization): the organization is derived from the event / hold.
    path("public/events/<int:event_id>/holds/", PublicHoldCreateView.as_view(), name="public-event-holds"),
    path("public/holds/", MyHoldsView.as_view(), name="public-my-holds"),
    path("public/holds/<uuid:token>/", PublicHoldDetailView.as_view(), name="public-hold"),
    path("public/holds/<uuid:token>/checkout/", PublicCheckoutView.as_view(), name="public-hold-checkout"),
    # PSP -> us (no auth, CSRF-exempt; authenticated by the HMAC signature)
    path("payments/webhooks/psp/", psp_webhook, name="psp-webhook"),
]
