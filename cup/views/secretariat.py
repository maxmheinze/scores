import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.text import slugify
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from .. import clock, policies
from ..engine.penalties import PENALTY_REASONS, penalty_types
from ..models import Game
from ..services.gamelog import game_log
from ..services.present import format_summary, game_card
from ..services.secretariat import ActionError, enter_result, perform, result_types, state_json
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
    if game.tournament.enters_results:
        return _result(request, game)
    lang = 1 if (request.LANGUAGE_CODE or "en").startswith("de") else 0
    return render(request, "cup/secretariat.html", {
        "game": game, "t": game.tournament, "now": clock.now(), "tab": "games",
        "penalty_types": penalty_types(lang, game.rules.minor_minutes, game.rules.major_minutes,
                                       game.rules.personal_minutes),
        "penalty_reasons": [(k, v[lang]) for k, v in PENALTY_REASONS.items()],
    })


def _result(request, game):
    """Cups without live secretariat: only the goals of both teams and how the game ended."""
    if not policies.can_enter_result(request.user, game):
        messages.error(request, _("The teams are not known yet.") if not (game.home_team_id and game.away_team_id)
                       else _("The result can no longer be changed."))
        return redirect("game", game.pk)
    entered = game.status in (Game.LIVE, Game.FINISHED)
    values = {"home": game.home_score if entered else None, "away": game.away_score if entered else None,
              "type": game.result_type}
    if request.method == "POST":
        values = {"home": request.POST.get("home", "").strip(), "away": request.POST.get("away", "").strip(),
                  "type": request.POST.get("type") or "reg"}
        goals = [int(v) if v.isdecimal() and len(v) <= 2 else -1 for v in (values["home"], values["away"])]
        try:
            enter_result(game, request.user, *goals, values["type"])
        except ActionError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, _("Result saved."))
            return redirect("game", game.pk)
    names = dict(Game.RESULT_TYPES)
    types = [(k, names[k]) for k in result_types(game)]
    if values["type"] not in dict(types):
        values["type"] = "reg"
    return render(request, "cup/result.html", {
        "game": game, "t": game.tournament, "now": clock.now(), "tab": "games", "values": values, "types": types,
        "game_format": format_summary(game)})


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
