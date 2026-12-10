from django.db.models import Model

from .models import AuditLog


def record(action: str, obj: Model, *, actor=None, data: dict | None = None) -> AuditLog:
    """Write an audit entry; the organization is taken from `obj.organization`."""
    org = getattr(obj, "organization", None)
    org_id = getattr(org, "pk", None) if org is not None else getattr(obj, "organization_id", None)
    return AuditLog.objects.create(
        organization_id=org_id,
        actor_id=getattr(actor, "pk", None),
        action=action,
        entity_type=obj._meta.label_lower,
        entity_id=str(obj.pk),
        data=data or {},
    )
