from django import forms
from django.conf import settings
from django.utils.translation import gettext_lazy

from .engine.rules import DEFAULT_RULES, RULE_CHOICES, RULE_LABELS, clean_overrides
from .engine.standings import POINT_SYSTEM_LABELS, TIEBREAKERS
from .services.photos import PhotoFormMixin
from .models import Club, Game, Person, SiteSettings, Tournament


class TournamentForm(forms.ModelForm):
    rinks = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), required=False,
                            label=gettext_lazy("Rinks"), help_text=gettext_lazy("One rink per line, e.g. Feld 1"))

    class Meta:
        model = Tournament
        fields = ["name", "series", "date", "venue", "published", "points_system", "language",
                  "secretariat_by_players", "duty_referees", "reopen_minutes", "info", "stats_mode", "live_secretariat"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"), "info": forms.Textarea(attrs={"rows": 2})}
        labels = {"name": gettext_lazy("Name"), "series": gettext_lazy("Series"), "date": gettext_lazy("Date"), "venue": gettext_lazy("Venue"),
                  "published": gettext_lazy("Published"), "points_system": gettext_lazy("Points system"), "language": gettext_lazy("Language"),
                  "secretariat_by_players": gettext_lazy("Players run the secretariat"),
                  "duty_referees": gettext_lazy("Secretariat team also referees"),
                  "reopen_minutes": gettext_lazy("Reopen window (min)"), "info": gettext_lazy("Info"),
                  "stats_mode": gettext_lazy("Player statistics"),
                  "live_secretariat": gettext_lazy("Live match secretariat")}
        help_texts = {"series": gettext_lazy("Event series, e.g. Spital Cup or USI-Turnier"),
                      "published": gettext_lazy("Visible to everyone, not only admins"),
                      "secretariat_by_players": gettext_lazy("Players of the duty team may also run the match secretariat"),
                      "duty_referees": gettext_lazy("Shown with the duty as information. Referees can still be entered for single games."),
                      "reopen_minutes": gettext_lazy("How long officials can reopen a finished game"),
                      "info": gettext_lazy("Short note shown on the tournament page"),
                      "stats_mode": gettext_lazy("Without statistics, players get a dash instead of zeros. Totals are entered once per player after the cup."),
                      "live_secretariat": gettext_lazy("Switched off, the same people only enter the final result of each game.")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["points_system"].choices = list(POINT_SYSTEM_LABELS.items())
        self.fields["language"].choices = settings.LANGUAGES
        if self.instance.pk:
            self.fields["rinks"].initial = "\n".join(r.name for r in self.instance.rinks.all())


def tiebreaker_choices():
    return [("", "—")] + list(TIEBREAKERS.items())


class RulesForm(forms.Form):
    """All rule fields; `inherit=True` makes every field optional (empty = inherited)."""

    def __init__(self, *args, inherit=False, initial_rules=None, inherited=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.inherit = inherit
        initial_rules = initial_rules or {}
        for key, default in DEFAULT_RULES.items():
            label = RULE_LABELS[key]
            base = (inherited or {}).get(key, default)
            if key in RULE_CHOICES:
                choices = list(RULE_CHOICES[key])
                if inherit:
                    choices = [("", gettext_lazy("Inherit (%(value)s)") % {"value": dict(choices).get(base, base)})] + choices
                field = forms.ChoiceField(label=label, choices=choices, required=False)
            elif isinstance(default, bool):
                choices = [("1", gettext_lazy("Yes")), ("0", gettext_lazy("No"))]
                if inherit:
                    choices = [("", gettext_lazy("Inherit (%(value)s)") % {"value": gettext_lazy("Yes") if base else gettext_lazy("No")})] + choices
                field = forms.ChoiceField(label=label, choices=choices, required=False)
            else:
                field = forms.IntegerField(label=label, min_value=0, max_value=999, required=not inherit,
                                           widget=forms.NumberInput(attrs={"placeholder": base if inherit else ""}))
            self.fields[f"rule_{key}"] = field
            value = initial_rules.get(key, None if inherit else default)
            if isinstance(value, bool):
                value = "1" if value else "0"
            self.fields[f"rule_{key}"].initial = value

    def rules(self) -> dict:
        raw = {}
        for key in DEFAULT_RULES:
            value = self.cleaned_data.get(f"rule_{key}")
            if value in (None, ""):
                continue
            if isinstance(DEFAULT_RULES[key], bool):
                value = value == "1"
            raw[key] = value
        return clean_overrides(raw)


class ClubForm(forms.ModelForm):
    class Meta:
        model = Club
        fields = ["name", "short_name", "logo", "color", "active"]
        labels = {"name": gettext_lazy("Name"), "short_name": gettext_lazy("Short name"), "logo": gettext_lazy("Logo"), "color": gettext_lazy("Colour"),
                  "active": gettext_lazy("Active")}
        help_texts = {"short_name": gettext_lazy("For tight spaces, e.g. FFC"), "color": gettext_lazy("Hex colour, e.g. #1d2b38")}


class PersonForm(PhotoFormMixin, forms.ModelForm):
    email = forms.EmailField(required=False, label=gettext_lazy("Email"),
                             help_text=gettext_lazy("Optional. For someone without a login, an invitation to set one up is sent."))

    class Meta:
        model = Person
        fields = ["first_name", "last_name"]  # the photo is saved by save_photo()
        labels = {"first_name": gettext_lazy("First name"), "last_name": gettext_lazy("Last name")}

    field_order = ["first_name", "last_name", "email", "photo", "remove_photo"]


class QuickPlayerForm(forms.Form):
    first_name = forms.CharField(max_length=80, label=gettext_lazy("First name"))
    last_name = forms.CharField(max_length=80, required=False, label=gettext_lazy("Last name"))
    number = forms.IntegerField(required=False, min_value=0, max_value=999, label=gettext_lazy("Number"))
    email = forms.EmailField(required=False, label=gettext_lazy("Email"),
                             help_text=gettext_lazy("Optional: sends an invitation to set up a login"))
    create_login = forms.BooleanField(required=False, label=gettext_lazy("Without email: create a login (user name and password are shown once, to pass on)"))


class GameEditForm(forms.ModelForm):
    start = forms.DateTimeField(required=False, widget=forms.DateTimeInput(attrs={"type": "datetime-local"},
                                                                           format="%Y-%m-%dT%H:%M"))

    class Meta:
        model = Game
        fields = ["code", "start", "rink", "referee", "status", "result_type", "forfeit_winner"]
        labels = {"code": gettext_lazy("Code"), "start": gettext_lazy("Start"), "rink": gettext_lazy("Rink"), "referee": gettext_lazy("Referees"),
                  "status": gettext_lazy("Status"), "result_type": gettext_lazy("Result type"), "forfeit_winner": gettext_lazy("Forfeit winner")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["rink"].queryset = self.instance.tournament.rinks.all()


class SiteLinksForm(forms.ModelForm):
    instagram_url = forms.URLField(
        required=False, assume_scheme="https", label=gettext_lazy("Instagram link"),
        help_text=gettext_lazy("Shown to everyone in the footer and under More."),
        widget=forms.URLInput(attrs={"class": "form-control", "placeholder": "https://www.instagram.com/…"}))
    whatsapp_url = forms.URLField(
        required=False, assume_scheme="https", label=gettext_lazy("WhatsApp group link"),
        help_text=gettext_lazy("Shown only to logged-in users."),
        widget=forms.URLInput(attrs={"class": "form-control", "placeholder": "https://chat.whatsapp.com/…"}))

    class Meta:
        model = SiteSettings
        fields = ["instagram_url", "whatsapp_url"]
