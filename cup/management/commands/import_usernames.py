"""Fill in Zuluru user names for logins that were imported before user names were kept.

    manage.py import_usernames zuluru-db.sql        (a Zuluru dump)
    manage.py import_usernames users.tsv            (id <tab> user_name, e.g. from
                                                     mysql -B zuluru -e "select id, user_name from users")
Only empty user names are filled in; matching is by the Zuluru user id. Safe to run again.
"""

from django.core.management.base import BaseCommand
from django.db.models.functions import Lower

from cup.importer.zuluru import clean_username
from cup.models import User


class Command(BaseCommand):
    help = "Fill in Zuluru user names (second way to log in) for imported logins."

    def add_arguments(self, parser):
        parser.add_argument("source", help="Zuluru dump (.sql) or a TSV file: id, user_name")

    def handle(self, source, **options):
        if source.endswith(".sql"):
            from cup.importer.dump import load_dump

            rows = load_dump(source).execute("SELECT id, user_name FROM users").fetchall()
        else:
            rows = []
            for line in open(source, encoding="utf-8"):
                parts = line.rstrip("\n").split("\t")
                if len(parts) >= 2 and parts[0].strip().isdigit():
                    rows.append((int(parts[0]), parts[1]))
        taken = set(User.objects.exclude(username=None).annotate(u=Lower("username")).values_list("u", flat=True))
        filled = skipped = 0
        for legacy_id, name in rows:
            name = clean_username(name)
            user = User.objects.filter(legacy_id=legacy_id).first()
            if not name or user is None or user.username:
                continue
            if name.lower() in taken:
                skipped += 1
                continue
            user.username = name
            user.save(update_fields=["username"])
            taken.add(name.lower())
            filled += 1
        self.stdout.write(f"{filled} user names filled in, {skipped} skipped (already used by another login).")
