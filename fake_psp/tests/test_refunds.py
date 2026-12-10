import pytest

from tests.helpers import CALLBACK, new_session, pay


def test_refund_idempotency_key_returns_same_refund(psp):
    client, rec, _, drain = psp()
    pay(client, new_session(client)["session_id"])
    drain()
    payment_id = rec.events()[0]["data"]["payment_id"]

    body = {"payment_id": payment_id, "amount_cents": 1000, "idempotency_key": "k-1"}
    first = client.post("/refunds", json=body)
    second = client.post("/refunds", json=body)
    # Same key with a different amount still returns the original refund (documented).
    third = client.post("/refunds", json={**body, "amount_cents": 2000})
    assert first.status_code == second.status_code == third.status_code == 200
    assert first.json()["refund_id"].startswith("re_")
    assert first.json() == second.json() == third.json()
    assert first.json()["status"] == "succeeded"
    assert first.json()["amount_cents"] == 1000

def test_over_refund_is_409(psp):
    client, rec, _, drain = psp()
    pay(client, new_session(client)["session_id"])
    drain()
    payment_id = rec.events()[0]["data"]["payment_id"]
    ok = client.post("/refunds", json={"payment_id": payment_id, "amount_cents": 12000, "idempotency_key": "a"})
    assert ok.status_code == 200
    over = client.post("/refunds", json={"payment_id": payment_id, "amount_cents": 346, "idempotency_key": "b"})
    assert over.status_code == 409
    rest = client.post("/refunds", json={"payment_id": payment_id, "amount_cents": 345, "idempotency_key": "c"})
    assert rest.status_code == 200

def test_refund_unknown_or_failed_payment(psp):
    client, rec, _, drain = psp()
    body = {"payment_id": "pay_nope", "amount_cents": 1, "idempotency_key": "x"}
    assert client.post("/refunds", json=body).status_code == 404
    pay(client, new_session(client)["session_id"], "failed")
    drain()
    failed_payment = rec.events()[0]["data"]["payment_id"]
    assert client.post("/refunds", json={**body, "payment_id": failed_payment}).status_code == 409

@pytest.mark.parametrize("amount", [0, -5, 1.5, "100", True])
def test_amount_must_be_positive_int(psp, amount):
    client, *_ = psp()
    response = client.post(
        "/sessions",
        json={"amount_cents": amount, "currency": "EUR", "reference": "r", "callback_url": CALLBACK},
    )
    assert response.status_code == 422
    refund = client.post("/refunds", json={"payment_id": "pay_x", "amount_cents": amount, "idempotency_key": "k"})
    assert refund.status_code == 422
