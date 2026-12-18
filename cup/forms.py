from django import forms
from django.conf import settings

from .engine.rules import DEFAULT_RULES, RULE_CHOICES, RULE_LABELS, clean_overrides
from .engine.standings import POINT_SYSTEM_LABELS, TIEBREAKERS
from .models import Club, Game, Person, Tournament


class TournamentForm(forms.ModelForm):
    rinks = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), required=False,
                            help_text="One rink per line, e.g. Feld 1")

    class Meta:
        model = Tournament
        fields = ["name", "series", "date", "venue", "published", "points_system", "language",
                  "secretariat_by_players", "reopen_minutes", "info"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"}), "info": forms.Textarea(attrs={"rows": 2})}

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
                    choices = [("", f"Inherit ({dict(choices).get(base, base)})")] + choices
                field = forms.ChoiceField(label=label, choices=choices, required=False)
            elif isinstance(default, bool):
                choices = [("1", "Yes"), ("0", "No")]
                if inherit:
                    choices = [("", f"Inherit ({'Yes' if base else 'No'})")] + choices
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


class PersonForm(forms.ModelForm):
    email = forms.EmailField(required=False, help_text="Needed to log in. An invitation is sent when set.")

    class Meta:
        model = Person
        fields = ["first_name", "last_name", "photo"]


class QuickPlayerForm(forms.Form):
    first_name = forms.CharField(max_length=80)
    last_name = forms.CharField(max_length=80, required=False)
    number = forms.IntegerField(required=False, min_value=0, max_value=999)
    email = forms.EmailField(required=False, help_text="Optional: sends an invitation to set up a login")


class GameEditForm(forms.ModelForm):
    start = forms.DateTimeField(required=False, widget=forms.DateTimeInput(attrs={"type": "datetime-local"},
                                                                           format="%Y-%m-%dT%H:%M"))

    class Meta:
        model = Game
        fields = ["code", "start", "rink", "referee", "status", "result_type", "forfeit_winner"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["rink"].queryset = self.instance.tournament.rinks.all()
