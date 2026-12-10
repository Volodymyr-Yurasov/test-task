from django.conf import settings
from django.db import models


class Role(models.TextChoices):
    OWNER = "owner"
    MANAGER = "manager"
    BOX_OFFICE = "box_office"
    ANALYST = "analyst"


# action name -> roles allowed to perform it
ACTIONS: dict[str, frozenset[Role]] = {
    "manage_catalog": frozenset({Role.OWNER, Role.MANAGER}),
    "publish_event": frozenset({Role.OWNER, Role.MANAGER}),
    "manage_promos": frozenset({Role.OWNER, Role.MANAGER}),
    "box_office_sale": frozenset({Role.OWNER, Role.MANAGER, Role.BOX_OFFICE}),
    "refund": frozenset({Role.OWNER, Role.MANAGER}),
    "reports": frozenset({Role.OWNER, Role.MANAGER, Role.ANALYST}),
    "manage_members": frozenset({Role.OWNER}),
}


class Organization(models.Model):
    slug = models.SlugField(unique=True)
    name = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.slug


class TenantQuerySet(models.QuerySet):
    def for_org(self, org) -> "TenantQuerySet":
        return self.filter(organization=org)


class TenantModel(models.Model):
    """Abstract base for every tenant-owned model. Query via `Model.objects.for_org(org)`."""

    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)

    objects = TenantQuerySet.as_manager()

    class Meta:
        abstract = True


class Membership(TenantModel):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="memberships")
    role = models.CharField(max_length=20, choices=Role.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "organization"], name="uniq_membership_user_org")]
        ordering = ["id"]
