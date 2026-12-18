"""Tournament builder: sources, bracket templates, schedule generation, conflicts."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta

from django.db import transaction

from ..engine.scheduling import DutyGame, PlannedGame, assign_duties, place_games, round_robin, slot_times
from ..models import Bracket, Game, Group, GroupSlot, Matchup, Source, Stage, Team, Tournament
from ..models.tournaments import ordinal
from .state import TournamentState, refresh

# --- sources ----------------------------------------------------------------------------------


def source_options(t: Tournament, exclude_matchup: Matchup | None = None) -> list[tuple[str, list[tuple[str, str]]]]:
    """Grouped choices for a source dropdown: [(group label, [(key, label), …]), …]."""
    groups_ = list(Group.objects.filter(stage__tournament=t).select_related("stage").prefetch_related("slots"))
    options = []
    teams = [(f"team:{tm.id}", tm.display_name) for tm in Team.objects.filter(tournament=t).select_related("club")
             .order_by("club__name")]
    options.append(("Teams", teams))
    for g in groups_:
        size = max(g.slots.count(), 1)
        label = g.name if len(g.name) <= 2 else g.name + " "
        options.append((f"{g.stage.name}: {g.name}",
                        [(f"rank:{g.id}:{r}", f"{label}{r}" if len(g.name) <= 2 else f"{ordinal(r)} {g.name}")
                         for r in range(1, size + 1)]))
    for stage in Stage.objects.filter(tournament=t, kind=Stage.GROUPS):
        sg = [g for g in groups_ if g.stage_id == stage.id]
        if len(sg) < 2:
            continue
        max_size = max((g.slots.count() for g in sg), default=0)
        choices = []
        for r in range(1, max_size + 1):
            for n in range(1, len(sg) + 1):
                prefix = "Best" if n == 1 else f"{ordinal(n)} best"
                choices.append((f"cross:{stage.id}:{r}:{n}", f"{prefix} {ordinal(r)}-placed ({stage.name})"))
        options.append((f"Best placed across groups ({stage.name})", choices))
    results = []
    for m in Matchup.objects.filter(bracket__stage__tournament=t).select_related("bracket"):
        if exclude_matchup and m.id == exclude_matchup.id:
            continue
        results += [(f"winner:{m.id}", f"Winner {m.code} ({m.bracket.name})"),
                    (f"loser:{m.id}", f"Loser {m.code} ({m.bracket.name})")]
    if results:
        options.append(("Results", results))
    return options


def source_from_key(t: Tournament, key: str | None, existing: Source | None = None) -> Source | None:
    """Create (or update in place) a Source from a dropdown key like 'rank:12:1'."""
    if not key:
        return None
    parts = key.split(":")
    kind = parts[0]
    values = {"team": None, "group": None, "stage": None, "matchup": None, "rank": None, "n": None}
    try:
        if kind == "team":
            values["team"] = Team.objects.get(pk=int(parts[1]), tournament=t)
        elif kind in ("rank", "seed"):
            values["group"] = Group.objects.get(pk=int(parts[1]), stage__tournament=t)
            values["rank"] = int(parts[2])
            kind = Source.GROUP_RANK if kind == "rank" else Source.SEED
        elif kind == "cross":
            values["stage"] = Stage.objects.get(pk=int(parts[1]), tournament=t)
            values["rank"], values["n"] = int(parts[2]), int(parts[3])
            kind = Source.CROSS_RANK
        elif kind in ("winner", "loser"):
            values["matchup"] = Matchup.objects.get(pk=int(parts[1]), bracket__stage__tournament=t)
        else:
            return None
    except (ValueError, IndexError, Team.DoesNotExist, Group.DoesNotExist, Stage.DoesNotExist, Matchup.DoesNotExist):
        return None
    source = existing or Source(tournament=t)
    source.kind = kind
    for k, v in values.items():
        setattr(source, k, v)
    source.save()
    return source


def cleanup_sources(t: Tournament) -> None:
    """Remove sources nothing refers to any more."""
    used = set(GroupSlot.objects.filter(group__stage__tournament=t).values_list("source_id", flat=True))
    for field in ("home_source_id", "away_source_id"):
        used |= set(Matchup.objects.filter(bracket__stage__tournament=t).values_list(field, flat=True))
    for field in ("home_source_id", "away_source_id", "duty_source_id"):
        used |= set(Game.objects.filter(tournament=t).values_list(field, flat=True))
    Source.objects.filter(tournament=t).exclude(id__in=[u for u in used if u]).delete()


# --- groups -----------------------------------------------------------------------------------


@transaction.atomic
def set_group_members(group: Group, team_ids: list[int]) -> None:
    """Make the group's slots fixed teams in this order (first stage)."""
    t = group.stage.tournament
    group.slots.all().delete()
    for pos, tid in enumerate(team_ids, start=1):
        src = Source.objects.create(tournament=t, kind=Source.TEAM, team_id=tid)
        GroupSlot.objects.create(group=group, position=pos, source=src)
    cleanup_sources(t)


def snake_draw(teams: list[Team], group_count: int) -> list[list[Team]]:
    """Distribute teams by seed: 1-2-3-3-2-1 …"""
    ordered = sorted(teams, key=lambda tm: (tm.seed or 999, tm.display_name))
    groups = [[] for _ in range(group_count)]
    for i, team in enumerate(ordered):
        row, col = divmod(i, group_count)
        groups[col if row % 2 == 0 else group_count - 1 - col].append(team)
    return groups


# --- bracket templates -------------------------------------------------------------------------

STANDARD_PAIRS = {2: [(1, 2)], 4: [(1, 4), (2, 3)], 8: [(1, 8), (4, 5), (2, 7), (3, 6)]}


def default_entrants(t: Tournament, size: int, offset: int = 0) -> list[str]:
    """Best guess for who enters a bracket: ranks across the first group stage, rank-major."""
    stage = Stage.objects.filter(tournament=t, kind=Stage.GROUPS).order_by("order").first()
    keys = []
    if stage:
        groups_ = list(stage.groups.order_by("order", "name"))
        max_size = max((g.slots.count() for g in groups_), default=0)
        for r in range(1, max_size + 1):
            for g in groups_:
                if g.slots.count() >= r:
                    keys.append(f"rank:{g.id}:{r}")
    keys = keys[offset:offset + size]
    return keys + [""] * (size - len(keys))


def remaining_entrants(t: Tournament) -> tuple[list[str], int]:
    """Teams not yet in any playoff, best first, and the best place still free.

    Counts group positions used by existing brackets (directly like "A1" or as
    "best 3rd-placed"), adds losers of play-in style games whose loser goes nowhere,
    then lists the rest of the group positions rank by rank.
    """
    stage = Stage.objects.filter(tournament=t, kind=Stage.GROUPS).order_by("order").first()
    matchups = list(Matchup.objects.filter(bracket__stage__tournament=t)
                    .select_related("home_source", "away_source", "bracket"))
    sources = [s for m in matchups for s in (m.home_source, m.away_source) if s]
    sources += [slot.source for slot in GroupSlot.objects.filter(
        group__stage__tournament=t, group__stage__kind=Stage.PLAYOFF).select_related("source")]
    has_playoffs = bool(sources)
    direct = {(s.group_id, s.rank) for s in sources if s.kind == Source.GROUP_RANK}
    cross: dict[int, set[int]] = {}
    for s in sources:
        if s.kind == Source.CROSS_RANK:
            cross.setdefault(s.rank, set()).add(s.n)
    used = len(direct) + sum(len(v) for v in cross.values())

    # losers of games whose winner moves on in another bracket but whose loser has no game or place
    referenced = {(s.kind, s.matchup_id) for s in sources if s.matchup_id}
    losers = []
    for m in matchups:
        winner_elsewhere = any(
            s.kind == Source.WINNER and s.matchup_id == m.id for o in matchups if o.bracket_id != m.bracket_id
            for s in (o.home_source, o.away_source) if s)
        if winner_elsewhere and (Source.LOSER, m.id) not in referenced and not m.loser_place:
            losers.append(f"loser:{m.id}")

    rest = []
    if stage:
        groups_ = list(stage.groups.order_by("order", "name"))
        sizes = {g.id: g.slots.count() for g in groups_}
        for r in range(1, max(sizes.values(), default=0) + 1):
            with_rank = [g for g in groups_ if sizes[g.id] >= r]
            if r in cross:
                free = len(with_rank) - sum(1 for g in with_rank if (g.id, r) in direct)
                rest += [f"cross:{stage.id}:{r}:{n}" for n in range(1, free + 1) if n not in cross[r]]
            else:
                rest += [f"rank:{g.id}:{r}" for g in with_rank if (g.id, r) not in direct]
    first_free = used - len(losers) + 1 if has_playoffs else 1
    return losers + rest, first_free


@transaction.atomic
def create_playoff_group(t: Tournament, stage: Stage, name: str, entrants: list[str], first_place: int,
                         schedule: str = "single") -> Group:
    """A small round robin that is part of the playoffs; its table decides the places."""
    group = Group.objects.create(stage=stage, name=name, schedule=schedule, first_place=first_place,
                                 order=stage.groups.count())
    for position, key in enumerate(entrants, start=1):
        source = source_from_key(t, key) or Source.objects.create(tournament=t, kind=Source.TEAM)
        GroupSlot.objects.create(group=group, position=position, source=source)
    create_group_games(group)
    return group


@transaction.atomic
def create_bracket(t: Tournament, stage: Stage, name: str, size: int, first_place: int | None,
                   best_of: int = 1, final_best_of: int | None = None, placement: bool = True,
                   entrants: list[str] | None = None, code_prefix: str = "") -> Bracket:
    """Templates: 2 (final / series), 3 (bye for the best, 2nd v 3rd plays in), 4 (semis, final,
    3rd place), 8 (quarters + all of that)."""
    bracket = Bracket.objects.create(stage=stage, name=name, order=stage.brackets.count())
    entrants = entrants or default_entrants(t, size)
    final_best_of = final_best_of or best_of
    p = code_prefix

    def mk(code, round_name, rnd, order, home_key, away_key, bo, wp=None, lp=None):
        m = Matchup.objects.create(bracket=bracket, code=code, round_name=round_name, round=rnd, order=order,
                                   best_of=bo, winner_place=wp, loser_place=lp)
        m.home_source = source_from_key(t, home_key)
        m.away_source = source_from_key(t, away_key)
        m.save()
        return m

    fp = first_place
    if size == 3:  # best team waits in the final, 2nd and 3rd play in
        semi = mk(f"{p}SF", "Play-in", 1, 0, entrants[1], entrants[2], best_of, None, fp + 2 if fp else None)
        mk(f"{p}F", "Final", 2, 0, entrants[0], f"winner:{semi.id}", final_best_of, fp, fp + 1 if fp else None)
    elif size == 2:
        mk(f"{p}F", "Final", 1, 0, entrants[0], entrants[1], final_best_of, fp, fp + 1 if fp else None)
    elif size == 4:
        sf1 = mk(f"{p}SF1", "Semifinal", 1, 0, entrants[0], entrants[3], best_of)
        sf2 = mk(f"{p}SF2", "Semifinal", 1, 1, entrants[1], entrants[2], best_of)
        mk(f"{p}F", "Final", 2, 0, f"winner:{sf1.id}", f"winner:{sf2.id}", final_best_of, fp, fp + 1 if fp else None)
        if placement:
            mk(f"{p}3", "3rd place", 2, 1, f"loser:{sf1.id}", f"loser:{sf2.id}", best_of,
               fp + 2 if fp else None, fp + 3 if fp else None)
    elif size == 8:
        qfs = []
        for i, (a, b) in enumerate(STANDARD_PAIRS[8]):
            qfs.append(mk(f"{p}QF{i + 1}", "Quarterfinal", 1, i, entrants[a - 1], entrants[b - 1], best_of))
        sf1 = mk(f"{p}SF1", "Semifinal", 2, 0, f"winner:{qfs[0].id}", f"winner:{qfs[1].id}", best_of)
        sf2 = mk(f"{p}SF2", "Semifinal", 2, 1, f"winner:{qfs[2].id}", f"winner:{qfs[3].id}", best_of)
        mk(f"{p}F", "Final", 3, 0, f"winner:{sf1.id}", f"winner:{sf2.id}", final_best_of, fp, fp + 1 if fp else None)
        if placement:
            mk(f"{p}3", "3rd place", 3, 1, f"loser:{sf1.id}", f"loser:{sf2.id}", best_of,
               fp + 2 if fp else None, fp + 3 if fp else None)
    else:
        raise ValueError("Bracket size must be 2, 4 or 8")
    return bracket


@transaction.atomic
def create_losers_bracket(t: Tournament, stage: Stage, name: str, of: Bracket, first_place: int,
                          best_of: int = 1) -> Bracket:
    """Placement playoff for the quarterfinal losers of another bracket (e.g. Contenders Playoff)."""
    qfs = list(of.matchups.filter(round=1).order_by("order"))
    keys = [f"loser:{m.id}" for m in qfs]
    if len(keys) == 4:
        # keep the tree shape: QF1/QF2 losers meet, QF3/QF4 losers meet
        keys = [keys[0], keys[2], keys[3], keys[1]]
    return create_bracket(t, stage, name, len(keys), first_place, best_of, entrants=keys,
                          code_prefix="".join(w[0] for w in name.split()[:2]).upper() + "-")


# --- games from structure -----------------------------------------------------------------------


@transaction.atomic
def _group_code(group: Group, n: int) -> str:
    if len(group.name) <= 2:
        return f"{group.name}{n}"
    if group.first_place:  # "Challengers Playoff" -> CP-1
        return "".join(w[0] for w in group.name.split() if w[:1].isalnum()).upper()[:4] + f"-{n}"
    return f"{group.name[:3]}{n}"


def create_group_games(group: Group) -> int:
    """(Re)create the round-robin games of a group. Played games are kept."""
    if group.schedule == "manual":
        return 0
    t = group.stage.tournament
    positions = [s.position for s in group.slots.all()]
    rounds = round_robin(positions, double=group.schedule == "double")
    wanted = sorted((h, a) for pairs in rounds for h, a in pairs)
    existing = sorted((g.home_source.rank, g.away_source.rank) for g in group.games.select_related(
        "home_source", "away_source") if g.home_source and g.away_source)
    if existing == wanted and group.games.count() == len(wanted):
        return 0  # already up to date: keep the games and their times
    if group.games.exclude(status=Game.SCHEDULED).exists():
        raise ValueError(f"Group {group.name} has games that already started")
    group.games.all().delete()
    n = 0
    for rnd, pairs in enumerate(rounds, start=1):
        for home, away in pairs:
            n += 1
            Game.objects.create(
                tournament=t, group=group, code=_group_code(group, n),
                home_source=Source.objects.create(tournament=t, kind=Source.SEED, group=group, rank=home),
                away_source=Source.objects.create(tournament=t, kind=Source.SEED, group=group, rank=away),
                rink=group.rink,
            )
    cleanup_sources(t)
    return n


@transaction.atomic
def create_matchup_games(matchup: Matchup) -> int:
    """Create the games of a matchup (one, or best_of for a series)."""
    t = matchup.bracket.stage.tournament
    existing = list(matchup.games.order_by("series_number", "id"))
    if any(g.status != Game.SCHEDULED for g in existing):
        return 0
    if len(existing) == matchup.best_of:
        return 0
    for g in existing:
        g.delete()
    for n in range(1, matchup.best_of + 1):
        Game.objects.create(tournament=t, matchup=matchup, series_number=n if matchup.best_of > 1 else None,
                            code=f"{matchup.code}-{n}" if matchup.best_of > 1 else matchup.code)
    return matchup.best_of


def _dependency_keys(game: Game, state: TournamentState) -> tuple[set, set]:
    """(games this game depends on, identities of the teams for rest checks)."""
    deps, teams = set(), set()

    def from_source(src: Source | None):
        if src is None:
            return
        if src.kind == Source.TEAM:
            teams.add(("team", src.team_id))
        elif src.kind == Source.SEED:
            slot = next((s for s in state.slots.get(src.group_id, []) if s.position == src.rank), None)
            if slot:
                from_source(slot.source)
        elif src.kind == Source.GROUP_RANK:
            deps.update(g.id for g in state.games_in_group(src.group_id))
            teams.add(("rank", src.group_id, src.rank))
        elif src.kind == Source.CROSS_RANK:
            for gr in state.groups.values():
                if gr.stage_id == src.stage_id:
                    deps.update(g.id for g in state.games_in_group(gr.id))
            teams.add(("cross", src.stage_id, src.rank, src.n))
        elif src.kind in (Source.WINNER, Source.LOSER):
            deps.update(g.id for g in state.games_in_matchup(src.matchup_id))
            teams.add((src.kind, src.matchup_id))

    if game.matchup_id and game.home_source_id is None:
        m = state.matchups[game.matchup_id]
        from_source(m.home_source)
        from_source(m.away_source)
        if game.series_number and game.series_number > 1:
            deps.update(g.id for g in state.games_in_matchup(m.id) if (g.series_number or 0) < game.series_number)
    else:
        from_source(game.home_source)
        from_source(game.away_source)
    return deps, teams


@transaction.atomic
def generate_schedule(t: Tournament, start: datetime, slot_minutes: int, assign_duty: bool = True,
                      only_unscheduled: bool = False) -> list[str]:
    """Place all games that have not started on rinks and times."""
    rinks = list(t.rinks.all())
    if not rinks:
        return ["Add at least one rink first"]
    state = TournamentState(t)
    movable = [g for g in state.games if g.status == Game.SCHEDULED and not (only_unscheduled and g.start)]
    stage_order = {}
    for g in movable:
        st = g.stage
        stage_order[g.id] = st.order if st else 99
    planned = []
    for g in sorted(movable, key=lambda g: (stage_order[g.id], g.matchup.round if g.matchup_id else 0, g.id)):
        deps, teams = _dependency_keys(g, state)
        allowed = None
        if g.group_id and g.group.rink_id:
            allowed = (g.group.rink_id,)
        round_ = g.matchup.round if g.matchup_id else 0
        planned.append(PlannedGame(key=g.id, teams=tuple(sorted(teams, key=str)), group=g.group_id, rinks=allowed,
                                   round=stage_order[g.id] * 10 + round_, depends_on=tuple(d for d in deps)))
    movable_ids = {g.id for g in movable}
    for p in planned:  # dependencies on games that are already played don't matter
        p.depends_on = tuple(d for d in p.depends_on if d in movable_ids)
    plan = place_games(planned, [r.id for r in rinks])
    count = max((p.slot for p in plan.games if p.slot is not None), default=-1) + 1
    times = slot_times(start, slot_minutes, count)
    by_id = {g.id: g for g in movable}
    for p in plan.games:
        if p.slot is None:
            continue
        g = by_id[p.key]
        g.start, g.rink_id = times[p.slot], p.rink
        g.save(update_fields=["start", "rink"])
    warnings = plan.warnings
    if assign_duty:
        warnings += auto_duties(t)
    refresh(t)
    return warnings


@transaction.atomic
def auto_duties(t: Tournament, overwrite: bool = False) -> list[str]:
    """Group games with known teams: balanced duties. Other games: the loser (or winner) of the
    previous game on the same rink, when that team is free."""
    state = TournamentState(t)
    games = [g for g in state.games if g.status == Game.SCHEDULED and g.start]
    if not overwrite:
        games = [g for g in games if g.duty_source_id is None and g.duty_team_id is None]
    all_games = [g for g in state.games if g.start and g.status != Game.CANCELLED]
    times = sorted({g.start for g in all_games})
    slot_of = {g.id: times.index(g.start) for g in all_games}

    fixed, dependent = [], []
    for g in games:
        home, away = state.game_sides(g)
        (fixed if home.team and away.team and home.final and away.final else dependent).append(g)

    duty_games = []
    for g in all_games:
        home, away = state.game_sides(g)
        teams = tuple(x.team.id for x in (home, away) if x.team and x.final)
        duty = None
        if g not in fixed:
            d = state.game_duty(g)
            duty = d.team.id if d.team and d.final else ("busy", g.id)
        duty_games.append(DutyGame(key=g.id, slot=slot_of[g.id], rink=g.rink_id, teams=teams,
                                   group=g.group_id, duty=duty))
    candidates = list(state.teams)
    result = assign_duties(duty_games, candidates, group_of={})
    for g in fixed:
        team_id = result.get(g.id)
        if team_id and not isinstance(team_id, tuple):
            g.duty_source = Source.objects.create(tournament=t, kind=Source.TEAM, team_id=team_id)
            g.save(update_fields=["duty_source"])

    warnings = []
    by_slot_rink = {(slot_of[g.id], g.rink_id): g for g in all_games}
    for g in dependent:
        prev = by_slot_rink.get((slot_of[g.id] - 1, g.rink_id))
        if prev and prev.matchup_id and prev.matchup.best_of == 1:
            g.duty_source = Source.objects.create(tournament=t, kind=Source.LOSER, matchup=prev.matchup)
            g.save(update_fields=["duty_source"])
        elif prev and prev.group_id:
            # loser not defined for group games: use the team ranked last after that group
            warnings.append(f"{g.code}: please choose the duty team")
        else:
            warnings.append(f"{g.code}: please choose the duty team")
    cleanup_sources(t)
    return warnings


# --- conflicts ------------------------------------------------------------------------------------


def conflicts(t: Tournament, state: TournamentState | None = None) -> dict[int, list[str]]:
    """{game id: [problem, …]} for the schedule grid."""
    state = state or TournamentState(t)
    games = [g for g in state.games if g.start and g.status != Game.CANCELLED]
    problems: dict[int, list[str]] = defaultdict(list)
    times = sorted({g.start for g in games})
    slot = {g.id: times.index(g.start) for g in games}
    identities = {}
    for g in games:
        deps, teams = _dependency_keys(g, state)
        home, away = state.game_sides(g)
        known = {("team", x.team.id) for x in (home, away) if x.team and x.final}
        identities[g.id] = (teams | known, deps)
    by_slot = defaultdict(list)
    for g in games:
        by_slot[slot[g.id]].append(g)
    for s, gs in by_slot.items():
        rinks = defaultdict(list)
        for g in gs:
            rinks[g.rink_id].append(g)
        for rink_games in rinks.values():
            if len(rink_games) > 1:
                for g in rink_games:
                    problems[g.id].append("Two games on the same rink at the same time")
        for i, a in enumerate(gs):
            for b in gs[i + 1:]:
                if identities[a.id][0] & identities[b.id][0]:
                    problems[a.id].append(f"A team also plays in {b.code}")
                    problems[b.id].append(f"A team also plays in {a.code}")
        for g in gs:
            duty = state.game_duty(g)
            if duty.team and any(duty.team in (state.game_sides(o)[0].team, state.game_sides(o)[1].team) for o in gs):
                problems[g.id].append("Duty team plays at the same time")
            prev = by_slot.get(s - 1, [])
            if any(identities[g.id][0] & identities[p.id][0] for p in prev):
                problems[g.id].append("A team plays twice in a row (no rest)")
    by_id = {g.id: g for g in games}
    for g in games:
        for dep in identities[g.id][1]:
            if dep in by_id and slot[dep] >= slot[g.id]:
                problems[g.id].append(f"Starts before {by_id[dep].code} is finished")
                break
    return dict(problems)


def grid(t: Tournament, state: TournamentState | None = None):
    """Rows of (time, [game or None per rink]) plus games without a time."""
    state = state or TournamentState(t)
    rinks = list(t.rinks.all())
    games = [g for g in state.games if g.status != Game.CANCELLED or g.is_final]
    times = sorted({g.start for g in games if g.start})
    rows = []
    for time in times:
        cells = []
        for rink in rinks:
            cells.append([g for g in games if g.start == time and g.rink_id == rink.id])
        rows.append((time, cells))
    unplaced = [g for g in games if not g.start or not g.rink_id]
    return rinks, rows, unplaced


@transaction.atomic
def move_game(game: Game, start: datetime, rink_id: int) -> None:
    """Move a game to a cell; swap with the game already there."""
    other = Game.objects.filter(tournament=game.tournament, start=start, rink_id=rink_id).exclude(pk=game.pk).first()
    if other and other.status == Game.SCHEDULED:
        other.start, other.rink_id = game.start, game.rink_id
        other.save(update_fields=["start", "rink"])
    game.start, game.rink_id = start, rink_id
    game.save(update_fields=["start", "rink"])
    game.tournament.bump()


def shift_from(t: Tournament, start: datetime, minutes: int) -> int:
    """Delay all not-yet-started games from `start` on (e.g. when running late)."""
    qs = Game.objects.filter(tournament=t, start__gte=start, status=Game.SCHEDULED)
    n = 0
    for g in qs:
        g.start += timedelta(minutes=minutes)
        g.save(update_fields=["start"])
        n += 1
    t.bump()
    return n
