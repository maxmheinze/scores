"""My Team: the landing page for logged-in players and officials."""

from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import render

from .. import clock, policies
from ..models import Source, TeamPlayer
from ..services.predictions import game_odds, group_odds
from ..services.present import current_tournament, game_card, next_games, player_stats
from ..services.state import TournamentState


@login_required
def my_team(request):
    t = current_tournament(request.user)
    team = policies.my_team(request.user, t) if t else None
    person = getattr(request.user, "person", None)
    ctx = {"t": t, "tab": "me", "team": team, "now": clock.now(), "my_team": team}
    if not team:
        ctx["past"] = (TeamPlayer.objects.filter(person=person).select_related("team__tournament", "team__club")
                       .order_by("-team__tournament__date")[:10] if person else [])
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
                 "notes": tb.notes, "complete": state.group_complete(group_id)}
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

    lines = player_stats(Q(game__tournament=t, team=team), t.effective_rules)
    ctx.update(
        state=state, next=nxt, duty=duty, remaining=remaining, table=table, my_odds=my_odds,
        next_odds=next_odds, path=path, possible=possible, scorers=lines[:5],
        players=team.players.select_related("person"), is_official=policies.official_team(request.user, t) == team,
        final=[x for x in state.final_ranking if x[1] == team],
    )
    return render(request, "cup/me.html", ctx)
