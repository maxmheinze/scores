import re
import secrets
import unicodedata

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.contrib.auth.models import PermissionsMixin
from django.db import models
from django.utils import timezone


def make_username(first_name: str = "", last_name: str = "", fallback: str = "") -> str:
    """A free user name, made like Zuluru's quick create: the first name in lower case; if taken,
    letters of the last name are added one by one, then numbers (anna, annab, annabe, …, annaberger2).
    Umlauts are written out (jürgen → juergen)."""

    def clean(text):
        text = (text or "").lower()
        for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
            text = text.replace(a, b)
        text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
        return re.sub(r"[^a-z0-9]", "", text)

    base = clean(first_name)[:30] or clean(fallback.split("@")[0])[:30] or "player"
    last = clean(last_name)[:9]
    name, i = base, 0
    while User.objects.filter(username__iexact=name).exists():
        name = base + last[:i + 1] if i < len(last) else f"{base}{last}{i - len(last) + 2}"
        i += 1
    return name


def make_password(length: int = 10) -> str:
    """Random password that is easy to read out and type (no 0/O, 1/l/I)."""
    alphabet = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(length))


class UserManager(BaseUserManager):
    use_in_migrations = True

    def create_user(self, email=None, password=None, username=None, **extra):
        email = self.normalize_email(email).lower() if email else None
        username = username or make_username(fallback=email or "")
        user = self.model(email=email, username=username, **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, username, password=None, email=None, **extra):
        extra.update(is_staff=True, is_superuser=True)
        return self.create_user(email, password, username=username, **extra)

    def get_by_natural_key(self, username):
        return self.get(username__iexact=username)


class User(AbstractBaseUser, PermissionsMixin):
    """A login. Admins (organisers) have is_staff. Everything else hangs off Person.

    Logs in with the user name or the email. The email is optional: organisers can create logins
    for players who never signed up (the password is shown once, to pass on)."""

    username = models.CharField(max_length=40, unique=True, help_text="Lower case, no @ (like on Zuluru)")
    email = models.EmailField(unique=True, null=True, blank=True)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField("admin", default=False, help_text="Organiser with all rights.")
    must_change_password = models.BooleanField(
        default=False, help_text="Password was made by an organiser: asked to choose an own one at the next login")
    date_joined = models.DateTimeField(default=timezone.now)
    language = models.CharField(max_length=5, blank=True)
    legacy_id = models.IntegerField(null=True, blank=True, unique=True)

    objects = UserManager()

    USERNAME_FIELD = "username"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS = []

    class Meta:
        ordering = ["username"]
        constraints = [models.UniqueConstraint(models.functions.Lower("username"), name="unique_username_ci")]

    def __str__(self):
        return self.username

    def save(self, *args, **kwargs):
        self.email = (self.email or "").strip().lower() or None
        super().save(*args, **kwargs)

    @property
    def is_admin(self) -> bool:
        return self.is_active and self.is_staff

    @property
    def display_name(self) -> str:
        """Full name for logged-in people, the user name for a login without a person."""
        person = getattr(self, "person", None)
        return person.full_name if person else self.username


class Person(models.Model):
    """Anyone who plays or officiates. May exist without a login."""

    first_name = models.CharField(max_length=80)
    last_name = models.CharField(max_length=80, blank=True)
    user = models.OneToOneField(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="person")
    # both files are made by services/photos.py from the upload (scaled down, no metadata)
    photo = models.ImageField(upload_to="people/", blank=True)
    photo_small = models.ImageField(upload_to="people/", blank=True, help_text="Square version for lists")
    has_dogs = models.BooleanField(default=False)
    has_cats = models.BooleanField(default=False)
    created = models.DateTimeField(auto_now_add=True)
    legacy_id = models.IntegerField(null=True, blank=True, unique=True)

    class Meta:
        ordering = ["last_name", "first_name"]

    def __str__(self):
        return self.full_name

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def public_name(self) -> str:
        """Shown to visitors who are not logged in: last name shortened."""
        if not self.last_name:
            return self.first_name
        return f"{self.first_name} {self.last_name[0]}."

    def name_for(self, viewer) -> str:
        return self.full_name if viewer is not None and viewer.is_authenticated else self.public_name


class Invitation(models.Model):
    """A one-time link to set up an account (password) for a person."""

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="invitations")
    email = models.EmailField()
    token = models.CharField(max_length=64, unique=True)
    created = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="+")
    used_at = models.DateTimeField(null=True, blank=True)

    VALID_DAYS = 30

    @property
    def is_valid(self) -> bool:
        return self.used_at is None and (timezone.now() - self.created).days < self.VALID_DAYS
