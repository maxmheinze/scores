"""Fun predictions for the My Team page (see engine/predict.py for the model)."""

from __future__ import annotations

from django.core.cache import cache

from ..engine import predict
from ..engine.standings import Result
from ..models import Game, Team
from .state import TournamentState, group_tiebreakers


def club_ratings(current=None, before=False) -> dict:
    """Ratings per club from all finished games up to the cup `current`, oldest first.
    Games of `current` itself weigh much more (see engine/predict.py). before=True: only
    earlier cups (as it stood when `current` started, e.g. for seeding)."""
    games = (Game.objects.filter(status=Game.FINISHED, home_score__isnull=False, home_team__isnull=False,
                                 away_team__isnull=False)
             .select_related("home_team", "away_team", "tournament")
             .order_by("tournament__date", "tournament_id", "start", "id"))
    if current is not None:
        games = games.filter(tournament__date__lte=current.date)
        if before:
            games = games.filter(tournament__date__lt=current.date)
    results = [(g.home_team.club_id, g.away_team.club_id, g.home_score, g.away_score, g.tournament_id)
               for g in games]
    ratings = predict.update_ratings({}, results, current=current.id if current else None)
    if current is not None and results and results[-1][4] != current.id:
        # no game of this cup yet: it still starts with the shrink of a new cup
        ratings = {c: predict.START + predict.CARRY_OVER * (r - predict.START) for c, r in ratings.items()}
    return ratings


def group_odds(state: TournamentState, group_id: int) -> dict:
    """{team_id: [P(1st), P(2nd), …]} or {} once the group is finished."""
    key = f"odds:{state.t.id}:{state.t.version}:{group_id}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    if state.group_complete(group_id):
        return {}
    members = [r.team for _, r in state.group_teams(group_id) if r.team]
    if len(members) < 2:
        return {}
    ratings = club_ratings(state.t)
    team_rating = {tm.id: ratings.get(tm.club_id, predict.START) for tm in members}
    played, remaining = [], []
    ids = {tm.id for tm in members}
    for g in state.games_in_group(group_id):
        if g.home_team_id not in ids or g.away_team_id not in ids:
            continue
        if g.is_final and g.has_score:
            played.append(Result(g.home_team_id, g.away_team_id, g.home_score, g.away_score, g.result_type))
        else:
            remaining.append((g.home_team_id, g.away_team_id))
    rules = state.groups[group_id].stage.tournament.effective_rules
    odds = predict.simulate_group(list(ids), played, remaining, team_rating, state.t.points_system,
                                  group_tiebreakers(state.groups[group_id], state.t.tiebreakers),
                                  {tm.id: tm.seed or 999 for tm in members},
                                  rules.overtime or rules.shootout)
    cache.set(key, odds, 600)
    return odds


def game_odds(home: Team | None, away: Team | None, best_of: int = 1) -> tuple[float, float] | None:
    if not home or not away:
        return None
    ratings = club_ratings(home.tournament)
    rh, ra = ratings.get(home.club_id, predict.START), ratings.get(away.club_id, predict.START)
    p_home, _, p_away = predict.win_probability(rh, ra, decided=True)
    if best_of > 1:
        p_home = predict.series_probability(p_home, best_of)
        p_away = 1 - p_home
    return p_home, p_away
