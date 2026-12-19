"""Remove what the local test tools leave behind in a copied database (e.g. on the server):

- test-bar logins (…@demo.invalid)
- Testcup's made-up players (tree surnames like "Kim Ahorn") that are on no team and have no goals
  or penalties. Imported and real people are never touched.
- the Testcup itself, if it is still there

    manage.py remove_demo_data --dry-run     (only counts)
    manage.py remove_demo_data
"""

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q

from cup.models import GameEvent, Person, Tournament, User
from cup.services.demo import DEMO_NAME, FIRST, LAST


class Command(BaseCommand):
    help = "Remove Testcup, test-bar logins and made-up demo players from a copied database."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    @transaction.atomic
    def handle(self, dry_run=False, **options):
        cups = Tournament.objects.filter(name=DEMO_NAME, legacy_id__isnull=True)
        logins = User.objects.filter(email__endswith="@demo.invalid", legacy_id__isnull=True)
        n_cups, n_logins = cups.count(), logins.count()
        if not dry_run:
            cups.delete()
            logins.delete()
        scored = set(GameEvent.objects.filter(deleted_at__isnull=True).values_list("player_id", flat=True)) | \
            set(GameEvent.objects.filter(deleted_at__isnull=True).values_list("assist_id", flat=True))
        people = (Person.objects.filter(legacy_id__isnull=True, first_name__in=FIRST, last_name__in=LAST,
                                        team_entries__isnull=True)
                  .filter(Q(user__isnull=True) | Q(user__email__endswith="@demo.invalid"))
                  .exclude(pk__in=scored))
        n_people = people.count()
        if not dry_run:
            people.delete()
        verb = "would remove" if dry_run else "removed"
        self.stdout.write(f"{verb}: {n_cups} Testcup, {n_logins} test-bar logins, {n_people} made-up players")
