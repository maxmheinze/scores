"""Turn models and derived state into simple structures for templates."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.db.models import Q
from django.utils.translation import gettext as _, ngettext

from .. import clock, policies
from ..engine.penalties import penalty_minutes
from ..engine.rules import merge_rules
from ..models import Game, GameEvent, Team, TeamPlayer, Tournament
from .state import Resolution, TournamentState


def current_tournament(user=None) -> Tournament | None:
    """Next upcoming published cup, otherwise the most recent one."""
    qs = policies.visible_tournaments(user)
    today = clock.now().date()
    upcoming = qs.filter(date__gte=today).order_by("date").first()
    return upcoming or qs.order_by("-date").first()


@dataclass
class Side:
    name: str
    short: str
    logo: str
    team: Team | None
    provisional: bool  # team not certain yet (shown as "currently …")
    label: str  # source label, e.g. "A1"
    score: int | None = None
    winner: bool = False


@dataclass
class GameCard:
    game: Game
    home: Side
    away: Side
    duty: str
    duty_team: Team | None
    label: str
    status: str
    suffix: str  # OT / SO / forfeit
    clock_seconds: int = 0
    clock_running: bool = False
    clock_max: int | None = None
    period_label: str = ""
    involved: set = field(default_factory=set)
    power_play: str | None = None  # "home" | "away" while one team has more players on the floor

    @property
    def is_live(self):
        return self.status == Game.LIVE

    @property
    def is_final(self):
        return self.status == Game.FINISHED


def _side(res: Resolution, score) -> Side:
    # Game lists show a team only once it is certain (the previous phase is over), never from
    # intermediate standings; until then the placeholder ("A1", "W QF1"). Only the live bracket
    # view fills in teams provisionally.
    team = res.team if res.final else None
    if team:
        return Side(team.display_name, team.short, team.logo_url, team, not res.final, res.label, score)
    return Side(res.label, res.label, "", None, True, res.label, score)


def game_seconds(game: Game, now=None) -> int | None:
    """Current game time in seconds since the start of the game."""
    rules = game.rules
    elapsed = game_clock(game, now)
    if game.phase == "so":
        return None
    if game.phase == "ot":
        return rules.regulation_seconds + min(elapsed, rules.overtime_minutes * 60)
    return (game.period - 1) * rules.period_seconds + min(elapsed, rules.period_seconds)


def penalty_state(game: Game, now=None, events=None) -> dict:
    """Running penalties and power play of a live game.

    {"home": [...], "away": [...], "pp": "home" | "away" | None, "home_out": n, "away_out": n}
    Each penalty: {"id", "end" (game second, None while waiting), "left" (seconds), "waiting", "length",
    "personal", "number", "player"}."""
    from ..engine.penalties import Ev, running_penalties

    result = {"home": [], "away": [], "pp": None, "home_out": 0, "away_out": 0}
    if game.status != Game.LIVE or game.phase == "so":
        return result
    rules = game.rules
    if events is None:
        events = list(game.events.filter(deleted_at__isnull=True, phase__in=["reg", "ot"]).select_related("player"))
    sec = game_seconds(game, now) or 0
    running = running_penalties([Ev(e.id, e.kind, e.team_id, e.seconds, e.penalty_type) for e in events], sec,
                                rules.minor_minutes, rules.major_minutes, rules.personal_minutes,
                                rules.simultaneous_penalties)
    if not running:
        return result
    by_id = {e.id: e for e in events}
    numbers = dict(TeamPlayer.objects.filter(team__in=[game.home_team_id, game.away_team_id])
                   .values_list("person_id", "number"))
    for p in running:
        e = by_id[p["id"]]
        key = "home" if e.team_id == game.home_team_id else "away"
        result[key].append({
            "id": p["id"], "end": p["end"], "left": (p["end"] - sec) if p["end"] is not None else p.get("length"),
            "waiting": p["waiting"], "personal": p["personal"],
            "number": numbers.get(e.player_id) if e.player_id else None,
            "player": e.player.full_name if e.player_id else None})
        if not p["waiting"] and not p["personal"]:
            result[key + "_out"] += 1
    if result["home_out"] != result["away_out"]:
        result["pp"] = "home" if result["away_out"] > result["home_out"] else "away"
    return result


def clock_limit(game: Game) -> int | None:
    """Length of the current period (regulation) or overtime: the clock stops there by itself."""
    rules = game.rules
    if game.phase == "ot":
        return rules.overtime_minutes * 60 or None
    if game.phase == "so":
        return None
    return rules.period_seconds or None


def game_clock(game: Game, now: datetime | None = None) -> int:
    seconds = game.clock_elapsed
    if game.clock_running_since:
        seconds += int(((now or clock.now()) - game.clock_running_since).total_seconds())
    limit = clock_limit(game)
    return max(0, min(seconds, limit) if limit else seconds)


def auto_stop_clock(game: Game, now: datetime | None = None) -> bool:
    """Stop a running clock that reached the end of the period. The game itself is not ended."""
    limit = clock_limit(game)
    if not (game.clock_running_since and limit):
        return False
    if game_clock(game, now) < limit:
        return False
    game.clock_elapsed = limit
    game.clock_running_since = None
    game.save(update_fields=["clock_elapsed", "clock_running_since"])
    return True


def period_label(game: Game) -> str:
    if game.status != Game.LIVE:
        return ""
    if game.phase == "so":
        return "SO"
    if game.phase == "ot":
        return "OT"
    return f"P{game.period}" if game.rules.periods > 1 else ""


def game_card(state: TournamentState, game: Game) -> GameCard:
    home_res, away_res = state.game_sides(game)
    duty_res = state.game_duty(game)
    home = _side(home_res, game.home_score)
    away = _side(away_res, game.away_score)
    if game.is_final and game.has_score and game.home_score != game.away_score:
        (home if game.home_score > game.away_score else away).winner = True
    suffix = {"ot": "OT", "so": "SO", "forfeit": "F"}.get(game.result_type, "") if game.is_final else ""
    duty_team = duty_res.team if duty_res.final else None
    duty = duty_team.display_name if duty_team else duty_res.label
    involved = {t.id for t in (home.team, away.team, duty_team) if t}
    return GameCard(game=game, home=home, away=away, duty=duty if duty != "TBD" else "", duty_team=duty_team,
                    label=game.label, status=game.status, suffix=suffix, clock_seconds=game_clock(game), clock_max=clock_limit(game),
                    clock_running=bool(game.clock_running_since), period_label=period_label(game), involved=involved,
                    power_play=penalty_state(game)["pp"] if game.status == Game.LIVE else None)


def schedule(state: TournamentState, rink=None, group=None, team=None) -> list[tuple[datetime | None, list[GameCard]]]:
    """Games grouped by start time, optionally filtered."""
    slots: dict = defaultdict(list)
    for g in state.games:
        if rink and str(g.rink_id) != str(rink):
            continue
        if group and str(g.group_id) != str(group) and str(getattr(g.matchup, "bracket_id", "")) != str(group):
            continue
        card = game_card(state, g)
        if team and int(team) not in card.involved:
            continue
        if g.status == Game.CANCELLED and not g.is_final:
            continue
        slots[g.start].append(card)
    return sorted(slots.items(), key=lambda kv: (kv[0] is None, kv[0] or datetime.min))


# --- statistics ----------------------------------------------------------------------------


STATS = ("goals", "assists", "pim")


@dataclass
class PlayerLine:
    """None = not recorded in this cup (shown as a dash)."""

    person: object
    team: Team | None
    goals: int | None = 0
    assists: int | None = 0
    pim: int | None = 0
    teams: list = field(default_factory=list)  # every team with an entry of this player, most entries first

    @property
    def points(self):
        return None if self.goals is None and self.assists is None else (self.goals or 0) + (self.assists or 0)


def recorded_stats(t: Tournament) -> set[str]:
    """Which of goals / assists / pim this cup has. With totals only: every column with an entry."""
    if t.stats_mode == Tournament.STATS_NONE:
        return set()
    if t.stats_mode == Tournament.STATS_TOTALS:
        entries = TeamPlayer.objects.filter(team__tournament=t)
        return {s for s in STATS if entries.filter(**{f"total_{s}__isnull": False}).exists()}
    return set(STATS)


def blank_line(person, team, recorded: set[str]) -> PlayerLine:
    return PlayerLine(person, team, *(0 if s in recorded else None for s in STATS))


def player_stats(teams_q: Q, rules=None) -> list[PlayerLine]:
    """Goals, assists and penalty minutes of the players of the given teams (a filter on Team), from the
    games or from the entered totals, depending on the cup."""
    rules = rules or merge_rules()
    teams = Team.objects.filter(teams_q)
    lines: dict = {}
    per_team: dict = defaultdict(Counter)  # person -> entries per team
    events = GameEvent.objects.filter(
        team__in=teams, team__tournament__stats_mode=Tournament.STATS_GAMES,
        deleted_at__isnull=True).select_related("player", "assist", "team__club")
    for e in events:
        if e.player_id:
            line = lines.setdefault(e.player_id, PlayerLine(e.player, e.team))
            per_team[e.player_id][e.team] += 1
            if e.kind == GameEvent.GOAL:
                line.goals += 1
            else:
                line.pim += penalty_minutes(e.penalty_type, rules.minor_minutes, rules.major_minutes,
                                            rules.personal_minutes)
        if e.kind == GameEvent.GOAL and e.assist_id:
            line = lines.setdefault(e.assist_id, PlayerLine(e.assist, e.team))
            per_team[e.assist_id][e.team] += 1
            line.assists += 1
    recorded: dict = {}
    entries = TeamPlayer.objects.filter(
        team__in=teams, team__tournament__stats_mode=Tournament.STATS_TOTALS).select_related(
        "person", "team__club", "team__tournament")
    for tp in entries:
        if not tp.has_totals:
            continue
        t = tp.team.tournament
        if t.pk not in recorded:
            recorded[t.pk] = recorded_stats(t)
        line = lines.setdefault(tp.person_id, PlayerLine(tp.person, tp.team, None, None, None))
        per_team[tp.person_id][tp.team] += 1
        for s in recorded[t.pk]:
            setattr(line, s, (getattr(line, s) or 0) + (getattr(tp, f"total_{s}") or 0))
    for person_id, line in lines.items():
        line.teams = [team for team, _n in per_team[person_id].most_common()]
        line.team = line.teams[0]
    return sorted(lines.values(), key=lambda line: (-(line.points or 0), -(line.goals or 0), line.pim or 0,
                                                    str(line.person)))


def format_summary(game: Game) -> list[str]:
    """Regulation, overtime and shootout in short: ["2×10 min", "OT 3 min", "no SO"].

    Empty for cups imported from Zuluru: it didn't store the format, only some of it could be guessed."""
    if game.tournament.legacy_id is not None:
        return []
    r = game.rules
    overtime = _("no OT")
    if r.overtime:
        overtime = _("OT %(n)s min") % {"n": r.overtime_minutes} if r.overtime_minutes else _("OT")
    shootout = _("no SO")
    if r.shootout:
        shots = r.shootout_shooters
        shootout = ngettext("SO %(n)s shot", "SO %(n)s shots", shots) % {"n": shots} if shots else _("SO")
    return [_("%(periods)s×%(minutes)s min") % {"periods": r.periods, "minutes": r.period_minutes},
            overtime, shootout]


# --- countdowns / my team ----------------------------------------------------------------------


def next_games(cards: list[GameCard], team: Team, now=None) -> tuple[GameCard | None, GameCard | None, list[GameCard]]:
    """(next game to play, next duty, remaining games of the team)."""
    now = now or clock.now()
    soon = now - timedelta(minutes=10)
    playing = [c for c in cards if team in (c.home.team, c.away.team) and not c.is_final
               and c.status != Game.CANCELLED and (c.is_live or not c.game.start or c.game.start >= soon)]
    duties = [c for c in cards if c.duty_team == team and not c.is_final and c.status != Game.CANCELLED]
    nxt = playing[0] if playing else None
    duty = duties[0] if duties else None
    return nxt, duty, playing
