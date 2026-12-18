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
            "points_system": "3-2-1-0", "language": "de", "reopen_minutes": "3", "info": "", "rinks": "Feld 1\nFeld 2",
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
