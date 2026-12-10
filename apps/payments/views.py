"""PSP webhook endpoint: plain Django view (no auth, CSRF-exempt, no throttle) so it sees the RAW body bytes."""
import json
import logging
import time

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .services import InvalidEvent, apply_webhook
from .signature import SignatureError, verify

logger = logging.getLogger("apps.payments")


@csrf_exempt
@require_POST
def psp_webhook(request):
    # 1. verify over the exact bytes received, BEFORE parsing JSON
    try:
        verify(request.headers.get("X-PSP-Signature", ""), request.body, settings.PSP_WEBHOOK_SECRET,
               now=int(time.time()))
    except SignatureError as exc:
        logger.warning("psp_webhook_rejected", extra={"reason": str(exc)})
        return JsonResponse({"detail": "Invalid signature."}, status=400)
    # 2. parse + apply; duplicates and ignored events still get 2xx (non-2xx makes the PSP retry)
    try:
        event = json.loads(request.body)
        outcome = apply_webhook(event)
    except (ValueError, RecursionError, InvalidEvent) as exc:  # JSONDecodeError is a ValueError; deep nesting
        logger.warning("psp_webhook_rejected", extra={"reason": f"malformed event: {exc}"})
        return JsonResponse({"detail": "Malformed event."}, status=400)
    logger.info("psp_webhook", extra={"event_id": event["id"], "event_type": event["type"],
                                      "session_id": event["data"]["session_id"], "outcome": outcome})
    return JsonResponse({"outcome": outcome})
