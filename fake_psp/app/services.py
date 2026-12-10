"""Domain operations on the PSP state. Errors are ServiceError(status_code, detail); routers map them."""

from __future__ import annotations

from app import webhooks
from app.log import log_event
from app.schemas import Outcome, RefundIn, SessionIn
from app.signing import new_id
from app.state import PSP, Payment, Session


class ServiceError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code, self.detail = status_code, detail


async def create_session(psp: PSP, body: SessionIn) -> Session:
    session = Session(new_id("cs"), body.amount_cents, body.currency.upper(), body.reference, body.callback_url)
    async with psp.lock:
        psp.sessions[session.session_id] = session
    log_event("session_created", session_id=session.session_id, reference=body.reference, auto=body.auto_outcome)
    if body.auto_outcome:
        psp.spawn(auto_settle(psp, session.session_id, body.auto_outcome), session_id=session.session_id)
    return session


async def settle(psp: PSP, session_id: str, outcome: Outcome) -> Session | None:
    """Settle a pending session and schedule its webhook. None if it is already settled."""
    async with psp.lock:
        session = psp.sessions[session_id]
        if session.status != "pending":
            return None
        session.status = outcome
        session.payment_id = new_id("pay")
        psp.payments[session.payment_id] = Payment(
            session.payment_id, session.session_id, session.amount_cents, session.currency, outcome
        )
    log_event("session_settled", session_id=session_id, payment_id=session.payment_id, outcome=outcome)
    psp.spawn(webhooks.dispatch(psp, session, outcome), session_id=session_id, payment_id=session.payment_id)
    return session


async def auto_settle(psp: PSP, session_id: str, outcome: Outcome) -> None:
    await psp.sleep(psp.settings.auto_outcome_delay)
    await settle(psp, session_id, outcome)


async def create_refund(psp: PSP, body: RefundIn) -> dict:
    async with psp.lock:
        if body.idempotency_key in psp.refunds:  # replay: original response, whatever the new body says
            return psp.refunds[body.idempotency_key]
        payment = psp.payments.get(body.payment_id)
        if payment is None:
            raise ServiceError(404, "Unknown payment")
        if payment.status != "succeeded":
            raise ServiceError(409, "Payment did not succeed")
        if payment.refunded_cents + body.amount_cents > payment.amount_cents:
            raise ServiceError(409, "Refund exceeds the remaining paid amount")
        payment.refunded_cents += body.amount_cents
        result = {
            "refund_id": new_id("re"),
            "status": "succeeded",
            "payment_id": payment.payment_id,
            "amount_cents": body.amount_cents,
        }
        psp.refunds[body.idempotency_key] = result
    log_event("refund_created", refund_id=result["refund_id"], payment_id=payment.payment_id, amount=body.amount_cents)
    return result
