"""Everything derived from results: tables, who fills which spot, series, final ranking.

`TournamentState` loads a tournament once and computes on demand (with memoisation).
`refresh(tournament)` writes resolved teams back to the games and handles series.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property

from django.db import transaction

from ..engine.rules import merge_rules
from ..engine.standings import Result, Table, coin_lots, compute_table, cross_group_order
from ..models import Game, GameEvent, Group, GroupSlot, Matchup, Source, Team, Tournament


@dataclass
class Resolution:
    team: Team | None
    final: bool  # True once results can no longer change it
    label: str  # e.g. "A1" or "Winner QF2"


@dataclass
class SeriesState:
    matchup: Matchup
    home: Resolution
    away: Resolution
    home_wins: int
    away_wins: int
    winner: Team | None
    loser: Team | None
    games: list[Game]

    @property
    def decided(self) -> bool:
        return self.winner is not None


class TournamentState:
    def __init__(self, tournament: Tournament, live: bool = False):
        self.t = tournament
        self.live = live  # tables count running games with their current score ("live standings")
        self.teams = {tm.id: tm for tm in Team.objects.filter(tournament=tournament).select_related("club")}
        self.games = list(
            Game.objects.filter(tournament=tournament)
            .select_related("group__stage", "matchup__bracket__stage", "rink", "home_source", "away_source",
                            "duty_source", "home_team__club", "away_team__club", "duty_team__club")
            .order_by("start", "rink__order", "id")
        )
        self.groups = {g.id: g for g in Group.objects.filter(stage__tournament=tournament).select_related("stage")}
        self.slots: dict[int, list[GroupSlot]] = {}
        for slot in GroupSlot.objects.filter(group__stage__tournament=tournament).select_related(
                "source__team__club", "source__group", "source__matchup", "source__stage").order_by("position"):
            self.slots.setdefault(slot.group_id, []).append(slot)
        self.matchups = {m.id: m for m in Matchup.objects.filter(bracket__stage__tournament=tournament)
                         .select_related("bracket__stage", "home_source__team__club", "away_source__team__club",
                                         "home_source__group", "away_source__group", "home_source__matchup",
                                         "away_source__matchup")}
        self.pim = self._load_pim()
        self._tables: dict[int, Table] = {}
        self._resolving: set = set()
        self._series: dict[int, SeriesState] = {}

    # --- basic helpers -------------------------------------------------------------

    def _load_pim(self) -> dict:
        from ..engine.penalties import penalty_minutes

        rules = merge_rules(self.t.rules)
        totals: dict = {}
        for e in GameEvent.objects.filter(game__tournament=self.t, kind="penalty", deleted_at__isnull=True):
            key = (e.game_id, e.team_id)
            totals[key] = totals.get(key, 0) + penalty_minutes(e.penalty_type, rules.minor_minutes,
                                                               rules.major_minutes, rules.personal_minutes)
        return totals

    def games_in_group(self, group_id: int) -> list[Game]:
        return [g for g in self.games if g.group_id == group_id and g.status != Game.CANCELLED]

    def games_in_matchup(self, matchup_id: int) -> list[Game]:
        return sorted((g for g in self.games if g.matchup_id == matchup_id),
                      key=lambda g: (g.series_number or 0, g.id))

    def group_complete(self, group_id: int) -> bool:
        games = self.games_in_group(group_id)
        return bool(games) and all(g.is_final for g in games)

    def group_started(self, group_id: int) -> bool:
        return any(g.is_final or g.status == Game.LIVE for g in self.games_in_group(group_id))

    def stage_complete(self, stage_id: int) -> bool:
        groups = [g for g in self.groups.values() if g.stage_id == stage_id]
        return bool(groups) and all(self.group_complete(g.id) for g in groups)

    # --- group tables --------------------------------------------------------------

    def group_teams(self, group_id: int) -> list[tuple[GroupSlot, Resolution]]:
        return [(slot, self.resolve(slot.source)) for slot in self.slots.get(group_id, [])]

    def table(self, group_id: int) -> Table:
        if group_id not in self._tables:
            group = self.groups[group_id]
            members = [r.team for _, r in self.group_teams(group_id) if r.team]
            ids = [tm.id for tm in members]
            results = []
            for g in self.games_in_group(group_id):
                running = self.live and g.status == Game.LIVE
                if (g.is_final or running) and g.has_score and g.home_team_id in ids and g.away_team_id in ids:
                    result_type = (g.phase if running else g.result_type)
                    results.append(Result(g.home_team_id, g.away_team_id, g.home_score, g.away_score,
                                          result_type, self.pim.get((g.id, g.home_team_id), 0),
                                          self.pim.get((g.id, g.away_team_id), 0)))
            seeds = {tm.id: (tm.seed or 999) for tm in members}
            names = {tm.id: tm.display_name for tm in members}
            self._tables[group_id] = compute_table(ids, results, self.t.points_system,
                                                   group_tiebreakers(group, self.t.tiebreakers),
                                                   seeds, names, group.manual_order or None,
                                                   coin_lots(group.coin_key or str(group.id), ids),
                                                   toss=self.group_complete(group_id))
        return self._tables[group_id]

    # --- sources -------------------------------------------------------------------

    def resolve(self, source: Source | None) -> Resolution:
        if source is None:
            return Resolution(None, False, "TBD")
        label = source.label
        if source.kind == Source.TEAM:
            return Resolution(self.teams.get(source.team_id), True, label)
        key = ("src", source.id)
        if key in self._resolving:  # circular reference in the set-up
            return Resolution(None, False, label)
        self._resolving.add(key)
        try:
            if source.kind == Source.SEED:
                slot = next((s for s in self.slots.get(source.group_id, []) if s.position == source.rank), None)
                inner = self.resolve(slot.source) if slot else Resolution(None, False, label)
                return Resolution(inner.team, inner.final, inner.label if inner.team is None else label)
            if source.kind == Source.GROUP_RANK:
                if not self.group_started(source.group_id):
                    return Resolution(None, False, label)
                team_id = self.table(source.group_id).team_at(source.rank)
                return Resolution(self.teams.get(team_id), self.group_complete(source.group_id), label)
            if source.kind == Source.CROSS_RANK:
                return self._resolve_cross(source)
            if source.kind in (Source.WINNER, Source.LOSER):
                state = self.series(source.matchup_id)
                if not state.decided:
                    return Resolution(None, False, label)
                team = state.winner if source.kind == Source.WINNER else state.loser
                return Resolution(team, True, label)
        finally:
            self._resolving.discard(key)
        return Resolution(None, False, label)

    def cross_ranking(self, stage_id: int, rank: int):
        """Rows of all teams placed `rank` in their group, best first."""
        rows = []
        for group in self.groups.values():
            if group.stage_id != stage_id:
                continue
            table = self.table(group.id)
            if len(table.rows) >= rank:
                rows.append((table.rows[rank - 1], group))
        ordered = cross_group_order([r for r, _ in rows], self.t.tiebreakers)
        group_of = {id(r): g for r, g in rows}
        return [(r, group_of[id(r)]) for r in ordered]

    def _resolve_cross(self, source: Source) -> Resolution:
        stage_groups = [g for g in self.groups.values() if g.stage_id == source.stage_id]
        if not any(self.group_started(g.id) for g in stage_groups):
            return Resolution(None, False, source.label)
        ranking = self.cross_ranking(source.stage_id, source.rank)
        n = source.n or 1
        team = self.teams.get(ranking[n - 1][0].team) if len(ranking) >= n else None
        return Resolution(team, self.stage_complete(source.stage_id), source.label)

    # --- matchups / series ---------------------------------------------------------

    def series(self, matchup_id: int) -> SeriesState:
        if matchup_id not in self._series:
            m = self.matchups[matchup_id]
            home, away = self.resolve(m.home_source), self.resolve(m.away_source)
            games = self.games_in_matchup(matchup_id)
            played = [g for g in games if g.status in (Game.LIVE, Game.FINISHED) and g.home_team_id]
            if played:
                # Once a game has started, its teams are fixed: they are the truth.
                g0 = played[0]
                h, a = g0.home_team, g0.away_team
                if g0.series_number and g0.series_number % 2 == 0:
                    h, a = a, h
                home, away = Resolution(h, True, home.label), Resolution(a, True, away.label)
            wins: dict = {}
            for g in games:
                if g.status == Game.CANCELLED:
                    continue
                w, _ = g.winner_loser()
                if w:
                    wins[w.id] = wins.get(w.id, 0) + 1
            hw = wins.get(home.team.id, 0) if home.team else 0
            aw = wins.get(away.team.id, 0) if away.team else 0
            winner = loser = None
            need = m.wins_needed
            if home.team and away.team:
                if hw >= need:
                    winner, loser = home.team, away.team
                elif aw >= need:
                    winner, loser = away.team, home.team
            self._series[matchup_id] = SeriesState(m, home, away, hw, aw, winner, loser, games)
        return self._series[matchup_id]

    # --- games -----------------------------------------------------------------------

    def game_sides(self, game: Game) -> tuple[Resolution, Resolution]:
        """Who plays this game (resolved or provisional)."""
        if game.status != Game.SCHEDULED or game.home_source_id is None and game.matchup_id is None:
            return (Resolution(game.home_team, True, game.home_team.display_name if game.home_team else "TBD"),
                    Resolution(game.away_team, True, game.away_team.display_name if game.away_team else "TBD"))
        if game.matchup_id and game.home_source_id is None:
            st = self.series(game.matchup_id)
            home, away = st.home, st.away
            if game.series_number and game.series_number % 2 == 0:
                home, away = away, home
            return home, away
        return self.resolve(game.home_source), self.resolve(game.away_source)

    def game_duty(self, game: Game) -> Resolution:
        if game.duty_source_id is None:
            return Resolution(game.duty_team, True, game.duty_team.display_name if game.duty_team else "")
        if game.status != Game.SCHEDULED and game.duty_team:
            return Resolution(game.duty_team, True, game.duty_team.display_name)
        return self.resolve(game.duty_source)

    # --- final ranking -----------------------------------------------------------------

    @cached_property
    def final_ranking(self) -> list[tuple[int, Team, bool]]:
        """[(place, team, final)] from the places configured on matchups, the rest by group results."""
        placed: dict[int, tuple[int, bool]] = {}
        for m in self.matchups.values():
            st = self.series(m.id)
            if st.decided:
                if m.winner_place:
                    placed[st.winner.id] = (m.winner_place, True)
                if m.loser_place:
                    placed[st.loser.id] = (m.loser_place, True)
        for group in self.groups.values():  # playoff round robins give places by their table
            if group.first_place and self.group_complete(group.id):
                for i, row in enumerate(self.table(group.id).rows):
                    placed[row.team] = (group.first_place + i, True)
        if not placed:
            return []
        result = [(place, self.teams[tid], fin) for tid, (place, fin) in placed.items()]
        all_done = all(g.is_final or g.status == Game.CANCELLED for g in self.games)
        rest = [tm for tm in self.teams.values() if tm.id not in placed]
        if rest and all_done:
            first_stage = next((g.stage_id for g in sorted(self.groups.values(), key=lambda g: g.stage.order)), None)
            rows = []
            for group in self.groups.values():
                if group.stage_id == first_stage:
                    rows += [(r.rank, r) for r in self.table(group.id).rows if r.team in {tm.id for tm in rest}]
            ordered = []
            for rank in sorted({rk for rk, _ in rows}):
                ordered += cross_group_order([r for rk, r in rows if rk == rank], self.t.tiebreakers)
            place = max(p for p, _, _ in result) + 1
            for row in ordered:
                result.append((place, self.teams[row.team], True))
                place += 1
        return sorted(result, key=lambda x: x[0])


def compute_score(game: Game) -> tuple[int | None, int | None]:
    if game.result_type == "forfeit" and game.forfeit_winner:
        goals = game.rules.forfeit_goals
        return (goals, 0) if game.forfeit_winner == "home" else (0, goals)
    events = game.events.filter(kind=GameEvent.GOAL, deleted_at__isnull=True)
    home = events.filter(team_id=game.home_team_id).count()
    away = events.filter(team_id=game.away_team_id).count()
    return home, away


def update_strengths(game: Game) -> None:
    from ..engine.penalties import Ev, goal_strengths

    rules = game.rules
    events = list(game.events.filter(deleted_at__isnull=True, phase__in=["reg", "ot"]))
    strengths = goal_strengths([Ev(e.id, e.kind, e.team_id, e.seconds, e.penalty_type) for e in events],
                               rules.minor_minutes, rules.major_minutes, rules.simultaneous_penalties)
    for e in events:
        if e.kind == GameEvent.GOAL and e.strength != strengths.get(e.id, ""):
            e.strength = strengths.get(e.id, "")
            e.save(update_fields=["strength"])


def update_all_strengths(tournament: Tournament) -> None:
    """After a change of the penalty lengths: power play / short-handed of all goals in games with penalties."""
    for game in Game.objects.filter(tournament=tournament, pk__in=GameEvent.objects.filter(
            kind=GameEvent.PENALTY, deleted_at__isnull=True).values("game")):
        update_strengths(game)


@transaction.atomic
def refresh(tournament: Tournament) -> TournamentState:
    """Write resolved teams to games that have not started, open/close series games."""
    state = TournamentState(tournament)
    changed = False
    for game in state.games:
        if game.status in (Game.SCHEDULED, Game.CANCELLED):
            home, away = state.game_sides(game)
            duty = state.game_duty(game)
            new = {
                "home_team": home.team if home.final else None,
                "away_team": away.team if away.final else None,
                "duty_team": duty.team if duty.final else None,
            }
            if game.home_source_id is None and game.matchup_id is None:
                new.pop("home_team"), new.pop("away_team")
            if game.duty_source_id is None:
                new.pop("duty_team")
            dirty = [f for f, v in new.items() if getattr(game, f) != v]
            for f in dirty:
                setattr(game, f, new[f])
            if game.matchup_id and game.matchup.best_of > 1:
                st = state.series(game.matchup_id)
                played = sum(1 for g in st.games if g.is_final)
                needed = not st.decided or game.series_number is None or game.series_number <= played
                target = Game.SCHEDULED if needed else Game.CANCELLED
                if game.status != target:
                    game.status = target
                    dirty.append("status")
            if dirty:
                game.save(update_fields=dirty)
                changed = True
    if changed:
        state = TournamentState(tournament)
    tournament.bump()
    return state


def group_tiebreakers(group, tiebreakers):
    """The cup's tie-breakers for this group. A partial round robin skips head-to-head: only some
    of the teams level on points have met, so it would apply to some ties and not to others."""
    from ..engine.standings import DEFAULT_TIEBREAKERS, HEAD_TO_HEAD

    tiebreakers = tiebreakers if tiebreakers is not None else DEFAULT_TIEBREAKERS
    if group.schedule == "partial":
        return [k for k in tiebreakers if k not in HEAD_TO_HEAD]
    return tiebreakers
