"""Turn models and derived state into simple structures for templates."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.db.models import Q

from .. import clock
from ..engine.penalties import penalty_minutes
from ..engine.rules import merge_rules
from ..models import Game, GameEvent, Team, Tournament
from .state import Resolution, TournamentState


def current_tournament(user=None) -> Tournament | None:
    """Next upcoming published cup, otherwise the most recent one."""
    qs = Tournament.objects.all() if (user and user.is_authenticated and user.is_staff) else \
        Tournament.objects.filter(published=True)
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

    @property
    def is_live(self):
        return self.status == Game.LIVE

    @property
    def is_final(self):
        return self.status == Game.FINISHED


def _side(res: Resolution, score) -> Side:
    team = res.team
    if team:
        return Side(team.display_name, team.short, team.logo_url, team, not res.final, res.label, score)
    return Side(res.label, res.label, "", None, True, res.label, score)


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
    duty = duty_res.team.display_name if duty_res.team else duty_res.label
    involved = {t.id for t in (home.team, away.team, duty_res.team) if t}
    return GameCard(game=game, home=home, away=away, duty=duty if duty != "TBD" else "", duty_team=duty_res.team,
                    label=game.label, status=game.status, suffix=suffix, clock_seconds=game_clock(game), clock_max=clock_limit(game),
                    clock_running=bool(game.clock_running_since), period_label=period_label(game), involved=involved)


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


@dataclass
class PlayerLine:
    person: object
    team: Team | None
    goals: int = 0
    assists: int = 0
    pim: int = 0
    games: int = 0

    @property
    def points(self):
        return self.goals + self.assists


def player_stats(events_q: Q, rules=None) -> list[PlayerLine]:
    rules = rules or merge_rules()
    lines: dict = {}
    events = GameEvent.objects.filter(events_q, deleted_at__isnull=True).select_related(
        "player", "assist", "team__club")
    for e in events:
        if e.player_id:
            line = lines.setdefault(e.player_id, PlayerLine(e.player, e.team))
            if e.kind == GameEvent.GOAL:
                line.goals += 1
            else:
                line.pim += penalty_minutes(e.penalty_type, rules.minor_minutes, rules.major_minutes,
                                            rules.personal_minutes)
        if e.kind == GameEvent.GOAL and e.assist_id:
            line = lines.setdefault(e.assist_id, PlayerLine(e.assist, e.team))
            line.assists += 1
    return sorted(lines.values(), key=lambda line: (-line.points, -line.goals, line.pim, str(line.person)))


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
