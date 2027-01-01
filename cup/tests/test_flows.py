"""End-to-end checks with the demo tournament: pages, permissions, secretariat, playoffs."""

import json
import random
import re
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from cup.models import Game, GameEvent, Official, TeamPlayer, Tournament, User
from cup.services.demo import create_demo
from cup.services.state import TournamentState


@pytest.fixture
def demo(db):
    return create_demo(date=timezone.localdate())


@pytest.fixture
def admin(db):
    return User.objects.create_user(email="admin@example.invalid", password="x-pass-123", is_staff=True)


def _player_user(t):
    tp = TeamPlayer.objects.filter(team__tournament=t).select_related("person").first()
    user = User.objects.create_user(email="player@example.invalid", password="x-pass-123")
    tp.person.user = user
    tp.person.save()
    return user, tp.team


def test_public_pages_as_visitor(client, demo):
    game = demo.games.first()
    team = demo.teams.first()
    for url in [reverse("home"), reverse("archive"), reverse("games", args=[demo.slug]),
                reverse("standings", args=[demo.slug]), reverse("stats", args=[demo.slug]),
                reverse("game", args=[game.pk]), reverse("team", args=[team.pk]),
                reverse("club", args=[team.club.slug]), reverse("live_version", args=[demo.slug]),
                reverse("more"), reverse("login")]:
        assert client.get(url).status_code == 200, url
    # visitors can't open admin pages or the secretariat
    assert client.get(reverse("manage")).status_code == 302
    assert client.get(reverse("secretariat", args=[game.pk])).status_code == 403  # explains who may open it


def test_last_names_hidden_for_visitors(client, demo):
    tp = TeamPlayer.objects.filter(team__tournament=demo).select_related("person").first()
    tp.person.last_name = "Verylongsurname"
    tp.person.save()
    html = client.get(reverse("team", args=[tp.team_id])).content.decode()
    html = html.split('<header class="topbar">', 1)[1]  # skip the local testing bar
    assert "Verylongsurname" not in html and "V." in html
    user = User.objects.create_user(email="x@example.invalid", password="x-pass-123")
    client.force_login(user)
    html = client.get(reverse("team", args=[tp.team_id])).content.decode()
    assert "Verylongsurname" in html


def test_admin_pages(client, demo, admin):
    client.force_login(admin)
    game = demo.games.first()
    for name in ["manage_basics", "manage_teams", "manage_groups", "manage_playoffs", "manage_schedule"]:
        assert client.get(reverse(name, args=[demo.slug])).status_code == 200, name
    for url in [reverse("manage"), reverse("manage_game", args=[game.pk]), reverse("people"), reverse("clubs"),
                reverse("person_new"), reverse("club_new")]:
        assert client.get(url).status_code == 200, url


def test_my_team_landing_page(client, demo):
    user, team = _player_user(demo)
    client.force_login(user)
    res = client.get(reverse("home"))
    assert res.status_code == 302 and res.url == reverse("my_team")
    html = client.get(reverse("my_team")).content.decode()
    assert team.display_name in html


def _act(client, game, **data):
    return client.post(reverse("secretariat_action", args=[game.pk]), json.dumps(data),
                       content_type="application/json")


def test_secretariat_only_for_duty_team_officials(client, demo):
    game = Game.objects.filter(tournament=demo, group__isnull=False).exclude(duty_team=None).first()
    duty_official = Official.objects.get(tournament=demo, team=game.duty_team).user
    other = Official.objects.filter(tournament=demo).exclude(team=game.duty_team).first().user
    client.force_login(other)
    assert client.get(reverse("secretariat", args=[game.pk])).status_code == 403  # explains who may open it
    client.force_login(duty_official)
    assert client.get(reverse("secretariat", args=[game.pk])).status_code == 200
    assert _act(client, game, action="start").status_code == 200


def test_secretariat_full_game(client, demo, admin):
    client.force_login(admin)
    game = Game.objects.filter(tournament=demo, group__isnull=False).order_by("start").first()
    home = game.home_team
    scorer = TeamPlayer.objects.filter(team=home).first().person_id
    assert _act(client, game, action="start").status_code == 200
    assert _act(client, game, action="penalty", uuid="p1", team=game.away_team_id, seconds=60,
                penalty_type="minor", reason="hook").status_code == 200
    assert _act(client, game, action="goal", uuid="g1", team=home.id, player=scorer, seconds=80,
                assist_state="none").status_code == 200
    # same event again (offline retry) is ignored
    assert _act(client, game, action="goal", uuid="g1", team=home.id, player=scorer, seconds=80).status_code == 200
    game.refresh_from_db()
    assert (game.home_score, game.away_score) == (1, 0)
    assert GameEvent.objects.get(uuid="g1").strength == "pp"
    # undo
    _act(client, game, action="delete_event", uuid="g1")
    game.refresh_from_db()
    assert game.home_score == 0
    _act(client, game, action="goal", uuid="g2", team=home.id, seconds=300)
    assert _act(client, game, action="end_game").status_code == 200
    game.refresh_from_db()
    assert game.status == Game.FINISHED and game.finalized_by == admin
    # reopen and finish again
    assert _act(client, game, action="reopen").status_code == 200
    assert _act(client, game, action="end_game").status_code == 200


def test_official_reopen_window(client, demo):
    game = Game.objects.filter(tournament=demo, group__isnull=False).exclude(duty_team=None).first()
    official = Official.objects.get(tournament=demo, team=game.duty_team).user
    client.force_login(official)
    _act(client, game, action="start")
    _act(client, game, action="end_game")
    Game.objects.filter(pk=game.pk).update(ended_at=timezone.now() - timedelta(minutes=5))
    res = _act(client, game, action="reopen")
    assert res.status_code in (400, 404)


def test_playoff_cannot_end_tied(client, demo, admin):
    from devtools.simulate import simulate_next

    client.force_login(admin)
    simulate_next(demo, 18, random.Random(3))  # group stage
    state = TournamentState(demo)
    game = next(g for g in state.games if g.matchup_id and g.status == Game.SCHEDULED and g.home_team_id)
    _act(client, game, action="start")
    res = _act(client, game, action="end_game")
    assert res.status_code == 400


def test_whole_demo_tournament(demo):
    from devtools.simulate import simulate_next

    played = simulate_next(demo, 60, random.Random(11))
    state = TournamentState(demo)
    assert all(g.status in (Game.FINISHED, Game.CANCELLED) for g in state.games), played
    ranking = state.final_ranking
    assert [p for p, _, _ in ranking] == list(range(1, 11))
    assert len({tm.id for _, tm, _ in ranking}) == 10
    # best-of-3: two or three games played, never a fourth
    ch = next(m for m in state.matchups.values() if m.code == "CH")
    series = state.series(ch.id)
    assert series.decided and max(series.home_wins, series.away_wins) == 2


def test_dev_tools_act_as(client, demo, admin):
    client.post(reverse("dev_act_as"), {"who": str(admin.pk), "next": "/manage/"})
    assert client.get(reverse("manage")).status_code == 200
    client.post(reverse("dev_act_as"), {"who": "anon"})
    assert client.get(reverse("manage")).status_code == 302


def test_tournament_only_admins_before_publishing(client, demo, admin):
    Tournament.objects.filter(pk=demo.pk).update(published=False)
    assert client.get(reverse("games", args=[demo.slug])).status_code == 404
    client.force_login(admin)
    assert client.get(reverse("games", args=[demo.slug])).status_code == 200


def test_add_players_with_empty_choice(client, demo, admin):
    client.force_login(admin)
    team = demo.teams.first()
    res = client.post(reverse("team_players", args=[team.pk]), {"action": "add", "person": [""]})
    assert res.status_code == 302
    html = client.get(reverse("team_players", args=[team.pk])).content.decode()
    assert reverse("manage_teams", args=[demo.slug]) in html


def test_merge_clubs(client, admin, db):
    from cup.models import Club, Team, Tournament

    client.force_login(admin)
    a, b = Club.objects.create(name="Ernsthaft"), Club.objects.create(name="Ernst reicht jetzt")
    t1 = Tournament.objects.create(name="Old cup", date="2024-01-06", slug="old")
    t2 = Tournament.objects.create(name="New cup", date="2025-01-06", slug="new")
    Team.objects.create(tournament=t1, club=b)
    Team.objects.create(tournament=t2, club=a)
    client.post(reverse("club_edit", args=[a.pk]), {"action": "merge", "other": b.pk})
    assert not Club.objects.filter(pk=b.pk).exists()
    old = Team.objects.get(tournament=t1)
    assert old.club == a and old.display_name == "Ernst reicht jetzt"
    c = Club.objects.create(name="Other")
    Team.objects.create(tournament=t2, club=c)
    client.post(reverse("club_edit", args=[a.pk]), {"action": "merge", "other": c.pk})
    assert Club.objects.filter(pk=c.pk).exists()  # both played in New cup: refused


def test_split_club(client, admin, db):
    from cup.models import Club, Team, Tournament

    client.force_login(admin)
    a = Club.objects.create(name="Riverside Rockets I")
    t1 = Tournament.objects.create(name="Old cup", date="2024-01-06", slug="old")
    t2 = Tournament.objects.create(name="New cup", date="2025-01-06", slug="new")
    old = Team.objects.create(tournament=t1, club=a, name="Riverside Rockets")
    Team.objects.create(tournament=t2, club=a)
    client.post(reverse("club_edit", args=[a.pk]), {"action": "split", "name": "Riverside Rockets", "team": [old.pk]})
    old.refresh_from_db()
    assert old.club.name == "Riverside Rockets" and old.club != a and old.name == ""
    assert a.teams.count() == 1


def test_clock_stops_at_end_of_period_but_game_goes_on(demo, admin):
    from datetime import timedelta
    from cup import clock
    from cup.models import Game
    from cup.services.present import game_clock
    from cup.services.secretariat import perform, state_json

    g = Game.objects.filter(tournament=demo, group__isnull=False).order_by("start").first()
    perform(g, admin, {"action": "start"})
    g.refresh_from_db()
    limit = g.rules.period_seconds
    g.clock_running_since = clock.now() - timedelta(seconds=limit + 40)
    g.save()
    assert game_clock(g) == limit
    data = state_json(g, admin)
    g.refresh_from_db()
    assert data["clock"] == {"elapsed": limit, "running": False, "max": limit}
    assert g.status == Game.LIVE and g.clock_running_since is None
    perform(g, admin, {"action": "goal", "uuid": "late-goal", "team": g.home_team_id})
    assert g.events.get(uuid="late-goal").seconds == limit


def test_live_standings(client, demo, admin):
    from cup.models import Game
    from cup.services.secretariat import perform

    g = Game.objects.filter(tournament=demo, group__isnull=False).order_by("start").first()
    perform(g, admin, {"action": "start"})
    perform(g, admin, {"action": "goal", "uuid": "live-1", "team": g.home_team_id, "seconds": 30})
    url = reverse("standings", args=[demo.slug])
    official = client.get(url).content.decode()
    live = client.get(url + "?view=live").content.decode()
    assert "?view=live" in official and "playing now" not in official
    assert "playing now" in live and "Running games count" in live


def test_own_duty_highlighted_in_games(client, demo):
    game = Game.objects.filter(tournament=demo, group__isnull=False).exclude(duty_team=None).first()
    client.force_login(Official.objects.get(tournament=demo, team=game.duty_team).user)
    html = client.get(reverse("games", args=[demo.slug])).content.decode()
    assert "duty-mine" in html and "your duty" in html and " mine" in html


def test_scoreboard(client, demo, admin):
    from cup.services.secretariat import perform

    g = Game.objects.filter(tournament=demo, group__isnull=False).order_by("start").first()
    assert client.get(reverse("game_board", args=[g.pk])).status_code == 200  # before the start
    perform(g, admin, {"action": "start"})
    scorer = TeamPlayer.objects.filter(team=g.away_team).first().person_id
    perform(g, admin, {"action": "penalty", "uuid": "pen-1", "team": g.away_team_id, "player": scorer,
                       "seconds": 0, "penalty_type": "minor", "penalty_reason": "hooking"})
    html = client.get(reverse("game_board", args=[g.pk])).content.decode()
    assert 'data-pen-end="120"' in html and "board-clock" in html
    assert reverse("game_board", args=[g.pk]) in client.get(reverse("game", args=[g.pk])).content.decode()


def test_standings_switch_for_players_and_provisional_bracket(client, demo):
    import random
    from devtools.simulate import simulate_next

    simulate_next(demo, 3, random.Random(1))  # group stage under way
    client.force_login(_player_user(demo)[0])
    url = reverse("standings", args=[demo.slug])
    official = client.get(url).content.decode()
    assert "?view=live" in official and "prov-team" not in official
    live = client.get(url + "?view=live").content.decode()
    assert "prov-team" in live


def test_game_list_shows_playoff_teams_only_after_group_stage(demo):
    from devtools.simulate import simulate_next
    from cup.services.present import game_card

    simulate_next(demo, 6, random.Random(5))  # part of the group stage
    state = TournamentState(demo)
    for g in state.games:
        if g.matchup_id is None:
            continue
        card = game_card(state, g)
        for side, res in ((card.home, state.game_sides(g)[0]), (card.away, state.game_sides(g)[1])):
            assert side.team is None or res.final, (g.code, side.name)
    # the live view still fills the bracket from the current tables
    live = TournamentState(demo, live=True)
    assert any(live.game_sides(g)[0].team for g in live.games if g.matchup_id)


def test_printouts_and_csv_for_admins_only(client, demo, admin):
    from devtools.simulate import simulate_next

    simulate_next(demo, 4, random.Random(2))
    url = lambda kind: reverse("manage_export", args=[demo.slug, kind])  # noqa: E731
    assert client.get(url("schedule.pdf")).status_code == 302  # not logged in
    client.force_login(admin)
    for kind in ("schedule.pdf", "scoresheets.pdf", "rosters.pdf"):
        res = client.get(url(kind))
        assert res.status_code == 200 and res.content.startswith(b"%PDF"), kind
    games = client.get(url("games.csv")).content.decode("utf-8-sig")
    assert games.splitlines()[0].startswith("Code;") and len(games.splitlines()) == 1 + demo.games.exclude(
        status=Game.CANCELLED).count()
    events = client.get(url("events.csv")).content.decode("utf-8-sig")
    assert len(events.splitlines()) == 1 + GameEvent.objects.filter(game__tournament=demo,
                                                                      deleted_at__isnull=True).count()
    game = demo.games.first()
    res = client.get(reverse("manage_game_scoresheet", args=[game.pk]))
    assert res.status_code == 200 and res.content.startswith(b"%PDF")
    assert client.get(url("nope.txt")).status_code == 404


def test_partial_round_robin_group(client, demo, admin):
    """One group of all 10 demo teams, 5 games each, opponents spread over the seeds."""
    from collections import Counter

    from cup.models import Group, Stage

    client.force_login(admin)
    stage = Stage.objects.filter(tournament=demo, kind=Stage.GROUPS).first()
    Game.objects.filter(tournament=demo).delete()
    stage.groups.all().delete()
    url = reverse("manage_groups", args=[demo.slug])
    client.post(url, {"action": "draw", "count": 1})
    g = Group.objects.get(stage=stage)
    client.post(url, {"action": "settings", "group": g.id, "name": "A", "schedule": "partial", "games_per_team": "5"})
    g.refresh_from_db()
    assert g.schedule == "partial" and g.games_per_team == 5
    client.post(url, {"action": "games"})
    state = TournamentState(demo)
    games = state.games_in_group(g.id)
    assert len(games) == 25
    count = Counter(t for x in games for t in (x.home_team_id, x.away_team_id))
    assert set(count.values()) == {5}
    assert len({frozenset((x.home_team_id, x.away_team_id)) for x in games}) == 25
    # without a number of games it is refused
    client.post(url, {"action": "settings", "group": g.id, "name": "A", "schedule": "partial", "games_per_team": ""})
    g.refresh_from_db()
    assert g.games_per_team == 5


def test_alltime_and_player_pages(client, demo, admin):
    from devtools.simulate import simulate_next

    simulate_next(demo, 60, random.Random(3))
    r = client.get(reverse("alltime") + "?series=Demo")
    assert r.status_code == 200
    rows = r.context["rows"]
    assert len(rows) == 10 and rows[0][0].rank == 1
    ppg = [row.pts_pg for row, _ in rows]
    assert ppg == sorted(ppg, reverse=True)
    group_gp = sum(row.gp for row, _ in rows)
    rows_all = client.get(reverse("alltime") + "?series=Demo&scope=all").context["rows"]
    assert sum(row.gp for row, _ in rows_all) > group_gp  # playoff games count too
    # player page: history per cup with scoring
    scorer = GameEvent.objects.filter(game__tournament=demo, kind=GameEvent.GOAL, player__isnull=False).first().player
    r = client.get(reverse("player", args=[scorer.pk]))
    assert r.status_code == 200
    row = r.context["rows"][0]
    assert row["t"] == demo and row["goals"] >= 1 and row["gp"] >= 1 and row["place"]
    # game page links the players
    game = GameEvent.objects.filter(game__tournament=demo, player=scorer).first().game
    assert reverse("player", args=[scorer.pk]) in client.get(reverse("game", args=[game.pk])).content.decode()


def test_elo_page_and_timeline(client, demo, admin):
    from devtools.simulate import simulate_next

    from cup.engine import predict

    url = reverse("elo")
    assert client.get(url).status_code == 200  # nothing played yet
    group_games = demo.games.filter(group__isnull=False).count()
    # half of the group stage played: only the moments reached so far
    simulate_next(demo, -(-group_games // 2), random.Random(3))
    assert [p["moment"] for p in client.get(url).context["points"]] == ["q25", "q50"]
    simulate_next(demo, 100, random.Random(3))
    # another series does not count
    other = Tournament.objects.create(name="Other", series="Z other", date=demo.date - timedelta(days=9), published=True)
    a, b = [other.teams.create(club=tm.club) for tm in demo.teams.all()[:2]]
    Game.objects.create(tournament=other, home_team=a, away_team=b, home_score=9, away_score=0, status=Game.FINISHED)
    r = client.get(url)
    assert [p["moment"] for p in r.context["points"]] == ["q25", "q50", "q75", "group", "semis", "end"]
    rows = r.context["rows"]
    played = demo.games.filter(status=Game.FINISHED)
    assert len(rows) == 10 and sum(x["gp"] for x in rows) == 2 * played.count()
    assert sum(x["elo"] for x in rows) == pytest.approx(10 * predict.START)
    elos = [x["elo"] for x in rows]
    assert elos == sorted(elos, reverse=True)
    assert [x["values"][-1] for x in rows] == pytest.approx(elos)  # the last point is the table
    # quarterfinals lie between "after the group stage" and "before the semifinals"
    group, semis = r.context["points"][3]["ratings"], r.context["points"][4]["ratings"]
    assert group != semis
    # a higher K spreads the ratings, a wrong one is refused
    high = client.get(url + "?k=64").context["rows"]
    assert high[0]["elo"] - high[-1]["elo"] > elos[0] - elos[-1]
    bad = client.get(url + "?k=abc")
    assert bad.context["k_error"] and [x["elo"] for x in bad.context["rows"]] == pytest.approx(elos)
    # chosen clubs, unknown ones ignored; without a choice the best three
    last = rows[-1]["club"].id
    assert client.get(url + f"?clubs={last},999999,x").context["chart"]["chosen"] == [last]
    assert r.context["chart"]["chosen"] == [x["club"].id for x in rows[:3]]


def test_seed_suggestions_on_teams_step(client, demo, admin):
    from devtools.simulate import simulate_next

    simulate_next(demo, 60, random.Random(5))
    nxt = Tournament.objects.create(name="Next cup", series="Demo", date=demo.date + timedelta(days=30))
    for tm in demo.teams.all():
        nxt.teams.create(club=tm.club)
    client.force_login(admin)
    r = client.get(reverse("manage_teams", args=[nxt.slug]))
    assert r.status_code == 200
    hints = [h for _, team, h in r.context["clubs"] if team]
    assert len(hints) == 10 and all(h["reg"] for h in hints) and all(h["all"] for h in hints)
    assert len({round(h["elo"]) for h in hints}) > 1
    assert 'data-seed-from="elo"' in r.content.decode()


def test_login_with_email_or_username(client, db):
    user = User.objects.create_user(email="Anna@example.invalid", password="x-pass-123", username="AnnaZ")
    url = reverse("login")
    for login in ("anna@example.invalid", "ANNA@example.invalid", "AnnaZ", "annaz", " annaz "):
        r = client.post(url, {"username": login, "password": "x-pass-123"})
        assert r.status_code == 302, login
        assert int(client.session["_auth_user_id"]) == user.pk
        client.logout()
    r = client.post(url, {"username": "annaz", "password": "wrong"})
    assert r.status_code == 200 and "_auth_user_id" not in client.session


ZULURU_DUMP = """CREATE TABLE `users` (
  `id` int,
  `user_name` varchar(40),
  `password` varchar(255),
  `email` varchar(100),
  `last_login` datetime,
  `client_ip` varchar(50),
  `force_password_change` tinyint
);
INSERT INTO `users` VALUES (11,'anna','$2y$10$abcdefghijklmnopqrstuuABCDEFGHIJKLMNOPQRSTUVWXYZ0123','a@example.invalid',NULL,NULL,0),(12,'bert','$2y$10$abcdefghijklmnopqrstuuABCDEFGHIJKLMNOPQRSTUVWXYZ0123',NULL,NULL,NULL,1);
CREATE TABLE `people` (
  `id` int,
  `user_id` int
);
INSERT INTO `people` VALUES (101,11),(102,12);
"""


def test_import_logins_command(db, tmp_path):
    """Adds the logins without email and replaces user name placeholders; safe to run twice."""
    from django.core.management import call_command

    from cup.models import Person

    anna = User.objects.create_user(email="a@example.invalid", password="x", legacy_id=11)
    anna.username = f"user{anna.pk}"  # placeholder from the migration
    anna.save()
    Person.objects.create(first_name="Anna", legacy_id=101, user=anna)
    bert = Person.objects.create(first_name="Bert", legacy_id=102)
    dump = tmp_path / "z.sql"
    dump.write_text(ZULURU_DUMP)
    call_command("import_logins", str(dump))
    call_command("import_logins", str(dump))
    anna.refresh_from_db(); bert.refresh_from_db()
    assert anna.username == "anna"
    assert bert.user.username == "bert" and bert.user.email is None and bert.user.must_change_password
    assert bert.user.password.startswith("zuluru_bcrypt$")
    assert User.objects.count() == 2


def test_make_username_like_zuluru(db):
    from cup.models.people import make_username

    assert make_username("Jürgen", "Müller") == "juergen"
    User.objects.create_user(None, "x", username="juergen")
    assert make_username("Jürgen", "Müller") == "juergenm"
    User.objects.create_user(None, "x", username="juergenm")
    assert make_username("jürgen", "Mü") == "juergenmu"
    User.objects.create_user(None, "x", username="JuergenMu")
    assert make_username("Jürgen", "Mü") == "juergenmue"
    User.objects.create_user(None, "x", username="juergenmue")
    assert make_username("Jürgen", "Mü") == "juergenmue2"


def test_organiser_made_logins_and_password_reset(client, admin, db):
    """Login without email: shown once; first login asks for an own password. Reset: shown once
    and emailed if there is an email."""
    from django.core import mail

    from cup.models import Person

    client.force_login(admin)
    p = Person.objects.create(first_name="Carla", last_name="Neu")
    r = client.post(reverse("person_edit", args=[p.pk]), {"action": "create_login"})
    creds = r.context["credentials"]
    assert creds["username"] == "carla" and creds["password"] in r.content.decode()
    p.refresh_from_db()
    assert p.user.email is None and p.user.must_change_password
    # shown once: not on the next visit
    assert creds["password"] not in client.get(reverse("person_edit", args=[p.pk])).content.decode()
    # the player logs in with it and has to choose an own password first
    client.logout()
    assert client.post(reverse("login"), {"username": "carla", "password": creds["password"]}).status_code == 302
    assert client.get(reverse("home"))["Location"] == reverse("account_setup")
    r = client.post(reverse("account_setup"), {"new_password1": "Floorball-2027!", "new_password2": "Floorball-2027!",
                                               "email": ""})
    assert r.status_code == 302
    p.user.refresh_from_db()
    assert not p.user.must_change_password and p.user.check_password("Floorball-2027!")
    assert client.get(reverse("home")).status_code in (200, 302) and \
        client.get(reverse("more")).status_code == 200
    # organiser resets: shown once, emailed when there is an email
    client.force_login(admin)
    p.user.email = "carla@example.invalid"
    p.user.save()
    r = client.post(reverse("person_edit", args=[p.pk]), {"action": "set_password"})
    creds = r.context["credentials"]
    assert creds["emailed"] and len(mail.outbox) == 1 and creds["password"] in mail.outbox[0].body
    p.user.refresh_from_db()
    assert p.user.check_password(creds["password"]) and p.user.must_change_password


def test_quick_add_player_with_login_for_admins(client, demo, admin):
    team = demo.teams.first()
    client.force_login(admin)
    r = client.post(reverse("team_players", args=[team.pk]),
                    {"action": "quick", "first_name": "Dora", "last_name": "Quick", "create_login": "on"})
    assert r.status_code == 200 and r.context["credentials"]["username"].startswith("dora")
    assert TeamPlayer.objects.filter(team=team, person__first_name="Dora", person__user__isnull=False).exists()


def test_my_team_follows_chosen_cup_and_roster_editable_after_cup(client, demo):
    from datetime import date

    from cup.models import Team

    user, team = _player_user(demo)
    Official.objects.create(tournament=demo, team=team, user=user)
    # a later cup where the user plays for the same club
    later = Tournament.objects.create(name="Later Cup", slug="later-cup", date=date(2099, 1, 6), published=True,
                                      series=demo.series)
    later_team = Team.objects.create(tournament=later, club=team.club)
    TeamPlayer.objects.create(team=later_team, person=user.person)
    client.force_login(user)
    html = client.get(reverse("my_team")).content.decode()
    assert "Later Cup" in html and f"?t={demo.slug}" in html  # other cups listed for switching
    r = client.get(reverse("my_team") + f"?t={demo.slug}")
    assert r.context["team"] == team
    html = r.content.decode()
    assert reverse("club", args=[team.club.slug]) in html and reverse("team_players", args=[team.pk]) in html
    # the nav keeps the chosen cup
    assert f'{reverse("my_team")}?t={demo.slug}' in client.get(reverse("stats", args=[demo.slug])).content.decode()
    # the old cup's roster can still be changed (e.g. a player was sick and is removed for the fees)
    for g in demo.games.all():
        g.status = Game.FINISHED
        g.save()
    sick = TeamPlayer.objects.filter(team=team).exclude(person=user.person).first()
    r = client.post(reverse("team_players", args=[team.pk]), {"action": "remove", "entry": sick.pk})
    assert r.status_code == 302 and not TeamPlayer.objects.filter(pk=sick.pk).exists()
    assert client.get(reverse("my_team") + "?t=nope").status_code == 404


def test_club_list_and_searchable_player_picker(client, demo, admin):
    team = demo.teams.first()
    html = client.get(reverse("club_list")).content.decode()
    assert reverse("club", args=[team.club.slug]) in html
    assert reverse("club_list") in client.get(reverse("more")).content.decode()
    client.force_login(admin)
    html = client.get(reverse("team_players", args=[team.pk])).content.decode()
    assert 'data-filter="#pick-people"' in html and 'id="pick-people"' in html
    assert "data-sortable" in client.get(reverse("team", args=[team.pk])).content.decode()


def test_header_cup_buttons_and_clubs_in_menu(client, demo):
    from datetime import date

    Tournament.objects.create(name="Old Cup", slug="old-cup", date=date(2001, 1, 1), published=True)
    Tournament.objects.create(name="Hidden Future", slug="hidden", date=date(2099, 1, 1), published=False)
    html = client.get(reverse("stats", args=["old-cup"])).content.decode()
    assert reverse("current_cup") in html and reverse("archive") in html
    assert f'href="{reverse("club_list")}"' in html.split('<nav class="topnav">', 1)[1].split("</nav>", 1)[0]
    r = client.get(reverse("current_cup"))
    assert r.status_code == 302 and r.url == reverse("games", args=[demo.slug])  # newest visible cup


def test_alltime_custom_weights_and_newest_cup_filter(client, demo, admin):
    from datetime import date

    from devtools.simulate import simulate_next

    from cup.models import Team

    simulate_next(demo, 60, random.Random(3))
    url = reverse("alltime")
    r = client.get(url + "?series=Demo&scope=custom&w=50+30+20&po=1")
    assert r.status_code == 200 and r.context["custom"] and r.context["playoffs"]
    assert len(r.context["weights"]) == 3 and len(r.context["rows"]) == 10
    assert client.get(url + "?series=Demo&scope=custom&w=abc").context["weights_error"]
    # newer cup with only two of the clubs (also an unpublished one, invisible to visitors)
    newest = Tournament.objects.create(name="Next Cup", slug="next-cup", date=date(2099, 1, 6), published=True,
                                       series="Demo")
    clubs = [t.club for t in demo.teams.all()[:2]]
    for c in clubs:
        Team.objects.create(tournament=newest, club=c)
    Tournament.objects.create(name="Secret", slug="secret", date=date(2100, 1, 1), published=False)
    assert client.get(url + "?series=Demo").context["recent"] is False  # off by default
    r = client.get(url + "?series=Demo&recent=1")
    rows = r.context["rows"]
    assert {c.id for _r, c in rows} == {c.id for c in clubs} and [x.rank for x, _ in rows] in ([1, 2], [1, 1])
    assert "Next Cup" in r.content.decode()
    r = client.get(url + "?series=Demo&recent=1&scope=custom&w=1")
    assert len(r.context["rows"]) == 2


def test_social_links_set_by_admin_shown_as_buttons(client, admin, demo):
    client.force_login(admin)
    r = client.post(reverse("manage"), {"action": "links", "instagram_url": "https://www.instagram.com/example/",
                                        "whatsapp_url": "https://chat.whatsapp.com/EXAMPLE"})
    assert r.status_code == 302
    html = client.get(reverse("more")).content.decode()
    assert "bi-instagram" in html.split('<footer', 1)[1] and "chat.whatsapp.com/EXAMPLE" in html.split('<footer', 1)[1]
    client.logout()
    footer = client.get(reverse("archive")).content.decode().split('<footer', 1)[1]
    assert "instagram.com/example" in footer and "whatsapp" not in footer  # WhatsApp only when logged in


def test_old_zuluru_links_redirect(client, demo):
    from cup.models import Person

    demo.legacy_id = 6
    demo.save()
    team = demo.teams.first()
    team.legacy_id = 77
    team.save()
    person = Person.objects.filter(team_entries__team=team).first()
    person.legacy_id = 555
    person.save()
    game = demo.games.first()
    game.legacy_id = 999
    game.save()
    cases = {
        "/leagues/view?league=6": reverse("games", args=[demo.slug]),
        "/leagues/standings?league=6": reverse("standings", args=[demo.slug]),
        "/divisions/standings?division=7": reverse("standings", args=[demo.slug]),  # division 7 = league 6
        "/divisions/stats?division=7": reverse("stats", args=[demo.slug]),
        "/divisions/schedule?division=7": reverse("games", args=[demo.slug]),
        "/teams/view?team=77": reverse("team", args=[team.pk]),
        "/teams/schedule?team=77": reverse("team", args=[team.pk]),
        "/people/view?person=555": reverse("player", args=[person.pk]),
        "/games/view?game=999": reverse("game", args=[game.pk]),
        "/users/login": reverse("login"),
        "/leagues": reverse("archive"),
        "/franchises": reverse("club_list"),
        "/franchises/view?franchise=3": reverse("club_list"),
    }
    for old, new in cases.items():
        r = client.get(old)
        assert r.status_code == 301 and r.url == new, old
    # no page here (or an unknown team): the start page, and not remembered by browsers
    for old in ("/registrations/view?registration=1", "/teams/view?team=12345", "/teams", "/help"):
        r = client.get(old)
        assert r.status_code == 302 and r.url == reverse("home"), old
    assert client.get(reverse("team", args=[team.pk])).status_code == 200  # own pages untouched


def test_invitation_never_takes_over_someone_elses_login(client, admin, db):
    from cup.models import Invitation, Person

    owner = Person.objects.create(first_name="Olga", last_name="Owner")
    owner.user = User.objects.create_user(email="olga@example.invalid", password="x-pass-123")
    owner.save()
    other = Person.objects.create(first_name="Otto", last_name="Other")
    client.force_login(admin)
    r = client.post(reverse("person_edit", args=[other.pk]), {"action": "invite", "email": "OLGA@example.invalid"})
    assert r.status_code == 302 and not Invitation.objects.filter(person=other).exists()
    # an old invitation to that address can't be used to take the login over either
    inv = Invitation.objects.create(person=other, email="olga@example.invalid", token="t" * 40)
    client.logout()
    r = client.post(reverse("invite", args=[inv.token]), {"new_password1": "Zz-long-pass-9", "new_password2": "Zz-long-pass-9"})
    assert r.status_code == 200
    owner.user.refresh_from_db()
    other.refresh_from_db()
    assert owner.user.check_password("x-pass-123") and other.user is None


def test_password_pages_use_the_site_templates_not_the_admins(client, db):
    for name in ["password_reset", "password_change"]:
        user = User.objects.create_user(email=f"{name}@example.invalid", password="x-pass-123")
        client.force_login(user)
        r = client.get(reverse(name))
        names = [t.name for t in r.templates]
        assert "cup/base.html" in names and "admin/base.html" not in names, name
        client.logout()


def _one_partial_group(client, demo, admin, **extra):
    from cup.models import Group, Stage

    client.force_login(admin)
    stage = Stage.objects.filter(tournament=demo, kind=Stage.GROUPS).first()
    Game.objects.filter(tournament=demo).delete()
    stage.groups.all().delete()
    url = reverse("manage_groups", args=[demo.slug])
    client.post(url, {"action": "draw", "count": 1})
    g = Group.objects.get(stage=stage)
    client.post(url, {"action": "settings", "group": g.id, "name": "A", "schedule": "partial", "games_per_team": "4",
                      **extra})
    client.post(url, {"action": "games"})
    g.refresh_from_db()
    return g, url


def test_partial_round_robin_skips_head_to_head(client, demo, admin):
    from cup.services.state import group_tiebreakers

    demo.tiebreakers = ["h2h_points", "gd", "h2h_gd", "gf", "seed"]
    demo.save()
    g, _url = _one_partial_group(client, demo, admin)
    assert group_tiebreakers(g, demo.tiebreakers) == ["gd", "gf", "seed"]
    r = client.get(reverse("standings", args=[demo.slug]))
    assert r.context["tiebreakers"] == ["gd", "gf", "seed"]
    g.schedule = "single"
    assert group_tiebreakers(g, demo.tiebreakers) == demo.tiebreakers


def test_pots_fill_draw_groups_and_balance_partial_round_robin(client, demo, admin):
    from collections import Counter

    from cup.models import Group, Stage

    client.force_login(admin)
    teams = list(demo.teams.order_by("seed"))
    # Teams step saves pots (4-3-3) next to the seeds
    data = {"club": [tm.club_id for tm in teams]}
    for i, tm in enumerate(teams):
        data[f"seed_{tm.club_id}"] = str(i + 1)
        data[f"pot_{tm.club_id}"] = str(1 if i < 4 else 2 if i < 7 else 3)
    client.post(reverse("manage_teams", args=[demo.slug]), data)
    assert Counter(demo.teams.values_list("pot", flat=True)) == {1: 4, 2: 3, 3: 3}
    r = client.get(reverse("manage_teams", args=[demo.slug]))
    assert r.context["pot_sizes"] == "4 3 3" and 'data-pot-from="elo"' in r.content.decode()
    # Groups step: two groups from the pots, group A gets 3 of pot 1
    stage = Stage.objects.filter(tournament=demo, kind=Stage.GROUPS).first()
    Game.objects.filter(tournament=demo).delete()
    stage.groups.all().delete()
    url = reverse("manage_groups", args=[demo.slug])
    r = client.get(url)
    assert [p["counts"] for p in r.context["pots"]] == ["2 2", "2 1", "1 2"]  # extra teams alternate
    client.post(url, {"action": "draw_pots", "count": "2", "pot_1": "3 1", "pot_2": "1 2", "pot_3": "1 1"})
    groups = list(stage.groups.order_by("order"))
    assert len(groups) == 2
    pots_in = [Counter(s.source.team.pot for s in g.slots.select_related("source__team")) for g in groups]
    assert pots_in == [{1: 3, 2: 1, 3: 1}, {1: 1, 2: 2, 3: 1}]
    # wrong numbers are refused and nothing changes
    before = list(Group.objects.filter(stage=stage).values_list("id", flat=True))
    client.post(url, {"action": "draw_pots", "count": "2", "pot_1": "4 1", "pot_2": "1 2", "pot_3": "1 1"})
    assert list(Group.objects.filter(stage=stage).values_list("id", flat=True)) == before
    # another number of groups than the page was made for: the pots are spread evenly
    client.post(url, {"action": "draw_pots", "count": "3", "pots_for": "2", "pot_1": "3 1", "pot_2": "1 2", "pot_3": "1 1"})
    pots_in = [Counter(s.source.team.pot for s in g.slots.select_related("source__team"))
               for g in stage.groups.order_by("order")]
    assert [sum(c.values()) for c in pots_in] == [4, 3, 3]
    assert [c[1] for c in pots_in] == [2, 1, 1] and all(c[2] == c[3] == 1 for c in pots_in)
    # both draws are offered next to each other; without pots the second one is off
    html = client.get(url).content.decode()
    assert re.search(r'value="draw">', html) and re.search(r'value="draw_pots" >', html)
    pots_saved = dict(demo.teams.values_list("id", "pot"))
    demo.teams.update(pot=None)
    assert 'value="draw_pots" disabled' in client.get(url).content.decode()
    for pk, pot in pots_saved.items():
        demo.teams.filter(pk=pk).update(pot=pot)
    # partial round robin balanced by pots: everyone meets the same mix as far as possible
    g, url = _one_partial_group(client, demo, admin, balance_by="pots")
    assert g.balance_by == "pots"
    state = TournamentState(demo)
    games = state.games_in_group(g.id)
    assert len(games) == 20
    r = client.get(url)
    mix = r.context["blocks"][0]["groups"][0]["opponents"]
    assert len(mix) == 10 and all(row["games"] == 4 for row in mix)
    # a redraw gives new match-ups
    old = {frozenset((x.home_team_id, x.away_team_id)) for x in games}
    client.post(url, {"action": "redraw", "group": g.id})
    g.refresh_from_db()
    assert g.draw_number
    new = {frozenset((x.home_team_id, x.away_team_id)) for x in TournamentState(demo).games_in_group(g.id)}
    assert len(new) == 20 and new != old


def test_schedule_warns_when_duty_team_depends_on_a_later_game(client, demo, admin):
    from cup.models import Source
    from cup.services import builder

    def warnings(g):
        return [w for w in builder.conflicts(demo).get(g.id, []) if w.startswith("Duty team not known yet")]

    games = [g for g in TournamentState(demo).games if g.start]
    assert not any(warnings(g) for g in games)  # the automatic duties are fine
    first = next(g for g in games if g.matchup_id)
    later = next(g for g in games if g.matchup_id and g.start > first.start)
    for kind in (Source.WINNER, Source.LOSER):
        later.duty_source = Source.objects.create(tournament=demo, kind=kind, matchup_id=first.matchup_id)
        later.save()
        assert warnings(later) == []
        # at the same time or earlier is too early
        for shift in (timedelta(0), timedelta(minutes=5)):
            Game.objects.filter(pk=later.pk).update(start=first.start - shift)
            assert len(warnings(later)) == 1 and first.code in warnings(later)[0]
        Game.objects.filter(pk=later.pk).update(start=later.start)
    # a group rank is only known after the whole group
    opener = next(g for g in games if g.group_id)
    opener.duty_source = Source.objects.create(tournament=demo, kind=Source.GROUP_RANK, group_id=opener.group_id, rank=1)
    opener.save()
    assert len(warnings(opener)) == 1
    client.force_login(admin)
    assert "Duty team not known yet" in client.get(reverse("manage_schedule", args=[demo.slug])).content.decode()
    # once the game has started, its duty team is settled
    Game.objects.filter(pk=opener.pk).update(status=Game.FINISHED, home_score=1, away_score=0)
    assert warnings(opener) == []


def test_schedule_warns_when_an_open_duty_team_plays_at_the_same_time(demo):
    from cup.models import Matchup, Source
    from cup.services import builder

    def warned(g):
        return "Duty team plays at the same time" in builder.conflicts(demo).get(g.id, [])

    games = [g for g in TournamentState(demo).games if g.start]
    assert not any(warned(g) for g in games)
    # a semifinal with the winner of a quarterfinal, and another playoff game without that team
    semi = Matchup.objects.filter(bracket__stage__tournament=demo, home_source__kind=Source.WINNER,
                                  winner_place__isnull=True).first()
    feeder = semi.home_source.matchup_id
    plays = semi.games.first()
    other = next(g for g in games if g.matchup_id and g.matchup_id not in (semi.id, feeder)
                 and not {feeder} & {g.matchup.home_source.matchup_id, g.matchup.away_source.matchup_id})

    def duty(game, kind):
        game.duty_source = Source.objects.create(tournament=demo, kind=kind, matchup_id=feeder)
        game.save()

    other.start = plays.start
    duty(other, Source.WINNER)
    assert warned(other)
    duty(other, Source.LOSER)  # the loser is free
    assert not warned(other)
    duty(other, Source.WINNER)
    Game.objects.filter(pk=other.pk).update(start=plays.start + timedelta(hours=3))  # at another time
    assert not warned(other)
    duty(plays, Source.WINNER)  # on duty in its own game
    assert warned(plays)


def test_custom_alltime_for_seeds_and_pots(client, demo, admin):
    from devtools.simulate import simulate_next

    simulate_next(demo, 60, random.Random(5))
    nxt = Tournament.objects.create(name="Next cup", series="Demo", date=demo.date + timedelta(days=30))
    for tm in demo.teams.all():
        nxt.teams.create(club=tm.club)
    client.force_login(admin)
    url = reverse("manage_teams", args=[nxt.slug])
    r = client.get(url)
    assert 'data-seed-from="cus"' not in r.content.decode()
    r = client.get(url, {"w": "60 40", "po": "1"})
    hints = [h for _, team, h in r.context["clubs"] if team]
    assert all(h["cus"] for h in hints)
    html = r.content.decode()
    assert 'data-seed-from="cus"' in html and 'data-pot-from="cus"' in html
    r = client.get(url, {"w": "abc"})
    assert r.context["weights_error"]
    # Elo with a custom K: a larger K spreads the ratings further from 1500
    assert 'data-seed-from="elk"' not in html
    r = client.get(url, {"k": "80"})
    html = r.content.decode()
    assert 'data-seed-from="elk"' in html and 'data-pot-from="elk"' in html and "data-elk=" in html
    hints = [h for _, team, h in r.context["clubs"] if team]
    spread = lambda key: max(h[key] for h in hints) - min(h[key] for h in hints)
    assert spread("elk") > spread("elo") > 0
    assert client.get(url, {"k": "0"}).context["weights_error"]


def test_best_defense_list_counts_all_finished_games(client, demo):
    from devtools.simulate import simulate_next

    simulate_next(demo, 200, random.Random(8))
    r = client.get(reverse("stats", args=[demo.slug]))
    rows = r.context["defense"]
    finished = [g for g in Game.objects.filter(tournament=demo, status=Game.FINISHED)]
    assert any(g.matchup_id for g in finished)  # playoffs included
    assert sum(x["gp"] for x in rows) == 2 * len(finished)
    assert sum(x["ga"] for x in rows) == sum(g.home_score + g.away_score for g in finished)
    assert [x["avg"] for x in rows] == sorted(x["avg"] for x in rows)
    assert "Best defence" in r.content.decode()


def test_player_cannot_join_two_teams_of_one_cup(client, demo, admin):
    client.force_login(admin)
    a, b = list(demo.teams.all()[:2])
    person = TeamPlayer.objects.filter(team=a).first().person
    client.post(reverse("team_players", args=[b.pk]), {"action": "add", "person": [person.pk]})
    assert not TeamPlayer.objects.filter(team=b, person=person).exists()


def test_changing_group_setup_rebuilds_games_and_schedule_warns(client, demo, admin):
    g, url = _one_partial_group(client, demo, admin)
    assert g.games.count() == 20
    sched = reverse("manage_schedule", args=[demo.slug])
    client.post(sched, {"action": "generate", "start": "09:00", "slot": "15", "duties": "1"})
    assert g.games.filter(start__isnull=False).count() == 20
    # saving the group with fewer games per team rebuilds its games at once
    client.post(url, {"action": "settings", "group": g.id, "name": "A", "schedule": "partial", "games_per_team": "3"})
    assert g.games.count() == 15 and not g.games.filter(start__isnull=False).exists()
    assert client.get(sched).context["outdated"] == []
    # a change elsewhere (here: the seeds) makes the schedule step warn, and one click fixes it
    a, b = list(demo.teams.order_by("seed")[:2])
    a.seed, b.seed = b.seed, a.seed
    a.save(); b.save()
    games_before = set(g.games.values_list("id", flat=True))
    assert client.get(sched).context["outdated"]
    assert "no longer match" in client.get(sched).content.decode()
    client.post(sched, {"action": "rebuild_groups"})
    assert client.get(sched).context["outdated"] == []
    assert set(g.games.values_list("id", flat=True)) != games_before
    # started games are never thrown away
    first = g.games.first()
    first.status = Game.LIVE
    first.save()
    client.post(url, {"action": "settings", "group": g.id, "name": "A", "schedule": "partial", "games_per_team": "4"})
    g.refresh_from_db()
    assert g.games_per_team == 3 and Game.objects.filter(pk=first.pk).exists()


def test_playoff_chance_column_and_win_chance_on_game_page(client, demo):
    from devtools.simulate import simulate_next

    r = client.get(reverse("standings", args=[demo.slug]))
    tables = [x for x in r.context["tables"] if x["playoff"]]
    assert tables, "the demo groups feed the playoffs"
    for x in tables:
        assert all(0 <= p <= 1 for p in x["playoff"].values())
    html = r.content.decode()
    assert "Chance to reach the playoffs" in html
    # a group's chances add up to its number of playoff spots
    from cup.services.predictions import playoff_spots
    from cup.services.state import TournamentState

    state = TournamentState(demo)
    x = tables[0]
    assert abs(sum(x["playoff"].values()) - sum(playoff_spots(state, x["group"].id).values())) < 1e-6
    # game page: chances before the start only
    g = Game.objects.filter(tournament=demo, group__isnull=False, status=Game.SCHEDULED).order_by("start").first()
    r = client.get(reverse("game", args=[g.pk]))
    home, tie, away = r.context["chances"]
    assert abs(home + tie + away - 1) < 1e-6
    assert 'class="win-chance"' in r.content.decode()
    simulate_next(demo, 1, random.Random(1))
    g.refresh_from_db()
    if g.status != Game.SCHEDULED:
        assert client.get(reverse("game", args=[g.pk])).context["chances"] is None
    # finished group: no more chances
    simulate_next(demo, 200, random.Random(2))
    r = client.get(reverse("standings", args=[demo.slug]))
    assert not any(x["playoff"] for x in r.context["tables"])


def test_coin_toss_marks_the_standings_once_the_group_is_over(client, demo, admin):
    demo.tiebreakers = ["gd", "opp_pts", "seed"]
    demo.save()
    g, _url = _one_partial_group(client, demo, admin)
    assert g.coin_key
    demo.teams.update(seed=None)
    games = list(Game.objects.filter(group=g).order_by("pk"))
    for game in games[:-1]:
        Game.objects.filter(pk=game.pk).update(status=Game.FINISHED, home_score=1, away_score=1, result_type="reg")
    r = client.get(reverse("standings", args=[demo.slug]))
    level = [row for x in r.context["tables"] for row, _ in x["rows"] if row.shared]
    assert level and not any(row.coin for row in level)  # still open: they share the rank
    assert "🪙" not in r.content.decode()
    Game.objects.filter(pk=games[-1].pk).update(status=Game.FINISHED, home_score=2, away_score=2, result_type="reg")
    demo.bump()
    r = client.get(reverse("standings", args=[demo.slug]))
    rows = [row for x in r.context["tables"] for row, _ in x["rows"]]
    assert all(row.coin and not row.shared for row in rows)
    assert sorted(row.rank for row in rows) == list(range(1, len(rows) + 1))
    html = r.content.decode()
    assert "Placed by coin toss" in html and "🪙" in html
    assert r.context["tiebreakers"] == ["gd", "opp_pts", "seed"]
