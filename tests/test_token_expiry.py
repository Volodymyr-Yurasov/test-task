from datetime import timedelta

import pytest
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from tests.concurrency import run_concurrently
from tests.factories import MembershipFactory

PW = "pw12345!"
URL = "/api/venues/"


def _owner(org):
    m = MembershipFactory(organization=org, role="owner")
    m.user.set_password(PW)
    m.user.save()
    return m.user


def _client(token, org):
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Token {token.key}", HTTP_X_ORGANIZATION=org.slug)
    return c


def test_token_older_than_ttl_is_401_and_deleted(org, freezer):
    token = Token.objects.create(user=_owner(org))
    c = _client(token, org)
    assert c.get(URL).status_code == 200
    freezer.tick(timedelta(days=7, seconds=1))
    r = c.get(URL)
    assert r.status_code == 401 and r["WWW-Authenticate"].startswith("Token")
    assert not Token.objects.filter(pk=token.pk).exists()


def test_login_after_expiry_returns_new_working_token(client, org, freezer):
    user = _owner(org)
    body = {"username": user.username, "password": PW}
    old = client.post("/api/auth/token/", body, content_type="application/json").json()["token"]
    assert client.post("/api/auth/token/", body, content_type="application/json").json()["token"] == old
    freezer.tick(timedelta(days=8))
    new = client.post("/api/auth/token/", body, content_type="application/json").json()["token"]
    assert new != old
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Token {new}", HTTP_X_ORGANIZATION=org.slug)
    assert c.get(URL).status_code == 200


def test_fresh_token_still_works(org, freezer):
    token = Token.objects.create(user=_owner(org))
    freezer.tick(timedelta(days=6, hours=23))
    assert _client(token, org).get(URL).status_code == 200


def test_logout_deletes_token_then_401(org):
    token = Token.objects.create(user=_owner(org))
    c = _client(token, org)
    assert c.post("/api/auth/logout/").status_code == 204
    assert not Token.objects.exists()
    assert c.get(URL).status_code == 401
    assert APIClient().post("/api/auth/logout/").status_code == 401


@pytest.mark.django_db(transaction=True)
def test_parallel_logins_all_succeed_with_one_token(org):
    user = _owner(org)
    body = {"username": user.username, "password": PW}

    def login():
        return APIClient().post("/api/auth/token/", body, format="json")

    results = run_concurrently([login] * 10)
    assert [r.status_code for r in results] == [200] * 10
    assert len({r.json()["token"] for r in results}) == 1 and Token.objects.filter(user=user).count() == 1


@pytest.mark.django_db(transaction=True)
def test_parallel_logins_after_expiry_issue_one_new_token(org):
    from django.utils import timezone

    user = _owner(org)
    old = Token.objects.create(user=user)
    Token.objects.filter(pk=old.pk).update(created=timezone.now() - timedelta(days=30))
    body = {"username": user.username, "password": PW}
    results = run_concurrently([lambda: APIClient().post("/api/auth/token/", body, format="json")] * 10)
    assert [r.status_code for r in results] == [200] * 10
    keys = {r.json()["token"] for r in results}
    assert len(keys) == 1 and old.key not in keys
