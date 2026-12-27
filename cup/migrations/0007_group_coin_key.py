import secrets

from django.db import migrations, models


def fill(apps, schema_editor):
    Group = apps.get_model("cup", "Group")
    for group in Group.objects.filter(coin_key=""):
        group.coin_key = secrets.token_hex(16)
        group.save(update_fields=["coin_key"])


class Migration(migrations.Migration):
    dependencies = [("cup", "0006_pots_and_balanced_partial")]

    operations = [
        migrations.AddField(
            model_name="group",
            name="coin_key",
            field=models.CharField(blank=True, default="", max_length=32,
                                   help_text="Secret for the coin toss, the last tie-breaker (set automatically)"),
        ),
        migrations.RunPython(fill, migrations.RunPython.noop),
    ]
