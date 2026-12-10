"""Concurrency on one event loop: requests interleave at every await."""

import asyncio

from tests.helpers import CALLBACK, build_app, paid_payment, run_async


def test_concurrent_pay_settles_once():
    app, rec = build_app()

    async def scenario(client):
        session = (await client.post("/sessions", json={
            "amount_cents": 500, "currency": "EUR", "reference": "r", "callback_url": CALLBACK,
        })).json()
        outcomes = ["succeeded", "failed"] * 10
        responses = await asyncio.gather(*(
            client.get(f"/pay/{session['session_id']}", params={"outcome": o}) for o in outcomes
        ))
        return [r.status_code for r in responses]

    codes = run_async(app, scenario)
    assert sorted(codes) == [200] + [409] * 19
    assert len(rec.calls) == 1
    assert len(app.state.psp.payments) == 1

def test_concurrent_refunds_never_exceed_paid_amount():
    app, rec = build_app()

    async def scenario(client):
        payment_id = await paid_payment(client, rec, app, amount=10_000)
        responses = await asyncio.gather(*(
            client.post("/refunds", json={"payment_id": payment_id, "amount_cents": 3_000, "idempotency_key": f"k{i}"})
            for i in range(10)
        ))
        return payment_id, [r.status_code for r in responses]

    payment_id, codes = run_async(app, scenario)
    assert codes.count(200) == 3 and codes.count(409) == 7
    payment = app.state.psp.payments[payment_id]
    assert payment.refunded_cents == 9_000 == 3_000 * codes.count(200)

def test_concurrent_same_idempotency_key_creates_one_refund():
    app, rec = build_app()

    async def scenario(client):
        payment_id = await paid_payment(client, rec, app)
        responses = await asyncio.gather(*(
            client.post("/refunds", json={"payment_id": payment_id, "amount_cents": 100, "idempotency_key": "same"})
            for _ in range(10)
        ))
        return payment_id, responses

    payment_id, responses = run_async(app, scenario)
    assert {r.status_code for r in responses} == {200}
    assert len({r.json()["refund_id"] for r in responses}) == 1
    assert app.state.psp.payments[payment_id].refunded_cents == 100
