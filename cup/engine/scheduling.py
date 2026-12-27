"""Round-robin pairings, placing games on rinks and times, and duty assignment."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from django.utils.translation import gettext as _


def round_robin(teams: list, double: bool = False) -> list[list[tuple]]:
    """Circle method. Returns rounds; each round is a list of (home, away) pairs.

    Home/away alternate so every team gets a fair share of home games. In a double
    round robin the second half repeats the first with home and away swapped.
    """
    players = list(teams)
    if len(players) < 2:
        return []
    if len(players) % 2:
        players.append(None)  # bye
    n = len(players)
    rounds = []
    for r in range(n - 1):
        pairs = []
        for i in range(n // 2):
            a, b = players[i], players[n - 1 - i]
            if a is None or b is None:
                continue
            # Alternate the fixed team's home games and mirror the others per round.
            if (i == 0 and r % 2) or (i > 0 and (r + i) % 2):
                a, b = b, a
            pairs.append((a, b))
        rounds.append(pairs)
        players = [players[0]] + [players[-1]] + players[1:-1]
    rounds = _balance_home(rounds)
    if double:
        rounds += [[(b, a) for a, b in rnd] for rnd in rounds]
    return rounds


def _balance_home(rounds: list[list[tuple]]) -> list[list[tuple]]:
    """Give the home side to the team with fewer home games so far."""
    home: dict = {}
    balanced = []
    for rnd in rounds:
        new = []
        for a, b in rnd:
            if home.get(b, 0) < home.get(a, 0):
                a, b = b, a
            home[a] = home.get(a, 0) + 1
            new.append((a, b))
        balanced.append(new)
    return balanced


@dataclass
class PlannedGame:
    key: object  # caller's identifier
    teams: tuple  # team identifiers involved (for rest / clash checks); may be empty
    group: object = None
    rinks: tuple | None = None  # allowed rinks, None = any
    round: int = 0
    earliest: int = 0  # earliest slot index (e.g. playoffs after the group stage)
    depends_on: tuple = ()  # keys of games that must be finished before this one starts
    slot: int | None = None
    rink: object = None


@dataclass
class Plan:
    games: list[PlannedGame]
    warnings: list[str] = field(default_factory=list)


def place_games(games: list[PlannedGame], rinks: list, start_slot: int = 0, rest_slots: int = 1) -> Plan:
    """Greedy placement into (slot, rink) cells.

    At every slot each rink takes the best waiting game: allowed on this rink, all
    dependencies finished in an earlier slot, no team playing elsewhere in this slot,
    preferring teams that did not play in the previous slot(s), then the lowest round.
    """
    waiting = list(games)
    last_played: dict = {}
    finished_at: dict = {}
    warnings: list[str] = []
    slot = start_slot
    guard = start_slot + len(games) * 4 + 50
    while waiting and slot < guard:
        busy: set = set()
        placed_any = False
        for rink in rinks:
            candidates = []
            for g in waiting:
                if g.rinks is not None and rink not in g.rinks:
                    continue
                if g.earliest > slot:
                    continue
                if any(dep not in finished_at or finished_at[dep] >= slot for dep in g.depends_on):
                    continue
                if any(t in busy for t in g.teams):
                    continue
                rested = all(slot - last_played.get(t, -99) > rest_slots for t in g.teams)
                tired = sum(1 for t in g.teams if slot - last_played.get(t, -99) <= 1)
                candidates.append((not rested, tired, g.round, waiting.index(g), g))
            if not candidates:
                continue
            candidates.sort(key=lambda c: c[:4])
            g = candidates[0][4]
            g.slot, g.rink = slot, rink
            waiting.remove(g)
            busy.update(g.teams)
            finished_at[g.key] = slot
            for t in g.teams:
                last_played[t] = slot
            placed_any = True
        if not placed_any and waiting and all(g.earliest <= slot for g in waiting):
            # Nothing fits although nothing is waiting for time: dependencies or rinks block.
            pass
        slot += 1
    for g in waiting:
        warnings.append(_("Could not place game %(key)s") % {"key": g.key})
    return Plan(games=games, warnings=warnings)


def slot_times(start: datetime, slot_minutes: int, count: int, breaks: dict[int, int] | None = None) -> list[datetime]:
    """Start time of each slot. breaks maps a slot index to extra minutes before it."""
    breaks = breaks or {}
    times, t = [], start
    for i in range(count):
        t = t + timedelta(minutes=breaks.get(i, 0))
        times.append(t)
        t = t + timedelta(minutes=slot_minutes)
    return times


@dataclass
class DutyGame:
    key: object
    slot: int
    rink: object
    teams: tuple
    group: object = None
    duty: object = None  # pre-set duty team (kept)


def assign_duties(games: list[DutyGame], candidates: list, group_of: dict | None = None) -> dict:
    """Pick a match-secretariat team for every game without one.

    Rules: never a team that plays in the same slot. Preferences, in order: fewest
    duties so far, a team that plays right before or after on the same rink (it is
    already there), a team from the same group, no duty in the previous slot.
    """
    group_of = group_of or {}
    count = {c: 0 for c in candidates}
    playing: dict[int, set] = {}
    on_rink: dict[tuple, set] = {}
    for g in games:
        playing.setdefault(g.slot, set()).update(g.teams)
        on_rink.setdefault((g.slot, g.rink), set()).update(g.teams)
        if g.duty in count:
            count[g.duty] += 1
    duty_slot: dict = {}
    result = {}
    for g in sorted(games, key=lambda x: (x.slot, str(x.rink))):
        if g.duty is not None:
            result[g.key] = g.duty
            duty_slot.setdefault(g.duty, set()).add(g.slot)
            continue
        busy = playing.get(g.slot, set()) | {t for t, s in duty_slot.items() if g.slot in s}
        options = [c for c in candidates if c not in busy]
        if not options:
            result[g.key] = None
            continue
        nearby = on_rink.get((g.slot - 1, g.rink), set())  # just played here: already at the rink
        plays_next = playing.get(g.slot + 1, set())

        def score(c):
            return (
                1 if c in plays_next else 0,  # no duty right before an own game, where possible
                count[c],
                0 if c in nearby else 1,
                0 if g.group is not None and group_of.get(c) == g.group else 1,
                1 if (g.slot - 1) in duty_slot.get(c, set()) else 0,
                str(c),
            )

        choice = min(options, key=score)
        result[g.key] = choice
        count[choice] += 1
        duty_slot.setdefault(choice, set()).add(g.slot)
    _rebalance(games, result, count, playing, duty_slot)
    return result


def _rebalance(games, result, count, playing, duty_slot) -> None:
    """Move duties from the busiest to the least busy teams where that is allowed."""
    fixed = {g.key for g in games if g.duty is not None}
    for _ in range(len(games) * 2):
        moved = False
        for g in games:
            current = result.get(g.key)
            if g.key in fixed or current is None:
                continue
            for c in sorted(count, key=lambda c: count[c]):
                if count[c] + 1 >= count[current]:
                    break
                if c in playing.get(g.slot, set()) or g.slot in duty_slot.get(c, set()):
                    continue
                if c in playing.get(g.slot + 1, set()) and current not in playing.get(g.slot + 1, set()):
                    continue  # don't trade a good duty for one right before an own game
                result[g.key] = c
                count[current] -= 1
                count[c] += 1
                duty_slot[current].discard(g.slot)
                duty_slot.setdefault(c, set()).add(g.slot)
                moved = True
                break
        if not moved:
            return


def partial_round_robin(teams: list, games_per_team: int) -> list[list[tuple]]:
    """Everyone plays `games_per_team` games instead of everyone (like the new Champions League).

    `teams` must be in seed order (strongest first). Teams sit on a circle in seed order and
    play the teams at a few fixed distances, spread from near to far (e.g. 1, 3 and 5 places
    away for 11 teams and 6 games). Every team gets the same mix: some similar, some stronger
    and some weaker opponents. If teams × games is odd, one team plays one game fewer.
    Returns rounds like round_robin (each team at most once per round)."""
    players = list(teams)
    n = len(players)
    k = max(0, min(games_per_team, n - 1))
    if n < 2 or k == 0:
        return []
    if k == n - 1:
        return round_robin(players)
    m = (n - 1) // 2  # distances 1..m give two opponents each
    half = k // 2
    distances = sorted({min(m, int(j * m / half + m / (2 * half)) + 1) for j in range(half)}) if half else []
    i = 1
    while len(distances) < half:  # (rounding collision, only for tiny groups)
        if i not in distances:
            distances.append(i)
        i += 1
    edges = []
    for d in distances:
        for a in range(n):
            edges.append((a, (a + d) % n))
    if k % 2:
        if n % 2 == 0:  # the team straight across the circle
            edges += [(a, a + n // 2) for a in range(n // 2)]
        else:  # odd × odd: pair up as many as possible, one team misses a game
            used = {frozenset(e) for e in edges}
            free = set(range(n))
            for d in range(m, 0, -1):
                for a in range(n):
                    b = (a + d) % n
                    if a in free and b in free and frozenset((a, b)) not in used:
                        edges.append((a, b))
                        free -= {a, b}
    # Along every distance each team is home once and away once; the extra game alternates.
    regular = len(distances) * n
    edges = edges[:regular] + [(a, b) if i % 2 == 0 else (b, a) for i, (a, b) in enumerate(edges[regular:])]
    rounds = _split_rounds(edges)
    return [[(players[a], players[b]) for a, b in rnd] for rnd in rounds]


def _split_rounds(edges: list[tuple]) -> list[list[tuple]]:
    """Split games into as few rounds as we can find (nobody twice in a round). Greedy, tried
    with a few deterministic shuffles; the fewest rounds win."""
    import random

    degree_all: dict = {}
    for a, b in edges:
        degree_all[a] = degree_all.get(a, 0) + 1
        degree_all[b] = degree_all.get(b, 0) + 1
    if not edges:
        return []
    per_round = max(1, len(degree_all) // 2)
    lower = max(max(degree_all.values()), -(-len(edges) // per_round))  # can't do better than this
    best = None
    for attempt in range(400):
        if best is not None and len(best) <= lower:
            break
        rng = random.Random(attempt)
        left = list(edges)
        rounds = []
        while left:
            degree: dict = {}
            for a, b in left:
                degree[a] = degree.get(a, 0) + 1
                degree[b] = degree.get(b, 0) + 1
            order = sorted(left, key=lambda e: (-(degree[e[0]] + degree[e[1]]), rng.random()))
            busy, rnd = set(), []
            for a, b in order:
                if a not in busy and b not in busy:
                    rnd.append((a, b))
                    busy |= {a, b}
            for e in rnd:
                left.remove(e)
            rounds.append(rnd)
        if best is None or len(rounds) < len(best):
            best = rounds
    return best


def balanced_partial_round_robin(teams: list, games_per_team: int, strength: dict | None = None,
                                 pots: dict | None = None, draw: int = 0) -> list[list[tuple]]:
    """Partial round robin where every team gets an equally hard set of opponents.

    `teams` in seed order (strongest first). By seeds (no `pots`): every team's opponents have
    about the same average strength (`strength`: lower = stronger, default the seed order). By
    pots: every team meets the same mix of pots, as far as the numbers allow (like the
    Champions League). `draw` picks one of the many equally fair match-ups, so a new number is a
    new draw while the same number always gives the same games. Returns rounds like round_robin."""
    import math
    import random

    players = list(teams)
    n = len(players)
    base = partial_round_robin(players, games_per_team)
    if n < 4 or not base or games_per_team >= n - 1:
        return base
    index = {p: i for i, p in enumerate(players)}
    strength = strength or {}
    s = [float(strength.get(p, i)) for i, p in enumerate(players)]
    mean = sum(s) / n
    adj = [set() for _ in range(n)]
    edges = []
    for rnd in base:
        for a, b in rnd:
            i, j = index[a], index[b]
            adj[i].add(j)
            adj[j].add(i)
            edges.append((i, j))

    if pots:
        pot = [pots.get(p) for p in players]
        missing = max([x for x in pot if x is not None], default=0) + 1
        pot = [missing if x is None else x for x in pot]
        sizes: dict = {}
        for x in pot:
            sizes[x] = sizes.get(x, 0) + 1

        def cost(i):
            deg = len(adj[i])
            have: dict = {}
            for j in adj[i]:
                have[pot[j]] = have.get(pot[j], 0) + 1
            return sum((have.get(x, 0) - deg * (size - (pot[i] == x)) / (n - 1)) ** 2 for x, size in sizes.items())
    else:
        def cost(i):
            return (sum(s[j] for j in adj[i]) / len(adj[i]) - mean) ** 2 if adj[i] else 0.0

    rng = random.Random(draw)
    costs = [cost(i) for i in range(n)]
    total = sum(costs)
    best_total, best_edges = total, list(edges)
    steps = 4000 + 400 * len(edges)
    for step in range(steps):
        temp = 0.5 * (1 - step / steps) ** 2 + 1e-9
        x, y = rng.randrange(len(edges)), rng.randrange(len(edges))
        (a, b), (c, d) = edges[x], edges[y]
        if len({a, b, c, d}) < 4:
            continue
        if rng.random() < 0.5:
            c, d = d, c
        if c in adj[a] or d in adj[b]:
            continue  # (a, c) and (b, d) must be new pairs
        for u, v in ((a, b), (c, d)):
            adj[u].discard(v)
            adj[v].discard(u)
        for u, v in ((a, c), (b, d)):
            adj[u].add(v)
            adj[v].add(u)
        touched = (a, b, c, d)
        new = {i: cost(i) for i in touched}
        delta = sum(new.values()) - sum(costs[i] for i in touched)
        if delta <= 0 or rng.random() < math.exp(-delta / temp):
            for i in touched:
                costs[i] = new[i]
            total += delta
            edges[x], edges[y] = (a, c), (b, d)
            if total <= best_total + 1e-9:  # ties too: the walk keeps moving among the fairest draws
                best_total, best_edges = min(total, best_total), list(edges)
        else:  # undo
            for u, v in ((a, c), (b, d)):
                adj[u].discard(v)
                adj[v].discard(u)
            for u, v in ((a, b), (c, d)):
                adj[u].add(v)
                adj[v].add(u)
    rounds = _split_rounds(_balanced_home_away(n, best_edges))
    return [[(players[a], players[b]) for a, b in rnd] for rnd in rounds]


def _balanced_home_away(n: int, edges: list[tuple]) -> list[tuple]:
    """Orient the games so everyone is home about as often as away (at most one apart):
    walk an Euler circuit, with a helper node joined to every team with an odd number of games."""
    helper = n
    adj: dict = {i: [] for i in range(n + 1)}
    all_edges = list(edges)
    degree = [0] * n
    for a, b in edges:
        degree[a] += 1
        degree[b] += 1
    for i in range(n):
        if degree[i] % 2:
            all_edges.append((i, helper))
    for k, (a, b) in enumerate(all_edges):
        adj[a].append((b, k))
        adj[b].append((a, k))
    used = [False] * len(all_edges)
    oriented = {}
    for start in range(n + 1):
        stack = [(start, None)]
        while stack:
            v, via = stack[-1]
            while adj[v] and used[adj[v][-1][1]]:
                adj[v].pop()
            if adj[v]:
                w, k = adj[v].pop()
                used[k] = True
                oriented[k] = (v, w)
                stack.append((w, k))
            else:
                stack.pop()
    return [oriented[k] for k in range(len(edges))]
