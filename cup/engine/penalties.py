"""Penalty types, reasons (based on the IFF Rules of the Game) and power-play detection.

The reason list is a practical selection for the secretariat; adjust freely.
Labels are (English, German).
"""

from __future__ import annotations

from dataclasses import dataclass

PENALTY_TYPES = {
    # key: (label EN, label DE); the minutes are filled in from the rules by penalty_label()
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


def penalty_label(kind: str, lang: int = 0, minor: int = 2, major: int = 5, personal: int = 10) -> str:
    """Label with the minutes of this tournament, e.g. '1 min' when minors are 1 minute. lang: 0 en, 1 de."""
    unit = "Min." if lang else "min"
    labels = {
        "minor": f"{minor} {unit}",
        "double": f"{minor}+{minor} {unit}",
        "major": f"{major} {unit}",
        "personal": f"{personal} {unit} persönlich" if lang else f"{personal} min personal",
    }
    return labels.get(kind) or PENALTY_TYPES.get(kind, (kind, kind))[lang]


def penalty_types(lang: int = 0, minor: int = 2, major: int = 5, personal: int = 10) -> list[tuple[str, str]]:
    return [(k, penalty_label(k, lang, minor, major, personal)) for k in PENALTY_TYPES]


@dataclass
class Ev:
    """Minimal event for strength calculation."""

    id: object
    kind: str  # goal | penalty
    team: object
    seconds: int | None
    penalty_type: str = ""


# Penalties that take a player off the floor (a 10 min personal penalty doesn't: the team gets a substitute).
TEAM_PENALTIES = {"minor", "double", "major", "match"}


@dataclass
class _Pen:
    id: object
    team: object
    length: int  # seconds of the part to serve next
    chain: int = 0  # seconds of the second half of a 2+2
    releasable: bool = True  # minors end when the opponents score
    start: int | None = None
    end: int | None = None
    given: int | None = None  # when it was called; a waiting penalty starts later


class PenaltyClock:
    """Plays the timed events of one game forward and keeps track of who sits on the bench.

    `simultaneous` is how many penalties of one team can run at the same time (4 on 4 without goalie:
    usually 2, or only 1). Another penalty waits and starts when one of the running ones ends, also when
    it ends early because the opponents scored.
    """

    def __init__(self, minor=2, major=5, personal=10, simultaneous=2):
        self.minor, self.major, self.personal = minor * 60, major * 60, personal * 60
        self.simultaneous = max(1, int(simultaneous or 2))
        self.serving: list[_Pen] = []
        self.waiting: list[_Pen] = []  # in the order they were given
        self.personals: list[dict] = []
        self.now = 0

    def count(self, team) -> int:
        return sum(1 for p in self.serving if p.team == team)

    def advance(self, t: int) -> None:
        while True:
            due = [p for p in self.serving if p.end <= t]
            if not due:
                break
            p = min(due, key=lambda x: x.end)
            self._finish(p, p.end)
        self.now = max(self.now, t)

    def _finish(self, p: _Pen, at: int) -> None:
        self.serving.remove(p)
        if p.chain:  # second half of a 2+2
            p.start, p.end, p.length, p.chain, p.releasable = at, at + p.chain, p.chain, 0, True
            self.serving.append(p)
            return
        nxt = next((w for w in self.waiting if w.team == p.team), None)
        if nxt is not None and self.count(p.team) < self.simultaneous:
            self.waiting.remove(nxt)
            nxt.start, nxt.end = at, at + nxt.length
            self.serving.append(nxt)

    def penalty(self, e: Ev, t: int) -> None:
        kind = e.penalty_type
        if kind == "personal":
            self.personals.append({"id": e.id, "team": e.team, "start": t, "end": t + self.personal})
            return
        if kind not in TEAM_PENALTIES:
            return
        if kind == "minor":
            p = _Pen(e.id, e.team, self.minor)
        elif kind == "double":
            p = _Pen(e.id, e.team, self.minor, chain=self.minor)
        else:
            p = _Pen(e.id, e.team, self.major, releasable=False)
        p.given = t
        if self.count(e.team) < self.simultaneous:
            p.start, p.end = t, t + p.length
            self.serving.append(p)
        else:
            self.waiting.append(p)

    def goal(self, team, t: int) -> str:
        """Strength of a goal ('pp', 'sh' or ''); a power-play goal ends the opponents' first minor.

        A penalty entered before a goal of the same second was a delayed one: nobody was off the floor
        yet, so it makes no power play, and the goal cancels it if it is a minor."""
        own = sum(1 for p in self.serving if p.team == team and p.given != t)
        opponents = [p for p in self.serving if p.team != team]
        other = sum(1 for p in opponents if p.given != t)
        releasable = sorted((p for p in opponents if p.releasable and (own < other or p.given == t)),
                            key=lambda p: p.end)
        if releasable:
            self._finish(releasable[0], t)
        if own < other:
            return "pp"
        return "sh" if own > other else ""

    def running(self) -> list[dict]:
        """Penalties to show on a scoreboard. `end` is when all of it is over (None while it waits)."""
        result = [{"id": p.id, "team": p.team, "end": p.end + p.chain, "waiting": False, "personal": False}
                  for p in self.serving]
        result += [{"id": p.id, "team": p.team, "end": None, "waiting": True, "personal": False,
                    "length": p.length + p.chain} for p in self.waiting]
        result += [dict(p, waiting=False, personal=True) for p in self.personals if p["end"] > self.now]
        return sorted(result, key=lambda p: (p["waiting"], p["end"] or 0))


def play(events: list[Ev], now: int | None = None, minor=2, major=5, personal=10, simultaneous=2):
    """Run all timed events (up to `now`). Returns (strengths {goal id: 'pp'|'sh'|''}, clock).

    Events of the same second count in the order given, which is the order they were entered."""
    clock = PenaltyClock(minor, major, personal, simultaneous)
    strengths = {}
    timed = sorted((e for e in events if e.seconds is not None and (now is None or e.seconds <= now)),
                   key=lambda e: e.seconds)
    for e in timed:
        clock.advance(e.seconds)
        if e.kind == "penalty":
            clock.penalty(e, e.seconds)
        elif e.kind == "goal":
            strengths[e.id] = clock.goal(e.team, e.seconds)
    if now is not None:
        clock.advance(now)
    return strengths, clock


def goal_strengths(events: list[Ev], minor: int = 2, major: int = 5, simultaneous: int = 2) -> dict:
    """Return {goal id: 'pp' | 'sh' | ''} from the timed events of one game.

    - A minor (and each half of a 2+2) ends when the opponents score during it.
    - 5 min and match penalties are served in full.
    - 10 min personal penalties and penalty shots don't change the number of players.
    - At most `simultaneous` penalties per team run at once; more wait for a free spot.
    Untimed events are ignored.
    """
    return play(events, None, minor, major, 10, simultaneous)[0]


def running_penalties(events: list[Ev], now: int, minor: int = 2, major: int = 5, personal: int = 10,
                      simultaneous: int = 2) -> list[dict]:
    """Penalties at game second `now`, for a scoreboard: [{"id", "team", "end", "waiting"}]."""
    return play(events, now, minor, major, personal, simultaneous)[1].running()
