"""Play games automatically through the real secretariat actions (local testing only)."""

import random
import uuid

from cup.engine import predict
from cup.models import Game, TeamPlayer, User
from cup.services.predictions import club_ratings
from cup.services.secretariat import enter_result, perform
from cup.services.state import TournamentState


def simulate_next(tournament, count: int = 1, rng=None) -> list[str]:
    rng = rng or random.Random()
    admin = User.objects.filter(is_staff=True, is_active=True).first() or User.objects.create_user(
        email="simulator@demo.invalid", password=None, is_staff=True)
    done = []
    for _ in range(count):
        state = TournamentState(tournament)
        game = next((g for g in state.games if g.status in (Game.SCHEDULED, Game.LIVE) and g.home_team_id
                     and g.away_team_id), None)
        if game is None:
            break
        play(game, admin, rng)
        done.append(game.code)
    return done


def play(game: Game, user, rng: random.Random) -> None:
    rules = game.rules
    ratings = club_ratings()
    rh = ratings.get(game.home_team.club_id, predict.START)
    ra = ratings.get(game.away_team.club_id, predict.START)
    lh, la = predict.expected_goals(rh, ra)
    if game.tournament.enters_results:
        home, away = (predict._poisson(lam * rules.regulation_seconds / 1200, rng) for lam in (lh, la))
        enter_result(game, user, home + (home == away and bool(game.matchup_id)), away, "reg")
        return
    if game.status == Game.SCHEDULED:
        perform(game, user, {"action": "start"})
    players = {side: list(TeamPlayer.objects.filter(team_id=tid).values_list("person_id", flat=True))
               for side, tid in (("home", game.home_team_id), ("away", game.away_team_id))}
    events = []
    for side, lam in (("home", lh), ("away", la)):
        goals = predict._poisson(lam * rules.regulation_seconds / 1200, rng)
        for _ in range(goals):
            events.append((rng.randint(10, rules.regulation_seconds - 5), side, "goal"))
        if rng.random() < 0.35:
            events.append((rng.randint(10, rules.regulation_seconds - 5), side, "penalty"))
    for seconds, side, kind in sorted(events):
        _event(game, user, rng, side, kind, seconds, players)
    game.refresh_from_db()
    if game.home_score == game.away_score and game.matchup_id and not (rules.overtime or rules.shootout):
        side = "home" if rng.random() < 0.5 else "away"
        _event(game, user, rng, side, "goal", rules.regulation_seconds - 2, players)
    elif game.home_score == game.away_score and (rules.overtime or rules.shootout):
        if rules.overtime:
            perform(game, user, {"action": "start_overtime"})
            if rng.random() < 0.55:
                side = "home" if rng.random() < predict.expected_score(rh, ra) else "away"
                _event(game, user, rng, side, "goal", rules.regulation_seconds + rng.randint(5, 170), players)
        game.refresh_from_db()
        if game.home_score == game.away_score and rules.shootout:
            perform(game, user, {"action": "start_shootout"})
            side = "home" if rng.random() < 0.5 else "away"
            _event(game, user, rng, side, "goal", None, players)
    perform(game, user, {"action": "end_game", "force": True})


def _event(game, user, rng, side, kind, seconds, players):
    team = game.home_team_id if side == "home" else game.away_team_id
    pool = players[side]
    data = {"action": kind, "uuid": str(uuid.uuid4()), "team": team, "seconds": seconds}
    if pool and rng.random() < 0.9:
        data["player"] = rng.choice(pool)
    if kind == "goal":
        helpers = [p for p in pool if p != data.get("player")]
        if helpers and rng.random() < 0.6:
            data["assist"] = rng.choice(helpers)
        else:
            data["assist_state"] = rng.choice(["none", "unknown"])
    else:
        data["penalty_type"] = rng.choice(["minor"] * 8 + ["double", "personal"])
        data["reason"] = rng.choice(["hook", "hit_stick", "obstruction", "high_stick", "floor_play", "unknown"])
    if seconds is None:
        data.pop("seconds")
    perform(game, user, data)
