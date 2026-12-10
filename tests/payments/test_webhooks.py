import json
import logging
import time

import pytest
from django.conf import settings

from apps.common.models import AuditLog
from apps.payments import signature
from apps.payments.models import Payment, WebhookEvent
from apps.payments.services import apply_webhook
from apps.sales.models import Order
from tests.concurrency import run_concurrently

from .conftest import deliver, make_event, post_raw

pytestmark = pytest.mark.django_db


def paid_audits(order):
    return AuditLog.objects.filter(action="order.paid", entity_id=str(order.pk)).count()


def test_succeeded_marks_order_paid(pending_order, payment, caplog):
    with caplog.at_level(logging.INFO, logger="apps.payments"):
        r = deliver(make_event(payment, "succeeded", payment_id="pay_ok"))
    assert r.status_code == 200 and r.json() == {"outcome": "succeeded"}
    pending_order.refresh_from_db()
    payment.refresh_from_db()
    assert pending_order.status == Order.Status.PAID and pending_order.paid_at is not None
    assert payment.status == Payment.Status.SUCCEEDED and payment.psp_payment_id == "pay_ok"
    assert payment.last_event_at is not None
    assert WebhookEvent.objects.get().outcome == "succeeded"
    assert any(getattr(rec, "outcome", None) == "succeeded" for rec in caplog.records)


def test_duplicate_event_processed_once(pending_order, payment):
    event = make_event(payment, "succeeded")
    outcomes = [deliver(event).json()["outcome"] for _ in range(3)]
    assert outcomes == ["succeeded", "duplicate", "duplicate"]
    assert paid_audits(pending_order) == 1
    assert WebhookEvent.objects.count() == 1


def test_failed_after_succeeded_is_ignored(pending_order, payment):
    now = int(time.time())
    assert deliver(make_event(payment, "succeeded", created=now)).json()["outcome"] == "succeeded"
    # the PSP's reordered stale event: new id, same data, older `created`, delivered later
    r = deliver(make_event(payment, "failed", created=now - 1))
    assert r.status_code == 200 and r.json()["outcome"] == "ignored_stale"
    pending_order.refresh_from_db()
    payment.refresh_from_db()
    assert pending_order.status == Order.Status.PAID
    assert payment.status == Payment.Status.SUCCEEDED
    assert WebhookEvent.objects.filter(outcome="ignored_stale").count() == 1  # stored with its outcome


def test_failed_leaves_order_pending(pending_order, payment):
    assert deliver(make_event(payment, "failed")).json()["outcome"] == "failed"
    pending_order.refresh_from_db()
    payment.refresh_from_db()
    assert pending_order.status == Order.Status.PENDING_PAYMENT
    assert payment.status == Payment.Status.FAILED


def test_succeeded_after_failed_marks_paid(pending_order, payment):
    now = int(time.time())
    assert deliver(make_event(payment, "failed", created=now)).json()["outcome"] == "failed"
    assert deliver(make_event(payment, "succeeded", created=now - 5)).json()["outcome"] == "succeeded"
    pending_order.refresh_from_db()
    assert pending_order.status == Order.Status.PAID


def test_second_succeeded_with_new_id_is_ignored(pending_order, payment):
    assert deliver(make_event(payment, "succeeded")).json()["outcome"] == "succeeded"
    assert deliver(make_event(payment, "succeeded")).json()["outcome"] == "ignored_stale"
    assert paid_audits(pending_order) == 1


def test_amount_mismatch_is_ignored(pending_order, payment):
    r = deliver(make_event(payment, "succeeded", amount_cents=payment.amount_cents - 1))
    assert r.status_code == 200 and r.json()["outcome"] == "ignored_mismatch"
    pending_order.refresh_from_db()
    payment.refresh_from_db()
    assert pending_order.status == Order.Status.PENDING_PAYMENT and payment.status == Payment.Status.CREATED


def test_currency_mismatch_is_ignored(pending_order, payment):
    assert deliver(make_event(payment, "succeeded", currency="USD")).json()["outcome"] == "ignored_mismatch"
    pending_order.refresh_from_db()
    assert pending_order.status == Order.Status.PENDING_PAYMENT


def test_payment_id_mismatch_after_success_is_ignored(pending_order, payment):
    assert deliver(make_event(payment, "succeeded", payment_id="pay_a")).json()["outcome"] == "succeeded"
    assert deliver(make_event(payment, "failed", payment_id="pay_b")).json()["outcome"] == "ignored_mismatch"


def test_payment_id_owned_by_another_payment_is_ignored(pending_order, payment):
    other = Payment.objects.create(organization_id=payment.organization_id, order=pending_order,
                                   psp_session_id="cs_other", payment_url="http://psp.test/pay/cs_other",
                                   amount_cents=payment.amount_cents, currency="EUR",
                                   status=Payment.Status.FAILED, psp_payment_id="pay_taken")
    r = deliver(make_event(payment, "succeeded", payment_id="pay_taken"))
    assert r.status_code == 200 and r.json()["outcome"] == "ignored_mismatch"
    payment.refresh_from_db()
    assert payment.status == Payment.Status.CREATED and payment.psp_payment_id is None
    assert other.pk and WebhookEvent.objects.get().outcome == "ignored_mismatch"


def test_unknown_session_is_acknowledged(db):
    event = {"id": "evt_x", "type": "payment.succeeded", "created": int(time.time()),
             "data": {"session_id": "cs_nope", "payment_id": "pay_x", "amount_cents": 100, "currency": "EUR"}}
    r = deliver(event)
    assert r.status_code == 200 and r.json() == {"outcome": "ignored_unknown_session"}
    assert WebhookEvent.objects.get(psp_event_id="evt_x").outcome == "ignored_unknown_session"


def test_bad_signature_rejected_and_not_stored(pending_order, payment):
    body = json.dumps(make_event(payment)).encode()
    header = signature.sign(body, "wrong-secret", int(time.time()))
    assert post_raw(body, header).status_code == 400
    assert not WebhookEvent.objects.exists()


def test_stale_timestamp_rejected(pending_order, payment):
    assert deliver(make_event(payment), ts=int(time.time()) - 301).status_code == 400
    pending_order.refresh_from_db()
    assert pending_order.status == Order.Status.PENDING_PAYMENT


@pytest.mark.parametrize("header", [None, "", "nonsense", "t=1,v1=abc"])
def test_missing_or_malformed_header_rejected(header, payment):
    assert post_raw(json.dumps(make_event(payment)).encode(), header).status_code == 400
    assert not WebhookEvent.objects.exists()


def test_body_is_verified_as_raw_bytes(pending_order, payment):
    """Re-serialising (e.g. with spaces) would change the bytes; the signature covers the exact body sent."""
    body = json.dumps(make_event(payment), indent=2).encode()
    r = post_raw(body, signature.sign(body, settings.PSP_WEBHOOK_SECRET, int(time.time())))
    assert r.status_code == 200 and r.json()["outcome"] == "succeeded"


@pytest.mark.parametrize("body", [
    b"not json", b"[]", b'{"id":"evt_1"}', b'{"id":"evt_1","type":"payment.succeeded","created":1,"data":{}}',
    b'{"id":"evt_1","type":"payment.refunded","created":1,"data":{"session_id":"cs","payment_id":"p",'
    b'"amount_cents":1,"currency":"EUR"}}',
    b'{"id":"evt_1","type":"payment.succeeded","created":1,"data":{"session_id":"cs","payment_id":"p",'
    b'"amount_cents":"1","currency":"EUR"}}',
    b'{"id":"evt_1","type":"payment.succeeded","created":99999999999999999,"data":{"session_id":"cs",'
    b'"payment_id":"p","amount_cents":1,"currency":"EUR"}}',
    b'{"id":"evt_1","type":"payment.succeeded","created":0,"data":{"session_id":"cs",'
    b'"payment_id":"p","amount_cents":1,"currency":"EUR"}}',
])
def test_signed_but_malformed_event_rejected(body, db):
    r = post_raw(body, signature.sign(body, settings.PSP_WEBHOOK_SECRET, int(time.time())))
    assert r.status_code == 400
    assert not WebhookEvent.objects.exists()


def test_deeply_nested_json_rejected(db):
    body = b"[" * 50000 + b"]" * 50000
    r = post_raw(body, signature.sign(body, settings.PSP_WEBHOOK_SECRET, int(time.time())))
    assert r.status_code == 400
    assert not WebhookEvent.objects.exists()


def _second_session(order, old):
    """Old payment FAILED -> buyer re-checks out -> a new CREATED payment (new PSP session)."""
    from apps.payments.services import start_payment
    new = start_payment(order)
    assert new.pk != old.pk
    return new


def _assert_one_paid_and_flagged(order, flagged):
    order.refresh_from_db()
    flagged.refresh_from_db()
    assert order.status == Order.Status.PAID and paid_audits(order) == 1
    assert flagged.status == Payment.Status.SUCCEEDED and flagged.needs_refund
    assert Payment.objects.filter(order=order, needs_refund=True).count() == 1
    assert AuditLog.objects.filter(action="payment.duplicate_charge", entity_id=str(flagged.pk)).count() == 1


def test_old_session_then_new_session_succeed_is_duplicate_charge(pending_order, payment):
    outcomes = [deliver(make_event(payment, "failed", payment_id="pay_old")).json()["outcome"]]
    new = _second_session(pending_order, payment)
    outcomes.append(deliver(make_event(payment, "succeeded", payment_id="pay_old")).json()["outcome"])
    outcomes.append(deliver(make_event(new, "succeeded", payment_id="pay_new")).json()["outcome"])
    assert outcomes == ["failed", "succeeded", "duplicate_charge"]
    _assert_one_paid_and_flagged(pending_order, new)
    assert not Payment.objects.get(pk=payment.pk).needs_refund


def test_new_session_then_old_session_succeed_is_duplicate_charge(pending_order, payment):
    outcomes = [deliver(make_event(payment, "failed", payment_id="pay_old")).json()["outcome"]]
    new = _second_session(pending_order, payment)
    outcomes.append(deliver(make_event(new, "succeeded", payment_id="pay_new")).json()["outcome"])
    outcomes.append(deliver(make_event(payment, "succeeded", payment_id="pay_old")).json()["outcome"])
    assert outcomes == ["failed", "succeeded", "duplicate_charge"]
    _assert_one_paid_and_flagged(pending_order, payment)


def test_success_on_cancelled_order_is_duplicate_charge(pending_order, payment):
    Order.objects.filter(pk=pending_order.pk).update(status=Order.Status.CANCELLED)
    assert deliver(make_event(payment, "succeeded")).json()["outcome"] == "duplicate_charge"
    payment.refresh_from_db()
    assert payment.status == Payment.Status.SUCCEEDED and payment.needs_refund


def test_get_not_allowed(db):
    from django.test import Client
    assert Client().get("/api/payments/webhooks/psp/").status_code == 405


@pytest.mark.django_db(transaction=True)
def test_concurrent_duplicate_deliveries_pay_once(pending_order, payment):
    event = make_event(payment, "succeeded")
    outcomes = run_concurrently([lambda: apply_webhook(event) for _ in range(3)])
    assert sorted(outcomes) == ["duplicate", "duplicate", "succeeded"]
    pending_order.refresh_from_db()
    assert pending_order.status == Order.Status.PAID
    assert paid_audits(pending_order) == 1
    assert WebhookEvent.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_succeeded_and_stale_failed(pending_order, payment):
    now = int(time.time())
    ok, stale = make_event(payment, "succeeded", created=now), make_event(payment, "failed", created=now - 1)
    run_concurrently([lambda: apply_webhook(ok), lambda: apply_webhook(stale)])
    pending_order.refresh_from_db()
    payment.refresh_from_db()
    # whichever ran first, FAILED -> SUCCEEDED is allowed and SUCCEEDED is terminal: the order ends PAID
    assert pending_order.status == Order.Status.PAID and payment.status == Payment.Status.SUCCEEDED
