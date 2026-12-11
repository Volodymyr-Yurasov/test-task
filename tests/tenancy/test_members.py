import pytest

from apps.common.models import AuditLog
from apps.tenancy.models import Membership, Role
from tests.factories import MembershipFactory, UserFactory

pytestmark = pytest.mark.django_db


def test_cannot_remove_last_owner(api_owner, owner_membership):
    assert api_owner.delete(f"/api/members/{owner_membership.id}/").status_code == 400
    assert Membership.objects.filter(pk=owner_membership.pk).exists()


def test_cannot_demote_last_owner(api_owner, owner_membership):
    r = api_owner.patch(f"/api/members/{owner_membership.id}/", {"role": "manager"}, format="json")
    assert r.status_code == 400
    owner_membership.refresh_from_db()
    assert owner_membership.role == Role.OWNER


def test_can_demote_owner_when_another_exists(api_owner, owner_membership, org):
    second = MembershipFactory(organization=org, role=Role.OWNER)
    r = api_owner.patch(f"/api/members/{owner_membership.id}/", {"role": "manager"}, format="json")
    assert r.status_code == 200 and r.json()["role"] == "manager"
    # the requester lost owner rights; `second` is now the last owner
    assert api_owner.delete(f"/api/members/{second.id}/").status_code == 403


def test_can_remove_owner_when_another_exists(api_owner, owner_membership, org):
    MembershipFactory(organization=org, role=Role.OWNER)
    assert api_owner.delete(f"/api/members/{owner_membership.id}/").status_code == 204


@pytest.mark.parametrize("role", [Role.MANAGER, Role.BOX_OFFICE, Role.ANALYST])
def test_non_owner_roles_get_403(member, role, org):
    c = member(role)
    target = MembershipFactory(organization=org)
    assert c.get("/api/members/").status_code == 403
    body = {"email": UserFactory().email, "role": "analyst"}
    assert c.post("/api/members/", body, format="json").status_code == 403
    assert c.patch(f"/api/members/{target.id}/", {"role": "owner"}, format="json").status_code == 403
    assert c.delete(f"/api/members/{target.id}/").status_code == 403


def test_owner_lists_creates_updates_deletes(api_owner, org):
    newcomer = UserFactory(email="New.Person@Example.com")
    r = api_owner.post("/api/members/", {"email": "new.person@example.COM", "role": "box_office"}, format="json")
    assert r.status_code == 201, r.content
    mid = r.json()["id"]
    assert Membership.objects.get(pk=mid).organization_id == org.id
    assert r.json()["user_email"] == newcomer.email and r.json()["role"] == "box_office"
    assert "user" not in r.json() and "username" not in r.json()
    assert any(m["id"] == mid for m in api_owner.get("/api/members/").json()["results"])
    r = api_owner.patch(f"/api/members/{mid}/", {"role": "analyst"}, format="json")
    assert r.status_code == 200 and r.json()["role"] == "analyst"
    assert api_owner.delete(f"/api/members/{mid}/").status_code == 204
    actions = set(AuditLog.objects.filter(organization=org).values_list("action", flat=True))
    assert {"membership.created", "membership.role_changed", "membership.removed"} <= actions


def test_create_ignores_client_supplied_organization(api_owner, org, other_org):
    body = {"email": UserFactory().email, "role": "analyst", "organization": other_org.id}
    r = api_owner.post("/api/members/", body, format="json")
    assert r.status_code == 201
    assert Membership.objects.get(pk=r.json()["id"]).organization_id == org.id


def test_create_by_pk_is_not_accepted(api_owner):
    r = api_owner.post("/api/members/", {"user": UserFactory().id, "role": "analyst"}, format="json")
    assert r.status_code == 400


def test_create_unknown_and_already_member_look_identical(api_owner, org):
    existing = MembershipFactory(organization=org)
    stranger_elsewhere = MembershipFactory()  # real user, member of another org
    post = lambda email: api_owner.post("/api/members/", {"email": email, "role": "analyst"}, format="json")  # noqa: E731
    a = post(existing.user.email)
    b = post("nobody@example.com")
    assert a.status_code == b.status_code == 400
    assert a.json() == b.json()
    # a registered user from another tenant can be added (by exact email) and nothing leaks in the response
    assert post(stranger_elsewhere.user.email).status_code == 201


def test_create_bad_role_is_400(api_owner):
    r = api_owner.post("/api/members/", {"email": UserFactory().email, "role": "god"}, format="json")
    assert r.status_code == 400


def test_update_cannot_move_member_to_another_org_or_user(api_owner, org, other_org):
    m = MembershipFactory(organization=org)
    original_user = m.user_id
    body = {"organization": other_org.id, "user": UserFactory().id, "email": UserFactory().email, "role": "analyst"}
    r = api_owner.patch(f"/api/members/{m.id}/", body, format="json")
    assert r.status_code == 200
    m.refresh_from_db()
    assert m.organization_id == org.id and m.role == Role.ANALYST and m.user_id == original_user


def test_service_calls_on_a_stale_deleted_row_are_404(org):
    from rest_framework.exceptions import NotFound

    from apps.tenancy import services

    m = MembershipFactory(organization=org, role=Role.ANALYST)
    stale = Membership.objects.get(pk=m.pk)
    m.delete()
    with pytest.raises(NotFound):
        services.change_role(stale, Role.MANAGER, actor=None)
    with pytest.raises(NotFound):
        services.remove_member(stale, actor=None)


def test_add_member_only_swallows_the_unique_violation(org, monkeypatch):
    from django.db import IntegrityError

    from apps.tenancy import services

    def boom(**kwargs):
        raise IntegrityError("some other constraint")

    monkeypatch.setattr(Membership.objects, "create", boom)
    with pytest.raises(IntegrityError):
        services.add_member(org, user=UserFactory(), role=Role.ANALYST, actor=None)
