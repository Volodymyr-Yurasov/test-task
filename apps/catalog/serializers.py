from rest_framework import serializers

from apps.tenancy.fields import TenantPrimaryKeyRelatedField

from . import services
from .models import Event, PriceTier, Section, Venue


class VenueSerializer(serializers.ModelSerializer):
    class Meta:
        model = Venue
        fields = ["id", "name"]
        read_only_fields = ["id"]


class RowSerializer(serializers.Serializer):
    row = serializers.CharField(max_length=20)
    seats = serializers.IntegerField(min_value=1, max_value=5000)


class SectionSerializer(serializers.ModelSerializer):
    rows = RowSerializer(many=True, write_only=True, required=False)
    seat_count = serializers.IntegerField(read_only=True, default=0)  # annotated by the view queryset

    class Meta:
        model = Section
        fields = ["id", "name", "kind", "capacity", "rows", "seat_count"]
        read_only_fields = ["id"]

    def _check_unique_name(self, name):
        venue = self.context.get("venue")
        if venue is None or name is None:
            return
        qs = Section.objects.filter(venue=venue, name=name)
        if self.instance is not None:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError({"name": [services.DUPLICATE_SECTION_NAME]})

    def validate(self, attrs):
        self._check_unique_name(attrs.get("name"))
        if self.instance is not None:  # kind/capacity/rows are fixed at creation (seats already exist)
            for f in ("kind", "capacity", "rows"):
                attrs.pop(f, None)
            return attrs
        kind, capacity, rows = attrs.get("kind"), attrs.get("capacity"), attrs.get("rows")
        if kind == Section.Kind.SEATED:
            if not rows:
                raise serializers.ValidationError({"rows": ["A seated section needs at least one row."]})
            if capacity is not None:
                raise serializers.ValidationError({"capacity": ["A seated section must not set capacity."]})
            names = [r["row"] for r in rows]
            if len(set(names)) != len(names):
                raise serializers.ValidationError({"rows": ["Row names must be unique."]})
            if sum(r["seats"] for r in rows) > services.MAX_SEATS_PER_SECTION:
                raise serializers.ValidationError({"rows": ["Too many seats in one section."]})
        else:
            if not capacity or capacity <= 0:
                raise serializers.ValidationError({"capacity": ["A general section needs a positive capacity."]})
            if rows:
                raise serializers.ValidationError({"rows": ["A general section must not define rows."]})
        return attrs


class EventSerializer(serializers.ModelSerializer):
    venue = TenantPrimaryKeyRelatedField(Venue)

    class Meta:
        model = Event
        fields = ["id", "venue", "name", "starts_at", "status"]
        read_only_fields = ["id", "status"]

    def validate(self, attrs):
        if self.instance is not None:
            attrs.pop("venue", None)  # venue is fixed once the event exists
        return attrs


class PriceTierSerializer(serializers.ModelSerializer):
    section = TenantPrimaryKeyRelatedField(Section)
    price_cents = serializers.IntegerField(min_value=0)

    class Meta:
        model = PriceTier
        fields = ["id", "section", "price_cents", "valid_from", "valid_until"]
        read_only_fields = ["id"]

    def validate(self, attrs):
        event = self.context["event"]
        section = attrs.get("section") or (self.instance.section if self.instance else None)
        if section is not None and section.venue_id != event.venue_id:
            raise serializers.ValidationError({"section": ["Section does not belong to the event's venue."]})
        start = attrs.get("valid_from") or (self.instance.valid_from if self.instance else None)
        until = attrs["valid_until"] if "valid_until" in attrs else (self.instance.valid_until if self.instance else None)
        if start is not None and until is not None and until <= start:
            raise serializers.ValidationError({"valid_until": ["Must be after valid_from."]})
        return attrs
