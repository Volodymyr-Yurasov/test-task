"""Real-thread tests against Postgres. Pattern for later tasks:

- `@pytest.mark.django_db(transaction=True)` so threads see committed fixture data;
- every thread opens its own DB connection implicitly and MUST `connection.close()` in `finally`
  (otherwise teardown/flush hangs on open connections);
- a `threading.Barrier` releases all workers at once.
"""
import threading

import pytest
from django.db import connection

from apps.tenancy.models import Membership, Role
from apps.tenancy.services import CANNOT_ADD
from tests.factories import MembershipFactory, UserFactory

pytestmark = pytest.mark.django_db(transaction=True)


def run_concurrently(calls):
    """Run each zero-arg callable in its own thread after a shared barrier; return results in order."""
    barrier = threading.Barrier(len(calls))
    results = [None] * len(calls)

    def worker(i, call):
        try:
            barrier.wait(timeout=10)
            results[i] = call()
        except BaseException as exc:  # surfaced by the assertions below
            results[i] = exc
        finally:
            connection.close()

    threads = [threading.Thread(target=worker, args=(i, c)) for i, c in enumerate(calls)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not any(t.is_alive() for t in threads), "worker hung (deadlock?)"
    for r in results:
        assert not isinstance(r, BaseException), repr(r)
    return results


@pytest.fixture
def two_owners(org, api):
    a = MembershipFactory(organization=org, role=Role.OWNER)
    b = MembershipFactory(organization=org, role=Role.OWNER)
    return a, b, api(a.user, org=org), api(b.user, org=org)


def owner_count(org):
    return Membership.objects.filter(organization=org, role=Role.OWNER).count()


def test_two_owners_removed_concurrently_leaves_one(org, two_owners):
    a, b, client_a, client_b = two_owners
    results = run_concurrently([
        lambda: client_a.delete(f"/api/members/{a.id}/").status_code,
        lambda: client_b.delete(f"/api/members/{b.id}/").status_code,
    ])
    # the winner may have removed itself; the loser's request is then 400 (last owner), or 404 if it
    # lost its own owner row first — never both succeeding.
    assert sorted(results) == [204, 400], results
    assert owner_count(org) == 1


def test_demote_and_remove_concurrently_keeps_an_owner(org, two_owners):
    a, b, client_a, client_b = two_owners
    results = run_concurrently([
        lambda: client_a.patch(f"/api/members/{a.id}/", {"role": "manager"}, format="json").status_code,
        lambda: client_b.delete(f"/api/members/{b.id}/").status_code,
    ])
    assert sorted(results) in ([200, 400], [204, 400]), results
    assert sorted(results) != [400, 400]
    assert owner_count(org) >= 1
    assert sum(r == 400 for r in results) == 1


def test_duplicate_create_race_yields_single_row(org, api_owner):
    user = UserFactory()
    body = {"email": user.email, "role": "analyst"}
    results = run_concurrently([
        (lambda: api_owner.post("/api/members/", body, format="json")) for _ in range(5)
    ])
    codes = sorted(r.status_code for r in results)
    assert codes == [201, 400, 400, 400, 400], codes
    bodies = [r.json() for r in results if r.status_code == 400]
    assert all(b == {"email": [CANNOT_ADD]} for b in bodies)
    assert Membership.objects.filter(organization=org, user=user).count() == 1


def test_concurrent_delete_of_same_member_is_204_then_404(org, api_owner):
    target = MembershipFactory(organization=org, role=Role.ANALYST)
    from apps.common.models import AuditLog

    results = run_concurrently([
        (lambda: api_owner.delete(f"/api/members/{target.id}/").status_code) for _ in range(2)
    ])
    assert sorted(results) == [204, 404], results
    assert AuditLog.objects.filter(action="membership.removed", entity_id=str(target.id)).count() == 1
