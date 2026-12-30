"""A deliberately simple prediction model.

- Every club gets an Elo-style rating (start 1500) that moves after each game,
  a bit more for clear wins.
- Older cups count less: at the start of every cup each rating moves part of the
  way back to 1500 (line-ups change between cups), so a cup's influence fades
  with every later cup.
- Games of the cup being predicted move ratings much more (higher K), so with
  every game played the current form outweighs the history.
- Expected goals per team follow from the rating difference; goals are drawn from a
  Poisson distribution.
- Remaining group games are simulated many times to estimate where each team finishes.
"""

from __future__ import annotations

import math
import random

from .standings import Result, compute_table

START = 1500.0
K = 32.0
K_CURRENT = 90.0  # games in the cup being predicted
CARRY_OVER = 0.55  # share of a rating's distance from 1500 kept into the next cup
AVG_GOALS = 2.6  # per team and game, roughly the Spital Cup average


def expected_score(r_a: float, r_b: float) -> float:
    return 1.0 / (1.0 + 10 ** ((r_b - r_a) / 400.0))


def update_ratings(ratings: dict, results: list[tuple], current=None, k: float = K) -> dict:
    """results: chronological (club_a, club_b, goals_a, goals_b[, cup]).

    When a new cup starts, all ratings shrink towards START (CARRY_OVER). Games of
    the cup `current` use the larger K_CURRENT; all others use k (default K)."""
    cup = None
    for row in results:
        a, b, ga, gb = row[:4]
        this_cup = row[4] if len(row) > 4 else None
        if this_cup != cup:
            if cup is not None:
                _start_new_cup(ratings)
            cup = this_cup
        step = K_CURRENT if current is not None and this_cup == current else k
        _rate_game(ratings, a, b, ga, gb, step)
    return ratings


def _start_new_cup(ratings: dict) -> None:
    for club in ratings:
        ratings[club] = START + CARRY_OVER * (ratings[club] - START)


def _rate_game(ratings: dict, a, b, ga: int, gb: int, k: float) -> None:
    ra, rb = ratings.get(a, START), ratings.get(b, START)
    exp_a = expected_score(ra, rb)
    actual = 1.0 if ga > gb else 0.0 if ga < gb else 0.5
    margin = math.log(abs(ga - gb) + 1) + 1 if ga != gb else 1.0
    delta = k * margin * (actual - exp_a)
    ratings[a] = ra + delta
    ratings[b] = rb - delta


def rating_history(cups: list[tuple], k: float = K) -> tuple[dict, list[tuple]]:
    """Ratings with the same K for every cup, and how they stood at chosen moments.

    cups: oldest first, (cup, [(club_a, club_b, goals_a, goals_b), …], [(moment, games played by then), …]).
    Returns (ratings now, [(cup, moment, {club: rating}), …]). Cups without a game are left out."""
    ratings: dict = {}
    history = []
    for cup, results, moments in cups:
        if not results:
            continue
        _start_new_cup(ratings)  # no effect in the first cup
        done = 0
        for moment, count in moments:
            for row in results[done:count]:
                _rate_game(ratings, *row, k)
            done = max(done, count)
            history.append((cup, moment, dict(ratings)))
        for row in results[done:]:
            _rate_game(ratings, *row, k)
    return ratings, history


def expected_goals(r_a: float, r_b: float) -> tuple[float, float]:
    diff = (r_a - r_b) / 400.0
    return AVG_GOALS * math.exp(0.6 * diff), AVG_GOALS * math.exp(-0.6 * diff)


def _poisson(lam: float, rng: random.Random) -> int:
    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


def _poisson_pmf(lam: float, k: int) -> float:
    return math.exp(-lam) * lam**k / math.factorial(k)


def win_probability(r_a: float, r_b: float, decided: bool = True) -> tuple[float, float, float]:
    """(P(a wins), P(tie), P(b wins)). With decided=True ties go to OT/SO by rating."""
    la, lb = expected_goals(r_a, r_b)
    pa = pt = pb = 0.0
    for i in range(15):
        for j in range(15):
            p = _poisson_pmf(la, i) * _poisson_pmf(lb, j)
            if i > j:
                pa += p
            elif i < j:
                pb += p
            else:
                pt += p
    if decided:
        e = expected_score(r_a, r_b)
        return pa + pt * e, 0.0, pb + pt * (1 - e)
    return pa, pt, pb


def series_probability(p_game: float, best_of: int) -> float:
    """Probability to win a best-of-N series when each game is won with p_game."""
    need = best_of // 2 + 1
    total = 0.0
    for losses in range(need):
        total += math.comb(need - 1 + losses, losses) * p_game**need * (1 - p_game) ** losses
    return total


def simulate_group(
    teams: list,
    played: list[Result],
    remaining: list[tuple],
    ratings: dict,
    system: str,
    tiebreakers: list[str],
    seeds: dict,
    overtime: bool,
    runs: int = 1500,
    seed: int = 7,
) -> dict:
    """Return {team: [P(rank 1), P(rank 2), ...]} for a group."""
    rng = random.Random(seed)
    counts = {t: [0] * len(teams) for t in teams}
    for _ in range(runs):
        sim = list(played)
        for home, away in remaining:
            rh, ra = ratings.get(home, START), ratings.get(away, START)
            lh, la = expected_goals(rh, ra)
            gh, ga = _poisson(lh, rng), _poisson(la, rng)
            rtype = "reg"
            if gh == ga and overtime:
                if rng.random() < expected_score(rh, ra):
                    gh += 1
                else:
                    ga += 1
                rtype = "ot"
            sim.append(Result(home, away, gh, ga, rtype))
        table = compute_table(teams, sim, system, tiebreakers, seeds,
                              lots={t: rng.random() for t in teams}, toss=True)
        for pos, row in enumerate(table.rows):
            counts[row.team][pos] += 1
    return {t: [c / runs for c in cs] for t, cs in counts.items()}
