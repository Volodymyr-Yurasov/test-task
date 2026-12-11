import re
import uuid

import pytest
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from apps.accounts.models import BuyerProfile

REG = "/api/public/auth/register/"
RESEND = "/api/public/auth/resend-verification/"
pytestmark = pytest.mark.django_db(transaction=True)  # on_commit mails

PW = "correct-horse-42"


def _ip():
    return {"REMOTE_ADDR": f"10.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}"}


def _rates(settings, **rates):
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK, "DEFAULT_THROTTLE_RATES": rates}


def _link(mail):
    return re.search(r"http\S+/api/public/auth/verify/\S+?/", mail.body).group(0)


def test_register_creates_unverified_buyer_and_sends_link(client, mailoutbox, settings):
    r = client.post(REG, {"email": "Bob@X.io", "password": PW}, content_type="application/json")
    assert r.status_code == 201 and r.json() == {"email": "bob@x.io", "verified": False}
    u = get_user_model().objects.get(username="bob@x.io")
    assert u.email == "bob@x.io" and u.has_usable_password()
    assert BuyerProfile.objects.get(user=u).email_verified_at is None
    assert len(mailoutbox) == 1 and mailoutbox[0].to == ["bob@x.io"]
    assert settings.PUBLIC_BASE_URL + "/api/public/auth/verify/" in mailoutbox[0].body


def test_register_duplicate_email_same_201_no_second_user(client, mailoutbox):
    first = client.post(REG, {"email": "bob@x.io", "password": PW}, content_type="application/json")
    second = client.post(REG, {"email": " BOB@x.io ", "password": "another-pass-77"}, content_type="application/json")
    assert second.status_code == 201 and second.json() == first.json()
    assert get_user_model().objects.count() == 1
    assert len(mailoutbox) == 2 and "already" in mailoutbox[1].body.lower()
    assert "/verify/" not in mailoutbox[1].body
    assert get_user_model().objects.get().check_password(PW)  # the second password did not replace the first


def test_register_weak_password_400(client):
    r = client.post(REG, {"email": "bob@x.io", "password": "12345678"}, content_type="application/json")
    assert r.status_code == 400 and "password" in r.json()
    assert not get_user_model().objects.exists()


def test_verify_link_marks_verified_and_is_idempotent(client, mailoutbox):
    client.post(REG, {"email": "bob@x.io", "password": PW}, content_type="application/json")
    link = _link(mailoutbox[0])
    for _ in range(2):
        r = client.get(link)
        assert r.status_code == 200 and r.json() == {"verified": True}
    assert BuyerProfile.objects.get().email_verified_at is not None


def test_verify_link_tampered_or_expired_400(client, mailoutbox, freezer):
    client.post(REG, {"email": "bob@x.io", "password": PW}, content_type="application/json")
    link = _link(mailoutbox[0])
    assert client.get(link[:-2] + "x/").status_code == 400
    assert client.get("/api/public/auth/verify/garbage/").status_code == 400
    freezer.tick(86401)
    assert client.get(link).status_code == 400
    assert BuyerProfile.objects.get().email_verified_at is None


def test_verify_link_of_deleted_user_400(client, mailoutbox):
    client.post(REG, {"email": "bob@x.io", "password": PW}, content_type="application/json")
    link = _link(mailoutbox[0])
    get_user_model().objects.all().delete()
    assert client.get(link).status_code == 400


def test_resend_always_202(client, mailoutbox):
    client.post(REG, {"email": "bob@x.io", "password": PW}, content_type="application/json")
    mailoutbox.clear()
    assert client.post(RESEND, {"email": "nobody@x.io"}, content_type="application/json").status_code == 202
    assert mailoutbox == []
    assert client.post(RESEND, {"email": "BOB@x.io"}, content_type="application/json").status_code == 202
    assert len(mailoutbox) == 1 and "/verify/" in mailoutbox[0].body
    assert client.post(RESEND, {}, content_type="application/json").status_code == 202


def test_resend_for_verified_buyer_sends_nothing(client, mailoutbox):
    client.post(REG, {"email": "bob@x.io", "password": PW}, content_type="application/json")
    client.get(_link(mailoutbox[0]))
    mailoutbox.clear()
    assert client.post(RESEND, {"email": "bob@x.io"}, content_type="application/json").status_code == 202
    assert mailoutbox == []


def test_me_requires_token_and_reports_verified(api_buyer, api_unverified_buyer):
    assert APIClient().get("/api/public/auth/me/").status_code == 401
    assert api_buyer.get("/api/public/auth/me/").json() == {"email": "buyer@x.io", "verified": True}
    assert api_unverified_buyer.get("/api/public/auth/me/").json() == {"email": "unverified@x.io", "verified": False}


def test_login_with_email_returns_token(client, mailoutbox):
    client.post(REG, {"email": "bob@x.io", "password": PW}, content_type="application/json")
    r = client.post("/api/auth/token/", {"username": "bob@x.io", "password": PW}, content_type="application/json")
    assert r.status_code == 200 and r.json()["token"]


def test_register_throttled_after_5_per_hour(settings):
    _rates(settings, register="5/hour")
    ip, c = _ip(), APIClient()
    codes = [c.post(REG, {"email": f"u{i}@x.io", "password": PW}, format="json", **ip).status_code for i in range(6)]
    assert codes == [201] * 5 + [429]
    assert c.post(REG, {"email": "z@x.io", "password": PW}, format="json", **_ip()).status_code == 201


def test_resend_throttled_per_email(settings):
    _rates(settings, resend="3/hour", resend_ip=None)
    c, email = APIClient(), f"{uuid.uuid4().hex}@x.io"
    codes = [c.post(RESEND, {"email": email}, format="json", **_ip()).status_code for _ in range(4)]
    assert codes == [202, 202, 202, 429]
    assert c.post(RESEND, {"email": email.upper()}, format="json", **_ip()).status_code == 429  # normalized
    assert c.post(RESEND, {"email": f"{uuid.uuid4().hex}@x.io"}, format="json", **_ip()).status_code == 202


def test_resend_throttled_per_ip(settings):
    _rates(settings, resend=None, resend_ip="10/hour")
    ip, c = _ip(), APIClient()
    codes = [c.post(RESEND, {"email": f"{i}@x.io"}, format="json", **ip).status_code for i in range(11)]
    assert codes == [202] * 10 + [429]


def test_verify_throttled_per_ip(settings):
    _rates(settings, verify="30/min")
    ip, c = _ip(), APIClient()
    codes = [c.get("/api/public/auth/verify/bad/", **ip).status_code for _ in range(31)]
    assert codes == [400] * 30 + [429]


def test_mails_are_queued_not_sent_in_the_request(client, mailoutbox, monkeypatch):
    from apps.accounts import tasks
    from config.celery import app

    calls = []
    app.conf.task_always_eager = False  # the autouse fixture restores it
    monkeypatch.setattr(tasks.send_buyer_mail, "apply_async", lambda args=None, kwargs=None, **kw: calls.append(tuple(args)))
    for email in ("a@x.io", "A@x.io"):  # new, then known
        assert client.post(REG, {"email": email, "password": PW}, content_type="application/json").status_code == 201
    assert client.post(RESEND, {"email": "a@x.io"}, content_type="application/json").status_code == 202
    assert client.post(RESEND, {"email": "nobody@x.io"}, content_type="application/json").status_code == 202
    assert calls == [("verify", "a@x.io"), ("exists", "a@x.io"), ("verify", "a@x.io")]
    assert mailoutbox == []  # nothing went to SMTP inside a request


def test_known_email_register_hashes_the_password_too(client, monkeypatch):
    from apps.accounts import services

    hashed = []
    real = services.make_password
    monkeypatch.setattr(services, "make_password", lambda p: hashed.append(p) or real(p))
    for _ in range(2):  # new email, then the same one
        client.post(REG, {"email": "bob@x.io", "password": PW}, content_type="application/json")
    assert hashed == [PW, PW]


def test_password_similar_to_email_rejected(client):
    r = client.post(REG, {"email": "johnsmith77@x.io", "password": "johnsmith77"}, content_type="application/json")
    assert r.status_code == 400


def test_resend_matches_username_case_insensitively(client, mailoutbox):
    client.post(REG, {"email": "bob@x.io", "password": PW}, content_type="application/json")
    get_user_model().objects.update(username="Bob@x.io")
    mailoutbox.clear()
    client.post(RESEND, {"email": "bob@x.io"}, content_type="application/json")
    assert len(mailoutbox) == 1
