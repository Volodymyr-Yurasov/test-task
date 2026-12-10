from rest_framework import serializers


class TenantPrimaryKeyRelatedField(serializers.PrimaryKeyRelatedField):
    """PK field whose queryset is restricted to the requesting organization."""

    def __init__(self, model, **kwargs):
        self.model = model
        super().__init__(queryset=model.objects.none(), **kwargs)

    def get_queryset(self):
        request = self.context.get("request")
        org = getattr(request, "organization", None)
        if org is None:  # e.g. schema generation
            return self.model.objects.none()
        return self.model.objects.for_org(org)
