"""Penalty types, reasons (based on the IFF Rules of the Game) and power-play detection.

The reason list is a practical selection for the secretariat; adjust freely.
Labels are (English, German).
"""

from __future__ import annotations

from dataclasses import dataclass

PENALTY_TYPES = {
    # key: (label EN, label DE)
    "minor": ("2 min", "2 Min."),
    "double": ("2+2 min", "2+2 Min."),
    "major": ("5 min", "5 Min."),
    "personal": ("10 min personal", "10 Min. persönlich"),
    "match": ("Match penalty", "Matchstrafe"),
    "ps": ("Penalty shot", "Penalty"),
}

PENALTY_REASONS = {
    "hit_stick": ("Hitting the stick", "Stockschlag"),
    "hook": ("Hooking", "Haken"),
    "lift_stick": ("Lifting the stick", "Stock anheben"),
    "kick_stick": ("Kicking the stick", "Stock treten"),
    "push": ("Pushing", "Stoßen"),
    "hold": ("Holding", "Halten"),
    "obstruction": ("Obstruction", "Behinderung"),
    "high_stick": ("High stick", "Hoher Stock"),
    "high_kick": ("High kick", "Hoher Fuß"),
    "floor_play": ("Playing the ball lying or sitting", "Bodenspiel"),
    "hand_ball": ("Hand / head play", "Handspiel / Kopfspiel"),
    "jumping": ("Jumping", "Springen"),
    "distance": ("Wrong distance at free hit", "Falscher Abstand"),
    "substitution": ("Faulty substitution / too many players", "Wechselfehler"),
    "delay": ("Delaying the game", "Spielverzögerung"),
    "equipment": ("Faulty equipment", "Fehlerhafte Ausrüstung"),
    "protest": ("Protest", "Reklamieren"),
    "repeated": ("Repeated offences", "Wiederholte Vergehen"),
    "unsporting": ("Unsportsmanlike behaviour", "Unsportliches Verhalten"),
    "dangerous": ("Dangerous play", "Gefährliches Spiel"),
    "violent": ("Violent play", "Brutales Spiel"),
    "abuse": ("Abusive language / behaviour", "Beleidigung"),
    "other": ("Other", "Sonstiges"),
    "unknown": ("Unknown", "Unbekannt"),
}


def penalty_minutes(kind: str, minor: int = 2, major: int = 5, personal: int = 10) -> int:
    """Minutes counted in the statistics (PIM)."""
    return {
        "minor": minor,
        "double": 2 * minor,
        "major": major,
        "personal": personal,
        "match": major + 20,
        "ps": 0,
    }.get(kind, 0)


@dataclass
class Ev:
    """Minimal event for strength calculation."""

    id: object
    kind: str  # goal | penalty
    team: object
    seconds: int | None
    penalty_type: str = ""


def goal_strengths(events: list[Ev], minor: int = 2, major: int = 5) -> dict:
    """Return {goal id: 'pp' | 'sh' | ''} from the timed events of one game.

    - 2 min (and each half of 2+2) ends when the opponents score during it.
    - 5 min and match penalties are served in full.
    - 10 min personal penalties and penalty shots don't change the number of players.
    Untimed events are ignored.
    """
    timed = sorted((e for e in events if e.seconds is not None), key=lambda e: (e.seconds, e.kind != "penalty"))
    # segment: [team, start, end, releasable, chained_minutes]
    segments: list[list] = []
    result = {}
    for e in timed:
        t = e.seconds
        segments = _expire(segments, t)
        if e.kind == "penalty":
            if e.penalty_type == "minor":
                segments.append([e.team, t, t + minor * 60, True, 0])
            elif e.penalty_type == "double":
                segments.append([e.team, t, t + minor * 60, True, minor])
            elif e.penalty_type in ("major", "match"):
                segments.append([e.team, t, t + major * 60, False, 0])
            continue
        if e.kind != "goal":
            continue
        own = sum(1 for s in segments if s[0] == e.team and s[1] <= t)
        other = sum(1 for s in segments if s[0] != e.team and s[1] <= t)
        if own < other:
            result[e.id] = "pp"
            releasable = sorted((s for s in segments if s[0] != e.team and s[3] and s[1] <= t), key=lambda s: s[2])
            if releasable:
                seg = releasable[0]
                segments.remove(seg)
                if seg[4]:
                    segments.append([seg[0], t, t + seg[4] * 60, True, 0])
        elif own > other:
            result[e.id] = "sh"
        else:
            result[e.id] = ""
    return result


def _expire(segments: list[list], t: int) -> list[list]:
    """Drop finished penalties; an expired first half of a 2+2 becomes its second half."""
    active = []
    for seg in segments:
        while seg is not None and seg[2] <= t:
            seg = [seg[0], seg[2], seg[2] + seg[4] * 60, True, 0] if seg[4] else None
        if seg is not None:
            active.append(seg)
    return active
