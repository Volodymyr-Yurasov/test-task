import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    """Turn AuditLog.organization_id / actor_id integers into real foreign keys.

    Renames first so the existing column values are kept, then alters to FK
    (which renames the column back to `<name>_id` and adds the constraint).
    """

    dependencies = [
        ("common", "0001_initial"),
        ("tenancy", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RenameField("auditlog", "organization_id", "organization"),
        migrations.RenameField("auditlog", "actor_id", "actor"),
        migrations.AlterField(
            "auditlog",
            "organization",
            models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to="tenancy.organization"),
        ),
        migrations.AlterField(
            "auditlog",
            "actor",
            models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to=settings.AUTH_USER_MODEL),
        ),
    ]
