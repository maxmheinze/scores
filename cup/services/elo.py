"""Elo ratings of all clubs over the cups of one series, and how they changed from cup to cup."""

from __future__ import annotations

from datetime import datetime, timezone

from django.core.cache import cache

from .. import clock
from ..engine import predict
from ..models import Club, Game, Matchup, Source, Stage, Team
from .alltime import _cache_key

# Moments of a cup on the timeline
QUARTERS = [("q25", 1), ("q50", 2), ("q75", 3)]
GROUP, SEMIS, END = "group", "semis", "end"
_LAST = datetime.max.replace(tzinfo=timezone.utc)


def _start(game: Game) -> datetime:
    return game.start or _LAST


def _semifinals(games: list[Game]) -> list[Game]:
    """Games of the matchups that lead to the final (the matchup for 1st place)."""
    ids = {g.matchup_id for g in games if g.matchup_id}
    final = (Matchup.objects.filter(pk__in=ids, winner_place=1)
             .select_related("home_source", "away_source").first())
    if final is None:
        return []
    sources = (final.home_source, final.away_source)
    semis = {s.matchup_id for s in sources if s and s.kind == Source.WINNER}
    if not semis:
        # Finalists set by hand (imported cups): what they played in the round before
        finalists = {x for g in games if g.matchup_id == final.pk for x in (g.home_team_id, g.away_team_id) if x}
        semis = {g.matchup_id for g in games if g.matchup_id and g.matchup.bracket_id == final.bracket_id
                 and g.matchup.round == final.round - 1 and finalists & {g.home_team_id, g.away_team_id}}
    return [g for g in games if g.matchup_id in semis]


def _cup_moments(games: list[Game], over: bool) -> tuple[list[tuple], list[tuple]]:
    """(results in the order played, [(moment, games played by then)]) of one cup.

    Only moments that have been reached. over: the cup's day has passed, so nothing more is coming."""
    group = [g for g in games if g.group_id and g.group.stage.kind == Stage.GROUPS and not g.group.first_place]
    in_group = {g.pk for g in group}
    playoffs = [g for g in games if g.pk not in in_group]
    semis = _semifinals(playoffs)
    first_semi = min(map(_start, semis), default=None)
    before = [g for g in playoffs if first_semi and _start(g) < first_semi]
    in_before = {g.pk for g in before}
    rest = [g for g in playoffs if g.pk not in in_before]

    counts = lambda g: (g.is_final and g.has_score and g.home_team_id and g.away_team_id)  # noqa: E731
    parts = [sorted(filter(counts, part), key=lambda g: (_start(g), g.pk)) for part in (group, before, rest)]
    results = [(g.home_team.club_id, g.away_team.club_id, g.home_score, g.away_score) for part in parts for g in part]
    n_group, n_before, n_rest = map(len, parts)
    done = lambda part: over or all(g.is_final for g in part)  # noqa: E731

    moments = []
    total = n_group if over else len(group)
    for name, quarter in QUARTERS:
        need = -(-total * quarter // 4)  # rounded up
        if total and n_group >= need:
            moments.append((name, need))
    if n_group and done(group):
        moments.append((GROUP, n_group))
    if done(group) and semis and done(before):
        moments.append((SEMIS, n_group + n_before))
    if n_before + n_rest and done(games):
        moments.append((END, len(results)))
    return results, moments


def elo_history(tournaments, k: float = predict.K) -> dict:
    """{"rows": [{"club", "elo", "gp", "cups"}] best first,
    "points": [{"cup": id, "moment": key, "ratings": {club id: rating}}], "entries": {cup id: {club ids}}}"""
    tournaments = sorted(tournaments, key=lambda t: (t.date, t.pk))
    today = clock.now().date()
    ids = ",".join(str(t.pk) for t in tournaments)
    key = _cache_key(f"elo:{k:g}:{today}:{ids}", tournaments)
    data = cache.get(key)
    if data is None:
        games: dict = {t.pk: [] for t in tournaments}
        for g in (Game.objects.filter(tournament__in=tournaments).exclude(status=Game.CANCELLED)
                  .select_related("home_team", "away_team", "group__stage", "matchup")):
            games[g.tournament_id].append(g)
        cups = [(t.pk, *_cup_moments(games[t.pk], t.date < today)) for t in tournaments]
        ratings, history = predict.rating_history(cups, k)
        played: dict = {}
        for cup, results, _moments in cups:
            for a, b, _ga, _gb in results:
                for club in (a, b):
                    gp, in_cups = played.get(club, (0, set()))
                    played[club] = (gp + 1, in_cups | {cup})
        entries: dict = {}
        for cup, club in Team.objects.filter(tournament__in=tournaments).values_list("tournament_id", "club_id"):
            entries.setdefault(cup, set()).add(club)
        data = (ratings, history, {c: (gp, len(x)) for c, (gp, x) in played.items()}, entries)
        cache.set(key, data, 3600)
    ratings, history, played, entries = data
    clubs = Club.objects.in_bulk(ratings)
    rows = [{"club": clubs[c], "elo": r, "gp": played[c][0], "cups": played[c][1]}
            for c, r in ratings.items() if c in clubs]
    rows.sort(key=lambda x: (-x["elo"], x["club"].name))
    points = [{"cup": cup, "moment": moment, "ratings": r} for cup, moment, r in history]
    return {"rows": rows, "points": points, "entries": entries}
