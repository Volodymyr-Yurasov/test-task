"""Fake payment service provider for TicketHub.

HTTP contract:
- POST /sessions {amount_cents, currency, reference, callback_url, auto_outcome?} -> 201 {session_id, payment_url}
- GET  /pay/{session_id}            -> HTML page with "Pay" / "Fail" links
- GET  /pay/{session_id}?outcome=…  -> settles the session and schedules the webhook (409 if already settled)
- POST /refunds {payment_id, amount_cents, idempotency_key} -> {refund_id, status: "succeeded", ...}
- GET  /healthz

Webhooks: POST callback_url, raw JSON body, header
`X-PSP-Signature: t=<unix>,v1=<hex HMAC_SHA256(secret, f"{t}.{raw_body}")>`.
Misbehaviour (duplicates, delays, reordering) is driven by env rates; see app.config.Settings.

State is in process memory: restarting the container loses every session, payment and refund.
"""
