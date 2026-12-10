from tests.helpers import new_session, pay


def test_pay_page_without_outcome_offers_links(psp):
    client, rec, _, drain = psp()
    session = new_session(client)
    page = client.get(f"/pay/{session['session_id']}")
    assert page.status_code == 200
    assert "text/html" in page.headers["content-type"]
    assert "?outcome=succeeded" in page.text and "?outcome=failed" in page.text
    drain()
    assert rec.calls == []

def test_unknown_session_is_404(psp):
    client, *_ = psp()
    assert client.get("/pay/cs_nope").status_code == 404
    assert pay(client, "cs_nope").status_code == 404

def test_pay_twice_is_409_and_sends_no_second_webhook(psp):
    client, rec, _, drain = psp()
    session = new_session(client)
    assert pay(client, session["session_id"], "failed").status_code == 200
    assert pay(client, session["session_id"], "succeeded").status_code == 409
    drain()
    assert [e["type"] for e in rec.events()] == ["payment.failed"]
