"""Pages for everyone: schedule, standings, games, statistics, clubs, players."""

from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _

from .. import clock, policies
from ..models import Club, Game, Person, Team, TeamPlayer, Tournament, User
from ..services.present import (STATS, blank_line, current_tournament, format_summary, game_card, player_stats,
                                recorded_stats, schedule)
from ..services.predictions import game_chances, playoff_chances
from ..services.state import TournamentState, group_tiebreakers


def get_tournament(request, slug) -> Tournament:
    t = get_object_or_404(Tournament, slug=slug)
    if not policies.can_view_tournament(request.user, t):
        raise Http404
    return t


def tournament_context(request, t: Tournament, tab: str) -> dict:
    return {
        "t": t,
        "tab": tab,
        "my_team": policies.my_team(request.user, t),
        "can_manage": policies.can_manage_tournament(request.user, t),
        "now": clock.now(),
    }


def home(request):
    t = current_tournament(request.user)
    if request.user.is_authenticated and t and policies.my_team(request.user, t):
        return redirect("my_team")
    if t is None:
        return render(request, "cup/empty.html", {"now": clock.now()})
    return games(request, t.slug)


def archive(request):
    qs = policies.visible_tournaments(request.user)
    return render(request, "cup/archive.html", {"tournaments": qs.order_by("-date"), "now": clock.now()})


def clubs(request):
    """All clubs that took part in a (visible) cup, with their number of cups and last cup."""
    from django.db.models import Count, Max

    teams = Team.objects.filter(tournament__in=policies.visible_tournaments(request.user))
    stats = {r["club"]: r for r in teams.values("club").annotate(n=Count("tournament", distinct=True),
                                                                 last=Max("tournament__date"))}
    rows = [(c, stats[c.pk]) for c in Club.objects.filter(pk__in=stats).order_by("name")]
    return render(request, "cup/clubs.html", {"rows": rows, "now": clock.now(), "tab": "clubs"})


def current_cup(request):
    """The newest cup by date (that the visitor may see)."""
    qs = policies.visible_tournaments(request.user)
    t = qs.order_by("-date", "-pk").first()
    return redirect("games", t.slug) if t else redirect("archive")


def games(request, slug):
    t = get_tournament(request, slug)
    state = TournamentState(t)
    filters = {k: request.GET.get(k) for k in ("rink", "group", "team") if request.GET.get(k)}
    slots = schedule(state, **filters)
    # where "now" is: the first time slot with a running game, else the next one still to play
    started = any(g.status in (Game.LIVE, Game.FINISHED) for g in state.games)
    now_start, now_live = None, False
    if started:
        for start, cards in slots:
            if any(c.is_live for c in cards):
                now_start, now_live = start, True
                break
        if not now_live:
            now_start = next((start for start, cards in slots
                              if any(c.status == Game.SCHEDULED for c in cards)), None)
    ctx = tournament_context(request, t, "games")
    ctx.update(
        now_start=now_start, now_live=now_live, has_now=now_live or now_start is not None,
        slots=slots,
        filters=filters,
        rinks=list(t.rinks.all()),
        groups=[g for g in state.groups.values()],
        brackets=sorted({m.bracket for m in state.matchups.values()}, key=lambda b: (b.stage.order, b.order)),
        teams=sorted(state.teams.values(), key=lambda tm: tm.display_name),
        finalizers=finalizer_names(state.games) if policies.is_cup_admin(request.user, t) else {},
    )
    return render(request, "cup/games.html", ctx)


def finalizer_names(games) -> dict:
    """{game id: who confirmed the result}, for finished games."""
    users = User.objects.select_related("person").in_bulk({g.finalized_by_id for g in games if g.finalized_by_id})
    return {g.id: users[g.finalized_by_id].display_name for g in games if g.is_final and g.finalized_by_id in users}


def standings(request, slug):
    t = get_tournament(request, slug)
    live = request.GET.get("view") == "live"
    state = TournamentState(t, live=live)
    live_games = [g for g in state.games if g.status == Game.LIVE]
    in_progress = any(g.status != Game.SCHEDULED for g in state.games) and \
        any(g.status in (Game.SCHEDULED, Game.LIVE) for g in state.games)
    tables = [x for x in group_tables(state) if not x["group"].first_place]
    playing = {tid for g in live_games for tid in (g.home_team_id, g.away_team_id)}
    ctx = tournament_context(request, t, "standings")
    ctx.update(live_view=live, has_live=bool(live_games), in_progress=in_progress,
               playing=playing if live else set(),
               tables=tables, playoff_tables=playoff_tables(state), brackets=bracket_view(state), final=state.final_ranking,
               cross=cross_tables(state))
    partial = [x["group"].schedule == "partial" for x in tables]
    if partial and all(partial):
        ctx["tiebreakers"] = group_tiebreakers(tables[0]["group"], t.tiebreakers)
    else:
        ctx["tiebreakers"] = t.tiebreakers
        ctx["partial_note"] = any(partial)
    return render(request, "cup/standings.html", ctx)


def group_tables(state: TournamentState) -> list:
    tables = []
    for group in sorted(state.groups.values(), key=lambda g: (g.stage.order, g.order, g.name)):
        table = state.table(group.id)
        tables.append({
            "group": group,
            "rows": [(row, state.teams[row.team]) for row in table.rows],
            "notes": table.notes,
            "complete": state.group_complete(group.id),
            "pending": [(slot, res) for slot, res in state.group_teams(group.id) if res.team is None],
            "first": group.first_place,
            "playoff": {} if group.first_place else playoff_chances(state, group.id),
            "last": (group.first_place or 1) + len(state.slots.get(group.id, [])) - 1,
        })
    return tables


def playoff_tables(state: TournamentState) -> list:
    """Round robins that are part of the playoffs (their table decides places)."""
    return [x for x in group_tables(state) if x["group"].first_place]


def cross_tables(state: TournamentState) -> list:
    """Rankings like "best third-placed teams", shown when a playoff uses them."""
    from ..models import Source

    used = {(s.stage_id, s.rank) for s in Source.objects.filter(tournament=state.t, kind=Source.CROSS_RANK)}
    result = []
    for stage_id, rank in sorted(used):
        rows = state.cross_ranking(stage_id, rank)
        result.append({"rank": rank, "rows": [
            (r, g, state.teams[r.team], r.pts / r.gp if r.gp else 0, r.gd / r.gp if r.gp else 0) for r, g in rows]})
    return result


def bracket_view(state: TournamentState) -> list:
    """Brackets as columns of matchups (rounds), for drawing the tree."""
    brackets: dict = {}
    for m in sorted(state.matchups.values(), key=lambda m: (m.bracket.stage.order, m.bracket.order, m.round, m.order)):
        st = state.series(m.id)
        if st.games and all(g.status == Game.CANCELLED for g in st.games):
            continue  # never played (e.g. dropped at an old cup when time ran out)
        games = [game_card(state, g) for g in st.games if g.status != Game.CANCELLED]
        entry = brackets.setdefault(m.bracket_id, {"bracket": m.bracket, "rounds": {}})
        # Official view: a team only appears once its place is certain (e.g. its group is over).
        # Live view: the current tables (running games included) fill the bracket provisionally.
        show = lambda res: res.team if (res.final or state.live) else None  # noqa: E731
        home, away = show(st.home), show(st.away)
        entry["rounds"].setdefault(m.round, []).append({
            "m": m, "s": st, "games": games, "home": home, "away": away,
            "cols": _series_columns(games, home) if m.best_of > 1 else [],
            "home_prov": bool(st.home.team and not st.home.final and state.live),
            "away_prov": bool(st.away.team and not st.away.final and state.live)})
    out = []
    for b in brackets.values():
        rounds = [b["rounds"][r] for r in sorted(b["rounds"])]
        out.append({"bracket": b["bracket"], "rounds": _tree_order(rounds)})
    return out


def _series_columns(cards, home) -> list[dict]:
    """Best-of series in the bracket: one column per game, scores from the tile's point of view
    (home row on top), even when the teams swap home and away between games."""
    cols = []
    for c in cards:
        played = c.is_final or c.is_live
        flip = home is not None and c.away.team == home
        top, bottom = (c.away, c.home) if flip else (c.home, c.away)
        cols.append({
            "card": c, "played": played, "live": c.is_live,
            "top": top.score if played else None, "bottom": bottom.score if played else None,
            "top_won": c.is_final and top.winner, "bottom_won": c.is_final and bottom.winner,
        })
    return cols


def _tree_order(rounds: list[list[dict]]) -> list[list[dict]]:
    """Order each column so the two games feeding a game sit next to each other, and only connect
    games in neighbouring columns. Old cups (imported) mix winners, losers and placement games freely;
    without this their lines cross and run through other games."""
    from ..models import Source

    def winner_of(src):
        return src.matchup_id if src is not None and src.kind == Source.WINNER else None

    # the last column top-down by the places it decides (final first), then back to front:
    # a column follows the order of the games it feeds
    if rounds:
        last = rounds[-1]
        rounds[-1] = sorted(last, key=lambda x: (x["m"].winner_place is None, x["m"].winner_place or 0,
                                                 last.index(x)))
    for i in range(len(rounds) - 2, -1, -1):
        by_id = {x["m"].id: x for x in rounds[i]}
        ordered = []
        for target in rounds[i + 1]:
            for mid in (winner_of(target["m"].home_source), winner_of(target["m"].away_source)):
                if mid in by_id and by_id[mid] not in ordered:
                    ordered.append(by_id[mid])
        rounds[i] = ordered + [x for x in rounds[i] if x not in ordered]
    for i, column in enumerate(rounds):
        prev = {x["m"].id for x in rounds[i - 1]} if i else set()
        for x in column:
            x["from"] = [mid for mid in (winner_of(x["m"].home_source), winner_of(x["m"].away_source))
                         if mid in prev]
    return rounds


def stats(request, slug):
    t = get_tournament(request, slug)
    lines = player_stats(Q(tournament=t), t.effective_rules)
    ctx = tournament_context(request, t, "stats")
    ctx.update(lines=lines, recorded=recorded_stats(t), can_totals=policies.is_cup_admin(request.user, t), full_names=policies.can_see_full_names(request.user),
               defense=defense_table(TournamentState(t)))
    return render(request, "cup/stats.html", ctx)


def defense_table(state: TournamentState) -> list[dict]:
    """Goals against per game over all finished games of the cup, playoffs included (fewest first).
    Goals count like in the group tables (a shootout winner counts as one goal)."""
    rows: dict = {}
    for g in state.games:
        if not (g.is_final and g.has_score and g.home_team_id and g.away_team_id):
            continue
        for team_id, against in ((g.home_team_id, g.away_score), (g.away_team_id, g.home_score)):
            r = rows.setdefault(team_id, {"team": state.teams.get(team_id), "gp": 0, "ga": 0})
            r["gp"] += 1
            r["ga"] += against
    out = [r for r in rows.values() if r["team"] and r["gp"]]
    for r in out:
        r["avg"] = r["ga"] / r["gp"]
    out.sort(key=lambda r: (r["avg"], r["ga"], -r["gp"], r["team"].display_name))
    rank = 0
    for i, r in enumerate(out):
        if i == 0 or r["avg"] != out[i - 1]["avg"]:
            rank = i + 1
        r["rank"] = rank
    return out


def game_detail(request, pk):
    game = get_object_or_404(Game.objects.select_related("tournament"), pk=pk)
    t = game.tournament
    if not policies.can_view_tournament(request.user, t):
        raise Http404
    state = TournamentState(t)
    game = next(g for g in state.games if g.pk == game.pk)
    card = game_card(state, game)
    events = list(game.events.filter(deleted_at__isnull=True).select_related("player", "assist", "team__club")
                  .order_by("phase", "seconds", "created_at"))
    timed = [e for e in events if e.seconds is not None or e.phase == "so"]
    untimed = [e for e in events if e.seconds is None and e.phase != "so"]
    if t.stats_mode != Tournament.STATS_GAMES and not any(e.player_id or e.assist_id or e.clock for e in events):
        timed = untimed = []  # nothing but goals by "unknown": the score says it all
    lineups = []
    for side in (card.home, card.away):
        if side.team:
            lineups.append((side.team, TeamPlayer.objects.filter(team=side.team).select_related("person")))
    chances = None
    if (game.status == Game.SCHEDULED and card.home.team and card.away.team
            and not card.home.provisional and not card.away.provisional):
        rules = game.rules
        chances = game_chances(card.home.team, card.away.team,
                               ties=not game.matchup_id and not (rules.overtime or rules.shootout))
    ctx = tournament_context(request, t, "games")
    ctx.update(card=card, game=game, game_format=format_summary(game), timed=timed, untimed=untimed, lineups=lineups, chances=chances,
               full_names=policies.can_see_full_names(request.user),
               can_secretariat=policies.can_run_secretariat(request.user, game),
               can_result=policies.can_enter_result(request.user, game),
               can_log=policies.can_see_log(request.user, game),
               finalizer=finalizer_names([game]).get(game.pk) if request.user.is_authenticated else None,
               rules=game.rules)
    return render(request, "cup/game.html", ctx)


def game_board(request, pk):
    """Full-screen scoreboard for a spare laptop (fallback game clock)."""
    from ..services.present import penalty_state

    game = get_object_or_404(Game.objects.select_related("tournament"), pk=pk)
    t = game.tournament
    if not policies.can_view_tournament(request.user, t):
        raise Http404
    state = TournamentState(t)
    game = next(g for g in state.games if g.pk == game.pk)
    card = game_card(state, game)
    rules = game.rules
    offset = None
    penalties = penalty_state(game)
    if card.is_live and game.phase != "so":
        offset = rules.regulation_seconds if game.phase == "ot" else (game.period - 1) * rules.period_seconds
    ctx = tournament_context(request, t, "games")
    ctx.update(card=card, game=game, offset=offset, penalties=penalties)
    return render(request, "cup/board.html", ctx)


def team_detail(request, pk):
    team = get_object_or_404(Team.objects.select_related("tournament", "club"), pk=pk)
    t = team.tournament
    if not policies.can_view_tournament(request.user, t):
        raise Http404
    state = TournamentState(t)
    cards = [game_card(state, g) for g in state.games]
    games_ = [c for c in cards if team.id in c.involved]
    lines = {line.person.id: line for line in player_stats(Q(pk=team.pk), t.effective_rules)}
    recorded = recorded_stats(t)
    players = [(tp, lines.get(tp.person_id) or blank_line(tp.person, team, recorded)) for tp in team.players.select_related("person")]
    ctx = tournament_context(request, t, "teams")
    ctx.update(team=team, cards=games_, players=players, full_names=policies.can_see_full_names(request.user),
               can_edit=policies.can_manage_team(request.user, team),
               officials=team.officials.select_related("user__person"))
    return render(request, "cup/team.html", ctx)


def club_detail(request, slug):
    club = get_object_or_404(Club, slug=slug)
    teams = club.teams.filter(tournament__in=policies.visible_tournaments(request.user))
    history = []
    for team in teams.select_related("tournament").order_by("-tournament__date"):
        state = TournamentState(team.tournament)
        place = next((p for p, tm, _ in state.final_ranking if tm.id == team.id), None)
        history.append((team, place))
    lines = player_stats(Q(club=club, tournament__published=True))
    members = club.memberships.filter(until__isnull=True).select_related("person")
    return render(request, "cup/club.html", {
        "club": club, "history": history, "lines": lines[:30], "members": members, "now": clock.now(),
        "full_names": policies.can_see_full_names(request.user), "tab": "clubs",
    })


def player_detail(request, pk):
    """A player's history: teams per cup with place and scoring."""
    from ..engine.penalties import penalty_minutes
    from ..models import GameEvent

    person = get_object_or_404(Person, pk=pk)
    visible = policies.visible_tournaments(request.user)
    entries = {e.team_id: e for e in person.team_entries.filter(team__tournament__in=visible)}
    events = list(GameEvent.objects.filter(Q(player=person) | Q(assist=person), deleted_at__isnull=True,
                                           game__tournament__in=visible).select_related("game__tournament"))
    team_ids = set(entries) | {e.team_id for e in events}
    teams = Team.objects.filter(pk__in=team_ids).select_related("tournament", "club")
    rows = []
    for team in sorted(teams, key=lambda tm: tm.tournament.date, reverse=True):
        t = team.tournament
        rules = t.effective_rules
        mine = [e for e in events if e.team_id == team.id]
        goals = [e for e in mine if e.kind == GameEvent.GOAL and e.player_id == person.id]
        state = TournamentState(t)
        place = next((p for p, tm, _fin in state.final_ranking if tm.id == team.id), None)
        recorded = recorded_stats(t)
        row = {
            "team": team, "t": t, "entry": entries.get(team.id), "place": place,
            "gp": sum(1 for g in state.games if g.is_final and team.id in (g.home_team_id, g.away_team_id)),
            "goals": len(goals),
            "assists": sum(1 for e in mine if e.kind == GameEvent.GOAL and e.assist_id == person.id),
            "ppg": sum(1 for e in goals if e.strength == "pp"),
            "shg": sum(1 for e in goals if e.strength == "sh"),
            "pim": sum(penalty_minutes(e.penalty_type, rules.minor_minutes, rules.major_minutes, rules.personal_minutes)
                       for e in mine if e.kind == GameEvent.PENALTY and e.player_id == person.id),
        }
        if t.stats_mode != Tournament.STATS_GAMES:  # nothing per game: the entered totals, or a dash
            entry = entries.get(team.id)
            row |= {"ppg": None, "shg": None}
            row |= {s: ((getattr(entry, f"total_{s}", None) or 0) if s in recorded else None) for s in STATS}
        row["points"] = (None if row["goals"] is None and row["assists"] is None
                         else (row["goals"] or 0) + (row["assists"] or 0))
        row["tracked"] = bool(recorded)
        rows.append(row)

    def add_up(key):
        values = [r[key] for r in rows if r[key] is not None]
        return sum(values) if values or not rows else None

    total = {k: add_up(k) for k in ("gp", "goals", "assists", "points", "ppg", "shg", "pim")}
    total["gp_stats"] = sum(r["gp"] for r in rows if r["tracked"])
    total["untracked"] = any(not r["tracked"] for r in rows)
    clubs = []
    for r in reversed(rows):
        if r["team"].club not in clubs:
            clubs.append(r["team"].club)
    return render(request, "cup/player.html", {
        "person": person, "rows": rows, "total": total, "clubs": clubs, "now": clock.now(),
        "name": person.name_for(request.user), "medal": {1: "gold", 2: "silver", 3: "bronze"},
    })


MAX_ELO_LINES = 5  # one colour each (see elo.js)


def elo(request):
    """Elo ratings of all clubs with a timeline, from the cups of the main series only."""
    from ..engine import predict
    from ..services.alltime import visible_tournaments
    from ..services.elo import elo_history

    visible = visible_tournaments(request.user)
    series = _default_series(visible)
    k_text = request.GET.get("k", "").strip()[:10]
    k, k_error = predict.K, None
    if k_text:
        try:
            k = float(k_text.replace(",", "."))
        except ValueError:
            k = 0
        if not 1 <= k <= 400:
            k, k_error = predict.K, _("K must be a number from 1 to 400.")
    tournaments = list(visible.filter(series=series)) if series else []
    data = elo_history(tournaments, k)
    newest = visible.order_by("-date", "-pk").first()
    recent = request.GET.get("recent") == "1" and newest is not None
    rows = data["rows"]
    if recent:
        taking_part = set(newest.teams.values_list("club_id", flat=True))
        rows = [r for r in rows if r["club"].id in taking_part]

    names = {t.pk: t.name for t in tournaments}
    moments = {**{f"q{n}": _("%(n)s percent of the group stage") % {"n": n} for n in (25, 50, 75)},
               "group": _("After the group stage"),
               "semis": _("Before the semifinals"), "end": _("After the playoffs")}
    ticks = {"q25": "25%", "q50": "50%", "q75": "75%", "group": "Gr.", "semis": _("SF"), "end": _("End")}
    points = data["points"]
    for p in points:
        p["name"], p["label"] = names[p["cup"]], moments[p["moment"]]
    shown = {r["club"].id for r in rows}
    chosen = [int(x) for x in request.GET.get("clubs", "").split(",") if x.isdecimal() and len(x) < 10]
    chosen = [c for c in dict.fromkeys(chosen) if c in shown][:MAX_ELO_LINES] or [r["club"].id for r in rows[:3]]
    for r in rows:
        r["values"] = [p["ratings"].get(r["club"].id) for p in points]
    chart = {
        "series": series, "chosen": chosen, "max": MAX_ELO_LINES,
        "points": [{"cup": p["cup"], "name": p["name"], "label": p["label"], "tick": ticks[p["moment"]]}
                   for p in points],
        "clubs": [{"id": r["club"].id, "name": r["club"].name, "short": r["club"].short_name or r["club"].name,
                   "values": [None if v is None else round(v) for v in r["values"]],
                   "in": [r["club"].id in data["entries"].get(p["cup"], ()) for p in points]} for r in rows],
    }
    return render(request, "cup/elo.html", {
        "rows": rows, "points": points, "chart": chart, "series": series, "k": k, "k_text": k_text,
        "k_error": k_error, "default_k": predict.K, "carry_over": predict.CARRY_OVER, "recent": recent,
        "newest": newest, "max_lines": MAX_ELO_LINES, "cups": len({p["cup"] for p in points}),
        "tab": "more", "now": clock.now(),
    })


def _default_series(tournaments) -> str:
    all_series = list(tournaments.exclude(series="").values_list("series", flat=True).order_by("series").distinct())
    return "Spital Cup" if "Spital Cup" in all_series else (all_series[0] if all_series else "")


def alltime(request):
    """All-time standings of all clubs: group stage only, with playoffs, or custom (weighted recent cups)."""
    from urllib.parse import urlencode

    from ..engine.alltime import parse_weights
    from ..services.alltime import alltime_rows, visible_tournaments

    all_series = list(visible_tournaments(request.user).exclude(series="").values_list("series", flat=True)
                      .order_by("series").distinct())
    default = _default_series(visible_tournaments(request.user))
    series = request.GET.get("series", default)
    if series not in all_series and series != "all":
        series = default
    scope = request.GET.get("scope")
    custom = scope == "custom"
    weights, weights_text, weights_error = None, "", None
    if custom:
        playoffs = request.GET.get("po") == "1"
        weights_text = request.GET.get("w", "").strip()[:200]
        try:
            weights = parse_weights(weights_text) or None
        except ValueError:
            weights_error = _("Enter numbers separated by spaces, e.g. 50 30 20.")
    else:
        playoffs = scope == "all"
    # optional: only clubs taking part in the newest cup (usually the upcoming one)
    newest = visible_tournaments(request.user).order_by("-date", "-pk").first()
    recent = request.GET.get("recent") == "1" and newest is not None
    scope_params = ({"scope": "custom", "po": "1" if playoffs else "", "w": weights_text} if custom
                    else ({"scope": "all"} if playoffs else {}))
    recent_params = {"recent": "1"} if recent else {}
    clean = lambda d: urlencode({k: v for k, v in d.items() if v})  # noqa: E731
    tournaments = visible_tournaments(request.user, None if series == "all" else series)
    rows = alltime_rows(tournaments, playoffs, weights)
    if recent:
        rows = only_clubs_of(rows, set(newest.teams.values_list("club_id", flat=True)))
    return render(request, "cup/alltime.html", {
        "rows": rows, "playoffs": playoffs, "series": series,
        "all_series": all_series, "cups": tournaments.count(), "tab": "more", "now": clock.now(),
        "custom": custom, "weights": weights, "weights_text": weights_text, "weights_error": weights_error,
        "recent": recent, "newest": newest,
        "keep": clean({**scope_params, **recent_params}),  # for the series chips
        "base": clean({"series": series, **recent_params}),  # for the view switch
    })


def only_clubs_of(rows, club_ids):
    """Keep the given clubs (ranked on all games) and number them 1..n again; ties stay shared."""
    from copy import copy

    kept = [(copy(r), c) for r, c in rows if c.id in club_ids]
    for i, (r, _c) in enumerate(kept):
        prev = kept[i - 1][0] if i else None
        old_rank = r.rank
        r.rank = prev.rank if prev is not None and prev._old_rank == old_rank else i + 1
        r._old_rank = old_rank
    for i, (r, _c) in enumerate(kept):
        r.shared = any(x._old_rank == r._old_rank for j, (x, _) in enumerate(kept) if j != i)
    return kept


def live_version(request, slug):
    """Polled every few seconds by open pages; tiny response."""
    t = get_object_or_404(Tournament, slug=slug)
    if not policies.can_view_tournament(request.user, t):
        raise Http404
    response = JsonResponse({"v": t.version, "now": clock.now().isoformat()})
    response["Cache-Control"] = "no-store"
    return response



def more(request):
    t = current_tournament(request.user)
    return render(request, "cup/more.html", {"t": t, "tab": "more", "now": clock.now()})
