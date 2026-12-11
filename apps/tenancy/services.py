from django.db import IntegrityError, transaction
from rest_framework.exceptions import NotFound, ValidationError

from apps.common.audit import record

from .models import Membership, Role

# Same body as "no such user" / "already a member" (see serializers): no existence oracle.
CANNOT_ADD = "This user cannot be added."
UNIQUE_VIOLATION = "23505"  # PostgreSQL SQLSTATE


def _lock_owners(org_id) -> list[int]:
    """Lock the org's owner rows (always in id order) so concurrent demotions/removals serialize."""
    return list(
        Membership.objects.select_for_update()
        .filter(organization_id=org_id, role=Role.OWNER)
        .order_by("id")
        .values_list("id", flat=True)
    )


def _lock_target(membership: Membership) -> Membership:
    """Re-fetch the target under lock; it may have been deleted since the view loaded it."""
    try:
        return Membership.objects.select_for_update().get(
            pk=membership.pk, organization_id=membership.organization_id)
    except Membership.DoesNotExist:
        raise NotFound() from None


def _guard_last_owner(membership: Membership, owner_ids: list[int]):
    if membership.id in owner_ids and len(owner_ids) <= 1:
        raise ValidationError({"detail": "An organization must keep at least one owner."})


def add_member(org, *, user, role, actor) -> Membership:
    with transaction.atomic():
        try:
            with transaction.atomic():  # savepoint: a unique violation must not poison the outer tx
                membership = Membership.objects.create(organization=org, user=user, role=role)
        except IntegrityError as exc:
            if getattr(exc.__cause__, "sqlstate", None) != UNIQUE_VIOLATION:
                raise  # not the (org, user) duplicate: a real bug, let it surface
            raise ValidationError({"email": [CANNOT_ADD]}) from None
        record("membership.created", membership, actor=actor, data={"user_id": user.pk, "role": role})
    return membership


@transaction.atomic
def change_role(membership: Membership, role, *, actor) -> Membership:
    owner_ids = _lock_owners(membership.organization_id)
    membership = _lock_target(membership)
    old = membership.role
    if old == Role.OWNER and role != Role.OWNER:
        _guard_last_owner(membership, owner_ids)
    if old != role:
        membership.role = role
        membership.save(update_fields=["role"])
        record("membership.role_changed", membership, actor=actor, data={"from": old, "to": role})
    return membership


@transaction.atomic
def remove_member(membership: Membership, *, actor) -> None:
    owner_ids = _lock_owners(membership.organization_id)
    membership = _lock_target(membership)
    _guard_last_owner(membership, owner_ids)
    record("membership.removed", membership, actor=actor, data={"user_id": membership.user_id, "role": membership.role})
    membership.delete()
