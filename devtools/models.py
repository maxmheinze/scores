from datetime import timedelta

from django.db import models
from django.utils import timezone


class DevState(models.Model):
    """Shared by all browsers on the local machine, so phones see the same fake time."""

    fake_now = models.DateTimeField(null=True, blank=True)
    set_at = models.DateTimeField(null=True, blank=True)
    speed = models.PositiveSmallIntegerField(default=1)

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def now(self):
        if not self.fake_now:
            return None
        real_elapsed = timezone.now() - self.set_at
        return self.fake_now + timedelta(seconds=real_elapsed.total_seconds() * self.speed)
