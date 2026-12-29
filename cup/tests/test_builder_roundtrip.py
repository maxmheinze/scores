"""Values entered in the builder must still be there when you come back to a step."""

import re

import pytest
from django.urls import reverse

from cup.engine.rules import DEFAULT_RULES
from cup.models import Group, Stage, Team, Tournament, User, Club


@pytest.fixture
def admin_client(client, db):
    user = User.objects.create_user(email="a@example.invalid", password="x-pass-123", is_staff=True)
    client.force_login(user)
    return client


def _value(html, name):
    m = re.search(r'<input[^>]*name="%s"[^>]*value="([^"]*)"' % name, html)
    if m:
        return m.group(1)
    i = html.index('name="%s"' % name)
    m = re.search(r'<option value="([^"]*)" selected', html[i:i + 3000])
    return m.group(1) if m else None


def test_basics_roundtrip(admin_client):
    admin_client.post(reverse("manage"), {"name": "Cup X", "date": "2027-01-06"})
    t = Tournament.objects.get(name="Cup X")
    data = {"name": "Cup X", "series": "Spital Cup", "date": "2027-01-06", "venue": "Halle", "published": "on",
            "points_system": "3-2-1-0", "language": "de", "reopen_minutes": "3", "info": "", "stats_mode": "games", "rinks": "Feld 1\nFeld 2",
            "tb0": "gd", "tb1": "h2h_points", "tb2": "seed"}
    for key, default in DEFAULT_RULES.items():
        data[f"rule_{key}"] = ("1" if default else "0") if isinstance(default, bool) else default
    data["rule_period_minutes"] = 13
    data["rule_overtime"] = "1"
    res = admin_client.post(reverse("manage_basics", args=[t.slug]), data)
    assert res.status_code == 302
    html = admin_client.get(reverse("manage_basics", args=[t.slug])).content.decode()
    assert _value(html, "venue") == "Halle"
    assert _value(html, "rule_period_minutes") == "13"
    assert _value(html, "rule_overtime") == "1"
    assert _value(html, "points_system") == "3-2-1-0"
    assert _value(html, "tb0") == "gd" and _value(html, "tb1") == "h2h_points"
    assert "Feld 1\nFeld 2" in html
    # visiting the other steps does not change anything
    for step in ["manage_teams", "manage_groups", "manage_playoffs", "manage_schedule"]:
        admin_client.get(reverse(step, args=[t.slug]))
    t.refresh_from_db()
    assert t.rules["period_minutes"] == 13 and t.venue == "Halle" and t.tiebreakers[:2] == ["gd", "h2h_points"]


def test_teams_and_groups_roundtrip(admin_client):
    admin_client.post(reverse("manage"), {"name": "Cup Y", "date": "2027-01-06"})
    t = Tournament.objects.get(name="Cup Y")
    clubs = [Club.objects.create(name=f"Club {i}") for i in range(4)]
    data = {"club": [c.id for c in clubs]}
    admin_client.post(reverse("manage_teams", args=[t.slug]), data)
    data.update({f"seed_{c.id}": str(i + 1) for i, c in enumerate(clubs)})
    data[f"name_{clubs[0].id}"] = "Special name"
    admin_client.post(reverse("manage_teams", args=[t.slug]), data)
    html = admin_client.get(reverse("manage_teams", args=[t.slug])).content.decode()
    assert _value(html, f"seed_{clubs[2].id}") == "3"
    assert _value(html, f"name_{clubs[0].id}") == "Special name"
    admin_client.post(reverse("manage_groups", args=[t.slug]), {"action": "draw", "count": "2"})
    g = Group.objects.filter(stage__tournament=t).first()
    admin_client.post(reverse("manage_groups", args=[t.slug]), {
        "action": "settings", "group": g.id, "name": "A", "schedule": "double", f"g{g.id}-rule_period_minutes": "9"})
    html = admin_client.get(reverse("manage_groups", args=[t.slug])).content.decode()
    assert _value(html, f"g{g.id}-rule_period_minutes") == "9"
    g.refresh_from_db()
    assert g.schedule == "double" and g.rules == {"period_minutes": 9}
    assert Team.objects.get(tournament=t, club=clubs[2]).seed == 3


def test_new_tournament_does_not_copy_demo(admin_client):
    from cup.services.demo import create_demo

    create_demo()
    admin_client.post(reverse("manage"), {"name": "Cup Z", "date": "2027-01-06"})
    t = Tournament.objects.get(name="Cup Z")
    assert t.venue != "Demo hall" and t.points_system == "3-1-0"
    assert Stage.objects.filter(tournament=t).count() == 2


def test_group_ties_playoff_overtime(admin_client):
    """Default: no overtime (ties allowed); a bracket switches overtime and shootout on."""
    from cup.services.demo import create_demo
    from cup.models import Bracket, Game

    t = create_demo()
    t.rules = {**t.rules, "overtime": False, "shootout": False}
    t.save()
    b = Bracket.objects.get(stage__tournament=t, name="Champions Playoff")
    data = {"action": "save", f"bname_{b.id}": b.name, f"b{b.id}-rule_overtime": "1", f"b{b.id}-rule_shootout": "1"}
    admin_client.post(reverse("manage_playoffs", args=[t.slug]), data)
    b.refresh_from_db()
    assert b.rules == {"overtime": True, "shootout": True}
    group_game = Game.objects.filter(tournament=t, group__isnull=False).first()
    final = Game.objects.get(tournament=t, matchup__bracket=b, matchup__code="F")
    assert not group_game.rules.overtime and final.rules.overtime and final.rules.shootout


def test_placement_playoff_takes_remaining_teams(admin_client):
    """A new playoff is filled with the teams not yet in one, and places continue."""
    from cup.services.demo import create_demo
    from cup.models import Bracket

    t = create_demo()
    Bracket.objects.get(stage__tournament=t, name="Challengers Playoff").delete()
    admin_client.post(reverse("manage_playoffs", args=[t.slug]), {
        "action": "template", "name": "Challengers Playoff", "size": "2", "best_of": "3", "prefix": "CH-"})
    b = Bracket.objects.get(stage__tournament=t, name="Challengers Playoff")
    m = b.matchups.get()
    assert m.home_source.kind == "loser" and m.home_source.matchup.code == "PI"
    assert m.away_source.kind == "group_rank" and m.away_source.rank == 4
    assert (m.winner_place, m.loser_place, m.best_of) == (9, 10, 3)
    html = admin_client.get(reverse("manage_groups", args=[t.slug])).content.decode()
    assert "Placement round" not in html


def _three_left(admin_client):
    """Demo with the 9/10 game removed and a third team freed up: C3 no longer in the play-in."""
    from cup.services.demo import create_demo
    from cup.models import Bracket

    t = create_demo()
    Bracket.objects.get(stage__tournament=t, name="Challengers Playoff").delete()
    return t


def test_three_team_bye_bracket(admin_client):
    from cup.models import Bracket

    t = _three_left(admin_client)
    admin_client.post(reverse("manage_playoffs", args=[t.slug]), {
        "action": "template", "name": "Bye Playoff", "size": "3", "best_of": "1", "final_best_of": "3",
        "first_place": "8", "prefix": "BY-"})
    b = Bracket.objects.get(stage__tournament=t, name="Bye Playoff")
    semi, final = b.matchups.order_by("round")
    assert (semi.code, semi.loser_place, semi.best_of) == ("BY-SF", 10, 1)
    assert final.away_source.kind == "winner" and final.away_source.matchup_id == semi.id
    assert (final.winner_place, final.loser_place, final.best_of) == (8, 9, 3)


def test_playoff_round_robin_gives_places(admin_client):
    import random
    from cup.models import Group, Game
    from cup.services.state import TournamentState
    from devtools.simulate import simulate_next

    t = _three_left(admin_client)
    admin_client.post(reverse("manage_playoffs", args=[t.slug]), {
        "action": "template", "name": "Challengers Playoff", "size": "3rr"})
    g = Group.objects.get(stage__tournament=t, name="Challengers Playoff")
    assert g.first_place == 9 and g.slots.count() == 3 and g.games.count() == 3
    # only 2 teams were left (L PI, A4): fill the third spot by hand, as an admin would
    from cup.models import Matchup
    from cup.services.builder import source_from_key
    empty = g.slots.get(position=3)
    source_from_key(t, f"loser:{Matchup.objects.get(bracket__stage__tournament=t, code='CP-3').id}", empty.source)
    assert sorted(g.games.values_list("code", flat=True)) == ["CP-1", "CP-2", "CP-3"]
    html = admin_client.get(reverse("standings", args=[t.slug])).content.decode()
    assert "places 9–11" in html
    html = admin_client.get(reverse("manage_groups", args=[t.slug])).content.decode()
    assert "Challengers Playoff" not in html
    html = admin_client.get(reverse("manage_playoffs", args=[t.slug])).content.decode()
    assert f'name="gfp_{g.id}" value="9"' in html and "places 9–11" in html
    admin_client.post(reverse("manage_schedule", args=[t.slug]), {"action": "generate", "start": "09:00",
                                                                  "slot": "16", "duties": "1"})
    simulate_next(t, 100, random.Random(1))
    assert not Game.objects.filter(tournament=t, status="scheduled", home_team__isnull=False).exists()
    places = {p: team for p, team, _ in TournamentState(t).final_ranking}
    assert {9, 10, 11} <= set(places)


def test_empty_placement_stages_disappear(admin_client):
    from cup.services.demo import create_demo

    t = create_demo()
    Stage.objects.create(tournament=t, name="Placement round", kind=Stage.GROUPS, order=5)
    html = admin_client.get(reverse("manage_groups", args=[t.slug])).content.decode()
    assert "Placement round" not in html
    assert not Stage.objects.filter(tournament=t, name="Placement round").exists()


def test_continue_buttons_create_games_and_keep_times(admin_client):
    from cup.services.demo import create_demo
    from cup.models import Game

    t = create_demo()
    before = dict(Game.objects.filter(tournament=t).values_list("id", "start"))
    res = admin_client.post(reverse("manage_groups", args=[t.slug]), {"action": "games"})
    assert res.url == reverse("manage_playoffs", args=[t.slug])
    res = admin_client.post(reverse("manage_playoffs", args=[t.slug]), {"action": "games"})
    assert res.url == reverse("manage_schedule", args=[t.slug])
    assert dict(Game.objects.filter(tournament=t).values_list("id", "start")) == before


def test_duties_never_clash_and_codes_unique(admin_client):
    """Auto duties: the duty team can never be playing in the same game or slot."""
    from cup.services.demo import create_demo
    from cup.services import builder
    from cup.models import Bracket, Game, Stage
    from cup.services.state import TournamentState
    import random
    from devtools.simulate import simulate_next

    t = create_demo()
    stage = Stage.objects.get(tournament=t, kind=Stage.PLAYOFF)
    b = builder.create_bracket(t, stage, "Extra Playoff", 2, 11, entrants=["", ""])
    assert not b.matchups.get().code == "F" and builder.duplicate_codes(t) == []
    b.delete()
    builder.auto_duties(t, overwrite=True)
    simulate_next(t, 100, random.Random(3))
    state = TournamentState(t)
    by_slot = {}
    for g in state.games:
        if g.is_final:
            by_slot.setdefault(g.start, set()).update({g.home_team_id, g.away_team_id})
    checked = 0
    for g in state.games:
        duty = state.game_duty(g).team
        if g.is_final and duty:
            assert duty.id not in by_slot[g.start], g.code
            checked += 1
    assert checked >= 30


def test_finish_setup(admin_client):
    admin_client.post(reverse("manage"), {"name": "Cup F", "date": "2027-01-06"})
    t = Tournament.objects.get(name="Cup F")
    html = admin_client.get(reverse("manage_schedule", args=[t.slug])).content.decode()
    assert "Finish setup" in html
    res = admin_client.post(reverse("manage_schedule", args=[t.slug]), {"action": "finish", "publish": "1"})
    assert res.url == reverse("manage")
    t.refresh_from_db()
    assert t.published


def test_renaming_matchup_renames_games(admin_client):
    from cup.services.demo import create_demo
    from cup.models import Matchup, Game

    t = create_demo()
    m = Matchup.objects.get(bracket__stage__tournament=t, code="CP-F")
    data = {"action": "save"}
    for x in Matchup.objects.filter(bracket__stage__tournament=t):
        data.update({f"code_{x.id}": "CX-F" if x.id == m.id else x.code, f"round_{x.id}": x.round,
                     f"best_of_{x.id}": x.best_of, f"home_{x.id}": x.home_source.as_key() if x.home_source else "",
                     f"away_{x.id}": x.away_source.as_key() if x.away_source else "",
                     f"wp_{x.id}": x.winner_place or "", f"lp_{x.id}": x.loser_place or ""})
    admin_client.post(reverse("manage_playoffs", args=[t.slug]), data)
    assert Game.objects.get(matchup=m).code == "CX-F"
