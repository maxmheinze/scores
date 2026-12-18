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
def reset_demo(request):
    t = create_demo()
    messages.success(request, "Testcup was reset.")
    return redirect("games", t.slug)
