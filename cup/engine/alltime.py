"""All-time standings: every club over all cups, ranked per game.

Clubs play different numbers of games, so everything is compared per game: points, then
goal difference, goals scored, head-to-head (points, goal difference, goals among the tied
clubs), and finally fewer penalty minutes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction

from .standings import points_for


@dataclass(frozen=True)
class AllTimeGame:
    home: int
    away: int
    home_goals: int
    away_goals: int
    result_type: str
    system: str  # points system of that cup
    cup: int
    home_pim: int = 0
    away_pim: int = 0


@dataclass
class AllTimeRow:
    club: int
    cups: set = field(default_factory=set)
    gp: int = 0
    w: int = 0
    otw: int = 0
    t: int = 0
    otl: int = 0
    l: int = 0
    gf: int = 0
    ga: int = 0
    pts: int = 0
    pim: int = 0
    rank: int = 0
    shared: bool = False

    @property
    def gd(self) -> int:
        return self.gf - self.ga

    @property
    def wins(self) -> int:
        return self.w + self.otw

    @property
    def losses(self) -> int:
        return self.l + self.otl

    def per_game(self, value) -> Fraction:
        return Fraction(value, self.gp) if self.gp else Fraction(0)

    @property
    def pts_pg(self):
        return self.per_game(self.pts)

    @property
    def gf_pg(self):
        return self.per_game(self.gf)

    @property
    def ga_pg(self):
        return self.per_game(self.ga)

    @property
    def gd_pg(self):
        return self.per_game(self.gd)


def _accumulate(rows: dict, games: list[AllTimeGame]) -> None:
    for g in games:
        for club, gf, ga, pim in ((g.home, g.home_goals, g.away_goals, g.home_pim),
                                  (g.away, g.away_goals, g.home_goals, g.away_pim)):
            row = rows.setdefault(club, AllTimeRow(club=club))
            pts, outcome = points_for(g.system, gf, ga, g.result_type)
            row.cups.add(g.cup)
            row.gp += 1
            row.gf += gf
            row.ga += ga
            row.pts += pts
            row.pim += pim
            setattr(row, outcome, getattr(row, outcome) + 1)


def alltime_table(games: list[AllTimeGame], names: dict | None = None) -> list[AllTimeRow]:
    names = names or {}
    rows: dict = {}
    _accumulate(rows, games)

    def main_key(r):
        return (r.pts_pg, r.gd_pg, r.gf_pg)

    ordered = sorted(rows.values(), key=lambda r: (main_key(r), ), reverse=True)
    result: list[AllTimeRow] = []
    i = 0
    while i < len(ordered):
        j = i
        while j < len(ordered) and main_key(ordered[j]) == main_key(ordered[i]):
            j += 1
        block = ordered[i:j]
        if len(block) > 1:
            ids = {r.club for r in block}
            mini: dict = {c: AllTimeRow(club=c) for c in ids}
            _accumulate(mini, [g for g in games if g.home in ids and g.away in ids])

            def tie_key(r):
                m = mini[r.club]
                return (m.pts_pg, m.gd_pg, m.gf_pg, -r.per_game(r.pim))

            block.sort(key=lambda r: names.get(r.club, ""))
            block.sort(key=tie_key, reverse=True)
            for r in block:
                same = [x for x in block if tie_key(x) == tie_key(r)]
                r.shared = len(same) > 1
            rank = None
            for k, r in enumerate(block):
                if k and tie_key(r) == tie_key(block[k - 1]):
                    r.rank = rank
                else:
                    rank = r.rank = len(result) + k + 1
        else:
            block[0].rank = len(result) + 1
        result.extend(block)
        i = j
    return result
