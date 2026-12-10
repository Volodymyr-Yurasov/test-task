from django.contrib.auth import get_user_model
from rest_framework import serializers

from .models import Membership, Role

from .services import CANNOT_ADD  # one message for "no such user" / "already a member" / lost race


class MembershipSerializer(serializers.ModelSerializer):
    # Create only: the user is looked up by exact (case-insensitive) email, never by id.
    email = serializers.EmailField(write_only=True, required=False)
    user = serializers.IntegerField(source="user_id", read_only=True)
    user_email = serializers.EmailField(source="user.email", read_only=True)
    username = serializers.CharField(source="user.username", read_only=True)
    role = serializers.ChoiceField(choices=Role.choices)

    class Meta:
        model = Membership
        fields = ["id", "email", "user", "user_email", "username", "role", "created_at"]
        read_only_fields = ["id", "created_at"]

    def validate(self, attrs):
        if self.instance is not None:
            attrs.pop("email", None)  # user is immutable after creation
            return attrs
        email = attrs.pop("email", None)
        if not email:
            raise serializers.ValidationError({"email": ["This field is required."]})
        if "role" not in attrs:
            raise serializers.ValidationError({"role": ["This field is required."]})
        users = list(get_user_model().objects.filter(email__iexact=email)[:2])
        org = self.context["request"].organization
        if len(users) != 1 or Membership.objects.for_org(org).filter(user=users[0]).exists():
            raise serializers.ValidationError({"email": [CANNOT_ADD]})
        attrs["user"] = users[0]
        return attrs
