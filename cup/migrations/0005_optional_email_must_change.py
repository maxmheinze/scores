from django.db import migrations, models


def fill_usernames(apps, schema_editor):
    """Every login gets a user name. Imported Zuluru logins get a placeholder (user<id>) that
    `manage.py import_logins` replaces with their Zuluru user name; others one from their name."""
    import re
    import unicodedata

    User = apps.get_model("cup", "User")
    taken = {u.lower() for u in User.objects.exclude(username=None).values_list("username", flat=True)}

    def clean(text):
        text = (text or "").lower()
        for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
            text = text.replace(a, b)
        return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode())

    for user in User.objects.filter(username=None).order_by("id"):
        if user.legacy_id:
            name = f"user{user.pk}"
        else:
            person = getattr(user, "person", None)
            base = clean(person.first_name if person else "") or clean((user.email or "").split("@")[0]) or "user"
            last = clean(person.last_name if person else "")
            name, i = base[:30], 0
            while name in taken:
                name = base + last[:i + 1] if i < len(last) else f"{base}{last}{i - len(last) + 2}"
                i += 1
        taken.add(name.lower())
        user.username = name
        user.save(update_fields=["username"])


class Migration(migrations.Migration):
    dependencies = [("cup", "0004_user_username")]

    operations = [
        migrations.AlterModelOptions(name="user", options={"ordering": ["username"]}),
        migrations.AddField(
            model_name="user", name="must_change_password",
            field=models.BooleanField(default=False, help_text="Password was made by an organiser: asked to choose an own one at the next login"),
        ),
        migrations.AlterField(model_name="user", name="email", field=models.EmailField(blank=True, max_length=254, null=True, unique=True)),
        migrations.RunPython(fill_usernames, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="user", name="username",
            field=models.CharField(help_text="Lower case, no @ (like on Zuluru)", max_length=40, unique=True),
        ),
    ]
