from django.db.models import ProtectedError
from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.response import Response
from rest_framework.views import exception_handler


class Conflict(APIException):
    """Base for domain errors that map to HTTP 409 (state conflicts)."""

    status_code = status.HTTP_409_CONFLICT
    default_code = "conflict"
    default_detail = "Conflict."


def api_exception_handler(exc, context):
    """DRF handler: adds the mapping of non-DRF errors to HTTP codes (single place)."""
    if isinstance(exc, ProtectedError):
        return Response({"detail": "Object is referenced by other records and cannot be deleted."},
                        status=status.HTTP_409_CONFLICT)
    return exception_handler(exc, context)
