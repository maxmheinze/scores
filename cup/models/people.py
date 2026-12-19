from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.contrib.auth.models import PermissionsMixin
from django.db import models
from django.utils import timezone


class UserManager(BaseUserManager):
    use_in_migrations = True

    def create_user(self, email, password=None, **extra):
        if not email:
            raise ValueError("An email address is required")
        user = self.model(email=self.normalize_email(email).lower(), **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra):
        extra.update(is_staff=True, is_superuser=True)
        return self.create_user(email, password, **extra)


class User(AbstractBaseUser, PermissionsMixin):
    """A login. Admins (organisers) have is_staff. Everything else hangs off Person."""

    email = models.EmailField(unique=True)
    username = models.CharField(max_length=40, null=True, blank=True,
                                help_text="Optional second way to log in (the user name from Zuluru); no @")
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField("admin", default=False, help_text="Organiser with all rights.")
    date_joined = models.DateTimeField(default=timezone.now)
    language = models.CharField(max_length=5, blank=True)
    legacy_id = models.IntegerField(null=True, blank=True, unique=True)

    objects = UserManager()

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"

    class Meta:
        ordering = ["email"]
        constraints = [models.UniqueConstraint(models.functions.Lower("username"), name="unique_username_ci")]

    def __str__(self):
        return self.email

    @property
    def is_admin(self) -> bool:
        return self.is_active and self.is_staff


class Person(models.Model):
    """Anyone who plays or officiates. May exist without a login."""

    first_name = models.CharField(max_length=80)
    last_name = models.CharField(max_length=80, blank=True)
    user = models.OneToOneField(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="person")
    photo = models.ImageField(upload_to="people/", blank=True)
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
