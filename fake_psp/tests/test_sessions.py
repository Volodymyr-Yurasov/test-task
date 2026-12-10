from tests.helpers import new_session, pay


def test_payment_url_uses_public_base_url(psp):
    client, *_ = psp(public_base_url="http://localhost:18001/")
    session = new_session(client)
    assert session["session_id"].startswith("cs_")
    assert session["payment_url"] == f"http://localhost:18001/pay/{session['session_id']}"

def test_auto_outcome_fires_once(psp):
    client, rec, sleeper, drain = psp(auto_outcome_delay=1.0)
    session = new_session(client, auto_outcome="succeeded")
    drain()
    assert 1.0 in sleeper.delays
    assert [e["type"] for e in rec.events()] == ["payment.succeeded"]
    # The session is now settled: a manual pay attempt is rejected and nothing else is sent.
    assert pay(client, session["session_id"]).status_code == 409
    drain()
    assert len(rec.calls) == 1

def test_healthz(psp):
    client, *_ = psp()
    assert client.get("/healthz").json() == {"status": "ok"}
