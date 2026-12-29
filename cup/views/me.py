"""My Team: the landing page for logged-in players and officials."""

from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.utils import timezone

from .. import clock, policies
from ..models import Game, Source, TeamPlayer, Tournament
from ..services.predictions import game_odds, group_odds, playoff_chances
from ..services.present import current_tournament, game_card, next_games, player_stats, recorded_stats
from ..services.state import TournamentState

SETUP_ENDS = timedelta(minutes=5)  # before the first game of the cup


def setup_task(state, team):
    """The team's task before the cup and when it disappears (None = no schedule yet)."""
    now = clock.now()
    starts = [g.start for g in state.games if g.start and g.status != Game.CANCELLED]
    until = min(starts) - SETUP_ENDS if starts else None
    over = now >= until if until else timezone.localdate(now) > state.t.date
    return ("" if over else team.setup_task), until


@login_required
def my_team(request):
    # The cup chosen elsewhere on the site (?t=slug) wins over the current one.
    if request.GET.get("t"):
        t = get_object_or_404(Tournament, slug=request.GET["t"])
        if not policies.can_view_tournament(request.user, t):
            raise Http404
    else:
        t = current_tournament(request.user)
    team = policies.my_team(request.user, t) if t else None
    person = getattr(request.user, "person", None)
    ctx = {"t": t, "tab": "me", "team": team, "now": clock.now(), "my_team": team,
           "other_teams": my_other_teams(request.user, person, t)}
    if not team:
        return render(request, "cup/me_none.html", ctx)

    state = TournamentState(t)
    cards = [game_card(state, g) for g in state.games]
    nxt, duty, remaining = next_games(cards, team)

    group_id = None
    for gid, slots in state.slots.items():
        if any(state.resolve(s.source).team == team for s in slots):
            if group_id is None or not state.group_complete(gid):
                group_id = gid
                if not state.group_complete(gid):
                    break
    table = None
    odds = {}
    if group_id:
        tb = state.table(group_id)
        table = {"group": state.groups[group_id], "rows": [(r, state.teams[r.team]) for r in tb.rows],
                 "notes": tb.notes, "complete": state.group_complete(group_id),
                 "playoff": playoff_chances(state, group_id)}
        odds = group_odds(state, group_id)

    # Playoff path: matchups the team is in, or could reach from its group.
    path = []
    for m in sorted(state.matchups.values(), key=lambda m: (m.bracket.stage.order, m.round, m.order)):
        st = state.series(m.id)
        if team in (st.home.team, st.away.team):
            path.append({"m": m, "s": st, "odds": game_odds(st.home.team, st.away.team, m.best_of)
                         if not st.decided else None})
    possible = []
    if group_id and not path:
        for src in Source.objects.filter(tournament=t, group_id=group_id, kind=Source.GROUP_RANK):
            m = next((m for m in state.matchups.values() if src.id in (m.home_source_id, m.away_source_id)), None)
            if m:
                possible.append((src.rank, m))
        possible.sort(key=lambda x: x[0])

    my_odds = odds.get(team.id) if odds else None
    next_odds = None
    if nxt and nxt.home.team and nxt.away.team:
        p = game_odds(nxt.home.team, nxt.away.team)
        if p:
            next_odds = p[0] if nxt.home.team == team else p[1]

    lines = player_stats(Q(pk=team.pk), t.effective_rules)
    task, task_until = setup_task(state, team)
    ctx.update(
        setup_task=task, setup_until=task_until,
        state=state, next=nxt, duty=duty, remaining=remaining, table=table, my_odds=my_odds,
        next_odds=next_odds, path=path, possible=possible,
        scorers=lines[:5], has_stats=bool(recorded_stats(t)),
        can_result=bool(duty) and policies.can_enter_result(request.user, duty.game),
        players=team.players.select_related("person"), is_official=policies.official_team(request.user, t) == team,
        final=[x for x in state.final_ranking if x[1] == team],
    )
    return render(request, "cup/me.html", ctx)


def my_other_teams(user, person, current):
    """The user's teams in other cups (as player or official), newest first, for switching cups."""
    from ..models import Official, Team

    ids = set(Official.objects.filter(user=user).values_list("team_id", flat=True))
    if person:
        ids |= set(TeamPlayer.objects.filter(person=person).values_list("team_id", flat=True))
    qs = Team.objects.filter(pk__in=ids).select_related("tournament", "club").order_by("-tournament__date")
    qs = qs.filter(tournament__in=policies.visible_tournaments(user))
    if current:
        qs = qs.exclude(tournament=current)
    return list(qs[:20])
