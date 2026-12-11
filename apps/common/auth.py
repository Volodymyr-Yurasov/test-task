"""Token authentication with an expiry (kept free of view imports: DRF settings import it while loading)."""
from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from rest_framework.authentication import TokenAuthentication
from rest_framework.exceptions import AuthenticationFailed


def token_is_expired(token) -> bool:
    return token.created < timezone.now() - timedelta(days=settings.TOKEN_TTL_DAYS)


class ExpiringTokenAuthentication(TokenAuthentication):
    """A token older than `TOKEN_TTL_DAYS` is deleted and rejected (401 `token_expired`); log in again for a new one."""

    def authenticate_credentials(self, key):
        user, token = super().authenticate_credentials(key)
        if token_is_expired(token):
            token.delete()
            raise AuthenticationFailed("Token expired.", code="token_expired")
        return user, token
