import json

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils.text import slugify
from django.views.decorators.http import require_POST

from .. import clock, policies
from ..engine.penalties import PENALTY_REASONS, penalty_types
from ..models import Game
from ..services.gamelog import game_log
from ..services.present import game_card
from ..services.secretariat import ActionError, perform, state_json
from ..services.state import TournamentState


def _game_for(request, pk) -> Game:
    game = get_object_or_404(Game.objects.select_related("tournament"), pk=pk)
    if not policies.can_run_secretariat(request.user, game) and not policies.can_reopen(request.user, game):
        raise Http404
    return game


def page(request, pk):
    game = get_object_or_404(Game.objects.select_related("tournament", "duty_team"), pk=pk)
    if not policies.can_view_tournament(request.user, game.tournament):
        raise Http404
    if not policies.can_run_secretariat(request.user, game) and not policies.can_reopen(request.user, game):
        # say why instead of a bare "not found"
        duty = game.duty_team
        return render(request, "cup/secretariat_denied.html", {
            "game": game, "t": game.tournament, "tab": "games", "duty": duty,
            "duty_has_officials": bool(duty and duty.officials.exists()),
            "by_players": game.tournament.secretariat_by_players,
        }, status=403)
    lang = 1 if (request.LANGUAGE_CODE or "en").startswith("de") else 0
    return render(request, "cup/secretariat.html", {
        "game": game, "t": game.tournament, "now": clock.now(), "tab": "games",
        "penalty_types": penalty_types(lang, game.rules.minor_minutes, game.rules.major_minutes,
                                       game.rules.personal_minutes),
        "penalty_reasons": [(k, v[lang]) for k, v in PENALTY_REASONS.items()],
    })


def state(request, pk):
    game = _game_for(request, pk)
    response = JsonResponse(state_json(game, request.user))
    response["Cache-Control"] = "no-store"
    return response


@require_POST
def action(request, pk):
    game = _game_for(request, pk)
    try:
        data = json.loads(request.body or "{}")
        info = perform(game, request.user, data)
    except (ActionError, ValueError, KeyError, TypeError) as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    game.refresh_from_db()
    return JsonResponse({"ok": True, "info": info, "state": state_json(game, request.user)})


def _log_card(request, pk):
    """The game with its teams etc., for admins and cup admins only."""
    game = get_object_or_404(Game.objects.select_related("tournament"), pk=pk)
    if not policies.can_view_tournament(request.user, game.tournament):
        raise Http404
    if not policies.can_see_log(request.user, game):
        raise PermissionDenied
    state = TournamentState(game.tournament)
    return game_card(state, next(g for g in state.games if g.pk == game.pk))


@login_required
def log(request, pk):
    """Game report: every change to the match record, with time and user."""
    card = _log_card(request, pk)
    return render(request, "cup/game_log.html", {
        "card": card, "game": card.game, "t": card.game.tournament, "tab": "games", "now": clock.now(),
        "lines": game_log(card.game)})


@login_required
def log_pdf(request, pk):
    from ..services import printouts
    from .manage import download

    card = _log_card(request, pk)
    game = card.game
    name = slugify(f"{game.tournament.slug}-{game.code or game.pk}-log")
    return download(printouts.game_log_pdf(card), "application/pdf", f"{name}.pdf", inline=False)
