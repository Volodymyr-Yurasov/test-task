import re

from rest_framework import serializers

from apps.catalog.models import Event
from apps.tenancy.fields import TenantPrimaryKeyRelatedField

from .models import PromoCode

CODE_RE = re.compile(r"[A-Z0-9-]{3,32}")
DUPLICATE_CODE = "A promo code with this code already exists."


class PromoCodeSerializer(serializers.ModelSerializer):
    code = serializers.CharField(max_length=40)
    percent_off = serializers.DecimalField(max_digits=5, decimal_places=2, min_value=0, max_value=100,
                                           required=False, allow_null=True)
    amount_off_cents = serializers.IntegerField(min_value=0, required=False, allow_null=True)
    usage_limit = serializers.IntegerField(min_value=1)
    min_order_cents = serializers.IntegerField(min_value=0, required=False)
    events = TenantPrimaryKeyRelatedField(Event, many=True, required=False)

    class Meta:
        model = PromoCode
        fields = ["id", "code", "percent_off", "amount_off_cents", "usage_limit", "used_count", "valid_from",
                  "valid_until", "min_order_cents", "events"]
        read_only_fields = ["id", "used_count"]

    def validate_code(self, value):
        value = value.strip()
        if not CODE_RE.fullmatch(value.upper()) or not value.isascii():
            raise serializers.ValidationError("Use 3-32 characters: letters A-Z, digits and hyphens.")
        request = self.context.get("request")
        org = getattr(request, "organization", None)
        if org is not None:
            qs = PromoCode.objects.for_org(org).filter(code__iexact=value)
            if self.instance is not None:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError(DUPLICATE_CODE)
        return value

    def validate(self, attrs):
        def current(name):
            if name in attrs:
                return attrs[name]
            return getattr(self.instance, name, None)

        if (current("percent_off") is None) == (current("amount_off_cents") is None):
            raise serializers.ValidationError("Set exactly one of percent_off and amount_off_cents.")
        valid_from, valid_until = current("valid_from"), current("valid_until")
        if valid_until is not None and valid_from is not None and valid_until <= valid_from:
            raise serializers.ValidationError({"valid_until": ["Must be after valid_from."]})
        if self.instance is not None and current("usage_limit") < self.instance.used_count:
            raise serializers.ValidationError({"usage_limit": ["Cannot be lower than the times already used."]})
        return attrs
