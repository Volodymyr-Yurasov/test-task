import pytest
from rest_framework.exceptions import NotFound
from rest_framework.test import APIRequestFactory

from apps.common.audit import record
from apps.common.models import AuditLog
from apps.tenancy.models import ACTIONS, Membership, Role
from apps.tenancy.permissions import TenantViewMixin
from tests.factories import MembershipFactory

pytestmark = pytest.mark.django_db


def test_missing_header_or_non_member_gets_404(api, user, other_org):
    assert api(user).get("/api/members/").status_code == 404
    assert api(user, org=other_org).get("/api/members/").status_code == 404


def test_unknown_slug_and_foreign_slug_look_identical(api, user, other_org):
    a = api(user, org_slug="nope").get("/api/members/")
    b = api(user, org_slug=other_org.slug).get("/api/members/")
    c = api(user).get("/api/members/")
    assert a.status_code == b.status_code == c.status_code == 404
    assert a.json() == b.json() == c.json()


def test_unauthenticated_is_rejected(api, org):
    assert api(None, org=org).get("/api/members/").status_code == 401


def test_for_org_never_returns_foreign_rows(org, other_org):
    MembershipFactory(organization=other_org)
    MembershipFactory(organization=org)
    rows = list(Membership.objects.for_org(org))
    assert rows and all(m.organization_id == org.id for m in rows)


def test_foreign_member_detail_is_404(api_owner, other_org):
    foreign = MembershipFactory(organization=other_org)
    original_role = foreign.role
    url = f"/api/members/{foreign.id}/"
    assert api_owner.get(url).status_code == 404
    assert api_owner.patch(url, {"role": "analyst"}, format="json").status_code == 404
    assert api_owner.delete(url).status_code == 404
    foreign.refresh_from_db()
    assert foreign.role == original_role and Membership.objects.filter(pk=foreign.pk).exists()


def test_list_only_shows_own_org(api_owner, other_org):
    MembershipFactory(organization=other_org)
    ids = {m["id"] for m in api_owner.get("/api/members/").json()["results"]}
    own = Membership.objects.for_org(api_owner.membership.organization).values_list("id", flat=True)
    assert ids == set(own)


def test_tenant_resolution_uses_one_query(api_owner, django_assert_num_queries):
    req = APIRequestFactory().get("/", HTTP_X_ORGANIZATION="acme")
    req.user = api_owner.user
    with django_assert_num_queries(1):
        TenantViewMixin().resolve_tenant(req)
    assert req.organization.slug == "acme" and req.membership.user_id == api_owner.user.id


def test_resolve_tenant_raises_notfound_without_header(user):
    req = APIRequestFactory().get("/")
    req.user = user
    with pytest.raises(NotFound):
        TenantViewMixin().resolve_tenant(req)


def test_actions_matrix_verbatim():
    o, m, b, a = Role.OWNER, Role.MANAGER, Role.BOX_OFFICE, Role.ANALYST
    assert ACTIONS == {
        "manage_catalog": frozenset({o, m}),
        "publish_event": frozenset({o, m}),
        "manage_promos": frozenset({o, m}),
        "box_office_sale": frozenset({o, m, b}),
        "refund": frozenset({o, m}),
        "reports": frozenset({o, m, a}),
        "manage_members": frozenset({o}),
    }


def test_tenant_pk_field_scopes_queryset(org, other_org):
    from apps.tenancy.fields import TenantPrimaryKeyRelatedField

    mine = MembershipFactory(organization=org)
    MembershipFactory(organization=other_org)
    req = APIRequestFactory().get("/")
    req.organization = org
    field = TenantPrimaryKeyRelatedField(Membership)
    field._context = {"request": req}
    assert list(field.get_queryset()) == [mine]


def test_audit_record_takes_org_from_object_and_actor_fk(org, user):
    m = MembershipFactory(organization=org)
    entry = record("membership.touched", m, actor=user, data={"k": 1})
    entry.refresh_from_db()
    assert entry.organization == org and entry.actor == user
    assert (entry.action, entry.entity_type, entry.entity_id, entry.data) == (
        "membership.touched", "tenancy.membership", str(m.pk), {"k": 1})


def test_audit_org_is_protected_and_actor_set_null(org, user):
    from django.db.models import ProtectedError

    m = MembershipFactory(organization=org)
    entry = record("x", m, actor=user)
    user.delete()
    entry.refresh_from_db()
    assert entry.actor is None
    with pytest.raises(ProtectedError):
        org.delete()
    assert AuditLog.objects.filter(pk=entry.pk).exists()


def test_404_bodies_identical_for_foreign_missing_and_non_member(api, api_owner, user, other_org):
    foreign = MembershipFactory(organization=other_org)
    a = api_owner.get(f"/api/members/{foreign.id}/")
    b = api_owner.get("/api/members/99999999/")
    c = api(user, org=other_org).get(f"/api/members/{foreign.id}/")
    assert a.status_code == b.status_code == c.status_code == 404
    assert a.json() == b.json() == c.json()


def test_role_check_survives_overridden_permission_classes(api, org, member):
    from rest_framework.permissions import AllowAny
    from rest_framework.response import Response
    from rest_framework.views import APIView

    class Open(TenantViewMixin, APIView):
        permission_classes = [AllowAny]
        required_action = "manage_members"

        def get(self, request):
            return Response({"ok": True})

    c = member(Role.ANALYST)
    req = APIRequestFactory().get("/", HTTP_X_ORGANIZATION=org.slug)
    from rest_framework.test import force_authenticate

    force_authenticate(req, user=c.user)
    assert Open.as_view()(req).status_code == 403
    owner = member(Role.OWNER)
    req = APIRequestFactory().get("/", HTTP_X_ORGANIZATION=org.slug)
    force_authenticate(req, user=owner.user)
    assert Open.as_view()(req).status_code == 200


def test_misordered_mixin_or_unknown_action_fails_at_class_creation():
    from rest_framework.views import APIView

    with pytest.raises(TypeError):
        class Bad(APIView, TenantViewMixin):
            required_action = "manage_members"

    with pytest.raises(TypeError):
        class Typo(TenantViewMixin, APIView):
            required_action = "manage_memberz"

    with pytest.raises(TypeError):
        class TypoDict(TenantViewMixin, APIView):
            required_action = {"get": "reports", "post": "nope"}


def test_tenant_pk_field_without_request_is_empty():
    from apps.tenancy.fields import TenantPrimaryKeyRelatedField

    field = TenantPrimaryKeyRelatedField(Membership)
    field._context = {}
    assert list(field.get_queryset()) == []
