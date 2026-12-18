from django.core.management.base import BaseCommand

from cup.importer.zuluru import ZuluruImporter
from cup.models import Tournament
from cup.services.state import refresh


class Command(BaseCommand):
    help = "Import people, logins, clubs and past tournaments from a Zuluru database dump (repeatable)."

    def add_arguments(self, parser):
        parser.add_argument("dump", help="Path to the mysqldump file (zuluru-db.sql)")
        parser.add_argument("--logos", help="Zuluru webroot/img/logos directory")
        parser.add_argument("--aliases", help="JSON file mapping Zuluru team names to club names")

    def handle(self, dump, logos=None, aliases=None, **options):
        report = ZuluruImporter(dump, logos, aliases).run()
        for t in Tournament.objects.filter(legacy_id__isnull=False):
            refresh(t)
        self.stdout.write(report.text())
