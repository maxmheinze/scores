"""All permission rules in one place. Views and templates only call these functions."""

from __future__ import annotations

from datetime import timedelta

from . import clock
from .models import Game, Official, Team, TeamPlayer, Tournament


def is_admin(user) -> bool:
    return bool(user and user.is_authenticated and user.is_active and user.is_staff)


def official_team(user, tournament: Tournament) -> Team | None:
    if not (user and user.is_authenticated):
        return None
    role = Official.objects.filter(tournament=tournament, user=user).select_related("team__club").first()
    return role.team if role else None


def player_team(user, tournament: Tournament) -> Team | None:
    if not (user and user.is_authenticated):
        return None
    person = getattr(user, "person", None)
    if person is None:
        return None
    entry = TeamPlayer.objects.filter(team__tournament=tournament, person=person).select_related("team__club").first()
    return entry.team if entry else None


def my_team(user, tournament: Tournament) -> Team | None:
    return official_team(user, tournament) or player_team(user, tournament)


def can_view_tournament(user, tournament: Tournament) -> bool:
    return tournament.published or is_admin(user)


def can_manage_tournament(user, tournament: Tournament | None = None) -> bool:
    return is_admin(user)


def can_manage_team(user, team: Team) -> bool:
    """Edit the player list and numbers of a team."""
    return is_admin(user) or official_team(user, team.tournament) == team


def can_run_secretariat(user, game: Game) -> bool:
    if is_admin(user):
        return True
    if game.duty_team_id is None:
        return False
    if official_team(user, game.tournament) == game.duty_team:
        return True
    return game.tournament.secretariat_by_players and player_team(user, game.tournament) == game.duty_team


def can_reopen(user, game: Game) -> bool:
    """Officials may reopen a finished game for a few minutes; admins at any time."""
    if game.status != Game.FINISHED:
        return False
    if is_admin(user):
        return True
    if not can_run_secretariat(user, game) or game.ended_at is None:
        return False
    return clock.now() - game.ended_at <= timedelta(minutes=game.tournament.reopen_minutes)


def can_see_full_names(user) -> bool:
    return bool(user and user.is_authenticated)
