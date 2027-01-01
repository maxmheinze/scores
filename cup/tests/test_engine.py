from datetime import datetime

from cup.engine.penalties import Ev, goal_strengths, penalty_minutes
from cup.engine.predict import series_probability, win_probability
from cup.engine.rules import merge_rules
from cup.engine.scheduling import DutyGame, PlannedGame, assign_duties, place_games, round_robin, slot_times
from cup.engine.standings import Result, compute_table, cross_group_order, points_for


# --- points -----------------------------------------------------------------

def test_point_systems():
    assert points_for("3-1-0", 2, 1, "reg") == (3, "w")
    assert points_for("3-1-0", 2, 1, "so") == (3, "otw")
    assert points_for("3-2-1-0", 2, 1, "ot") == (2, "otw")
    assert points_for("3-2-1-0", 1, 2, "so") == (1, "otl")
    assert points_for("2-2-1-0", 2, 1, "so") == (2, "otw")
    assert points_for("2-2-1-0", 1, 2, "ot") == (1, "otl")
    assert points_for("2-1-0", 1, 1, "reg") == (1, "t")


# --- tie-breakers ---------------------------------------------------------------

def test_head_to_head_beats_goal_difference():
    # A and B both 3 points; B has the better goal difference but A beat B.
    results = [Result(1, 2, 1, 0), Result(2, 3, 9, 0), Result(3, 1, 1, 0)]
    t = compute_table([1, 2, 3], results, "3-1-0", ["h2h_points", "gd"])
    # all three on 3 points: h2h among all three is a circle (3 each) -> goal difference
    assert [r.team for r in t.rows] == [2, 1, 3]
    assert t.notes


def test_three_way_tie_restarts_with_remaining_teams():
    # 1,2,3 level on points. Overall GD separates 3 (worst); 1 vs 2 is then decided by
    # their head-to-head game (restart from the first criterion with only 1 and 2).
    results = [
        Result(1, 2, 0, 1),  # 2 beats 1
        Result(2, 3, 0, 1),  # 3 beats 2
        Result(3, 1, 0, 5),  # 1 beats 3 5-0
        Result(1, 4, 0, 0), Result(2, 4, 0, 0), Result(3, 4, 0, 0),
    ]
    t = compute_table([1, 2, 3, 4], results, "3-1-0", ["h2h_points", "h2h_gd", "gd"])
    order = [r.team for r in t.rows]
    # h2h mini table: 1: 3 pts GD +4, 2: 3 pts GD 0, 3: 3 pts GD -4 -> h2h_gd separates all
    assert order[:3] == [1, 2, 3]


def test_restart_uses_only_remaining_teams():
    # 1,2,3 on equal points. h2h_points among all three: 1 has 6, 2 and 3 have 0+... construct:
    # 1 beats 2 and 3; 2 and 3 tie; everyone beats 4 so that 1,2,3 are level overall? No:
    # use a points system where we control totals directly.
    results = [
        Result(1, 2, 1, 0), Result(1, 3, 1, 0),  # 1: 6
        Result(2, 3, 2, 2),  # 2: 1, 3: 1
        Result(2, 4, 1, 0), Result(3, 4, 1, 0), Result(2, 5, 1, 0), Result(3, 5, 9, 0),  # 2: 7, 3: 7
        Result(4, 1, 1, 0),  # 1: 6 ... 4 gets 3
        Result(5, 1, 0, 0),  # 1: 7
    ]
    t = compute_table([1, 2, 3, 4, 5], results, "3-1-0", ["h2h_points", "gd"])
    order = [r.team for r in t.rows]
    assert order[0] == 1  # best h2h among 1,2,3
    assert order[1:3] == [3, 2]  # 2 and 3 level h2h (tie) -> restart -> h2h still level -> GD: 3 better


def test_unresolved_tie_is_shared_or_seed():
    results = [Result(1, 2, 1, 1)]
    t = compute_table([1, 2], results, "3-1-0", ["h2h_points", "gd"])
    assert t.rows[0].rank == t.rows[1].rank == 1 and t.rows[0].shared
    t = compute_table([1, 2], results, "3-1-0", ["h2h_points", "seed"], seeds={1: 2, 2: 1})
    assert [r.team for r in t.rows] == [2, 1]


def test_manual_order():
    results = [Result(1, 2, 1, 1)]
    t = compute_table([1, 2], results, "3-1-0", ["gd"], manual_order=[2, 1])
    assert [r.team for r in t.rows] == [2, 1]


def test_cross_group_ranking_per_game():
    a = compute_table([1, 2, 3, 4], [Result(1, 2, 1, 0), Result(3, 4, 0, 1), Result(1, 3, 1, 0)], "3-1-0")
    b = compute_table([5, 6, 7], [Result(5, 6, 3, 0)], "3-1-0")
    seconds = cross_group_order([a.rows[1], b.rows[1]])
    assert len(seconds) == 2


# --- scheduling -----------------------------------------------------------------

def test_round_robin_counts():
    for n in range(2, 9):
        rounds = round_robin(list(range(n)))
        pairs = [p for r in rounds for p in r]
        assert len(pairs) == n * (n - 1) // 2
        assert len({frozenset(p) for p in pairs}) == len(pairs)
        for r in rounds:
            teams = [t for p in r for t in p]
            assert len(teams) == len(set(teams))
    double = [p for r in round_robin([1, 2, 3], double=True) for p in r]
    assert len(double) == 6 and len(set(double)) == 6


def test_home_balance():
    pairs = [p for r in round_robin(list(range(6))) for p in r]
    homes = [sum(1 for h, _ in pairs if h == t) for t in range(6)]
    assert max(homes) - min(homes) <= 1


def test_place_games_respects_rinks_rest_and_dependencies():
    games = []
    for i, (h, a) in enumerate(p for r in round_robin(["a", "b", "c", "d"]) for p in r):
        games.append(PlannedGame(key=f"A{i}", teams=(h, a), rinks=("R1",)))
    for i, (h, a) in enumerate(p for r in round_robin(["e", "f", "g"], double=True) for p in r):
        games.append(PlannedGame(key=f"B{i}", teams=(h, a), rinks=("R2",)))
    games.append(PlannedGame(key="F", teams=(), depends_on=("A5", "B5")))
    plan = place_games(games, ["R1", "R2"])
    assert not plan.warnings
    by_key = {g.key: g for g in plan.games}
    assert all(by_key[f"A{i}"].rink == "R1" for i in range(6))
    assert by_key["F"].slot > max(by_key["A5"].slot, by_key["B5"].slot)
    seen = set()
    for g in plan.games:
        for t in g.teams:
            assert (g.slot, t) not in seen
            seen.add((g.slot, t))


def test_slot_times_with_break():
    times = slot_times(datetime(2027, 1, 6, 9, 0), 25, 3, {2: 15})
    assert [t.strftime("%H:%M") for t in times] == ["09:00", "09:25", "10:05"]


def test_duties_never_while_playing_and_balanced():
    games = [DutyGame(key=i, slot=i, rink="R1", teams=(p[0], p[1]))
             for i, p in enumerate(p for r in round_robin([1, 2, 3, 4, 5]) for p in r)]
    duties = assign_duties(games, [1, 2, 3, 4, 5])
    for g in games:
        assert duties[g.key] not in g.teams
    counts = [list(duties.values()).count(t) for t in [1, 2, 3, 4, 5]]
    assert max(counts) - min(counts) <= 1


# --- penalties / strength ---------------------------------------------------------

def test_power_play_and_short_handed():
    ev = [
        Ev(1, "penalty", "A", 60, "minor"),
        Ev(2, "goal", "B", 90),  # PP goal, A's penalty ends
        Ev(3, "goal", "B", 100),  # even strength again
        Ev(4, "penalty", "A", 200, "major"),
        Ev(5, "goal", "B", 220),  # PP, major continues
        Ev(6, "goal", "A", 240),  # SH
        Ev(7, "goal", "B", 600),  # major over (200+300)
        Ev(8, "penalty", "B", 700, "personal"),
        Ev(9, "goal", "A", 710),  # personal penalty: even strength
    ]
    s = goal_strengths(ev)
    assert s == {2: "pp", 3: "", 5: "pp", 6: "sh", 7: "", 9: ""}


def test_double_minor():
    ev = [Ev(1, "penalty", "A", 0, "double"), Ev(2, "goal", "B", 30), Ev(3, "goal", "B", 100),
          Ev(4, "goal", "B", 200)]
    s = goal_strengths(ev)
    # goal at 30 ends first half, second half 30..150: goal at 100 is PP too, 200 even
    assert s == {2: "pp", 3: "pp", 4: ""}


def test_untimed_events_ignored_and_pim():
    assert goal_strengths([Ev(1, "goal", "A", None)]) == {}
    assert penalty_minutes("double") == 4 and penalty_minutes("ps") == 0


# --- rules / predictions ---------------------------------------------------------

def test_rule_inheritance():
    r = merge_rules({"period_minutes": 12}, {"overtime": "on"}, {"period_minutes": "8"})
    assert r.period_minutes == 8 and r.overtime is True and r.periods == 2


def test_predictions_are_probabilities():
    pa, pt, pb = win_probability(1600, 1500)
    assert abs(pa + pt + pb - 1) < 1e-6 and pa > pb
    assert series_probability(0.6, 3) > 0.6
    assert abs(series_probability(0.5, 3) - 0.5) < 1e-9


def test_old_cups_fade_and_current_cup_counts_more():
    from cup.engine.predict import START, update_ratings

    history = [("A", "B", 5, 0, 1)] * 4  # A dominated cup 1
    after_one = update_ratings({}, history)
    later = update_ratings({}, history + [("C", "D", 1, 1, 2)] * 3 + [("C", "D", 1, 1, 3)])
    assert START < later["A"] < after_one["A"]  # two cups later the old dominance has faded
    # in the current cup, B beating A twice outweighs the faded history
    now = update_ratings({}, history + [("B", "A", 3, 1, 9)] * 2, current=9)
    assert now["B"] > now["A"]
    slow = update_ratings({}, history + [("B", "A", 3, 1, 9)] * 2)
    assert slow["B"] < now["B"]


def test_running_penalties_for_scoreboard():
    from cup.engine.penalties import Ev, running_penalties

    evs = [Ev(1, "penalty", "A", 60, "minor"), Ev(2, "penalty", "B", 90, "double"), Ev(3, "penalty", "A", 100, "personal")]
    now = running_penalties(evs, 120)
    assert [(p["id"], p["end"]) for p in now] == [(1, 180), (2, 330), (3, 700)]
    # A's minor is over at 180; A scores in power play at 190: B's first 2 min end, the second 2 start
    evs.append(Ev(4, "goal", "A", 190))
    after = {p["id"]: p["end"] for p in running_penalties(evs, 200)}
    assert after == {2: 310, 3: 700}


# --- penalties that wait (4 on 4 without goalie) ---------------------------------------------

from cup.engine.penalties import Ev as _Ev, goal_strengths as _gs, penalty_label, running_penalties as _rp


def _pen(i, team, t, kind="minor"):
    return _Ev(i, "penalty", team, t, kind)


def _goal(i, team, t):
    return _Ev(i, "goal", team, t)


def test_one_at_a_time_second_penalty_waits_and_starts_after_pp_goal():
    events = [_pen(1, "A", 0), _pen(2, "A", 30), _goal(3, "B", 60), _goal(4, "B", 100), _goal(5, "A", 200)]
    run = _rp(events, 30, simultaneous=1)
    assert [(p["id"], p["waiting"]) for p in run] == [(1, False), (2, True)]
    # B's goal ends the first penalty; the waiting one starts at 60 and runs to 180
    run = _rp(events, 90, simultaneous=1)
    assert [(p["id"], p["end"]) for p in run] == [(2, 180)]
    assert _gs(events, simultaneous=1) == {3: "pp", 4: "pp", 5: ""}


def test_two_at_a_time_third_penalty_waits():
    events = [_pen(1, "A", 0), _pen(2, "A", 10), _pen(3, "A", 20)]
    run = _rp(events, 50, simultaneous=2)
    assert [(p["id"], p["waiting"]) for p in run] == [(1, False), (2, False), (3, True)]
    # the first one ends at 120, then the third starts: 120 + 120 = 240
    run = _rp(events, 125, simultaneous=2)
    assert sorted((p["id"], p["end"]) for p in run) == [(2, 130), (3, 240)]
    # with a power-play goal at 50 the third starts at 50
    run = _rp(events + [_goal(4, "B", 50)], 60, simultaneous=2)
    assert sorted((p["id"], p["end"]) for p in run) == [(2, 130), (3, 170)]


def test_waiting_double_minor_keeps_both_halves():
    events = [_pen(1, "A", 0), _pen(2, "A", 10, "double")]
    run = _rp(events, 130, simultaneous=1)
    assert [(p["id"], p["end"]) for p in run] == [(2, 120 + 240)]


def test_personal_penalty_never_waits_or_counts():
    events = [_pen(1, "A", 0), _pen(2, "A", 10, "personal"), _goal(3, "B", 20)]
    run = _rp(events, 15, simultaneous=1)
    assert {p["id"]: p["waiting"] for p in run} == {1: False, 2: False}
    assert _gs(events, simultaneous=1) == {3: "pp"}


def test_penalty_label_uses_tournament_minutes():
    assert penalty_label("minor", 0, minor=1) == "1 min"
    assert penalty_label("double", 1, minor=1) == "1+1 Min."
    assert penalty_label("personal", 0, personal=5) == "5 min personal"


def test_partial_round_robin():
    from collections import Counter

    from cup.engine.scheduling import partial_round_robin

    for n, k in [(11, 6), (12, 5), (36, 8), (8, 4), (6, 3)]:
        rounds = partial_round_robin(list(range(1, n + 1)), k)
        games = [g for rnd in rounds for g in rnd]
        assert len(games) == n * k // 2
        assert set(Counter(t for g in games for t in g).values()) == {k}
        assert len({frozenset(g) for g in games}) == len(games)  # nobody meets twice
        assert all(len({t for g in rnd for t in g}) == 2 * len(rnd) for rnd in rounds)  # once per round
        home = Counter(g[0] for g in games)
        assert max(home.values()) - min(home.values()) <= 1
    # odd × odd: one team plays one game fewer
    games = [g for rnd in partial_round_robin(list(range(11)), 5) for g in rnd]
    assert sorted(Counter(t for g in games for t in g).values()) == [4] + [5] * 10
    # as many games as opponents = full round robin
    assert len([g for rnd in partial_round_robin(list(range(6)), 5) for g in rnd]) == 15


def test_alltime_ranking_per_game_and_head_to_head():
    from cup.engine.alltime import AllTimeGame, alltime_table

    G = AllTimeGame
    games = [
        G(1, 2, 3, 1, "reg", "3-1-0", 1),  # 1 beats 2
        G(2, 3, 2, 0, "reg", "3-1-0", 1),  # 2 beats 3
        G(3, 1, 1, 0, "reg", "3-1-0", 1),  # 3 beats 1 → all 3 pts, 1 game won each
        G(4, 5, 1, 1, "reg", "3-1-0", 2, 2, 0),
    ]
    rows = alltime_table(games)
    order = [r.club for r in rows]
    assert order[:3] == [1, 2, 3]  # equal points per game, so +/- decides
    r1, r2, r3 = rows[:3]
    assert (r1.gd, r2.gd, r3.gd) == (1, 0, -1)
    # 4 and 5 equal in everything incl. head-to-head: fewer PIM decides (5 has none)
    assert order[3:] == [5, 4] and rows[3].rank == 4 and rows[4].rank == 5


def test_alltime_weighted_recent_cups():
    from fractions import Fraction as F

    import pytest as _pytest

    from cup.engine.alltime import AllTimeGame as G, alltime_table, parse_weights

    assert parse_weights("50 30 20") == [F(1, 2), F(3, 10), F(1, 5)]
    assert parse_weights("5, 3;2%") == [F(1, 2), F(3, 10), F(1, 5)]
    assert parse_weights("  ") == []
    for bad in ("abc", "0 1", "-1 2"):
        with _pytest.raises(ValueError):
            parse_weights(bad)
    # club 1 in cups 10 (old), 20, 30 (newest); club 2 only in cups 20 and 30; club 9 is the opponent
    games = [
        G(1, 9, 5, 0, "reg", "3-1-0", 10),   # old cup: 3 pts, ignored with 2 weights
        G(1, 9, 0, 1, "reg", "3-1-0", 20),   # 0 pts
        G(1, 9, 1, 0, "reg", "3-1-0", 30),   # 3 pts
        G(2, 9, 1, 0, "reg", "3-1-0", 20),   # 3 pts
        G(2, 9, 0, 0, "reg", "3-1-0", 30),   # 1 pt
    ]
    order = {10: (1,), 20: (2,), 30: (3,)}
    rows = {r.club: r for r in alltime_table(games, weights=[F(3, 4), F(1, 4)], cup_order=order)}
    assert rows[1].pts_pg == F(3, 4) * 3 + F(1, 4) * 0
    assert rows[2].pts_pg == F(3, 4) * 1 + F(1, 4) * 3
    assert rows[1].cups == {20, 30} and rows[1].gp == 2  # totals over the counted cups only
    # three weights, club 2 has only two cups: 50/30 scaled up to 62.5/37.5
    rows = {r.club: r for r in alltime_table(games, weights=parse_weights("50 30 20"), cup_order=order)}
    assert rows[2].weights == [F(5, 8), F(3, 8)]
    assert rows[1].pts_pg == F(1, 2) * 3 + F(3, 10) * 0 + F(1, 5) * 3
    # club 9's most recent cup is 30, where it played twice
    assert rows[9].parts[0][1] == 30


def test_series_columns_keep_tile_order_when_home_and_away_swap():
    from types import SimpleNamespace as N

    from cup.views.public import _series_columns

    a, b = object(), object()

    def card(home, hs, away, as_, final=True):
        return N(is_final=final, is_live=False, home=N(team=home, score=hs, winner=final and hs > as_),
                 away=N(team=away, score=as_, winner=final and as_ > hs), game=N(pk=1, start=None))

    cols = _series_columns([card(a, 3, b, 1), card(b, 4, a, 2), card(a, None, b, None, final=False)], a)
    assert [(c["top"], c["bottom"]) for c in cols] == [(3, 1), (2, 4), (None, None)]
    assert cols[0]["top_won"] and cols[1]["bottom_won"] and not cols[2]["played"]


def test_balanced_partial_round_robin_by_seeds_and_pots():
    from collections import Counter

    from cup.engine.scheduling import balanced_partial_round_robin

    for n, k in [(11, 6), (12, 5), (10, 4), (11, 5), (16, 6)]:
        rounds = balanced_partial_round_robin(list(range(n)), k)
        games = [g for rnd in rounds for g in rnd]
        assert len(games) == n * k // 2
        assert len({frozenset(g) for g in games}) == len(games)
        assert all(len({t for g in rnd for t in g}) == 2 * len(rnd) for rnd in rounds)
        played = Counter(t for g in games for t in g)
        assert max(played.values()) == k and min(played.values()) >= k - 1
        home, away = Counter(g[0] for g in games), Counter(g[1] for g in games)
        assert all(abs(home[t] - away[t]) <= 1 for t in range(n))
        opp = {t: [b if a == t else a for a, b in games if t in (a, b)] for t in range(n)}
        avg = [sum(opp[t]) / len(opp[t]) for t in range(n)]
        assert max(avg) - min(avg) <= 1.0, (n, k, avg)  # the circle alone gives up to 3 seeds apart
    # same draw number = same games; another number = another draw
    a = balanced_partial_round_robin(list(range(12)), 5, draw=1)
    assert a == balanced_partial_round_robin(list(range(12)), 5, draw=1)
    assert a != balanced_partial_round_robin(list(range(12)), 5, draw=2)
    # pots 4-4-4, 6 games: everyone meets two teams of every pot
    pots = {t: 1 + t // 4 for t in range(12)}
    games = [g for rnd in balanced_partial_round_robin(list(range(12)), 6, pots=pots, draw=3) for g in rnd]
    for t in range(12):
        mix = Counter(pots[b if a == t else a] for a, b in games if t in (a, b))
        assert mix == {1: 2, 2: 2, 3: 2}, (t, mix)


def test_strength_of_schedule_criteria():
    from cup.engine.standings import Fraction

    # 1, 2 and 3 have 3 points; 1 played the 3-point team 3, 3 played 1 and 4, 2 only 4
    results = [Result(1, 3, 1, 0), Result(2, 4, 1, 0), Result(3, 4, 5, 0)]
    t = compute_table([1, 2, 3, 4], results, "3-1-0", ["opp_pts"])
    assert [r.team for r in t.rows] == [1, 3, 2, 4] and not any(r.shared for r in t.rows)
    assert t.row_for(3).opp_pts == Fraction(3, 2)
    assert t.row_for(1).opp_pts == Fraction(3) and t.row_for(2).opp_pts == 0
    t = compute_table([1, 2, 3, 4], results, "3-1-0", ["opp_gd"])
    assert t.row_for(1).opp_gd == 4 and t.row_for(2).opp_gd == -6
    t = compute_table([1, 2, 3, 4], results, "3-1-0", ["opp_gf"])
    assert t.row_for(1).opp_gf == 5 and t.row_for(2).opp_gf == 0


def test_coin_toss_only_once_the_group_is_over():
    from cup.engine.standings import coin_lots

    results = [Result(1, 2, 0, 0)]
    lots = coin_lots("secret", [1, 2])
    open_ = compute_table([1, 2], results, "3-1-0", ["gd", "seed"], lots=lots)
    assert all(r.shared and not r.coin for r in open_.rows) and {r.rank for r in open_.rows} == {1}
    done = compute_table([1, 2], results, "3-1-0", ["gd", "seed"], lots=lots, toss=True)
    assert [r.rank for r in done.rows] == [1, 2] and all(r.coin and not r.shared for r in done.rows)
    assert done.rows[0].team == max(lots, key=lots.get)
    assert "coin toss" in done.notes[-1]
    # unique seeds settle it first: no coin
    seeded = compute_table([1, 2], results, "3-1-0", ["gd", "seed"], seeds={1: 2, 2: 1}, lots=lots, toss=True)
    assert seeded.rows[0].team == 2 and not any(r.coin for r in seeded.rows)
    assert coin_lots("secret", [1, 2]) == lots  # fixed, never changes once shown


def test_rating_history_matches_ratings_and_stops_at_the_moments():
    import pytest

    from cup.engine.predict import CARRY_OVER, START, rating_history, update_ratings

    one = [("a", "b", 3, 1), ("b", "c", 2, 2), ("a", "c", 0, 1)]
    two = [("a", "c", 4, 0)]
    ratings, history = rating_history([(1, one, [("half", 2), ("end", 3)]), (2, two, [("end", 1)]), (3, [], [])], k=50)
    flat = [(*r, 1) for r in one] + [(*r, 2) for r in two]
    assert ratings == pytest.approx(update_ratings({}, flat, k=50))
    assert [(cup, m) for cup, m, _ in history] == [(1, "half"), (1, "end"), (2, "end")]
    assert history[0][2] == pytest.approx(update_ratings({}, flat[:2], k=50))
    # b skipped the second cup: only the way back towards the start value
    assert ratings["b"] == pytest.approx(START + CARRY_OVER * (history[1][2]["b"] - START))


def test_goal_and_penalty_in_the_same_second_count_in_the_order_entered():
    # goal first, then a penalty for the team that conceded: no power play, the penalty is served in full
    events = [_goal(1, "B", 60), _pen(2, "A", 60), _goal(3, "B", 90)]
    assert [(p["id"], p["end"]) for p in _rp(events, 60)] == [(2, 180)]
    assert _gs(events) == {1: "", 3: "pp"}
    # delayed penalty first, then the goal: cancelled at once, no power play
    events = [_pen(1, "A", 60), _goal(2, "B", 60), _goal(3, "B", 90)]
    assert _rp(events, 60) == [] and _gs(events) == {2: "", 3: ""}
    # of a 2+2 the goal cancels the first half; 5 minutes are served in full
    assert [p["end"] for p in _rp([_pen(1, "A", 60, "double"), _goal(2, "B", 60)], 60)] == [180]
    assert [p["end"] for p in _rp([_pen(1, "A", 60, "major"), _goal(2, "B", 60)], 60)] == [360]
    # the penalised team's own goal changes nothing
    events = [_pen(1, "A", 60), _goal(2, "A", 60)]
    assert [p["end"] for p in _rp(events, 60)] == [180] and _gs(events) == {2: ""}
    # already in power play: it stays a power-play goal and ends the running penalty, not the new one
    events = [_pen(1, "A", 0), _pen(2, "A", 60), _goal(3, "B", 60)]
    assert [(p["id"], p["end"]) for p in _rp(events, 60)] == [(2, 180)] and _gs(events) == {3: "pp"}
