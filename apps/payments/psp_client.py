"""Thin HTTP client for the PSP (contract: docs/PROJECT_CONTEXT.md "Fake PSP HTTP contract")."""
from dataclasses import dataclass

import httpx
from django.conf import settings

TIMEOUT = 5.0
TRANSIENT_4XX = {408, 429}  # request timeout / rate limited: worth retrying
_transport: httpx.BaseTransport | None = None  # tests inject an httpx.MockTransport (tests/fake_psp.py)


class PspError(Exception):
    """The PSP was unreachable, timed out, or answered with an error or an unexpected body (worth retrying)."""


class PspRejected(PspError):
    """The PSP answered 4xx other than 408/429 (e.g. 409 over-refund, 404 unknown payment): retrying the same
    request cannot help."""

    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class PspSession:
    session_id: str
    payment_url: str


@dataclass(frozen=True)
class PspRefund:
    refund_id: str
    status: str


def _post(path: str, payload: dict) -> dict:
    try:
        with httpx.Client(base_url=settings.PSP_BASE_URL, timeout=TIMEOUT, transport=_transport) as client:
            response = client.post(path, json=payload)
            if 400 <= response.status_code < 500 and response.status_code not in TRANSIENT_4XX:
                raise PspRejected(f"PSP {path} rejected the request: {response.status_code} {response.text[:200]}",
                                  response.status_code)
            response.raise_for_status()
            data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise PspError(f"PSP {path} failed: {exc!r}") from exc
    if not isinstance(data, dict):
        raise PspError(f"PSP {path}: unexpected body")
    return data


def _str_fields(data: dict, *names: str) -> list[str]:
    values = [data.get(n) for n in names]
    if not all(isinstance(v, str) and v for v in values):
        raise PspError(f"PSP response is missing {names}")
    return values


def create_session(amount_cents: int, reference: str, callback_url: str, currency: str | None = None) -> PspSession:
    data = _post("/sessions", {"amount_cents": amount_cents, "currency": currency or settings.PAYMENT_CURRENCY,
                               "reference": reference, "callback_url": callback_url})
    return PspSession(*_str_fields(data, "session_id", "payment_url"))


def refund(psp_payment_id: str, amount_cents: int, idempotency_key: str) -> PspRefund:
    data = _post("/refunds", {"payment_id": psp_payment_id, "amount_cents": amount_cents,
                              "idempotency_key": idempotency_key})
    return PspRefund(*_str_fields(data, "refund_id", "status"))
