"""All permission rules in one place. Views and templates only call these functions."""

from __future__ import annotations

from datetime import timedelta

from django.db.models import Q

from . import clock
from .models import Game, Official, Team, TeamPlayer, Tournament


def is_admin(user) -> bool:
    return bool(user and user.is_authenticated and user.is_active and user.is_staff)


def is_cup_admin(user, tournament: Tournament) -> bool:
    """Runs the game day of this cup: any match secretariat, all player lists, the secretariat log.
    Admins can do all of that too. No rights to the cup's set-up, other cups or logins."""
    if is_admin(user):
        return True
    return bool(user and user.is_authenticated and user.is_active
                and tournament.cup_admins.filter(pk=user.pk).exists())


def visible_tournaments(user):
    """Published cups; admins see all, cup admins also their own unpublished ones."""
    if is_admin(user):
        return Tournament.objects.all()
    visible = Q(published=True)
    if user and user.is_authenticated and user.is_active:
        visible |= Q(pk__in=user.cup_admin_of.values("pk"))
    return Tournament.objects.filter(visible)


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
    return tournament.published or is_cup_admin(user, tournament)


def can_manage_tournament(user, tournament: Tournament | None = None) -> bool:
    return is_admin(user)


def can_manage_team(user, team: Team) -> bool:
    """Edit the player list and numbers of a team."""
    return is_cup_admin(user, team.tournament) or official_team(user, team.tournament) == team


def can_create_players(user, team: Team) -> bool:
    """Officials only add people who already exist; new ones come from the organisers."""
    return is_cup_admin(user, team.tournament)


def can_run_secretariat(user, game: Game) -> bool:
    if is_cup_admin(user, game.tournament):
        return True
    if game.duty_team_id is None:
        return False
    if official_team(user, game.tournament) == game.duty_team:
        return True
    return game.tournament.secretariat_by_players and player_team(user, game.tournament) == game.duty_team


def can_reopen(user, game: Game) -> bool:
    """Officials may reopen a finished game for a few minutes; admins and cup admins at any time.
    A reopened game is live again, so the duty team can edit it too, whoever reopened it."""
    if game.status != Game.FINISHED:
        return False
    if is_cup_admin(user, game.tournament):
        return True
    if not can_run_secretariat(user, game) or game.ended_at is None:
        return False
    return clock.now() - game.ended_at <= timedelta(minutes=game.tournament.reopen_minutes)


def can_enter_result(user, game: Game) -> bool:
    """Cups without live secretariat: the same people, with the same time limit for corrections."""
    if not (game.tournament.enters_results and game.home_team_id and game.away_team_id):
        return False
    if game.status == Game.FINISHED:
        return can_reopen(user, game)
    return game.status != Game.CANCELLED and can_run_secretariat(user, game)


def can_see_log(user, game: Game) -> bool:
    return is_cup_admin(user, game.tournament)


def can_see_photos(user) -> bool:
    """Like full names: not for visitors."""
    return can_see_full_names(user)


def can_see_full_names(user) -> bool:
    return bool(user and user.is_authenticated)
