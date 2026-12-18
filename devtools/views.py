"""Local testing tools: act as someone, fake clock, simulate games, reset the demo."""

from datetime import datetime

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.decorators.http import require_POST

from cup.models import Tournament
from cup.services.demo import create_demo

from .models import DevState
from .simulate import simulate_next


def _back(request):
    nxt = request.POST.get("next") or "/"
    return redirect(nxt if nxt.startswith("/") else "/")


@require_POST
def act_as(request):
    value = request.POST.get("who", "")
    if value in ("", "me"):
        request.session.pop("act_as", None)
    else:
        request.session["act_as"] = value
    return _back(request)


@require_POST
def set_clock(request):
    state = DevState.load()
    value = request.POST.get("when", "")
    if not value or value == "real":
        state.fake_now = state.set_at = None
        state.speed = 1
    else:
        when = datetime.fromisoformat(value)
        if timezone.is_naive(when):
            when = timezone.make_aware(when)
        state.fake_now, state.set_at = when, timezone.now()
        state.speed = max(1, min(60, int(request.POST.get("speed") or 1)))
    state.save()
    for t in Tournament.objects.all():
        t.bump()
    return _back(request)


@require_POST
def simulate(request):
    t = get_object_or_404(Tournament, slug=request.POST.get("tournament"))
    done = simulate_next(t, int(request.POST.get("count") or 1))
    messages.info(request, f"Simulated: {', '.join(done) or 'nothing left to play'}")
    return _back(request)


@require_POST
def reset_results(request):
    """Put every game of a tournament back to 'not played' (for trying out a real cup locally)."""
    from cup.models import Game, GameEvent
    from cup.services.state import refresh

    t = get_object_or_404(Tournament, slug=request.POST.get("tournament"))
    games = Game.objects.filter(tournament=t)
    GameEvent.objects.filter(game__in=games).delete()
    games.update(status=Game.SCHEDULED, result_type="reg", forfeit_winner="", home_score=None, away_score=None,
                 phase="reg", period=1, clock_elapsed=0, clock_running_since=None, started_at=None,
                 started_by=None, ended_at=None, finalized_by=None)
    # teams that came from results are filled in again by refresh()
    from django.db.models import Q

    games.filter(Q(home_source__isnull=False) | Q(matchup__isnull=False)).update(home_team=None, away_team=None)
    games.filter(duty_source__isnull=False).update(duty_team=None)
    refresh(t)
    t.bump()
    messages.success(request, f"All results of {t.name} were reset.")
    return _back(request)


@require_POST
def reset_demo(request):
    t = create_demo()
    messages.success(request, "Testcup was reset.")
    return redirect("games", t.slug)
