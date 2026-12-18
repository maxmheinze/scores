"""Competition rules.

Rules are stored as small JSON dicts on the tournament, stage, group/bracket and matchup.
A lower level only stores the values it changes; everything else is inherited.
"""

from dataclasses import dataclass, fields

DEFAULT_RULES = {
    "periods": 2,
    "period_minutes": 10,
    "effective_time": False,  # stopped clock
    "break_minutes": 2,
    "overtime": False,
    "overtime_minutes": 5,
    "overtime_format": "sudden_death",  # sudden_death | full
    "shootout": False,
    "shootout_shooters": 3,
    "shootout_format": "goalie",  # goalie (1 vs 1) | empty_net
    "minor_minutes": 2,
    "major_minutes": 5,
    "personal_minutes": 10,
    "timeouts": 0,
    "slot_minutes": 25,
    "game_minutes": 20,  # information only
    "forfeit_goals": 5,
}

RULE_LABELS = {
    "periods": "Periods",
    "period_minutes": "Period length (min)",
    "effective_time": "Effective (stopped) time",
    "break_minutes": "Break between periods (min)",
    "overtime": "Overtime if tied",
    "overtime_minutes": "Overtime length (min)",
    "overtime_format": "Overtime format",
    "shootout": "Shootout if still tied",
    "shootout_shooters": "Shooters per team",
    "shootout_format": "Shootout format",
    "minor_minutes": "Minor penalty (min)",
    "major_minutes": "Major penalty (min)",
    "personal_minutes": "Personal penalty (min)",
    "timeouts": "Timeouts per team",
    "slot_minutes": "Slot length (min)",
    "game_minutes": "Game length (min, information)",
    "forfeit_goals": "Forfeit score (goals)",
}

RULE_CHOICES = {
    "overtime_format": [("sudden_death", "Sudden death"), ("full", "Full length")],
    "shootout_format": [("goalie", "1 vs 1 with goalie"), ("empty_net", "Without goalie")],
}


@dataclass(frozen=True)
class Rules:
    periods: int
    period_minutes: int
    effective_time: bool
    break_minutes: int
    overtime: bool
    overtime_minutes: int
    overtime_format: str
    shootout: bool
    shootout_shooters: int
    shootout_format: str
    minor_minutes: int
    major_minutes: int
    personal_minutes: int
    timeouts: int
    slot_minutes: int
    game_minutes: int
    forfeit_goals: int

    @property
    def period_seconds(self) -> int:
        return self.period_minutes * 60

    @property
    def regulation_seconds(self) -> int:
        return self.periods * self.period_seconds

    def as_dict(self) -> dict:
        return {f.name: getattr(self, f.name) for f in fields(self)}


def clean_overrides(raw: dict | None) -> dict:
    """Keep only known keys, coerced to the type of the default value."""
    result = {}
    for key, value in (raw or {}).items():
        if key not in DEFAULT_RULES or value is None or value == "":
            continue
        default = DEFAULT_RULES[key]
        if isinstance(default, bool):
            value = value in (True, "1", "true", "on", 1)
        elif isinstance(default, int):
            value = int(value)
        else:
            value = str(value)
        result[key] = value
    return result


def merge_rules(*levels: dict | None) -> Rules:
    """Merge rule overrides from the most general to the most specific level."""
    merged = dict(DEFAULT_RULES)
    for level in levels:
        merged.update(clean_overrides(level))
    return Rules(**merged)
