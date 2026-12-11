import pytest
from rest_framework.test import APIClient

from apps.payments.models import Payment
from apps.payments.services import OrderNotPayable, start_payment
from apps.sales.holds import create_hold
from apps.sales.models import Order

from .conftest import deliver, make_event

pytestmark = pytest.mark.django_db


@pytest.fixture
def hold(e, seats):
    return create_hold(e.id, "buyer@x.io", [seats[0]], [])


def post_checkout(hold):
    return APIClient().post(f"/api/public/holds/{hold.public_token}/checkout/", {"buyer_email": "buyer@x.io"},
                            format="json")


def test_checkout_returns_payment_url_and_creates_session(hold, fake_psp, settings):
    r = post_checkout(hold)
    assert r.status_code == 201, r.content
    order = Order.objects.get(number=r.data["order_number"])
    payment = Payment.objects.get(order=order)
    assert r.data["payment_url"] == payment.payment_url == f"http://psp.test/pay/{payment.psp_session_id}"
    assert payment.status == Payment.Status.CREATED and payment.amount_cents == order.total_cents
    assert payment.currency == "EUR" and payment.organization_id == order.organization_id
    sent = fake_psp.sessions[payment.psp_session_id]
    assert sent == {"amount_cents": order.total_cents, "currency": "EUR", "reference": order.number,
                    "callback_url": settings.PSP_CALLBACK_URL}


def test_checkout_replay_reuses_the_session(hold, fake_psp):
    first, second = post_checkout(hold), post_checkout(hold)
    assert second.status_code == 201
    assert first.data["payment_url"] == second.data["payment_url"]
    assert len(fake_psp.sessions) == 1 and Payment.objects.count() == 1


def test_psp_down_returns_503_then_replay_succeeds(hold, fake_psp):
    fake_psp.down = True
    r = post_checkout(hold)
    assert r.status_code == 503 and r.data["code"] == "psp_unavailable"
    assert Order.objects.filter(hold=hold, status=Order.Status.PENDING_PAYMENT).count() == 1  # order kept
    assert not Payment.objects.exists()
    fake_psp.down = False
    r = post_checkout(hold)
    assert r.status_code == 201 and r.data["payment_url"].startswith("http://psp.test/pay/")
    assert Order.objects.filter(hold=hold).count() == 1 and Payment.objects.count() == 1


def test_psp_http_error_is_psp_error(hold, fake_psp, monkeypatch):
    import httpx
    from apps.payments import psp_client
    monkeypatch.setattr(psp_client, "_transport", httpx.MockTransport(lambda req: httpx.Response(500)))
    assert post_checkout(hold).status_code == 503


def test_start_payment_refuses_non_pending_order(pending_order):
    Order.objects.filter(pk=pending_order.pk).update(status=Order.Status.PAID)
    pending_order.refresh_from_db()
    with pytest.raises(OrderNotPayable):
        start_payment(pending_order)


def test_new_session_after_failed_payment(pending_order, payment, fake_psp):
    assert deliver(make_event(payment, "failed")).json()["outcome"] == "failed"
    again = start_payment(pending_order)
    assert again.pk != payment.pk and again.status == Payment.Status.CREATED
    assert len(fake_psp.sessions) == 2
    assert start_payment(pending_order).pk == again.pk  # and that one is reused


def test_refund_client_is_idempotent(fake_psp):
    from apps.payments.psp_client import refund
    a = refund("pay_1", 500, "key-1")
    b = refund("pay_1", 500, "key-1")
    assert a == b and a.status == "succeeded"


def test_checkout_replay_after_payment_is_409_and_keeps_one_order(hold):
    r = post_checkout(hold)
    payment = Payment.objects.get(order__number=r.data["order_number"])
    assert deliver(make_event(payment, "succeeded")).json()["outcome"] == "succeeded"
    again = post_checkout(hold)
    # since Task 11 payment converts the hold, so the replay stops at the hold check
    assert again.status_code == 409 and again.data["code"] == "hold_not_active"
    assert Order.objects.filter(hold=hold).count() == 1
