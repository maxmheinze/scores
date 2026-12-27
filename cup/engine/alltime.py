"""All-time standings: every club over all cups, ranked per game.

Clubs play different numbers of games, so everything is compared per game: points, then
goal difference, goals scored, head-to-head (points, goal difference, goals among the tied
clubs), and finally fewer penalty minutes.

Optionally the most recent cups of each club can be weighted (e.g. 50/30/20): every club's own
last cups count, per game, with those weights; a club with fewer cups gets the weights of the
cups it has, scaled up to 100 %. Older cups do not count then.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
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

    @property
    def pim_pg(self):
        return self.per_game(self.pim)


@dataclass
class WeightedRow(AllTimeRow):
    """Totals over the counted cups; per-game values are the weighted mean of each cup's per-game values."""

    parts: list = field(default_factory=list)  # [(weight, cup id, AllTimeRow of that cup)], most recent first

    def _mean(self, attr):
        return sum((w * getattr(row, attr) for w, _cup, row in self.parts), Fraction(0))

    @property
    def pts_pg(self):
        return self._mean("pts_pg")

    @property
    def gf_pg(self):
        return self._mean("gf_pg")

    @property
    def ga_pg(self):
        return self._mean("ga_pg")

    @property
    def gd_pg(self):
        return self._mean("gd_pg")

    @property
    def pim_pg(self):
        return self._mean("pim_pg")

    @property
    def weights(self):
        return [w for w, _cup, _row in self.parts]


def parse_weights(text: str) -> list[Fraction]:
    """'50 30 20' (also with commas, semicolons or %) -> [5/10, 3/10, 2/10]. Raises ValueError."""
    parts = [p for p in re.split(r"[\s;,/%]+", text.strip()) if p]
    if not parts:
        return []
    try:
        values = [Fraction(Decimal(p)) for p in parts]
    except (InvalidOperation, ValueError):
        raise ValueError("not a number") from None
    if len(values) > 30 or any(v < 0 for v in values) or not sum(values) or not values[0]:
        raise ValueError("weights must be zero or positive, the first one above zero")
    total = sum(values)
    return [v / total for v in values]


def _accumulate(rows: dict, games: list[AllTimeGame], by_cup: bool = False) -> None:
    for g in games:
        for club, gf, ga, pim in ((g.home, g.home_goals, g.away_goals, g.home_pim),
                                  (g.away, g.away_goals, g.home_goals, g.away_pim)):
            row = rows.setdefault((club, g.cup) if by_cup else club, AllTimeRow(club=club))
            pts, outcome = points_for(g.system, gf, ga, g.result_type)
            row.cups.add(g.cup)
            row.gp += 1
            row.gf += gf
            row.ga += ga
            row.pts += pts
            row.pim += pim
            setattr(row, outcome, getattr(row, outcome) + 1)


_COUNTS = ("gp", "w", "otw", "t", "otl", "l", "gf", "ga", "pts", "pim")


def _weighted_rows(games: list[AllTimeGame], weights: list[Fraction], cup_order: dict) -> dict:
    per_cup: dict = {}
    _accumulate(per_cup, games, by_cup=True)
    cups_of: dict = {}
    for club, cup in per_cup:
        cups_of.setdefault(club, []).append(cup)
    rows = {}
    for club, cups in cups_of.items():
        recent = sorted(cups, key=lambda c: cup_order.get(c, (c,)), reverse=True)[:len(weights)]
        ws = weights[:len(recent)]
        total = sum(ws)
        row = WeightedRow(club=club)
        for w, cup in zip(ws, recent):
            part = per_cup[(club, cup)]
            if total and w:
                row.parts.append((w / total, cup, part))
                row.cups.add(cup)
                for attr in _COUNTS:
                    setattr(row, attr, getattr(row, attr) + getattr(part, attr))
        if row.parts:
            rows[club] = row
    return rows


def alltime_table(games: list[AllTimeGame], names: dict | None = None, weights: list[Fraction] | None = None,
                  cup_order: dict | None = None) -> list[AllTimeRow]:
    """Ranked rows. With weights, each club's most recent cups (by cup_order: cup -> sort key) are weighted."""
    names = names or {}
    rows: dict = {}
    if weights:
        rows = _weighted_rows(games, weights, cup_order or {})
        # head-to-head only from games in cups that count for both clubs
        games = [g for g in games if g.home in rows and g.away in rows
                 and g.cup in rows[g.home].cups and g.cup in rows[g.away].cups]
    else:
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
                return (m.pts_pg, m.gd_pg, m.gf_pg, -r.pim_pg)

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
