"""Webhook events: building, misbehaviour (duplicate / delay / reorder) and delivery with retries."""

from __future__ import annotations

import json
import time

from app.log import log_event
from app.schemas import Outcome
from app.signing import new_id, sign
from app.state import PSP, Session


def _encode(event: dict) -> bytes:
    return json.dumps(event, separators=(",", ":")).encode()


async def dispatch(psp: PSP, session: Session, outcome: Outcome) -> None:
    """Build the event and deliver it, applying the configured misbehaviour.

    Copies and the stale event go out sequentially from this one task.
    """
    s, rng = psp.settings, psp.rng
    now = int(time.time())
    data = {
        "session_id": session.session_id,
        "payment_id": session.payment_id,
        "amount_cents": session.amount_cents,
        "currency": session.currency,
    }
    event = {"id": new_id("evt"), "type": f"payment.{outcome}", "created": now, "data": data}
    copies = rng.randint(2, 3) if rng.random() < s.duplicate_rate else 1
    if rng.random() < s.delay_rate:
        log_event("webhook_delayed", event_id=event["id"], seconds=s.delay_seconds)
        await psp.sleep(s.delay_seconds)
    body = _encode(event)
    for _ in range(copies):
        await deliver(psp, session.callback_url, event["id"], body)
    if outcome == "succeeded" and rng.random() < s.reorder_rate:
        stale = {"id": new_id("evt"), "type": "payment.failed", "created": now - 1, "data": data}
        log_event("webhook_reorder", event_id=stale["id"], original_event_id=event["id"])
        await deliver(psp, session.callback_url, stale["id"], _encode(stale))


async def deliver(psp: PSP, url: str, event_id: str, body: bytes) -> bool:
    """POST one event; retry on non-2xx or connection error, once per entry in retry_delays."""
    delays = psp.settings.retry_delays
    for attempt in range(1, len(delays) + 2):
        headers = {
            "Content-Type": "application/json",
            "X-PSP-Signature": sign(psp.settings.webhook_secret, int(time.time()), body),
        }
        try:
            status = await psp.post(url, body, headers)
            error = None
        except Exception as exc:  # connection refused, timeout, ...
            status, error = None, repr(exc)
        ok = status is not None and 200 <= status < 300
        log_event("webhook_attempt", event_id=event_id, url=url, attempt=attempt, status=status, error=error, ok=ok)
        if ok:
            return True
        if attempt <= len(delays):
            await psp.sleep(delays[attempt - 1])
    log_event("webhook_gave_up", event_id=event_id, url=url, attempts=len(delays) + 1)
    return False
