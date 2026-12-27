"""Fun predictions for the My Team page (see engine/predict.py for the model)."""

from __future__ import annotations

from django.core.cache import cache

from ..engine import predict
from ..engine.standings import Result
from ..models import Game, Team
from .state import TournamentState, group_tiebreakers


def club_ratings(current=None, before=False, k: float | None = None) -> dict:
    """Ratings per club from all finished games up to the cup `current`, oldest first.
    Games of `current` itself weigh much more (see engine/predict.py). before=True: only
    earlier cups (as it stood when `current` started, e.g. for seeding). k: a custom K for
    the games of other cups (seeding only)."""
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
    ratings = predict.update_ratings({}, results, current=current.id if current else None,
                                     k=predict.K if k is None else k)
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


def playoff_spots(state: TournamentState, group_id: int) -> dict:
    """{rank in this group: share of a spot in the main playoffs} (the bracket or playoff round robin
    that decides 1st place). A rank taken directly counts fully; "the n best k-th placed teams
    across the groups" counts as n / number of groups (an estimate)."""
    from ..models import Source

    group = state.groups[group_id]
    main = [m for m in state.matchups.values() if m.winner_place == 1]
    sources = []
    if main:
        bracket_id = main[0].bracket_id
        for m in state.matchups.values():
            if m.bracket_id == bracket_id:
                sources += [m.home_source, m.away_source]
    for g in state.groups.values():
        if g.first_place == 1:
            sources += [slot.source for slot in state.slots.get(g.id, [])]
    spots: dict = {}
    stage_groups = sum(1 for g in state.groups.values() if g.stage_id == group.stage_id and not g.first_place)
    for s in sources:
        if s is None:
            continue
        if s.kind == Source.GROUP_RANK and s.group_id == group_id and s.rank:
            spots[s.rank] = 1.0
        elif s.kind == Source.CROSS_RANK and s.stage_id == group.stage_id and s.rank and stage_groups:
            spots[s.rank] = min(1.0, spots.get(s.rank, 0.0) + 1.0 / stage_groups)
    return spots


def playoff_chances(state: TournamentState, group_id: int) -> dict:
    """{team_id: chance to reach the main playoffs} while the group is still being played, else {}."""
    spots = playoff_spots(state, group_id)
    if not spots:
        return {}
    odds = group_odds(state, group_id)
    return {team: sum(p * spots.get(rank, 0.0) for rank, p in enumerate(probs, start=1))
            for team, probs in odds.items()}


def game_chances(home: Team | None, away: Team | None, ties: bool = False) -> tuple[float, float, float] | None:
    """(home wins, tie, away wins) for one game; tie is 0 unless the game can end level."""
    if not home or not away:
        return None
    ratings = club_ratings(home.tournament)
    rh, ra = ratings.get(home.club_id, predict.START), ratings.get(away.club_id, predict.START)
    return predict.win_probability(rh, ra, decided=not ties)
