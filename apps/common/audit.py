from django.db.models import Model

from .models import AuditLog


def record(action: str, obj: Model, *, actor=None, data: dict | None = None) -> AuditLog:
    """Write an audit entry; the organization is taken from `obj.organization`."""
    org_id = obj.pk if obj._meta.label_lower == "tenancy.organization" else getattr(obj, "organization_id", None)
    return AuditLog.objects.create(
        organization_id=org_id,
        actor=actor,
        action=action,
        entity_type=obj._meta.label_lower,
        entity_id=str(obj.pk),
        data=data or {},
    )
