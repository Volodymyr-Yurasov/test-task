import pytest
from rest_framework.test import APIClient

from apps.common.logging import request_id_var
from apps.tenancy.models import Role
from tests.factories import MembershipFactory, OrganizationFactory, UserFactory
from tests.fake_psp import FakePsp


@pytest.fixture(autouse=True)
def _reset_request_id():
    token = request_id_var.set("-")
    yield
    request_id_var.reset(token)


@pytest.fixture(autouse=True)
def _no_throttling(settings):
    """Rate limits are exercised only by the tests that set them explicitly."""
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK,
                               "DEFAULT_THROTTLE_RATES": {"holds": None, "orders": None, "auth": None}}


@pytest.fixture(autouse=True)
def _buyer_switch_off(settings):
    """The suite starts from the code default whatever `.env` says; `require_buyer` turns it on."""
    settings.REQUIRE_VERIFIED_BUYER = False


@pytest.fixture(autouse=True)
def _celery_eager():
    """Tasks run in-process: tests must never publish to the dev broker (a dev worker would run them against the
    dev DB). Non-transactional tests never fire on_commit, so `delay_on_commit` is a no-op there."""
    from config.celery import app

    old = app.conf.task_always_eager, app.conf.task_eager_propagates
    app.conf.task_always_eager, app.conf.task_eager_propagates = True, True
    yield
    app.conf.task_always_eager, app.conf.task_eager_propagates = old


@pytest.fixture(autouse=True)
def fake_psp(monkeypatch):
    """Every test talks to an in-process fake PSP (never the compose container). `fake_psp.down = True`
    simulates an outage; `fake_psp.sessions` records the created sessions."""
    from apps.payments import psp_client

    psp = FakePsp()
    monkeypatch.setattr(psp_client, "_transport", psp.transport())
    return psp


@pytest.fixture
def api():
    """api(user, org=None, org_slug=None) -> force-authenticated APIClient.

    Sends `X-Organization: <org.slug>` (or `org_slug` verbatim) when given; no header otherwise.
    """

    def make(user=None, *, org=None, org_slug=None):
        client = APIClient()
        if user is not None:
            client.force_authenticate(user=user)
        slug = org_slug if org_slug is not None else getattr(org, "slug", None)
        if slug is not None:
            client.credentials(HTTP_X_ORGANIZATION=slug)
        return client

    return make


@pytest.fixture
def user(db):
    """A plain user with no memberships."""
    return UserFactory()


@pytest.fixture
def org(db):
    return OrganizationFactory(slug="acme", name="Acme")


@pytest.fixture
def other_org(db):
    return OrganizationFactory(slug="other", name="Other")


@pytest.fixture
def member(api, org):
    """member(role, organization=<default org>) -> APIClient for a fresh user holding `role`.

    The client carries `.user` and `.membership` for convenience.
    """

    def make(role, organization=None):
        organization = organization or org
        membership = MembershipFactory(organization=organization, role=role)
        client = api(membership.user, org=organization)
        client.user, client.membership = membership.user, membership
        return client

    return make


@pytest.fixture
def api_owner(member):
    return member(Role.OWNER)


@pytest.fixture
def owner_membership(api_owner):
    return api_owner.membership


@pytest.fixture
def api_manager(member):
    return member(Role.MANAGER)


@pytest.fixture
def api_box_office(member):
    return member(Role.BOX_OFFICE)


@pytest.fixture
def api_analyst(member):
    return member(Role.ANALYST)


# --- verified buyers ---
def _buyer_client(email, *, verified):
    from django.contrib.auth import get_user_model
    from django.utils import timezone

    from apps.accounts.models import BuyerProfile

    user = get_user_model().objects.create_user(username=email, email=email, password="correct-horse-42")
    BuyerProfile.objects.create(user=user, email_verified_at=timezone.now() if verified else None)
    client = APIClient()
    client.force_authenticate(user=user)
    client.user = user
    return client


@pytest.fixture
def api_buyer(db):
    return _buyer_client("buyer@x.io", verified=True)


@pytest.fixture
def api_buyer2(db):
    return _buyer_client("buyer2@x.io", verified=True)


@pytest.fixture
def api_unverified_buyer(db):
    return _buyer_client("unverified@x.io", verified=False)


@pytest.fixture
def require_buyer(settings):
    settings.REQUIRE_VERIFIED_BUYER = True
