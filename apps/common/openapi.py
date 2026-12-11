"""OpenAPI additions that drf-spectacular cannot derive: the PSP webhook is a plain Django view (it must read
the raw request body for the HMAC check), so it is documented here."""

WEBHOOK_PATH = "/api/payments/webhooks/psp/"


def add_webhook_path(result, generator, request, public):
    result["paths"][WEBHOOK_PATH] = {"post": {
        "operationId": "payments_webhooks_psp_create",
        "summary": "PSP webhook (payment.succeeded / payment.failed)",
        "description": (
            "Called by the payment provider, not by API clients. No session or token: the request is authenticated "
            "by the `X-PSP-Signature: t=<unix>,v1=<hex HMAC-SHA256(secret, '<t>.' + raw body)>` header, checked over "
            "the raw bytes within a 300 s tolerance. Events are deduplicated by `id`; duplicates, stale and "
            "out-of-order events still return 200 so the PSP stops retrying."),
        "tags": ["payments"],
        "security": [{}],
        "parameters": [{"in": "header", "name": "X-PSP-Signature", "required": True, "schema": {"type": "string"}}],
        "requestBody": {"required": True, "content": {"application/json": {"schema": {
            "type": "object", "required": ["id", "type", "created", "data"],
            "properties": {
                "id": {"type": "string", "example": "evt_123"},
                "type": {"type": "string", "enum": ["payment.succeeded", "payment.failed"]},
                "created": {"type": "integer", "description": "Event time (unix seconds)"},
                "data": {"type": "object", "required": ["session_id", "payment_id", "amount_cents", "currency"],
                         "properties": {"session_id": {"type": "string"}, "payment_id": {"type": "string"},
                                        "amount_cents": {"type": "integer"}, "currency": {"type": "string"}}},
            }}}}},
        "responses": {
            "200": {"description": "Processed or ignored", "content": {"application/json": {"schema": {
                "type": "object", "properties": {"outcome": {"type": "string", "enum": [
                    "succeeded", "failed", "duplicate", "ignored_stale", "ignored_mismatch", "late_refunded",
                    "duplicate_charge"]}}}}}},
            "400": {"description": "Bad, missing or stale signature, or a malformed event (nothing stored)"},
        },
    }}
    return result
