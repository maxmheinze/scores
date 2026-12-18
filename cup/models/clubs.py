from django.db import models
from django.utils.text import slugify

from .people import Person


class Club(models.Model):
    """A club exists across tournaments. In each tournament it takes part as a Team."""

    name = models.CharField(max_length=100, unique=True)
    short_name = models.CharField(max_length=12, blank=True, help_text="For tight spaces, e.g. FFC")
    slug = models.SlugField(max_length=110, unique=True)
    logo = models.ImageField(upload_to="logos/", blank=True)
    color = models.CharField(max_length=7, blank=True, help_text="Hex colour, e.g. #1d2b38")
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.name) or "club"
            slug, i = base, 2
            while Club.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug, i = f"{base}-{i}", i + 1
            self.slug = slug
        super().save(*args, **kwargs)

    @property
    def abbreviation(self) -> str:
        return self.short_name or "".join(w[0] for w in self.name.split()[:3]).upper()


class ClubMembership(models.Model):
    """Long-term membership: who belongs to a club, independent of single tournaments."""

    club = models.ForeignKey(Club, on_delete=models.CASCADE, related_name="memberships")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="club_memberships")
    since = models.DateField(null=True, blank=True)
    until = models.DateField(null=True, blank=True)

    class Meta:
        unique_together = [("club", "person")]
        ordering = ["person__last_name", "person__first_name"]

    def __str__(self):
        return f"{self.person} @ {self.club}"

    @property
    def is_current(self) -> bool:
        return self.until is None
