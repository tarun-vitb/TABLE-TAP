from decimal import Decimal

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


def snapshot_names(apps, schema_editor):
    OrderItem = apps.get_model("core", "OrderItem")
    for oi in OrderItem.objects.filter(name="").select_related("menu_item"):
        if oi.menu_item_id:
            oi.name = oi.menu_item.name
            oi.save(update_fields=["name"])


def dedupe_tables(apps, schema_editor):
    # Existing duplicate table numbers would block the new unique constraint;
    # rename the extras ("2" -> "2 (2)") instead of deleting anything.
    Table = apps.get_model("core", "Table")
    seen = set()
    for t in Table.objects.order_by("id"):
        key = (t.restaurant_id, t.number)
        if key in seen:
            n = 2
            while (t.restaurant_id, f"{t.number} ({n})") in seen: n += 1
            t.number = f"{t.number} ({n})"
            t.save(update_fields=["number"])
        seen.add((t.restaurant_id, t.number))


class Migration(migrations.Migration):
    dependencies = [("core", "0002_menuitem_image")]

    operations = [
        migrations.AddField(model_name="orderitem", name="name", field=models.CharField(blank=True, max_length=100)),
        migrations.RunPython(snapshot_names, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="orderitem", name="menu_item",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to="core.menuitem"),
        ),
        migrations.AlterField(model_name="orderitem", name="quantity", field=models.PositiveIntegerField(default=1)),
        migrations.AlterField(
            model_name="menuitem", name="price",
            field=models.DecimalField(decimal_places=2, max_digits=8, validators=[django.core.validators.MinValueValidator(Decimal("0"))]),
        ),
        migrations.RunPython(dedupe_tables, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="table",
            constraint=models.UniqueConstraint(fields=("restaurant", "number"), name="unique_table_number_per_restaurant"),
        ),
    ]
