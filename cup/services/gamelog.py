"""Match secretariat log: who changed what in a game's record, and when.

`record()` writes one AuditLog row per change, `game_log()` turns the rows into readable lines for
the page and the PDF. Goals and penalties are looked up by their id (deleted ones stay in the
database), so the log shows names and not only numbers.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from django.utils import timezone
from django.utils.translation import get_language, gettext as _

from ..engine.penalties import PENALTY_REASONS, penalty_label
from ..models import AuditLog, Game, GameEvent

CLOCK_ACTIONS = {"pause", "resume"}  # routine, shown less prominently


@dataclass
class LogLine:
    at: datetime
    user: str
    clock: str  # game time, e.g. 07:31
    text: str
    score: str
    other_day: bool = False  # not on the day of the cup: show the date too
    minor: bool = False  # clock stopped / started
    removed: bool = False  # this goal or penalty was deleted later


def record(game: Game, user, action: str, clock: int | None = None, **detail) -> AuditLog:
    if game.has_score:
        detail["score"] = [game.home_score, game.away_score]
    if clock is not None:
        detail["clock"] = clock
    return AuditLog.objects.create(tournament=game.tournament, game=game, user=user, action=action, detail=detail)


def snapshot(game: Game) -> dict:
    """The fields an admin can change on the game's edit page, as plain text."""
    start = timezone.localtime(game.start).strftime("%Y-%m-%d %H:%M") if game.start else ""
    label = lambda source: source.label if source else ""  # noqa: E731
    return {
        "code": game.code, "start": start, "rink": game.rink.name if game.rink else "", "referee": game.referee,
        "status": game.status, "result_type": game.result_type, "forfeit_winner": game.forfeit_winner,
        "home": label(game.home_source), "away": label(game.away_source), "duty": label(game.duty_source),
    }


def record_edit(game: Game, user, before: dict) -> None:
    """Log what an admin changed on the edit page (nothing if nothing changed)."""
    after = snapshot(game)
    changes = {k: [before[k], after[k]] for k in after if before[k] != after[k]}
    if changes:
        record(game, user, "admin_edit", changes=changes)


def _mmss(seconds) -> str:
    return "" if seconds is None else f"{int(seconds) // 60:02d}:{int(seconds) % 60:02d}"


def describe_event(event: GameEvent | None, kind: str, game: Game, numbers: dict) -> str:
    kind_name = _("Goal") if kind == GameEvent.GOAL else _("Penalty")
    if event is None:
        return kind_name

    def who(person):
        if person is None:
            return _("Unknown")
        number = numbers.get((event.team_id, person.pk))
        return f"#{number} {person.full_name}" if number is not None else person.full_name

    parts = [f"{kind_name} {event.team.display_name}", _("Own goal") if event.own_goal else who(event.player)]
    if kind == GameEvent.GOAL:
        if event.assist:
            parts[-1] += f" ({who(event.assist)})"
        if event.penalty_shot:
            parts.append(_("Penalty shot"))
    else:
        lang = 1 if (get_language() or "en").startswith("de") else 0
        r = game.rules
        parts.append(penalty_label(event.penalty_type, lang, r.minor_minutes, r.major_minutes, r.personal_minutes))
        if event.penalty_reason in PENALTY_REASONS:
            parts.append(PENALTY_REASONS[event.penalty_reason][lang])
    return " · ".join(parts)


def _edit_text(changes: dict) -> str:
    names = {"code": _("Code"), "start": _("Start"), "rink": _("Rink"), "referee": _("Referees"),
             "status": _("Status"), "result_type": _("Result type"), "forfeit_winner": _("Forfeit winner"),
             "home": _("Home"), "away": _("Away"), "duty": _("Match secretariat")}
    values = {"status": dict(Game.STATUSES), "result_type": dict(Game.RESULT_TYPES),
              "forfeit_winner": {"home": _("Home"), "away": _("Away")}}
    parts = []
    for key, (old, new) in changes.items():
        show = lambda v: str(values.get(key, {}).get(v, v)) or "–"  # noqa: B023,E731
        parts.append(_("%(field)s: %(new)s (was %(old)s)") % {"field": names.get(key, key), "new": show(new),
                                                             "old": show(old)})
    return _("Game edited") + (": " + ", ".join(parts) if parts else "")


def game_log(game: Game) -> list[LogLine]:
    """All changes of a game, oldest first."""
    from ..models import TeamPlayer

    rows = list(game.log.select_related("user__person").order_by("at", "id"))
    events = {e.uuid: e for e in game.events.select_related("player", "assist", "team__club")}
    numbers = {(tp.team_id, tp.person_id): tp.number for tp in TeamPlayer.objects.filter(
        team__in=[game.home_team_id, game.away_team_id])}
    texts = {
        "start": _("Game started"), "pause": _("Clock stopped"), "resume": _("Clock started"),
        "start_overtime": _("Overtime started"), "start_shootout": _("Shootout started"),
        "next_period": _("Next period"), "end_game": _("Game ended, result confirmed"), "reopen": _("Game reopened"),
    }
    lines = []
    for row in rows:
        d = row.detail or {}
        event = events.get(d.get("uuid"))
        clock, removed = _mmss(d.get("clock")), False
        if row.action in (GameEvent.GOAL, GameEvent.PENALTY):
            text = describe_event(event, row.action, game, numbers)
            if event:
                clock, removed = event.clock, event.deleted_at is not None
        elif row.action == "delete_event":
            text = _("Deleted: %(event)s") % {
                "event": describe_event(event, event.kind, game, numbers) if event else "?"}
            if event and event.clock:
                text += f" · {event.clock}"
        elif row.action == "set_clock":
            text = _("Clock set to %(new)s (was %(old)s)") % {"new": _mmss(d.get("seconds")) or "?",
                                                             "old": _mmss(d.get("from")) or "?"}
        elif row.action == "result":
            kind = d.get("result_type")
            text = _("Result entered")
            if kind != "reg":
                text += f" ({dict(Game.RESULT_TYPES).get(kind, kind)})"
        elif row.action == "admin_edit":
            text = _edit_text(d.get("changes") or {})
        else:
            text = texts.get(row.action, row.action)
        score = d.get("score")
        lines.append(LogLine(at=row.at, user=row.user.display_name if row.user else "–", clock=clock, text=text,
                             score=f"{score[0]}:{score[1]}" if score else "",
                             other_day=timezone.localdate(row.at) != game.tournament.date, minor=row.action in CLOCK_ACTIONS, removed=removed))
    return lines
