import json

from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_POST

from .. import clock, policies
from ..engine.penalties import PENALTY_REASONS, penalty_types
from ..models import Game
from ..services.secretariat import ActionError, perform, state_json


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
