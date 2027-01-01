"""Cups with statistics per game, only totals or none; penalty shot goals; format of a game."""

import json
from datetime import timedelta
from uuid import uuid4

import pytest
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone, translation

from cup.models import Game, GameEvent, Person, TeamPlayer, Tournament, User
from cup.services.demo import create_demo
from cup.services.gamelog import game_log
from cup.services.present import format_summary, player_stats
from cup.services.printouts import events_csv
from cup.views.people import merge_people


@pytest.fixture
def demo(db):
    return create_demo(date=timezone.localdate())


@pytest.fixture
def admin(db):
    return User.objects.create_user(email="admin@example.invalid", password="x-pass-123", is_staff=True)


def _act(client, game, **data):
    return client.post(reverse("secretariat_action", args=[game.pk]), json.dumps(data),
                       content_type="application/json")


def _game(t):
    return Game.objects.filter(tournament=t, group__isnull=False).exclude(home_team=None).first()


def _played(client, t):
    """A finished 1:0; returns (game, the entry of the scorer)."""
    game = _game(t)
    entry = game.home_team.players.first()
    _act(client, game, action="start")
    _act(client, game, action="goal", uuid=str(uuid4()), team=game.home_team_id, player=entry.person_id, seconds=60)
    assert _act(client, game, action="end_game").status_code == 200
    game.refresh_from_db()
    return game, entry


def _mode(t, mode):
    Tournament.objects.filter(pk=t.pk).update(stats_mode=mode)
    t.refresh_from_db()


def _row(client, person, t):
    r = client.get(reverse("player", args=[person.pk]))
    return next(x for x in r.context["rows"] if x["t"] == t), r


def test_cup_without_statistics_shows_dashes(client, demo, admin):
    client.force_login(admin)
    game, entry = _played(client, demo)
    row, r = _row(client, entry.person, demo)
    assert (row["goals"], row["assists"], row["points"]) == (1, 0, 1) and not r.context["total"]["untracked"]
    _mode(demo, "none")
    row, r = _row(client, entry.person, demo)
    assert row["goals"] is row["assists"] is row["points"] is row["pim"] is row["ppg"] is None
    assert row["gp"] == 1 and r.context["total"]["gp"] == 1 and r.context["total"]["gp_stats"] == 0
    assert r.context["total"]["goals"] is None
    assert client.get(reverse("stats", args=[demo.slug])).context["lines"] == []
    r = client.get(reverse("team", args=[game.home_team_id]))
    assert all(line.goals is None for _tp, line in r.context["players"])
    assert player_stats(Q(club=game.home_team.club)) == []


def test_games_with_statistics_are_counted_separately(client, demo, admin):
    client.force_login(admin)
    _game_, entry = _played(client, demo)
    demo.name = "Old Cup"
    demo.save()
    _mode(demo, "none")
    newer = create_demo(date=demo.date + timedelta(days=30))
    game = _game(newer)
    TeamPlayer.objects.get_or_create(team=game.home_team, person=entry.person)
    _played(client, newer)
    r = client.get(reverse("player", args=[entry.person.pk]))
    total = r.context["total"]
    assert (total["gp"], total["gp_stats"], total["untracked"]) == (2, 1, True)


def test_totals_are_entered_and_shown(client, demo, admin):
    client.force_login(admin)
    game, scorer = _played(client, demo)
    url = reverse("manage_totals", args=[demo.slug])
    assert client.get(url).status_code == 302  # only for cups with totals
    _mode(demo, "totals")
    row, _r = _row(client, scorer.person, demo)
    assert row["goals"] is None and not row["tracked"]  # nothing entered yet
    assert client.get(url).status_code == 200
    a, b = game.away_team.players.all()[:2]
    assert client.post(url, {f"goals_{a.pk}": "7", f"assists_{a.pk}": "2", f"goals_{b.pk}": ""}).status_code == 302
    r = client.get(reverse("stats", args=[demo.slug]))
    assert [(x.person, x.goals, x.assists, x.points, x.pim) for x in r.context["lines"]] == [(a.person, 7, 2, 9, None)]
    row, r = _row(client, a.person, demo)
    assert (row["goals"], row["assists"], row["points"], row["pim"], row["ppg"]) == (7, 2, 9, None, None)
    assert r.context["total"]["gp_stats"] == r.context["total"]["gp"] == 1
    row, _r = _row(client, b.person, demo)
    assert (row["goals"], row["assists"], row["pim"]) == (0, 0, None)  # the games' events don't count
    row, _r = _row(client, scorer.person, demo)
    assert row["goals"] == 0
    # wrong input keeps the old value, clearing empties it
    client.post(url, {f"goals_{a.pk}": "x"})
    a.refresh_from_db()
    assert (a.total_goals, a.total_assists) == (7, 2)
    client.post(url, {f"goals_{a.pk}": ""})
    a.refresh_from_db()
    assert a.total_goals is None


def test_totals_are_for_admins_and_survive_merging_and_removing(client, demo, admin):
    _mode(demo, "totals")
    team = demo.teams.first()
    a, b = team.players.all()[:2]
    url = reverse("manage_totals", args=[demo.slug])
    client.force_login(User.objects.create_user(email="p@example.invalid", password="x-pass-123"))
    assert client.post(url, {f"goals_{a.pk}": "7"}).status_code == 403
    TeamPlayer.objects.filter(pk=a.pk).update(total_goals=3)
    TeamPlayer.objects.filter(pk=b.pk).update(total_goals=2, total_pim=4)
    client.force_login(admin)
    client.post(reverse("team_players", args=[team.pk]), {"action": "remove", "entry": a.pk})
    assert TeamPlayer.objects.filter(pk=a.pk).exists()
    merge_people(a.person, b.person)
    a.refresh_from_db()
    assert (a.total_goals, a.total_assists, a.total_pim) == (5, None, 4)


def test_unknown_goals_are_hidden_without_statistics(client, demo, admin):
    client.force_login(admin)
    game, _entry = _played(client, demo)
    GameEvent.objects.filter(game=game).update(player=None, seconds=None)
    url = reverse("game", args=[game.pk])
    assert client.get(url).context["events"]
    _mode(demo, "none")
    r = client.get(url)
    assert not r.context["events"]


def test_penalty_shot_goal(client, demo, admin):
    client.force_login(admin)
    game = _game(demo)
    a, b = game.home_team.players.all()[:2]
    _act(client, game, action="start")
    r = _act(client, game, action="goal", uuid="shot-1", team=game.home_team_id, player=a.person_id,
             assist=b.person_id, seconds=30, penalty_shot=True)
    assert r.json()["state"]["events"][0]["penalty_shot"] is True
    goal = GameEvent.objects.get(uuid="shot-1")
    assert goal.penalty_shot and goal.assist is None and goal.assist_state == "none"
    _act(client, game, action="goal", uuid="normal", team=game.home_team_id, player=a.person_id, seconds=40)
    assert not GameEvent.objects.get(uuid="normal").penalty_shot
    with translation.override("en"):
        assert "Penalty shot" in " ".join(x.text for x in game_log(game))
    assert client.get(reverse("game", args=[game.pk])).content.decode().count('<span class="tag">Penalty') == 1
    client.post(reverse("manage_game", args=[game.pk]), {
        "action": "add_event", "kind": "goal", "team": game.home_team_id, "player": a.person_id, "phase": "reg",
        "assist": b.person_id, "penalty_shot": "1"})
    manual = GameEvent.objects.get(source="manual")
    assert manual.penalty_shot and manual.assist is None


def test_own_goal(client, demo, admin):
    client.force_login(admin)
    game = _game(demo)
    a, b = game.home_team.players.all()[:2]
    url = reverse("game", args=[game.pk])
    _act(client, game, action="start")
    # counts for the team that gets it, without scorer or assist, whatever else is sent
    r = _act(client, game, action="goal", uuid="own-1", team=game.home_team_id, player=a.person_id,
             assist=b.person_id, seconds=30, penalty_shot=True, own_goal=True)
    state = r.json()["state"]
    assert state["events"][0]["own_goal"] is True and state["score"] == [1, 0]
    goal = GameEvent.objects.get(uuid="own-1")
    assert goal.own_goal and not goal.penalty_shot and goal.player is None and goal.assist is None
    assert goal.assist_state == "none"
    with translation.override("en"):
        assert "Own goal" in " ".join(x.text for x in game_log(game))
        assert "Own goal" in events_csv(demo).decode("utf-8-sig")
    html = client.get(url).content.decode()
    assert "Own goal" in html and "Unknown" not in html
    assert not any(line.goals for line in player_stats(Q(tournament=demo), demo.effective_rules))
    # by hand on the edit page
    client.post(reverse("manage_game", args=[game.pk]), {
        "action": "add_event", "kind": "goal", "team": game.away_team_id, "player": a.person_id, "phase": "reg",
        "own_goal": "1"})
    manual = GameEvent.objects.get(source="manual")
    assert manual.own_goal and manual.player is None and manual.team_id == game.away_team_id
    game.refresh_from_db()
    assert (game.home_score, game.away_score) == (1, 1)


def test_events_are_listed_in_playing_order(client, demo, admin):
    client.force_login(admin)
    game = _game(demo)
    for uuid, phase, seconds in (("so", "so", None), ("ot", "ot", 1210), ("ot-open", "ot", None), ("late", "reg", 400),
                                 ("open", "reg", None), ("early", "reg", 20)):
        GameEvent.objects.create(uuid=uuid, game=game, team=game.home_team, kind="goal", phase=phase, seconds=seconds)
    right = ["early", "late", "open", "ot", "ot-open", "so"]
    assert [e.uuid for e in client.get(reverse("game", args=[game.pk])).context["events"]] == right
    assert [e.uuid for e in client.get(reverse("manage_game", args=[game.pk])).context["events"]] == right
    state = client.get(reverse("secretariat_state", args=[game.pk])).json()
    assert [e["uuid"] for e in state["events"]] == right
    demo.language = "en"
    demo.save()
    phases = [row.split(";")[1] for row in events_csv(demo).decode("utf-8-sig").splitlines()[1:]]
    assert phases == ["Regulation"] * 3 + ["Overtime"] * 2 + ["Shootout"]


def test_new_penalty_length_updates_power_play_goals(client, demo, admin):
    client.force_login(admin)
    game = _game(demo)
    demo.rules = {**demo.rules, "minor_minutes": 2}
    demo.save()
    _act(client, game, action="start")
    _act(client, game, action="penalty", uuid="pen", team=game.home_team_id, seconds=90, penalty_type="minor")
    _act(client, game, action="goal", uuid="late", team=game.home_team_id, seconds=190)
    strength = lambda: GameEvent.objects.get(uuid="late").strength  # noqa: E731
    assert strength() == "sh"
    html = client.get(reverse("manage_basics", args=[demo.slug]))
    forms = (html.context["form"], html.context["rules_form"])
    data = {f.html_name: f.value() for form in forms for f in form if f.value() is not None and f.value() is not False}
    data.update({f"tb{i}": key for i, key in enumerate(demo.tiebreakers)})
    url = reverse("manage_basics", args=[demo.slug])
    before = list(Game.objects.values_list("pk", "home_score", "away_score", "status"))
    r = client.post(url, {**data, "rule_minor_minutes": 1})
    assert r.status_code == 302, (r.context["form"].errors, r.context["rules_form"].errors)
    assert strength() == ""
    assert client.post(url, {**data, "rule_minor_minutes": 2}).status_code == 302
    assert strength() == "sh"
    assert list(Game.objects.values_list("pk", "home_score", "away_score", "status")) == before
    # a group can have its own length
    client.post(reverse("manage_groups", args=[demo.slug]), {
        "action": "settings", "group": game.group_id, "name": game.group.name, "schedule": game.group.schedule,
        f"g{game.group_id}-rule_minor_minutes": "1"})
    assert strength() == ""


def test_format_of_a_game(client, demo, admin):
    game = _game(demo)

    def parts(lang="en", **rules):
        demo.rules = rules
        demo.save()
        with translation.override(lang):
            return format_summary(Game.objects.get(pk=game.pk))

    assert parts(periods=1, period_minutes=10) == ["1×10 min", "no OT", "no SO"]
    full = {"periods": 2, "period_minutes": 8, "overtime": True, "overtime_minutes": 3, "shootout": True,
            "shootout_shooters": 5}
    assert parts(**full) == ["2×8 min", "OT 3 min", "SO 5 shots"]
    assert parts("de", **full) == ["2×8 Min.", "OT 3 Min.", "SO 5 Schüsse"]
    client.force_login(admin)
    assert 'class="game-format"' in client.get(reverse("game", args=[game.pk])).content.decode()
    state = client.get(reverse("secretariat_state", args=[game.pk])).json()
    assert len(state["format"]) == 3 and state["track_players"] is True
    demo.legacy_id = 1  # imported cup: the format wasn't stored
    demo.save()
    assert 'class="game-format"' not in client.get(reverse("game", args=[game.pk])).content.decode()


def test_playoff_paths_use_ordinals(client, demo):
    person = Person.objects.exclude(user=None).filter(team_entries__team__tournament=demo).first()
    client.force_login(person.user)
    client.cookies["django_language"] = "en"
    html = client.get(reverse("my_team")).content.decode()
    assert "If you finish 1st<" in html
    client.cookies["django_language"] = "de"
    assert "Wenn ihr 1. werdet<" in client.get(reverse("my_team")).content.decode()


# --- final results instead of the live secretariat ---------------------------------------------


def _results_only(t, mode="none"):
    Tournament.objects.filter(pk=t.pk).update(stats_mode=mode, live_secretariat=False)
    t.refresh_from_db()


def _duty(t):
    game = Game.objects.filter(tournament=t, group__isnull=False).exclude(duty_team=None).exclude(home_team=None).first()
    return game, game.duty_team.officials.first().user


def test_duty_team_enters_the_result(client, demo):
    _results_only(demo)
    game, official = _duty(demo)
    client.force_login(official)
    url, page = reverse("secretariat", args=[game.pk]), reverse("game", args=[game.pk])
    assert client.get(url).templates[0].name == "cup/result.html"
    assert "Enter result" in client.get(page, headers={"accept-language": "en"}).content.decode()
    assert _act(client, game, action="start").status_code == 400  # no live secretariat
    assert client.post(url, {"home": "5", "away": "3", "type": "reg"}).status_code == 302
    game.refresh_from_db()
    assert (game.status, game.home_score, game.away_score, game.result_type) == ("finished", 5, 3, "reg")
    assert game.finalized_by == official
    r = client.get(page)
    assert not r.context["events"] and r.context["can_result"]
    # correction: score and way of winning, within the time limit, which it doesn't extend
    ended = game.ended_at
    client.post(url, {"home": "2", "away": "3", "type": "so"})
    game.refresh_from_db()
    assert (game.home_score, game.away_score, game.result_type, game.ended_at) == (2, 3, "so", ended)
    assert [x.score for x in game_log(game)] == ["5:3", "2:3"]
    Game.objects.filter(pk=game.pk).update(ended_at=timezone.now() - timedelta(hours=1))
    client.post(url, {"home": "9", "away": "0", "type": "reg"})
    game.refresh_from_db()
    assert game.home_score == 2 and not client.get(page).context["can_result"]


def test_result_rights_are_those_of_the_secretariat(client, demo, admin):
    _results_only(demo)
    game, official = _duty(demo)
    url = reverse("secretariat", args=[game.pk])
    data = {"home": "1", "away": "0", "type": "reg"}
    other = User.objects.create_user(email="p@example.invalid", password="x-pass-123")
    assert client.post(url, data).status_code == 403
    client.force_login(other)
    assert client.post(url, data).status_code == 403
    demo.cup_admins.add(other)
    assert client.post(url, data).status_code == 302
    Game.objects.filter(pk=game.pk).update(ended_at=timezone.now() - timedelta(days=30))
    client.post(url, data | {"home": "4"})  # cup admins: no time limit
    game.refresh_from_db()
    assert game.home_score == 4


@pytest.mark.parametrize("data", [
    {"home": "", "away": "1", "type": "reg"}, {"home": "-1", "away": "1", "type": "reg"},
    {"home": "x", "away": "1", "type": "reg"}, {"home": "3", "away": "1", "type": "so"},
    {"home": "2", "away": "2", "type": "so"}, {"home": "2", "away": "1", "type": "forfeit"}])
def test_impossible_results_are_refused(client, demo, admin, data):
    _results_only(demo)
    game = _game(demo)
    client.force_login(admin)
    assert client.post(reverse("secretariat", args=[game.pk]), data).status_code == 200
    game.refresh_from_db()
    assert game.status == "scheduled" and not game.events.exists()


def test_result_types_follow_the_rules(client, demo, admin):
    demo.rules = {"overtime": False, "shootout": False}
    demo.save()
    _results_only(demo)
    game = _game(demo)
    client.force_login(admin)
    url = reverse("secretariat", args=[game.pk])
    assert [k for k, _label in client.get(url).context["types"]] == ["reg"]
    client.post(url, {"home": "2", "away": "1", "type": "ot"})
    game.refresh_from_db()
    assert game.status == "scheduled"


def test_known_scorers_are_kept_if_possible(client, demo, admin):
    client.force_login(admin)
    game, entry = _played(client, demo)
    _results_only(demo, "totals")
    url = reverse("secretariat", args=[game.pk])
    client.post(url, {"home": "3", "away": "0", "type": "reg"})
    client.post(url, {"home": "1", "away": "0", "type": "reg"})
    goals = game.events.filter(deleted_at__isnull=True)
    assert [g.player for g in goals] == [entry.person]


def test_live_secretariat_stays_with_statistics_per_game(client, demo, admin):
    Tournament.objects.filter(pk=demo.pk).update(live_secretariat=False)  # stats per game: no effect
    client.force_login(admin)
    game = _game(demo)
    assert client.get(reverse("secretariat", args=[game.pk])).templates[0].name == "cup/secretariat.html"
    assert _act(client, game, action="start").status_code == 200


def test_whole_cup_with_results_only(demo):
    from devtools.simulate import simulate_next

    _results_only(demo)
    simulate_next(demo, 100)
    assert not Game.objects.filter(tournament=demo, status__in=["scheduled", "live"]).exists()


def test_cup_admins_enter_totals(client, demo):
    _mode(demo, "totals")
    helper = User.objects.create_user(email="h@example.invalid", password="x-pass-123")
    client.force_login(helper)
    url, tp = reverse("manage_totals", args=[demo.slug]), demo.teams.first().players.first()
    assert client.get(url).status_code == 403
    demo.cup_admins.add(helper)
    html = client.get(url).content.decode()
    assert f'href="{reverse("manage_basics", args=[demo.slug])}"' not in html
    assert url in client.get(reverse("stats", args=[demo.slug])).content.decode()
    client.post(url, {f"goals_{tp.pk}": "6"})
    tp.refresh_from_db()
    assert tp.total_goals == 6
    _mode(demo, "none")
    assert client.get(url).url == reverse("stats", args=[demo.slug])


def test_player_with_points_for_two_teams_shows_both(client, demo, admin):
    a, b = demo.teams.all()[:2]
    game = _game(demo)
    person = a.players.first().person
    for n, team in enumerate((a, b, b)):
        GameEvent.objects.create(uuid=f"two-{n}", game=game, team=team, kind="goal", player=person, seconds=n)
    line = next(x for x in player_stats(Q(tournament=demo)) if x.person == person)
    assert (line.goals, line.team, line.teams) == (3, b, [b, a])
    client.force_login(admin)
    html = client.get(reverse("stats", args=[demo.slug])).content.decode()
    assert f"{b.short} / {a.short}" in html
