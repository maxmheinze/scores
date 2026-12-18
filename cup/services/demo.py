"""Demo tournament "Testcup" for local testing (also used by the tests).

Uses existing clubs and players if there are any (e.g. after the Zuluru import),
otherwise creates fictional ones. Never run against production data you care about:
it only adds a tournament named "Testcup" (and fictional clubs if none exist).
"""

from __future__ import annotations

import random
from datetime import datetime, time

from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from .. import clock
from ..models import Club, Official, Person, Rink, Stage, Team, TeamPlayer, Tournament, User
from . import builder
from .state import refresh

DEMO_NAME = "Testcup"
FICTIONAL_CLUBS = ["Lakeside Lynx", "Northside Owls", "Riverside Rockets", "Hilltop Hornets", "Old Town Otters",
                   "Harbour Herons", "Meadow Moles", "Station Stingers", "Market Magpies", "Park Pandas"]
FIRST = ["Alex", "Kim", "Sam", "Robin", "Chris", "Jo", "Mika", "Toni", "Nico", "Lou", "Max", "Eli"]
LAST = ["Ahorn", "Birke", "Eiche", "Linde", "Buche", "Esche", "Ulme", "Erle", "Kiefer", "Tanne", "Pappel", "Weide"]


def _fictional_players(team: Team, rng: random.Random, n=8):
    for i in range(n):
        p = Person.objects.create(first_name=rng.choice(FIRST), last_name=rng.choice(LAST))
        TeamPlayer.objects.create(team=team, person=p, number=i + 2 * (i + 1), note="Goalie" if i == 0 else "")


def _demo_user(email: str, person: Person | None = None) -> User:
    user = User.objects.filter(email=email).first()
    if not user:
        user = User.objects.create_user(email=email, password=None)  # unusable password: role switcher only
    if person and person.user_id is None and not Person.objects.filter(user=user).exists():
        person.user = user
        person.save(update_fields=["user"])
    return user


@transaction.atomic
def create_demo(date=None, seed: int = 6) -> Tournament:
    rng = random.Random(seed)
    Tournament.objects.filter(name=DEMO_NAME).delete()
    date = date or clock.now().astimezone(timezone.get_current_timezone()).date()

    clubs = list(Club.objects.annotate(n=Count("teams")).order_by("-n", "name")[:10])
    if len(clubs) < 10:
        for name in FICTIONAL_CLUBS[len(clubs):]:
            clubs.append(Club.objects.get_or_create(name=name, defaults={"short_name": name[:3].upper()})[0])

    t = Tournament.objects.create(
        name=DEMO_NAME, series="Demo", date=date, venue="Demo hall", published=True, points_system="3-2-1-0",
        rules={"periods": 1, "period_minutes": 12, "overtime": True, "overtime_minutes": 3, "shootout": True,
               "slot_minutes": 16, "game_minutes": 12},
        info="Demo tournament for testing. Results are simulated.",
    )
    for i, name in enumerate(["Feld 1", "Feld 2"]):
        Rink.objects.create(tournament=t, name=name, order=i)
    rink1 = t.rinks.first()

    teams = []
    for i, club in enumerate(clubs):
        team = Team.objects.create(tournament=t, club=club, seed=i + 1)
        teams.append(team)
        previous = Team.objects.filter(club=club).exclude(tournament=t).order_by("-tournament__date").first()
        if previous and previous.players.exists():
            for tp in previous.players.all():
                TeamPlayer.objects.create(team=team, person=tp.person, number=tp.number, note=tp.note)
        else:
            _fictional_players(team, rng)
        # one official per team
        old = Official.objects.filter(team=previous).select_related("user").first() if previous else None
        if old:
            Official.objects.create(tournament=t, team=team, user=old.user)
        else:
            first = team.players.select_related("person").first()
            user = _demo_user(f"official-{club.slug}@demo.invalid", first.person if first else None)
            if not Official.objects.filter(tournament=t, user=user).exists():
                Official.objects.create(tournament=t, team=team, user=user)

    groups_stage = Stage.objects.create(tournament=t, name="Group stage", kind=Stage.GROUPS, order=1)
    playoff_stage = Stage.objects.create(tournament=t, name="Playoffs", kind=Stage.PLAYOFF, order=2)
    a = groups_stage.groups.create(name="A", order=0, rink=rink1, schedule="single")
    b = groups_stage.groups.create(name="B", order=1, schedule="double")
    c = groups_stage.groups.create(name="C", order=2, schedule="double")
    builder.set_group_members(a, [teams[i].id for i in (0, 5, 6, 9)])
    builder.set_group_members(b, [teams[i].id for i in (1, 4, 7)])
    builder.set_group_members(c, [teams[i].id for i in (2, 3, 8)])

    def key_rank(g, r):
        return f"rank:{g.id}:{r}"

    def key_cross(r, n):
        return f"cross:{groups_stage.id}:{r}:{n}"

    # Play-in: 2nd best third vs 3rd best third
    play = builder.Bracket.objects.create(stage=playoff_stage, name="Play-in", order=0)
    pi = builder.Matchup.objects.create(bracket=play, code="PI", round_name="Play-in", round=1)
    pi.home_source = builder.source_from_key(t, key_cross(3, 2))
    pi.away_source = builder.source_from_key(t, key_cross(3, 3))
    pi.save()

    champions = builder.create_bracket(
        t, playoff_stage, "Champions Playoff", 8, 1, best_of=1,
        entrants=[key_rank(a, 1), key_rank(b, 1), key_rank(c, 1), key_cross(2, 1),
                  key_cross(2, 2), key_cross(2, 3), key_cross(3, 1), f"winner:{pi.id}"])
    champions.order = 1
    champions.save()
    contenders = builder.create_losers_bracket(t, playoff_stage, "Contenders Playoff", champions, 5)
    contenders.order = 2
    contenders.save()
    challengers = builder.Bracket.objects.create(stage=playoff_stage, name="Challengers Playoff", order=3)
    ch = builder.Matchup.objects.create(bracket=challengers, code="CH", round_name="9th place", round=1, best_of=3,
                                        winner_place=9, loser_place=10)
    ch.home_source = builder.source_from_key(t, key_rank(a, 4))
    ch.away_source = builder.source_from_key(t, f"loser:{pi.id}")
    ch.save()

    for g in groups_stage.groups.all():
        builder.create_group_games(g)
    for m in builder.Matchup.objects.filter(bracket__stage=playoff_stage):
        builder.create_matchup_games(m)
    start = timezone.make_aware(datetime.combine(date, time(9, 0)))
    builder.generate_schedule(t, start, 16, assign_duty=True)
    refresh(t)
    return t
