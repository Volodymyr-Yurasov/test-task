import itertools
import json
import time

import pytest
from django.conf import settings
from django.test import Client

from apps.payments import signature
from apps.payments.models import Payment
from apps.payments.services import start_payment
from apps.sales.checkout import checkout
from apps.sales.holds import create_hold
from tests.sales.conftest import *  # noqa: F401,F403  (venue, seated, e, seats, ...)

WEBHOOK_URL = "/api/payments/webhooks/psp/"
_event_ids = itertools.count(1)


@pytest.fixture
def pending_order(e, seats):
    """A PENDING_PAYMENT order (one 5000 seat) with a CREATED Payment on the fake PSP."""
    hold = create_hold(e.id, "buyer@x.io", [seats[0]], [])
    order = checkout(hold.public_token, "buyer@x.io", None)
    start_payment(order)
    return order


@pytest.fixture
def payment(pending_order) -> Payment:
    return Payment.objects.get(order=pending_order)


def make_event(payment: Payment, type_: str = "succeeded", *, event_id: str | None = None, created: int | None = None,
               payment_id: str = "pay_1", **data_overrides) -> dict:
    data = {"session_id": payment.psp_session_id, "payment_id": payment_id,
            "amount_cents": payment.amount_cents, "currency": payment.currency, **data_overrides}
    return {"id": event_id or f"evt_{next(_event_ids)}", "type": f"payment.{type_}",
            "created": created if created is not None else int(time.time()), "data": data}


def post_raw(body: bytes, header: str | None):
    extra = {"HTTP_X_PSP_SIGNATURE": header} if header is not None else {}
    return Client().post(WEBHOOK_URL, data=body, content_type="application/json", **extra)


def deliver(event: dict, *, ts: int | None = None, secret: str | None = None):
    """POST the event exactly like the PSP: compact JSON, signed over the raw bytes."""
    body = json.dumps(event, separators=(",", ":")).encode()
    header = signature.sign(body, secret or settings.PSP_WEBHOOK_SECRET, ts if ts is not None else int(time.time()))
    return post_raw(body, header)
