"""Match secretariat actions. Every action is validated, logged and bumps the live version."""

from __future__ import annotations

from uuid import uuid4

from django.db import transaction

from .. import clock, policies
from ..engine.penalties import PENALTY_REASONS, PENALTY_TYPES, penalty_types
from ..models import Game, GameEvent, Person, TeamPlayer
from .gamelog import record
from .present import auto_stop_clock, clock_limit, format_summary, game_clock, game_seconds, penalty_state
from .state import compute_score, refresh, update_strengths
from django.utils.translation import gettext as _


class ActionError(Exception):
    pass


def _stop_clock(game: Game, now):
    if game.clock_running_since:
        game.clock_elapsed = game_clock(game, now)
        game.clock_running_since = None


def _person_for(team_id: int, person_id) -> Person | None:
    if not person_id:
        return None
    tp = TeamPlayer.objects.filter(team_id=team_id, person_id=person_id).select_related("person").first()
    if not tp:
        raise ActionError(_("Player is not on this team"))
    return tp.person


@transaction.atomic
def perform(game: Game, user, data: dict) -> dict:
    game = Game.objects.select_for_update().get(pk=game.pk)
    action = data.get("action")
    now = clock.now()
    rules = game.rules
    info = {}
    detail = {k: v for k, v in data.items() if k != "action"}

    if action == "reopen":
        if not policies.can_reopen(user, game):
            raise ActionError(_("The game can no longer be reopened"))
    elif not policies.can_run_secretariat(user, game):
        raise ActionError(_("Not allowed"))
    auto_stop_clock(game, now)  # end of period reached: clock stops (the game is not ended)

    if action == "start":
        if game.tournament.enters_results:
            raise ActionError(_("In this cup only the final result is entered"))
        if game.status != Game.SCHEDULED:
            raise ActionError(_("Game already started"))
        if not (game.home_team_id and game.away_team_id):
            raise ActionError(_("Teams are not known yet"))
        game.status, game.started_at, game.started_by = Game.LIVE, now, user
        game.phase, game.period, game.clock_elapsed, game.clock_running_since = "reg", 1, 0, now
        game.home_score = game.away_score = 0
    elif action in ("pause", "resume", "set_clock", "next_period", "start_overtime", "start_shootout"):
        _require_live(game)
        if action == "pause":
            _stop_clock(game, now)
        elif action == "resume":
            if not game.clock_running_since:
                game.clock_running_since = now
        elif action == "set_clock":
            seconds = int(data.get("seconds", 0))
            detail["from"] = game_clock(game, now)
            game.clock_elapsed = max(0, seconds)
            game.clock_running_since = now if game.clock_running_since else None
        elif action == "next_period":
            if game.phase != "reg" or game.period >= rules.periods:
                raise ActionError(_("No further period"))
            game.period += 1
            game.clock_elapsed, game.clock_running_since = 0, None
        elif action == "start_overtime":
            if not rules.overtime or game.phase != "reg":
                raise ActionError(_("No overtime in this game"))
            game.phase, game.clock_elapsed, game.clock_running_since = "ot", 0, None
        elif action == "start_shootout":
            if not rules.shootout or game.phase == "so":
                raise ActionError(_("No shootout in this game"))
            _stop_clock(game, now)
            game.phase = "so"
    elif action in ("goal", "penalty"):
        _require_live(game)
        info = _add_event(game, user, data, now)
        if info.get("duplicate"):
            return info  # nothing changed, nothing to log
    elif action == "delete_event":
        _require_live(game)
        ev = GameEvent.objects.filter(game=game, uuid=data.get("uuid"), deleted_at__isnull=True).first()
        if not ev:
            return info  # already deleted (sent twice)
        ev.deleted_at, ev.deleted_by = now, user
        ev.save(update_fields=["deleted_at", "deleted_by"])
    elif action == "end_game":
        _require_live(game)
        _stop_clock(game, now)
        home, away = compute_score(game)
        if home == away and game.matchup_id and game.phase != "so" and not data.get("force"):
            raise ActionError(_("A playoff game cannot end in a tie"))
        game.status, game.ended_at, game.finalized_by = Game.FINISHED, now, user
        game.result_type = game.phase
    elif action == "reopen":
        game.status, game.ended_at, game.finalized_by = Game.LIVE, None, None
    else:
        raise ActionError(_("Unknown action"))

    if game.status in (Game.LIVE, Game.FINISHED):
        game.home_score, game.away_score = compute_score(game)
    game.save()
    update_strengths(game)
    record(game, user, action, clock=game_seconds(game, now), **detail)
    if action in ("end_game", "reopen", "start"):
        refresh(game.tournament)
    else:
        game.tournament.bump()
    return info


def result_types(game: Game) -> list[str]:
    """How a game can have ended. Imported cups: all, as their rules were only guessed."""
    rules, imported = game.rules, game.tournament.legacy_id is not None
    return ["reg"] + (["ot"] if rules.overtime or imported else []) + (["so"] if rules.shootout or imported else [])


@transaction.atomic
def enter_result(game: Game, user, home: int, away: int, result_type: str) -> None:
    """Final result without a live secretariat. The score always comes from the goals, so goals by
    "unknown" are added (or goals removed, unknown ones first) until it fits."""
    game = Game.objects.select_for_update().get(pk=game.pk)
    if not policies.can_enter_result(user, game):
        raise ActionError(_("Not allowed"))
    if result_type not in result_types(game):
        raise ActionError(_("Unknown action"))
    if not (0 <= home <= 99 and 0 <= away <= 99):
        raise ActionError(_("Please enter the goals of both teams (0 to 99)."))
    if home == away and game.matchup_id:
        raise ActionError(_("A playoff game cannot end in a tie"))
    if result_type == "so" and abs(home - away) != 1:
        raise ActionError(_("After a shootout the winner has exactly one goal more."))
    now = clock.now()
    was_final = game.status == Game.FINISHED
    before = (game.home_score, game.away_score, game.result_type) if was_final else None
    if before == (home, away, result_type):
        return
    for team_id, goals in ((game.home_team_id, home), (game.away_team_id, away)):
        have = list(GameEvent.objects.filter(game=game, team_id=team_id, kind=GameEvent.GOAL, deleted_at__isnull=True))
        for _i in range(goals - len(have)):
            GameEvent.objects.create(uuid=f"result-{uuid4()}", game=game, team_id=team_id, kind=GameEvent.GOAL,
                                     assist_state="unknown", source="result", created_by=user)
        have.sort(key=lambda e: (e.player_id is not None or e.own_goal, e.assist_id is not None, -e.pk))
        for e in have[:max(0, len(have) - goals)]:
            e.deleted_at, e.deleted_by = now, user
            e.save(update_fields=["deleted_at", "deleted_by"])
    game.status, game.result_type, game.forfeit_winner, game.phase = Game.FINISHED, result_type, "", result_type
    game.clock_running_since, game.finalized_by = None, user
    if not was_final:
        game.ended_at = now  # a correction doesn't extend the time for corrections
    game.home_score, game.away_score = compute_score(game)
    game.save()
    update_strengths(game)
    record(game, user, "result", result_type=result_type)
    refresh(game.tournament)
    game.tournament.bump()


def _require_live(game: Game):
    if game.status != Game.LIVE:
        raise ActionError(_("Game is not running"))


def _add_event(game: Game, user, data: dict, now) -> dict:
    uuid = str(data.get("uuid") or "")[:40]
    if not uuid:
        raise ActionError(_("Missing event id"))
    if GameEvent.objects.filter(uuid=uuid).exists():
        return {"duplicate": True}  # sent twice (offline queue): ignore
    team_id = int(data.get("team"))
    if team_id not in (game.home_team_id, game.away_team_id):
        raise ActionError(_("Team is not playing"))
    seconds = data.get("seconds")
    seconds = game_seconds(game, now) if seconds in (None, "") else int(seconds)
    event = GameEvent(uuid=uuid, game=game, team_id=team_id, kind=data["action"], seconds=seconds,
                      period=game.period if game.phase == "reg" else None, phase=game.phase, created_by=user,
                      player=_person_for(team_id, data.get("player")))
    if event.kind == GameEvent.GOAL:
        event.own_goal = bool(data.get("own_goal")) and game.phase != "so"
        if event.own_goal:
            event.player = None
        event.penalty_shot = bool(data.get("penalty_shot")) and game.phase != "so" and not event.own_goal
        alone = event.own_goal or event.penalty_shot
        event.assist = None if alone else _person_for(team_id, data.get("assist"))
        event.assist_state = "assisted" if event.assist else (
            "none" if alone else data.get("assist_state") or "unknown")
        if event.assist and event.assist == event.player:
            raise ActionError(_("Scorer and assist must differ"))
    else:
        if game.phase == "so":
            raise ActionError(_("No penalties during the shootout"))
        event.penalty_type = data.get("penalty_type") if data.get("penalty_type") in PENALTY_TYPES else "minor"
        event.penalty_reason = data.get("reason") if data.get("reason") in PENALTY_REASONS else "unknown"
    event.save()
    return {"event": uuid}


def _lang() -> int:
    from django.utils.translation import get_language

    return 1 if (get_language() or "en").startswith("de") else 0


def state_json(game: Game, user) -> dict:
    """Everything the secretariat screen needs."""
    rules = game.rules
    now = clock.now()
    if game.status == Game.LIVE and auto_stop_clock(game, now):
        game.refresh_from_db()

    def side(team):
        if not team:
            return None
        players = [{"id": tp.person_id, "num": tp.number, "name": tp.person.full_name}
                   for tp in TeamPlayer.objects.filter(team=team).select_related("person")]
        return {"id": team.id, "name": team.display_name, "short": team.short, "logo": team.logo_url,
                "players": players}

    events = []
    for e in game.events.filter(deleted_at__isnull=True).select_related("player", "assist").in_order():
        events.append({
            "uuid": e.uuid, "kind": e.kind, "team": e.team_id, "clock": e.clock, "phase": e.phase,
            "player": e.player.full_name if e.player else None, "assist": e.assist.full_name if e.assist else None,
            "assist_state": e.assist_state, "strength": e.strength, "penalty_type": e.penalty_type,
            "penalty_reason": e.penalty_reason, "penalty_shot": e.penalty_shot,
            "own_goal": e.own_goal,
        })
    reopen_until = None
    if game.status == Game.FINISHED and game.ended_at:
        from datetime import timedelta

        reopen_until = (game.ended_at + timedelta(minutes=game.tournament.reopen_minutes)).isoformat()
    return {
        "id": game.id, "status": game.status, "phase": game.phase, "period": game.period,
        "home": side(game.home_team), "away": side(game.away_team),
        "score": [game.home_score or 0, game.away_score or 0],
        "clock": {"elapsed": game_clock(game, now), "running": bool(game.clock_running_since),
                  "max": clock_limit(game)},
        "server_now": now.isoformat(),
        "rules": {"periods": rules.periods, "period_seconds": rules.period_seconds,
                  "ot_seconds": rules.overtime_minutes * 60, "overtime": rules.overtime, "shootout": rules.shootout,
                  "effective_time": rules.effective_time},
        "format": format_summary(game),
        "track_players": game.tournament.stats_mode == game.tournament.STATS_GAMES,
        "penalty_types": penalty_types(_lang(), rules.minor_minutes, rules.major_minutes, rules.personal_minutes),
        "is_playoff": bool(game.matchup_id),
        "events": events,
        "reopen_until": reopen_until,
        "can_reopen": policies.can_reopen(user, game),
        "is_admin": policies.is_cup_admin(user, game.tournament),
        "label": game.label,
        "penalties": penalty_state(game, now),
        "now_seconds": game_seconds(game, now),
    }
