from django.core.management.base import BaseCommand

from cup.services.demo import create_demo


class Command(BaseCommand):
    help = "Create (or recreate) the demo tournament 'Testcup' for local testing."

    def handle(self, **options):
        t = create_demo()
        self.stdout.write(f"Created {t.name} on {t.date}: {t.games.count()} games")
