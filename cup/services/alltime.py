"""All-time standings and seed suggestions (Elo, all-time table) from the database."""

from __future__ import annotations

from collections import defaultdict

from django.core.cache import cache
from django.db.models import Count, Max, Sum

from ..engine import predict
from ..engine.alltime import AllTimeGame, alltime_table
from ..engine.penalties import penalty_minutes
from ..models import Club, Game, GameEvent, Stage, Tournament


def _finished_games(tournaments, playoffs: bool):
    qs = (Game.objects.filter(tournament__in=tournaments, status=Game.FINISHED, home_score__isnull=False,
                              away_score__isnull=False, home_team__isnull=False, away_team__isnull=False)
          .select_related("home_team", "away_team", "tournament"))
    if not playoffs:
        # regular season = group stage; placement round robins (first_place set) are playoffs
        qs = qs.filter(group__isnull=False, group__stage__kind=Stage.GROUPS, group__first_place__isnull=True)
    return list(qs)


def alltime_games(tournaments, playoffs: bool) -> list[AllTimeGame]:
    games = _finished_games(tournaments, playoffs)
    pim: dict = defaultdict(int)  # (game id, team id) -> minutes
    rules = {}
    for e in (GameEvent.objects.filter(game__in=[g.id for g in games], kind=GameEvent.PENALTY,
                                       deleted_at__isnull=True).select_related("game__tournament")):
        t = e.game.tournament
        r = rules.setdefault(t.id, t.effective_rules)
        pim[(e.game_id, e.team_id)] += penalty_minutes(e.penalty_type, r.minor_minutes, r.major_minutes,
                                                      r.personal_minutes)
    return [AllTimeGame(g.home_team.club_id, g.away_team.club_id, g.home_score, g.away_score, g.result_type,
                        g.tournament.points_system, g.tournament_id,
                        pim[(g.id, g.home_team_id)], pim[(g.id, g.away_team_id)]) for g in games]


def _cache_key(prefix, tournaments) -> str:
    ids = [t.pk for t in tournaments]
    agg = Tournament.objects.filter(pk__in=ids).aggregate(v=Sum("version"), m=Max("id"))
    games = Game.objects.filter(tournament__in=ids, status=Game.FINISHED).aggregate(n=Count("id"), m=Max("id"))
    return f"{prefix}:{len(ids)}:{agg['v']}:{agg['m']}:{games['n']}:{games['m']}"


def alltime_rows(tournaments, playoffs: bool, weights=None) -> list[tuple]:
    """[(row, club)] ranked, cached until any of the cups changes.

    weights: normalized weights for each club's most recent cups (see engine.alltime)."""
    tournaments = list(tournaments)
    wkey = ",".join(f"{w.numerator}/{w.denominator}" for w in weights) if weights else "-"
    key = _cache_key(f"alltime:{int(playoffs)}:{wkey}", tournaments)
    rows = cache.get(key)
    if rows is None:
        clubs = {c.id: c for c in Club.objects.all()}
        rows = alltime_table(alltime_games(tournaments, playoffs), {i: c.name for i, c in clubs.items()},
                             weights=weights, cup_order={t.pk: (t.date, t.pk) for t in tournaments})
        cache.set(key, rows, 3600)
    clubs = Club.objects.in_bulk([r.club for r in rows])
    return [(r, clubs[r.club]) for r in rows if r.club in clubs]


def visible_tournaments(user, series: str | None = None):
    from .. import policies

    qs = Tournament.objects.all() if policies.is_admin(user) else Tournament.objects.filter(published=True)
    if series:
        qs = qs.filter(series=series)
    return qs


# --- seeds -------------------------------------------------------------------------------------


def seed_suggestions(t: Tournament, weights=None, playoffs: bool = False, k: float | None = None) -> dict:
    """For the Teams step: per club its Elo rating and all-time ranks before this cup.

    Returns {club_id: {"elo": rating, "elk": rating with the custom K or None, "reg": rank or None,
    "all": rank or None, "cus": rank or None}}.
    The all-time ranks use earlier cups of the same series (all series if there are none); "cus"
    is the custom all-time table (weights for each club's most recent cups), if weights are given."""
    from .predictions import club_ratings

    ratings = club_ratings(t, before=True)
    earlier = Tournament.objects.filter(date__lt=t.date).exclude(pk=t.pk)
    same = earlier.filter(series=t.series)
    earlier = same if same.exists() else earlier
    out: dict = defaultdict(lambda: {"elo": predict.START, "elk": predict.START if k else None,
                                     "reg": None, "all": None, "cus": None})
    for club, r in ratings.items():
        out[club]["elo"] = r
    if k:
        for club, r in club_ratings(t, before=True, k=k).items():
            out[club]["elk"] = r
    tables = [("reg", False, None), ("all", True, None)]
    if weights:
        tables.append(("cus", playoffs, weights))
    for key, po, w in tables:
        for row, club in alltime_rows(earlier, po, w):
            out[club.id][key] = row.rank
    return out
