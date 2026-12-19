"""Logins made by organisers: created without an email, or a new password set for someone.

The password is shown once to the organiser (to pass on, e.g. in the team chat) and never stored
in readable form. People with such a password choose their own one at the next login."""

from __future__ import annotations

from contextlib import nullcontext

from django.core.mail import send_mail
from django.urls import reverse
from django.utils.translation import gettext as _, override

from ..models import AuditLog, Person, User
from ..models.people import make_password, make_username


def create_login(person: Person, by: User) -> tuple[User, str]:
    """A login without email for a person who has none yet. Returns (user, password)."""
    password = make_password()
    user = User.objects.create_user(None, password, username=make_username(person.first_name, person.last_name),
                                    must_change_password=True)
    person.user = user
    person.save(update_fields=["user"])
    AuditLog.objects.create(user=by, action="login_created", detail={"person": person.pk, "username": user.username})
    return user, password


def reset_password(user: User, by: User, request=None) -> tuple[str, bool]:
    """Set a new random password. Returns (password, emailed)."""
    password = make_password()
    user.set_password(password)
    user.must_change_password = True
    user.save(update_fields=["password", "must_change_password"])
    emailed = False
    if user.email:
        url = request.build_absolute_uri(reverse("login")) if request else ""
        name = user.person.first_name if hasattr(user, "person") else user.username
        with override(user.language) if user.language else nullcontext():
            send_mail(_("Your new Spital Cup password"),
                      _("Hi %(name)s,\n\nan organiser set a new password for your Spital Cup login.\n\n"
                        "User name: %(username)s\nPassword: %(password)s\n\n"
                        "Log in here (with the user name or this email) and choose your own password:\n%(url)s")
                      % {"name": name, "username": user.username, "password": password, "url": url},
                      None, [user.email])
        emailed = True
    AuditLog.objects.create(user=by, action="password_reset", detail={"user": user.pk, "emailed": emailed})
    return password, emailed
