"""The single source of "now". Local testing can shift it (devtools fake clock)."""

from django.conf import settings
from django.utils import timezone


def now():
    if settings.DEV_TOOLS:
        try:
            from devtools.models import DevState

            fake = DevState.load().now()
            if fake:
                return fake
        except Exception:  # table missing during migrations
            pass
    return timezone.now()
