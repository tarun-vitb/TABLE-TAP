from django.db import migrations, models

DEFAULT_STOCK = 20


def seed_stock(apps, schema_editor):
    # Existing items: available ones start with DEFAULT_STOCK portions,
    # unavailable ones with 0 (so they stay hidden from customers).
    MenuItem = apps.get_model("core", "MenuItem")
    MenuItem.objects.filter(is_available=True).update(stock=DEFAULT_STOCK)
    MenuItem.objects.filter(is_available=False).update(stock=0)


class Migration(migrations.Migration):
    dependencies = [("core", "0004_order_payment_card")]

    operations = [
        migrations.AddField(
            model_name="menuitem", name="stock",
            field=models.PositiveIntegerField(default=20, help_text="How many portions are left. 0 hides the item from customers."),
        ),
        migrations.RunPython(seed_stock, migrations.RunPython.noop),
    ]
