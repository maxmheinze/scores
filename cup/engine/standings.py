"""Group tables, points systems and tie-breakers.

Tie-breakers work like the IFF rules: teams level on points are separated by the
configured criteria in order. Head-to-head criteria only use the games among the
teams that are still tied. Whenever a criterion separates some teams but others
remain level, the remaining teams are ranked again from the first criterion, using
only the games among themselves.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from django.utils.translation import get_language, gettext as _
from django.utils.translation import gettext_lazy

POINT_SYSTEMS = {
    # key: (regulation win, OT/SO win, tie, OT/SO loss, regulation loss)
    "3-1-0": (3, 3, 1, 0, 0),
    "2-1-0": (2, 2, 1, 0, 0),
    "3-2-1-0": (3, 2, 1, 1, 0),
    "2-2-1-0": (2, 2, 1, 1, 0),
}
POINT_SYSTEM_LABELS = {
    "3-1-0": gettext_lazy("3-1-0 (win 3, tie 1)"),
    "2-1-0": gettext_lazy("2-1-0 (win 2, tie 1)"),
    "3-2-1-0": gettext_lazy("3-2-1-0 (win 3, OT/SO win 2, OT/SO loss 1)"),
    "2-2-1-0": gettext_lazy("2-2-1-0 (win 2, OT/SO loss 1)"),
}

TIEBREAKERS = {
    "h2h_points": gettext_lazy("Head-to-head points"),
    "h2h_gd": gettext_lazy("Head-to-head goal difference"),
    "h2h_gf": gettext_lazy("Head-to-head goals scored"),
    "gd": gettext_lazy("Goal difference"),
    "gf": gettext_lazy("Goals scored"),
    "wins": gettext_lazy("Wins"),
    "fewer_losses": gettext_lazy("Fewer losses"),
    "pim": gettext_lazy("Fewer penalty minutes"),
    "seed": gettext_lazy("Seed"),
}
DEFAULT_TIEBREAKERS = ["h2h_points", "h2h_gd", "h2h_gf", "gd", "gf", "seed"]
HEAD_TO_HEAD = {"h2h_points", "h2h_gd", "h2h_gf"}


@dataclass(frozen=True)
class Result:
    """A finished game. result_type: reg | ot | so | forfeit."""

    home: int
    away: int
    home_goals: int
    away_goals: int
    result_type: str = "reg"
    home_pim: int = 0
    away_pim: int = 0


@dataclass
class Row:
    team: int
    seed: int = 999
    gp: int = 0
    w: int = 0  # regulation wins (incl. forfeit wins)
    otw: int = 0
    t: int = 0
    otl: int = 0
    l: int = 0
    gf: int = 0
    ga: int = 0
    pts: int = 0
    pim: int = 0
    rank: int = 0
    shared: bool = False  # rank shared with another team (nothing separated them)

    @property
    def gd(self) -> int:
        return self.gf - self.ga

    @property
    def wins(self) -> int:
        return self.w + self.otw

    @property
    def losses(self) -> int:
        return self.l + self.otl


@dataclass
class Table:
    rows: list[Row]
    notes: list[str] = field(default_factory=list)  # human readable tie-break explanations

    def team_at(self, rank: int) -> int | None:
        for row in self.rows:
            if row.rank == rank:
                return row.team
        return self.rows[rank - 1].team if 0 < rank <= len(self.rows) else None

    def row_for(self, team: int) -> Row | None:
        return next((r for r in self.rows if r.team == team), None)


def points_for(system: str, goals_for: int, goals_against: int, result_type: str) -> tuple[int, str]:
    """Return (points, outcome) for one team. outcome: w | otw | t | otl | l."""
    reg_win, ot_win, tie, ot_loss, reg_loss = POINT_SYSTEMS[system]
    decided_late = result_type in ("ot", "so")
    if goals_for > goals_against:
        return (ot_win, "otw") if decided_late else (reg_win, "w")
    if goals_for < goals_against:
        return (ot_loss, "otl") if decided_late else (reg_loss, "l")
    return tie, "t"


def _accumulate(rows: dict[int, Row], results: list[Result], system: str) -> None:
    for r in results:
        if r.home not in rows or r.away not in rows:
            continue
        for team, gf, ga, pim in ((r.home, r.home_goals, r.away_goals, r.home_pim),
                                  (r.away, r.away_goals, r.home_goals, r.away_pim)):
            row = rows[team]
            pts, outcome = points_for(system, gf, ga, r.result_type)
            row.gp += 1
            row.gf += gf
            row.ga += ga
            row.pts += pts
            row.pim += pim
            setattr(row, outcome, getattr(row, outcome) + 1)


def _mini_rows(teams: list[int], results: list[Result], system: str) -> dict[int, Row]:
    rows = {t: Row(team=t) for t in teams}
    subset = set(teams)
    _accumulate(rows, [r for r in results if r.home in subset and r.away in subset], system)
    return rows


def _criterion_value(key: str, row: Row, mini: dict[int, Row]):
    """Higher is better."""
    if key == "h2h_points":
        return mini[row.team].pts
    if key == "h2h_gd":
        return mini[row.team].gd
    if key == "h2h_gf":
        return mini[row.team].gf
    if key == "gd":
        return row.gd
    if key == "gf":
        return row.gf
    if key == "wins":
        return row.wins
    if key == "fewer_losses":
        return -row.losses
    if key == "pim":
        return -row.pim
    if key == "seed":
        return -row.seed
    raise ValueError(_("unknown tie-breaker %(key)s") % {"key": key})


def _names(teams, names):
    return ", ".join(names.get(t, str(t)) for t in teams)


def _break_tie(tied: list[Row], results, system, tiebreakers, names, notes, manual_order) -> list[list[Row]]:
    """Order a list of teams that are level on points. Returns blocks of still-tied teams."""
    if len(tied) == 1:
        return [tied]
    if manual_order:
        known = [r for r in tied if r.team in manual_order]
        if len(known) == len(tied):
            ordered = sorted(tied, key=lambda r: manual_order.index(r.team))
            notes.append(_("%(teams)s: order set by the organisers") % {"teams": _names([r.team for r in ordered], names)})
            return [[r] for r in ordered]
    mini = _mini_rows([r.team for r in tied], results, system)
    for key in tiebreakers:
        values = {r.team: _criterion_value(key, r, mini) for r in tied}
        distinct = sorted(set(values.values()), reverse=True)
        if len(distinct) == 1:
            continue
        notes.append(_("%(teams)s level: separated by %(criterion)s") % {"teams": _names([r.team for r in tied], names), "criterion": str(TIEBREAKERS[key]) if (get_language() or "").startswith("de") else str(TIEBREAKERS[key]).lower()})
        blocks: list[list[Row]] = []
        for v in distinct:
            sub = [r for r in tied if values[r.team] == v]
            if len(sub) > 1:
                # IFF: start again from the first criterion with only these teams.
                blocks.extend(_break_tie(sub, results, system, tiebreakers, names, notes, manual_order))
            else:
                blocks.append(sub)
        return blocks
    return [tied]


def compute_table(
    teams: list[int],
    results: list[Result],
    system: str = "3-1-0",
    tiebreakers: list[str] | None = None,
    seeds: dict[int, int] | None = None,
    names: dict[int, str] | None = None,
    manual_order: list[int] | None = None,
) -> Table:
    tiebreakers = tiebreakers if tiebreakers is not None else DEFAULT_TIEBREAKERS
    seeds = seeds or {}
    names = names or {}
    rows = {t: Row(team=t, seed=seeds.get(t, 999)) for t in teams}
    _accumulate(rows, results, system)

    notes: list[str] = []
    ordered: list[Row] = []
    by_points: dict[int, list[Row]] = {}
    for row in rows.values():
        by_points.setdefault(row.pts, []).append(row)
    for pts in sorted(by_points, reverse=True):
        group = sorted(by_points[pts], key=lambda r: (r.seed, names.get(r.team, "")))
        any_played = any(r.gp for r in group)
        if not any_played:
            for block in [[r] for r in group]:
                ordered.extend(block)
            continue
        for block in _break_tie(group, results, system, tiebreakers, names, notes, manual_order):
            rank = len(ordered) + 1
            for r in block:
                r.rank = rank
                r.shared = len(block) > 1
            ordered.extend(block)
    for i, r in enumerate(ordered, start=1):
        if not r.rank:
            r.rank = i
    return Table(rows=ordered, notes=notes)


def cross_group_order(rows: list[Row], tiebreakers: list[str] | None = None) -> list[Row]:
    """Rank teams from different groups (e.g. all third-placed teams).

    Head-to-head criteria do not apply; values are compared per game so that groups
    of different sizes are treated fairly.
    """
    tiebreakers = [k for k in (tiebreakers or DEFAULT_TIEBREAKERS) if k not in HEAD_TO_HEAD]

    def per_game(value, row):
        return Fraction(value, row.gp) if row.gp else Fraction(0)

    def key(row: Row):
        parts = [per_game(row.pts, row)]
        for k in tiebreakers:
            if k == "seed":
                parts.append(-row.seed)
            elif k == "gd":
                parts.append(per_game(row.gd, row))
            elif k == "gf":
                parts.append(per_game(row.gf, row))
            elif k == "wins":
                parts.append(per_game(row.wins, row))
            elif k == "fewer_losses":
                parts.append(-per_game(row.losses, row))
            elif k == "pim":
                parts.append(-per_game(row.pim, row))
        return tuple(parts)

    return sorted(rows, key=key, reverse=True)
