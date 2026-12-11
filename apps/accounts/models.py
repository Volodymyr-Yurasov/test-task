from django.conf import settings
from django.db import models


class BuyerProfile(models.Model):
    """Marks a User as a public buyer (no org membership). `email_verified_at` is set by the confirmation link."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="buyer_profile")
    email_verified_at = models.DateTimeField(null=True, blank=True)
