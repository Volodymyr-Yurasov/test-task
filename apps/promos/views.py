from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import viewsets
from rest_framework.exceptions import ValidationError

from apps.tenancy.permissions import TenantViewMixin

from .models import PromoCode
from .services import _taken
from .serializers import DUPLICATE_CODE, PromoCodeSerializer


class PromoCodeViewSet(TenantViewMixin, viewsets.ModelViewSet):
    tenant_model = PromoCode
    required_action = "manage_promos"
    serializer_class = PromoCodeSerializer

    def get_queryset(self):
        return super().get_queryset().prefetch_related("events")

    def _save(self, serializer, **kwargs):
        try:
            with transaction.atomic():
                if serializer.instance is not None:
                    self._check_limit(serializer)
                serializer.save(**kwargs)
        except IntegrityError as exc:
            if "uniq_promo_org_code_ci" not in str(exc):
                raise
            raise ValidationError({"code": [DUPLICATE_CODE]}) from None

    def _check_limit(self, serializer):
        """Under the promo row lock: the limit may not drop below used + live reservations."""
        limit = serializer.validated_data.get("usage_limit")
        promo = PromoCode.objects.select_for_update().get(pk=serializer.instance.pk)
        if limit is not None and limit < _taken(promo, timezone.now()):
            raise ValidationError({"usage_limit": ["Cannot be lower than uses plus active reservations."]})

    def perform_create(self, serializer):
        self._save(serializer, organization=self.request.organization)

    def perform_update(self, serializer):
        self._save(serializer)
