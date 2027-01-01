"""Accounts, people, clubs and team player lists."""

import secrets

from django import forms
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import SetPasswordForm
from django.core.exceptions import PermissionDenied
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from .. import clock, policies
from ..forms import ClubForm, PersonForm, QuickPlayerForm
from ..models.people import make_username
from ..services.accounts import create_login, reset_password
from ..services.photos import PhotoFormMixin, remove_photo
from ..models import (AuditLog, Club, ClubMembership, GameEvent, Invitation, Official, Person, Team, TeamPlayer,
                      User)
from .manage import admin_required
from django.utils.translation import gettext as _, gettext_lazy, ngettext

# --- invitations -----------------------------------------------------------------------------


def send_invitation(request, person: Person, email: str) -> Invitation:
    inv = Invitation.objects.create(person=person, email=email.lower(), token=secrets.token_urlsafe(32),
                                    created_by=request.user if request.user.is_authenticated else None)
    url = request.build_absolute_uri(reverse("invite", args=[inv.token]))
    send_mail(_("Your Spital Cup login"),
              _("Hi %(name)s,\n\nset up your login for the Spital Cup here:\n%(url)s\n\n"
                "The link is valid for %(days)s days.") % {"name": person.first_name, "url": url,
                                                           "days": Invitation.VALID_DAYS}, None, [inv.email])
    return inv


def invite(request, token):
    inv = get_object_or_404(Invitation, token=token)
    if not inv.is_valid:
        return render(request, "cup/message.html", {"title": "Link expired",
                                                    "text": "Please ask an organiser for a new link.",
                                                    "now": clock.now()})
    user = inv.person.user or User.objects.filter(email=inv.email).first() or User(email=inv.email)
    if user.pk and getattr(user, "person", None) not in (None, inv.person):
        # the address belongs to someone else's login: never take it over through an invitation
        return render(request, "cup/message.html", {"title": _("Link not valid"),
                                                    "text": _("Please ask an organiser for a new link."),
                                                    "now": clock.now()})
    if not user.username:
        user.username = make_username(inv.person.first_name, inv.person.last_name)
    form = SetPasswordForm(user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            user = form.save(commit=False)
            user.must_change_password = False
            user.save()
            inv.person.user = user
            inv.person.save(update_fields=["user"])
            inv.used_at = timezone.now()
            inv.save(update_fields=["used_at"])
        login(request, user, backend="cup.backends.EmailOrUsernameBackend")
        messages.success(request, _("Welcome! Your login is ready."))
        return redirect("home")
    return render(request, "cup/invite.html", {"form": form, "inv": inv, "now": clock.now()})


class SetupForm(SetPasswordForm):
    """First login with a password an organiser made: choose an own one, optionally add an email."""

    email = forms.EmailField(required=False, label=gettext_lazy("Email (optional)"),
                             help_text=gettext_lazy("With an email you can reset a forgotten password yourself."))

    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip().lower()
        if email and User.objects.filter(email=email).exclude(pk=self.user.pk).exists():
            raise forms.ValidationError(_("This email belongs to another login."))
        return email

    def clean_new_password1(self):
        password = self.cleaned_data.get("new_password1")
        if password and password.lower() == self.user.username.lower():
            raise forms.ValidationError(_("Please don't use your user name as password."))
        return password


@login_required
def account_setup(request):
    from django.contrib.auth import update_session_auth_hash

    if not request.user.must_change_password:
        return redirect("home")
    form = SetupForm(request.user, request.POST or None,
                     initial={"email": request.user.email or ""})
    if request.method == "POST" and form.is_valid():
        user = form.save(commit=False)
        if form.cleaned_data.get("email"):
            user.email = form.cleaned_data["email"]
        user.must_change_password = False
        user.save()
        update_session_auth_hash(request, user)
        messages.success(request, _("Your password is saved. Welcome!"))
        return redirect("home")
    return render(request, "cup/account_setup.html", {"form": form, "now": clock.now()})


class AccountForm(PhotoFormMixin):
    first_name = forms.CharField(max_length=80, label=gettext_lazy("First name"))
    last_name = forms.CharField(max_length=80, required=False, label=gettext_lazy("Last name"))
    has_dogs = forms.BooleanField(required=False, label=gettext_lazy("I have a dog (or several)"),
                                  widget=forms.CheckboxInput(attrs={"class": "form-check-input"}))
    has_cats = forms.BooleanField(required=False, label=gettext_lazy("I have a cat (or several)"),
                                  widget=forms.CheckboxInput(attrs={"class": "form-check-input"}))
    language = forms.ChoiceField(choices=[("", gettext_lazy("Tournament default")), ("en", "English"), ("de", "Deutsch")],
                                 required=False, label=gettext_lazy("Language"))

    field_order = ["first_name", "last_name", "photo", "remove_photo", "has_dogs", "has_cats", "language"]


@login_required
def account(request):
    person = getattr(request.user, "person", None)
    form = AccountForm(request.POST or None, request.FILES or None, initial={
        "first_name": person.first_name if person else "", "last_name": person.last_name if person else "",
        "has_dogs": person.has_dogs if person else False, "has_cats": person.has_cats if person else False,
        "language": request.user.language})
    if request.method == "POST" and form.is_valid():
        if person is None:
            person = Person.objects.create(first_name=form.cleaned_data["first_name"], user=request.user)
        person.first_name = form.cleaned_data["first_name"]
        person.last_name = form.cleaned_data["last_name"]
        person.has_dogs = form.cleaned_data["has_dogs"]
        person.has_cats = form.cleaned_data["has_cats"]
        person.save()
        form.save_photo(person)
        request.user.language = form.cleaned_data["language"]
        request.user.save(update_fields=["language"])
        messages.success(request, _("Saved."))
        return redirect("account")
    return render(request, "cup/account.html", {"form": form, "person": person, "now": clock.now(), "tab": "more"})


# --- people (admins) ------------------------------------------------------------------------------


@admin_required
def people(request):
    q = request.GET.get("q", "").strip()
    qs = Person.objects.select_related("user")
    if q:
        qs = qs.filter(Q(first_name__icontains=q) | Q(last_name__icontains=q) | Q(user__email__icontains=q) | Q(user__username__icontains=q))
    return render(request, "cup/manage/people.html", {"people": qs[:200], "q": q, "now": clock.now(),
                                                       "tab": "manage", "total": Person.objects.count()})


@admin_required
def person_edit(request, pk=None):
    person = get_object_or_404(Person, pk=pk) if pk else Person()
    credentials = None  # a password made here is shown once, in this response only
    saving = request.method == "POST" and request.POST.get("action", "save") == "save"
    form = PersonForm(request.POST if saving else None, request.FILES if saving else None, instance=person,
                      initial={"email": person.user.email if person.pk and person.user else ""})
    if request.method == "POST":
        action = request.POST.get("action", "save")
        if action == "save" and form.is_valid():
            with transaction.atomic():
                person = form.save()
                form.save_photo(person)
                email = (form.cleaned_data.get("email") or "").lower()
                user = person.user
                if not email and user and user.email:
                    user.email = None  # login stays (user name); password resets then only by an organiser
                    user.save(update_fields=["email"])
                elif email and user and user.email != email:
                    if User.objects.filter(email=email).exclude(pk=user.pk).exists():
                        messages.error(request, _("This email belongs to another login."))
                        return redirect("person_edit", person.pk)
                    user.email = email
                    user.save(update_fields=["email"])
                elif email and not user:
                    if User.objects.filter(email=email).exists():
                        messages.error(request, _("This email belongs to another login."))
                        return redirect("person_edit", person.pk)
                    send_invitation(request, person, email)
                    messages.info(request, _("Invitation sent to %(email)s.") % {"email": email})
                if user and "is_admin" in request.POST:
                    user.is_staff = user.is_superuser = request.POST.get("is_admin") == "1"
                    user.is_active = request.POST.get("is_active") == "1"
                    if user == request.user:
                        user.is_staff = user.is_active = True  # never lock yourself out
                    user.save()
            messages.success(request, _("Saved."))
            return redirect("person_edit", person.pk)
        if action == "set_password" and person.user:
            password, emailed = reset_password(person.user, request.user, request)
            credentials = {"username": person.user.username, "password": password, "emailed": emailed,
                           "email": person.user.email}
        if action == "create_login" and person.pk and not person.user:
            user, password = create_login(person, request.user)
            credentials = {"username": user.username, "password": password, "new": True}
        if action == "invite" and request.POST.get("email"):
            email = request.POST["email"].strip().lower()
            owner = User.objects.filter(email=email).first()
            if owner and owner != person.user:
                messages.error(request, _("This email belongs to another login."))
                return redirect("person_edit", person.pk)
            send_invitation(request, person, email)
            messages.info(request, _("Invitation sent."))
            return redirect("person_edit", person.pk)
        other_id = next((x for x in request.POST.getlist("other") if x.strip().isdigit()), None)
        if action == "merge" and other_id and int(other_id) != person.pk:
            other = get_object_or_404(Person, pk=other_id)
            merge_people(person, other)
            messages.success(request, _("%(other)s merged into %(person)s.") % {"other": other, "person": person})
            return redirect("person_edit", person.pk)
    candidates = []
    if person.pk:
        candidates = Person.objects.filter(last_name__iexact=person.last_name).exclude(pk=person.pk)[:20]
    return render(request, "cup/manage/person.html", {
        "form": form, "person": person, "now": clock.now(), "tab": "manage", "candidates": candidates,
        "credentials": credentials,
        "entries": person.team_entries.select_related("team__tournament", "team__club") if person.pk else [],
        "invitations": person.invitations.all() if person.pk else []})


@transaction.atomic
def merge_people(keep: Person, other: Person) -> None:
    """Move everything from `other` to `keep` and delete `other` (duplicate clean-up)."""
    for tp in TeamPlayer.objects.filter(person=other):
        mine = TeamPlayer.objects.filter(team=tp.team, person=keep).first()
        if mine:
            for field in ("total_goals", "total_assists", "total_pim"):
                if getattr(tp, field) is not None:
                    setattr(mine, field, (getattr(mine, field) or 0) + getattr(tp, field))
            mine.save()
            tp.delete()
        else:
            tp.person = keep
            tp.save()
    for m in ClubMembership.objects.filter(person=other):
        if ClubMembership.objects.filter(club=m.club, person=keep).exists():
            m.delete()
        else:
            m.person = keep
            m.save()
    GameEvent.objects.filter(player=other).update(player=keep)
    GameEvent.objects.filter(assist=other).update(assist=keep)
    if other.user and not keep.user:
        keep.user, other.user = other.user, None
        other.save(update_fields=["user"])
        keep.save(update_fields=["user"])
    if other.photo and not keep.photo:
        keep.photo, keep.photo_small = other.photo.name, other.photo_small.name
    elif other.photo:
        remove_photo(other)
    keep.has_dogs, keep.has_cats = keep.has_dogs or other.has_dogs, keep.has_cats or other.has_cats
    keep.save(update_fields=["photo", "photo_small", "has_dogs", "has_cats"])
    AuditLog.objects.create(action="merge_people", detail={"kept": keep.pk, "removed": other.pk, "name": str(other)})
    other.delete()


# --- clubs (admins) --------------------------------------------------------------------------------


def split_club(club: Club, name: str, teams: list, member_ids: list) -> Club:
    """Move some tournaments (teams, with their players) and members to a new club."""
    new = Club.objects.create(name=name, logo=club.logo.name if club.logo else "")
    for team in teams:
        if team.name == name:
            team.name = ""  # the new club carries that name now
        team.club = new
        team.save()
    ClubMembership.objects.filter(club=club, pk__in=member_ids).update(club=new)
    AuditLog.objects.create(action="split_club", detail={"from": club.pk, "new": new.pk, "teams": [t.pk for t in teams]})
    return new


def merge_clubs(keep: Club, other: Club) -> None:
    """Move all teams and members of `other` to `keep` and delete `other` (duplicates, renamed clubs).

    Past teams keep showing the name they played under. Not possible if both clubs played
    in the same tournament (then they really were two teams)."""
    both = Team.objects.filter(club=keep, tournament__in=other.teams.values("tournament")).select_related("tournament")
    if both.exists():
        raise ValueError(_("Both clubs played in %(cups)s, so they can't be one club.")
                         % {"cups": ", ".join(tm.tournament.name for tm in both)})
    for team in other.teams.all():
        if not team.name and other.name != keep.name:
            team.name = other.name  # history shows the old name
        if not team.logo and other.logo and other.logo.name != keep.logo.name:
            team.logo = other.logo.name
        team.club = keep
        team.save()
    for m in ClubMembership.objects.filter(club=other):
        if ClubMembership.objects.filter(club=keep, person=m.person).exists():
            m.delete()
        else:
            m.club = keep
            m.save()
    if not keep.logo and other.logo:
        keep.logo = other.logo.name
        keep.save(update_fields=["logo"])
    AuditLog.objects.create(action="merge_clubs", detail={"kept": keep.pk, "removed": other.pk, "name": other.name})
    other.delete()


@admin_required
def clubs(request):
    return render(request, "cup/manage/clubs.html", {"clubs": Club.objects.all(), "now": clock.now(),
                                                      "tab": "manage"})


@admin_required
def club_edit(request, pk=None):
    club = get_object_or_404(Club, pk=pk) if pk else Club()
    form = ClubForm(request.POST or None, request.FILES or None, instance=club)
    if request.method == "POST":
        action = request.POST.get("action", "save")
        if action == "save" and form.is_valid():
            club = form.save()
            messages.success(request, _("Saved."))
            return redirect("club_edit", club.pk)
        if action == "merge" and request.POST.get("other"):
            other = get_object_or_404(Club, pk=request.POST["other"])
            try:
                with transaction.atomic():
                    merge_clubs(club, other)
                messages.success(request, _("%(name)s was merged into %(name2)s.") % {"name": other.name, "name2": club.name})
            except ValueError as exc:
                messages.error(request, str(exc))
            return redirect("club_edit", club.pk)
        if action == "split":
            name = request.POST.get("name", "").strip()
            teams = list(club.teams.filter(pk__in=[x for x in request.POST.getlist("team") if x.isdigit()]))
            if not name or not teams:
                messages.error(request, _("Enter a name and tick at least one tournament."))
            elif Club.objects.filter(name__iexact=name).exists():
                messages.error(request, _("A club called %(name)s exists already. Use merge there instead.") % {"name": name})
            elif len(teams) == club.teams.count():
                messages.error(request, _("Leave at least one tournament with this club (or just rename it)."))
            else:
                with transaction.atomic():
                    new = split_club(club, name, teams, [int(x) for x in request.POST.getlist("member") if x.isdigit()])
                messages.success(request, ngettext("%(name)s is now a separate club with %(n)s tournament.",
                                                  "%(name)s is now a separate club with %(n)s tournaments.", len(teams))
                                         % {"name": new.name, "n": len(teams)})
                return redirect("club_edit", new.pk)
            return redirect("club_edit", club.pk)
        if action == "remove_member":
            ClubMembership.objects.filter(club=club, pk=request.POST.get("membership")).update(until=clock.now().date())
            return redirect("club_edit", club.pk)
        if action == "add_member" and request.POST.get("person"):
            m, created = ClubMembership.objects.get_or_create(club=club, person_id=request.POST["person"],
                                                              defaults={"since": clock.now().date()})
            if not created:
                m.until = None
                m.save()
            return redirect("club_edit", club.pk)
    members = club.memberships.select_related("person") if club.pk else []
    return render(request, "cup/manage/club.html", {"form": form, "club": club, "members": members,
                                                     "now": clock.now(), "tab": "manage",
                                                     "people": Person.objects.all() if club.pk else [],
                                                     "other_clubs": Club.objects.exclude(pk=club.pk) if club.pk else [],
                                                     "history": club.teams.select_related("tournament")
                                                     .order_by("-tournament__date") if club.pk else []})


# --- team player list (officials and admins) ------------------------------------------------------------


@login_required
def team_players(request, pk):
    team = get_object_or_404(Team.objects.select_related("tournament", "club"), pk=pk)
    if not policies.can_manage_team(request.user, team):
        raise PermissionDenied
    t = team.tournament
    can_create = policies.can_create_players(request.user, team)
    quick = QuickPlayerForm(request.POST if request.POST.get("action") == "quick" else None)
    credentials = None  # shown once, in this response only
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "quick" and not can_create:
            raise PermissionDenied
        with transaction.atomic():
            if action == "quick" and quick.is_valid():
                d = quick.cleaned_data
                person = Person.objects.create(first_name=d["first_name"], last_name=d["last_name"])
                TeamPlayer.objects.create(team=team, person=person, number=d["number"])
                ClubMembership.objects.get_or_create(club=team.club, person=person, defaults={"since": t.date})
                if d["email"]:
                    if User.objects.filter(email=d["email"].lower()).exists():
                        messages.warning(request, _("This email already has a login; no invitation sent."))
                    else:
                        send_invitation(request, person, d["email"])
                elif d["create_login"] and policies.is_admin(request.user):
                    user, password = create_login(person, request.user)
                    credentials = {"name": person.full_name, "username": user.username, "password": password}
                messages.success(request, _("%(person)s added.") % {"person": person})
            elif action == "add":
                ids = [pid for pid in request.POST.getlist("person") if pid.isdigit()]
                if not ids:
                    messages.warning(request, _("Choose at least one player."))
                    return redirect("team_players", team.pk)
                added = 0
                for pid in ids:
                    person = get_object_or_404(Person, pk=pid)
                    elsewhere = TeamPlayer.objects.filter(person=person, team__tournament=t).exclude(
                        team=team).select_related("team__club").first()
                    if elsewhere:  # one team per person and cup
                        messages.error(request, _("%(person)s already plays for %(team)s in this cup.")
                                       % {"person": person, "team": elsewhere.team.display_name})
                        continue
                    TeamPlayer.objects.get_or_create(team=team, person=person)
                    ClubMembership.objects.get_or_create(club=team.club, person=person, defaults={"since": t.date})
                    added += 1
                if added:
                    messages.success(request, _("Players added."))
            elif action == "save":
                for tp in team.players.all():
                    num = request.POST.get(f"num_{tp.id}", "")
                    tp.number = int(num) if num.isdigit() else None
                    tp.note = request.POST.get(f"note_{tp.id}", "")[:60]
                    tp.save()
                messages.success(request, _("Saved."))
            elif action == "remove":
                tp = get_object_or_404(TeamPlayer, pk=request.POST.get("entry"), team=team)
                if tp.has_totals or GameEvent.objects.filter(Q(player=tp.person) | Q(assist=tp.person), team=team,
                                            deleted_at__isnull=True).exists():
                    messages.error(request, _("This player already has goals or penalties in this tournament."))
                else:
                    tp.delete()
            elif action == "officials" and policies.is_admin(request.user):
                ids = [int(x) for x in request.POST.getlist("official") if x.isdigit()]
                Official.objects.filter(team=team).exclude(user_id__in=ids).delete()
                for uid in ids:
                    existing = Official.objects.filter(tournament=t, user_id=uid).first()
                    if existing and existing.team_id != team.id:
                        messages.error(request, _("%(user)s is already an official of %(team)s.") % {"user": existing.user, "team": existing.team})
                        continue
                    Official.objects.get_or_create(tournament=t, team=team, user_id=uid)
                messages.success(request, _("Officials saved."))
            t.bump()
        if credentials is None:
            return redirect("team_players", team.pk)
        quick = QuickPlayerForm()
    on_team = set(team.players.values_list("person_id", flat=True))
    members = [m.person for m in team.club.memberships.filter(until__isnull=True).select_related("person")
               if m.person_id not in on_team]
    others = Person.objects.exclude(id__in=on_team).exclude(id__in=[p.id for p in members])
    previous = Team.objects.filter(club=team.club).exclude(pk=team.pk).order_by("-tournament__date").first()
    if request.GET.get("copy") and previous:
        for tp in previous.players.all():
            TeamPlayer.objects.get_or_create(team=team, person=tp.person, defaults={"number": tp.number,
                                                                                  "note": tp.note})
        messages.success(request, _("Players copied from %(tournament)s.") % {"tournament": previous.tournament})
        return redirect("team_players", team.pk)
    users = User.objects.filter(person__team_entries__team=team).distinct()
    return render(request, "cup/team_players.html", {
        "team": team, "t": t, "players": team.players.select_related("person__user"), "members": members,
        "others": others, "quick": quick, "can_create": can_create, "now": clock.now(), "tab": "me", "previous": previous,
        "is_admin": policies.is_admin(request.user), "own_team": policies.my_team(request.user, t) == team, "users": users,
        "officials": set(team.officials.values_list("user_id", flat=True)), "credentials": credentials})
