"""Bring the logins of a database imported earlier up to date with Zuluru, without re-importing:

    manage.py import_logins zuluru-db.sql
    (on the server, from Zuluru's own database: sudo mysqldump zuluru users people groups_people > z.sql)

- Logins that were left out (no email: made by organisers for players who never signed up) are added
  to their person, with their Zuluru user name and password.
- Imported logins get their Zuluru user name (instead of the placeholder user<id>) and Zuluru's
  "choose your password at the next login" flag.
Nothing else changes. Safe to run again.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from cup.importer.dump import load_dump
from cup.importer.zuluru import ADMIN_GROUP, clean_username, login_from_zuluru
from cup.models import Person, User


class Command(BaseCommand):
    help = "Add missing Zuluru logins (e.g. without email) and fill in Zuluru user names."

    def add_arguments(self, parser):
        parser.add_argument("dump", help="Zuluru dump (.sql), at least the tables users, people, groups_people")

    @transaction.atomic
    def handle(self, dump, **options):
        db = load_dump(dump)
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        admins = set()
        if "groups_people" in tables:
            admins = {r[0] for r in db.execute("SELECT person_id FROM groups_people WHERE group_id=?", (ADMIN_GROUP,))}
        person_of = {r["user_id"]: r["id"] for r in db.execute("SELECT id, user_id FROM people WHERE user_id IS NOT NULL")}
        added = renamed = flagged = 0
        notes = []
        for u in db.execute("SELECT * FROM users ORDER BY id"):
            user = User.objects.filter(legacy_id=u["id"]).first()
            if user is None:
                person = Person.objects.filter(legacy_id=person_of.get(u["id"])).first()
                if person is None:
                    continue
                if person.user_id:
                    notes.append(f"person #{person.pk} has another login already, Zuluru user {u['id']} skipped")
                    continue
                user = login_from_zuluru(u, person_of.get(u["id"]) in admins)
                person.user = user
                person.save(update_fields=["user"])
                added += 1
                continue
            name = clean_username(u["user_name"])
            if name and user.username != name and (user.username == f"user{user.pk}" or not user.username):
                if User.objects.filter(username__iexact=name).exclude(pk=user.pk).exists():
                    notes.append(f"user name {name} is taken, login #{user.pk} keeps {user.username}")
                else:
                    user.username = name
                    user.save(update_fields=["username"])
                    renamed += 1
            # still the Zuluru password (never logged in here) and Zuluru wanted a new one
            if u["force_password_change"] and not user.must_change_password and user.password.startswith("zuluru_bcrypt$"):
                user.must_change_password = True
                user.save(update_fields=["must_change_password"])
                flagged += 1
        for note in notes:
            self.stdout.write("  " + note)
        self.stdout.write(f"{added} logins added, {renamed} user names filled in, {flagged} asked to choose a password.")
