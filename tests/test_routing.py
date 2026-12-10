import pytest


def test_api_root_is_public_and_lists_all_endpoints(client):
    r = client.get("/api/", HTTP_ACCEPT="application/json")
    assert r.status_code == 200
    assert {"members", "venues", "events"} <= set(r.json())


def test_login_page(client):
    assert client.get("/api-auth/login/").status_code == 200


def test_static_served(client):
    assert client.get("/static/rest_framework/css/bootstrap.min.css").status_code == 200


def test_root_redirects_to_api(client):
    r = client.get("/")
    assert r.status_code == 302 and r["Location"] == "/api/"


@pytest.mark.parametrize("path", ["/api/venues/", "/api/events/", "/api/members/"])
def test_endpoints_still_need_auth(client, path):
    r = client.get(path)
    assert r.status_code == 401 and r["WWW-Authenticate"] == "Token"


@pytest.mark.parametrize("header", ["Token " + "x" * 40, "Token", "Token a b", "Bearer abc"])
def test_bad_credentials_get_401(db, client, header):
    assert client.get("/api/venues/", HTTP_AUTHORIZATION=header).status_code == 401


def test_session_login_still_works(client, org):
    from apps.tenancy.models import Membership, Role
    from tests.factories import UserFactory
    user = UserFactory()
    Membership.objects.create(organization=org, user=user, role=Role.OWNER)
    client.force_login(user)
    assert client.get("/api/venues/", HTTP_X_ORGANIZATION=org.slug).status_code == 200


def test_token_login_and_use(client, org):
    from rest_framework.test import APIClient
    from apps.tenancy.models import Role
    from tests.factories import MembershipFactory, UserFactory
    user = UserFactory()
    user.set_password("pw12345!")
    user.save()
    MembershipFactory(user=user, organization=org, role=Role.MANAGER)
    r = client.post("/api/auth/token/", {"username": user.username, "password": "pw12345!"}, content_type="application/json")
    assert r.status_code == 200 and r.json()["token"]
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Token {r.json()['token']}", HTTP_X_ORGANIZATION=org.slug)
    assert c.get("/api/venues/").status_code == 200


def test_token_bad_password_is_400(client, user):
    r = client.post("/api/auth/token/", {"username": user.username, "password": "nope"}, content_type="application/json")
    assert r.status_code == 400
