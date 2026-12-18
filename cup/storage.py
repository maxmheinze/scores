"""Local development: static URLs carry the file's modification time (?v=...),
so the browser loads a changed CSS/JS file at once instead of a cached copy."""

import os

from django.contrib.staticfiles import finders
from django.contrib.staticfiles.storage import StaticFilesStorage


class DevStaticStorage(StaticFilesStorage):
    def url(self, name):
        url = super().url(name)
        path = finders.find(name)
        if path and isinstance(path, str):
            url += f"?v={int(os.path.getmtime(path))}"
        return url
