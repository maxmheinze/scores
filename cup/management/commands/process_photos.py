"""Scale down profile pictures stored before uploads were processed: manage.py process_photos"""

from django.core.management.base import BaseCommand
from django.db import transaction

from cup.models import Person
from cup.services.photos import process, set_photo


class Command(BaseCommand):
    help = "Scale down profile pictures that have no small version yet (safe to run again)."

    def handle(self, *args, **options):
        for person in Person.objects.exclude(photo="").filter(photo_small=""):
            try:
                with person.photo.open() as f:
                    photo = process(f)
            except (OSError, ValueError) as exc:
                self.stderr.write(f"{person.pk}: {exc}")
                continue
            with transaction.atomic():
                set_photo(person, photo)
            self.stdout.write(f"{person.pk}: {len(photo.large) // 1024} KB")
