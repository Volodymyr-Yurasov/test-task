"""The single API router. Every app's viewsets are registered here (mounted once at /api/)."""
from rest_framework.permissions import AllowAny
from rest_framework.routers import APIRootView, DefaultRouter

from apps.catalog.views import EventViewSet, PriceTierViewSet, SectionViewSet, VenueViewSet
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
router.register("events", EventViewSet, basename="event")
router.register(r"events/(?P<event_pk>[^/.]+)/price-tiers", PriceTierViewSet, basename="event-price-tier")

urlpatterns = router.urls
