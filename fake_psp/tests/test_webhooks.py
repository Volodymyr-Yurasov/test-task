import json

import httpx

from app import webhooks
from tests.helpers import CALLBACK, new_session, pay, verify


def test_signature_verifies_with_shared_secret(psp):
    client, rec, _, drain = psp()
    session = new_session(client)
    assert pay(client, session["session_id"]).status_code == 200
    drain()

    [(url, body, headers)] = rec.calls
    assert url == CALLBACK
    assert headers["Content-Type"] == "application/json"
    assert verify(headers, body)
    assert not verify(headers, body, secret="wrong")
    assert not verify(headers, body + b" ")
    event = json.loads(body)
    assert event["id"].startswith("evt_")
    assert event["type"] == "payment.succeeded"
    assert isinstance(event["created"], int)
    data = event["data"]
    assert data["session_id"] == session["session_id"]
    assert data["payment_id"].startswith("pay_")
    assert (data["amount_cents"], data["currency"]) == (12345, "EUR")

def test_duplicated_event_keeps_same_id(psp):
    client, rec, _, drain = psp(duplicate_rate=1.0)
    session = new_session(client)
    pay(client, session["session_id"])
    drain()

    assert all(verify(headers, body) for _, body, headers in rec.calls)
    events = rec.events()
    assert 2 <= len(events) <= 3
    assert len({e["id"] for e in events}) == 1
    assert len({json.dumps(e, sort_keys=True) for e in events}) == 1

def test_reorder_sends_failed_with_new_id_and_older_created(psp):
    client, rec, _, drain = psp(reorder_rate=1.0)
    pay(client, new_session(client)["session_id"])
    drain()
    succeeded, failed = rec.events()  # delivery order: the stale failed event arrives last
    assert (succeeded["type"], failed["type"]) == ("payment.succeeded", "payment.failed")
    assert failed["id"] != succeeded["id"]
    assert failed["created"] < succeeded["created"]
    assert failed["data"] == succeeded["data"]

def test_delay_rate_waits_delay_seconds_before_delivery(psp):
    client, rec, sleeper, drain = psp(delay_rate=1.0, delay_seconds=30.0)
    pay(client, new_session(client)["session_id"])
    drain()
    assert 30.0 in sleeper.delays
    assert len(rec.calls) == 1

def test_delivery_retries_with_backoff_then_stops_after_five(psp):
    client, rec, sleeper, drain = psp(statuses=[500] * 10)
    pay(client, new_session(client)["session_id"])
    drain()
    assert len(rec.calls) == 6  # first attempt + 5 retries
    assert sleeper.delays == [0.5, 1.0, 2.0, 4.0, 8.0]
    assert len({json.loads(body)["id"] for _, body, _ in rec.calls}) == 1

def test_delivery_retries_on_connection_error_until_2xx(psp):
    client, rec, sleeper, drain = psp(statuses=[httpx.ConnectError("down"), 503, 204])
    pay(client, new_session(client)["session_id"])
    drain()
    assert len(rec.calls) == 3
    assert sleeper.delays == [0.5, 1.0]

def test_task_failure_is_logged(psp, caplog, monkeypatch):
    client, _, _, drain = psp()

    async def broken(*_):
        raise RuntimeError("boom")

    monkeypatch.setattr(webhooks, "deliver", broken)
    with caplog.at_level("INFO", logger="fake_psp"):
        session = new_session(client)
        pay(client, session["session_id"])
        drain()
    [record] = [r for r in caplog.records if r.getMessage() == "task_failed"]
    assert record.fields["session_id"] == session["session_id"]
    assert record.fields["payment_id"].startswith("pay_")
