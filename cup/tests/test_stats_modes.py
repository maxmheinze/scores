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
    assert client.get(url).context["untimed"]
    _mode(demo, "none")
    r = client.get(url)
    assert not r.context["untimed"] and not r.context["timed"]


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
