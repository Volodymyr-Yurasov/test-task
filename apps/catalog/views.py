from typing import TYPE_CHECKING

from django.db import IntegrityError, transaction
from django.db.models import Count
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response

from apps.tenancy.models import TenantModel
from apps.tenancy.permissions import TenantViewMixin

from . import services
from .models import Event, PriceTier, Section, Venue
from .serializers import EventSerializer, PriceTierSerializer, SectionSerializer, VenueSerializer

if TYPE_CHECKING:
    from rest_framework.generics import GenericAPIView as _ViewBase
else:
    _ViewBase = object

_CRUD = {a: "manage_catalog" for a in ("list", "retrieve", "create", "update", "partial_update", "destroy")}


class VenueViewSet(TenantViewMixin, viewsets.ModelViewSet):
    tenant_model = Venue
    required_action = "manage_catalog"
    serializer_class = VenueSerializer

    def perform_create(self, serializer):
        serializer.save(organization=self.request.organization)


class _ParentScopedMixin(_ViewBase):
    """Resolves the parent object from the URL within the request's organization (404 otherwise)."""

    parent_model: type[TenantModel]
    parent_kwarg = ""

    def get_parent(self):
        if not hasattr(self, "_parent"):
            try:
                self._parent = self.parent_model.objects.for_org(self.request.organization).get(
                    pk=self.kwargs[self.parent_kwarg])
            except (self.parent_model.DoesNotExist, ValueError):
                raise NotFound() from None
        return self._parent


class SectionViewSet(
    TenantViewMixin, _ParentScopedMixin,
    mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin,
    mixins.UpdateModelMixin, viewsets.GenericViewSet,
):
    tenant_model = Section
    required_action = "manage_catalog"
    serializer_class = SectionSerializer
    parent_model = Venue
    parent_kwarg = "venue_pk"
    http_method_names = ["get", "post", "patch", "put", "head", "options"]

    def get_queryset(self):
        return super().get_queryset().filter(venue=self.get_parent()).annotate(seat_count=Count("seats"))

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        if hasattr(self.request, "organization"):
            ctx["venue"] = self.get_parent()
        return ctx

    def perform_update(self, serializer):
        try:
            with transaction.atomic():
                serializer.save()
        except IntegrityError:  # lost a rename race on (venue, name)
            raise ValidationError({"name": [services.DUPLICATE_SECTION_NAME]}) from None

    def create(self, request, *args, **kwargs):
        venue = self.get_parent()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        section = services.create_section(
            venue, name=d["name"], kind=d["kind"], capacity=d.get("capacity"), rows=d.get("rows", []))
        section = self.get_queryset().get(pk=section.pk)  # re-read with seat_count annotation
        return Response(self.get_serializer(section).data, status=status.HTTP_201_CREATED)


class EventViewSet(TenantViewMixin, viewsets.ModelViewSet):
    tenant_model = Event
    serializer_class = EventSerializer
    required_action = {
        **_CRUD, "publish": "publish_event", "start_sales": "publish_event",
        "finish": "publish_event", "cancel": "publish_event",
    }

    def perform_create(self, serializer):
        serializer.save(organization=self.request.organization)

    def perform_destroy(self, instance):
        services.delete_event(instance, actor=self.request.user)

    def _transition(self, request, to):
        event = services.transition_event(self.get_object(), to, request.user)
        return Response(self.get_serializer(event).data)

    @extend_schema(request=None)
    @action(detail=True, methods=["post"])
    def publish(self, request, pk=None):
        return self._transition(request, Event.Status.PUBLISHED)

    @extend_schema(request=None)
    @action(detail=True, methods=["post"], url_path="start-sales")
    def start_sales(self, request, pk=None):
        return self._transition(request, Event.Status.ON_SALE)

    @extend_schema(request=None)
    @action(detail=True, methods=["post"])
    def finish(self, request, pk=None):
        return self._transition(request, Event.Status.FINISHED)

    @extend_schema(request=None)
    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        return self._transition(request, Event.Status.CANCELLED)


class PriceTierViewSet(TenantViewMixin, _ParentScopedMixin, viewsets.ModelViewSet):
    tenant_model = PriceTier
    required_action = "manage_catalog"
    serializer_class = PriceTierSerializer
    parent_model = Event
    parent_kwarg = "event_pk"

    def get_queryset(self):
        return super().get_queryset().filter(event=self.get_parent()).select_related("event", "section")

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        if getattr(self, "request", None) is not None and hasattr(self.request, "organization"):
            ctx["event"] = self.get_parent()
        return ctx

    def create(self, request, *args, **kwargs):
        event = self.get_parent()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        tier = services.create_price_tier(event, actor=request.user, **serializer.validated_data)
        return Response(self.get_serializer(tier).data, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        tier = self.get_object()
        serializer = self.get_serializer(tier, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        tier = services.update_price_tier(tier, dict(serializer.validated_data), actor=request.user)
        return Response(self.get_serializer(tier).data)

    def perform_destroy(self, instance):
        services.delete_price_tier(instance, actor=self.request.user)
