"""`Order.shift_id` (integer placeholder since Task 7) becomes a real FK to `boxoffice.CashierShift` (Task 14).

Rename + alter keeps the `shift_id` column and its data: the rename moves the column to `shift`, the alter to a FK
moves it back to `shift_id` and adds the constraint and index. Reversible."""
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("boxoffice", "0001_initial"),
        ("sales", "0003_order_tickets_sent_at"),
    ]

    operations = [
        migrations.RenameField(model_name="order", old_name="shift_id", new_name="shift"),
        migrations.AlterField(
            model_name="order",
            name="shift",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name="orders", to="boxoffice.cashiershift"),
        ),
    ]
