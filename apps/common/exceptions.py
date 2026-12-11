from django.db.models import ProtectedError, RestrictedError
from rest_framework import status
from rest_framework.exceptions import APIException, NotFound
from rest_framework.response import Response
from rest_framework.views import exception_handler, set_rollback


class Conflict(APIException):
    """Base for domain errors that map to HTTP 409 (state conflicts)."""

    status_code = status.HTTP_409_CONFLICT
    default_code = "conflict"
    default_detail = "Conflict."


def _domain_error_map():
    """Plain-exception domain errors -> (HTTP status, machine code). Imported lazily (apps import this module)."""
    from apps.boxoffice.exceptions import ShiftAlreadyOpen, ShiftNotOpen
    from apps.catalog.services import NoPriceTier
    from apps.payments.psp_client import PspError
    from apps.payments.services import OrderNotPayable
    from apps.refunds.services import (InvalidRefundRequest, ItemNotRefundable, OrderNotRefundable,
                                       RefundExceedsPayment, RefundLimitExceeded)
    from apps.sales.exceptions import (EventNotOnSale, EventNotVisible, HoldContention, HoldLimitExceeded, HoldNotActive,
                                       InvalidHoldRequest)

    return {
        EventNotVisible: (status.HTTP_404_NOT_FOUND, None),
        InvalidHoldRequest: (status.HTTP_400_BAD_REQUEST, "invalid_hold_request"),
        EventNotOnSale: (status.HTTP_409_CONFLICT, "event_not_on_sale"),
        HoldLimitExceeded: (status.HTTP_409_CONFLICT, "hold_limit_exceeded"),
        HoldContention: (status.HTTP_409_CONFLICT, "hold_contention"),
        NoPriceTier: (status.HTTP_409_CONFLICT, "no_price_tier"),
        HoldNotActive: (status.HTTP_409_CONFLICT, "hold_not_active"),
        OrderNotPayable: (status.HTTP_409_CONFLICT, "order_not_payable"),
        PspError: (status.HTTP_503_SERVICE_UNAVAILABLE, "psp_unavailable"),
        InvalidRefundRequest: (status.HTTP_400_BAD_REQUEST, "invalid_refund_request"),
        ItemNotRefundable: (status.HTTP_409_CONFLICT, "item_not_refundable"),
        OrderNotRefundable: (status.HTTP_409_CONFLICT, "order_not_refundable"),
        RefundExceedsPayment: (status.HTTP_409_CONFLICT, "refund_exceeds_payment"),
        RefundLimitExceeded: (status.HTTP_403_FORBIDDEN, "refund_limit_exceeded"),
        ShiftNotOpen: (status.HTTP_409_CONFLICT, "shift_not_open"),
        ShiftAlreadyOpen: (status.HTTP_409_CONFLICT, "shift_already_open"),
    }


def api_exception_handler(exc, context):
    """DRF handler: adds the mapping of non-DRF errors to HTTP codes (single place)."""
    from apps.accounts.permissions import EmailNotVerified
    from apps.promos.services import PromoRejected

    if isinstance(exc, PromoRejected):  # one code per reason: promo_not_found, promo_exhausted, ...
        return Response({"detail": f"Promo code rejected: {exc.reason.replace('_', ' ')}.",
                         "code": f"promo_{exc.reason}"}, status=status.HTTP_409_CONFLICT)
    for cls, (code_status, code) in _domain_error_map().items():
        if isinstance(exc, cls):
            if code is None:  # 404: same body as DRF's NotFound, nothing to tell apart
                return Response({"detail": NotFound.default_detail}, status=code_status)
            return Response({"detail": str(exc) or code.replace("_", " ").capitalize() + ".", "code": code},
                            status=code_status)
    if isinstance(exc, (ProtectedError, RestrictedError)):
        set_rollback()
        return Response({"detail": "Object is referenced by other records and cannot be deleted."},
                        status=status.HTTP_409_CONFLICT)
    response = exception_handler(exc, context)
    if response is not None and isinstance(exc, EmailNotVerified):
        response.data = {"detail": str(exc.detail), "code": "email_not_verified"}
    return response
