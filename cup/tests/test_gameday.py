"""Cup admins, match secretariat log, reopening, locker rooms, pets and profile pictures."""

import io
import json
from datetime import timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from cup.engine.penalties import PENALTY_REASONS
from cup.models import AuditLog, Game, GameEvent, Official, Person, TeamPlayer, Tournament, User
from cup.services.demo import create_demo
from cup.services.gamelog import game_log
from cup.views.people import merge_people


@pytest.fixture
def demo(db):
    return create_demo(date=timezone.localdate())


@pytest.fixture
def admin(db):
    return User.objects.create_user(email="admin@example.invalid", password="x-pass-123", is_staff=True)


@pytest.fixture
def helper(demo):
    """A cup admin who is on no team."""
    user = User.objects.create_user(email="helper@example.invalid", password="x-pass-123")
    Person.objects.create(first_name="Hanna", last_name="Helper", user=user)
    demo.cup_admins.add(user)
    return user


def _act(client, game, **data):
    return client.post(reverse("secretariat_action", args=[game.pk]), json.dumps(data),
                       content_type="application/json")


def _duty_game(t):
    game = Game.objects.filter(tournament=t, group__isnull=False).exclude(duty_team=None).first()
    return game, Official.objects.get(tournament=t, team=game.duty_team).user


def _image(size=(3000, 4000), fmt="JPEG", mode="RGB", **save):
    out = io.BytesIO()
    Image.effect_noise((size[0] // 8, size[1] // 8), 60).resize(size).convert(mode).save(out, fmt, **save)
    return SimpleUploadedFile(f"photo.{fmt.lower()}", out.getvalue())


# --- cup admins ----------------------------------------------------------------------------------


def test_cup_admin_runs_every_secretariat_and_edits_every_roster(client, demo, helper):
    client.force_login(helper)
    game, _official = _duty_game(demo)
    assert client.get(reverse("secretariat", args=[game.pk])).status_code == 200
    assert _act(client, game, action="start").status_code == 200
    for team in demo.teams.all()[:3]:
        url = reverse("team_players", args=[team.pk])
        assert client.get(url).status_code == 200
        r = client.post(url, {"action": "quick", "first_name": "Neu", "last_name": "Zugang", "create_login": "on"})
        assert r.status_code == 302  # added, but no login made
    assert Person.objects.filter(first_name="Neu").count() == 3
    assert not Person.objects.filter(first_name="Neu", user__isnull=False).exists()


def test_officials_add_existing_players_but_create_none(client, demo):
    official = Official.objects.filter(tournament=demo).select_related("team", "user").first()
    url = reverse("team_players", args=[official.team_id])
    client.force_login(official.user)
    html = client.get(url).content.decode()
    assert 'value="quick"' not in html and 'id="pick-people"' in html
    before = Person.objects.count()
    for more in ({}, {"email": "neu@example.invalid"}, {"create_login": "on"}):
        r = client.post(url, {"action": "quick", "first_name": "Neu", "last_name": "Zugang", **more})
        assert r.status_code == 403
    assert Person.objects.count() == before
    person = Person.objects.create(first_name="Schon", last_name="Da")
    client.post(url, {"action": "add", "person": [person.pk]})
    assert official.team.players.filter(person=person).exists()


def test_cup_admin_sees_only_the_own_unpublished_cup(client, demo, helper):
    Tournament.objects.filter(pk=demo.pk).update(published=False)
    other = Tournament.objects.create(name="Secret Cup", date=demo.date + timedelta(days=9), published=False)
    client.force_login(helper)
    game = demo.games.first()
    for url in [reverse("games", args=[demo.slug]), reverse("standings", args=[demo.slug]),
                reverse("live_version", args=[demo.slug]), reverse("game", args=[game.pk]),
                reverse("team", args=[demo.teams.first().pk])]:
        assert client.get(url).status_code == 200, url
    html = client.get(reverse("archive")).content.decode()
    assert demo.name in html and "Secret Cup" not in html
    assert client.get(reverse("games", args=[other.slug])).status_code == 404
    # everyone else still sees neither
    client.force_login(User.objects.create_user(email="p@example.invalid", password="x-pass-123"))
    assert client.get(reverse("games", args=[demo.slug])).status_code == 404


def test_cup_admin_has_no_platform_or_setup_rights(client, demo, helper):
    client.force_login(helper)
    game, team = demo.games.first(), demo.teams.first()
    for name, args in [("manage", []), ("people", []), ("person_new", []), ("clubs", []), ("club_new", []),
                       ("manage_basics", [demo.slug]), ("manage_teams", [demo.slug]), ("manage_groups", [demo.slug]),
                       ("manage_playoffs", [demo.slug]), ("manage_schedule", [demo.slug]),
                       ("manage_delete", [demo.slug]), ("manage_game", [game.pk]),
                       ("manage_export", [demo.slug, "rosters.pdf"])]:
        assert client.get(reverse(name, args=args)).status_code == 403, name
        assert client.post(reverse(name, args=args)).status_code == 403, name
    # naming officials gives rights to others: admins only
    before = set(team.officials.values_list("user_id", flat=True))
    client.post(reverse("team_players", args=[team.pk]), {"action": "officials", "official": [helper.pk]})
    assert set(team.officials.values_list("user_id", flat=True)) == before


def test_rights_end_with_the_cup(client, demo, helper):
    other = Tournament.objects.create(name="Other Cup", date=demo.date, published=True)
    team = other.teams.create(club=demo.teams.first().club)
    client.force_login(helper)
    assert client.get(reverse("team_players", args=[team.pk])).status_code == 403
    demo.cup_admins.clear()
    assert client.get(reverse("team_players", args=[demo.teams.first().pk])).status_code == 403


def _basics_data(client, t):
    """What the browser would send for the unchanged page."""
    r = client.get(reverse("manage_basics", args=[t.slug]))
    data = {}
    for form in (r.context["form"], r.context["rules_form"]):
        for bf in form:
            value = bf.value()
            if value is True:
                data[bf.html_name] = "on"
            elif value is not None and value is not False:
                data[bf.html_name] = value
    data["date"] = t.date.isoformat()
    return data


def test_admin_sets_cup_admins(client, demo, admin, helper):
    client.force_login(admin)
    url = reverse("manage_basics", args=[demo.slug])
    assert 'data-filter="#pick-cup-admins"' in client.get(url).content.decode()
    data = _basics_data(client, demo)
    r = client.post(url, data)
    assert r.status_code == 302, (r.context["form"].errors, r.context["rules_form"].errors)
    assert list(demo.cup_admins.all()) == [helper]  # list not part of the request: unchanged
    official = Official.objects.filter(tournament=demo).first()
    client.post(url, data | {"cup_admins": "1", "cup_admin": [official.user_id]})
    assert list(demo.cup_admins.all()) == [official.user]
    assert AuditLog.objects.filter(action="cup_admins", user=admin).exists()


def test_locker_rooms_per_team_are_shown_to_all_its_players(client, demo, admin):
    client.force_login(admin)
    url = reverse("manage_teams", args=[demo.slug])
    teams = list(demo.teams.all())
    a, b, c = teams[:3]
    data = {"club": [tm.club_id for tm in teams]} | {f"seed_{tm.club_id}": tm.seed or "" for tm in teams}
    # two teams share both rooms, the third has only one number
    rooms = {a: ("3", "5a"), b: ("3", "5a"), c: ("", "7")}
    for tm, (women, men) in rooms.items():
        data |= {f"locker_women_{tm.club_id}": women, f"locker_men_{tm.club_id}": f" {men} "}
    assert client.post(url, data).status_code == 302
    assert f'name="locker_men_{a.club_id}" value="5a"' in client.get(url).content.decode()
    for tm, numbers in rooms.items():
        tm.refresh_from_db()
        assert (tm.locker_women, tm.locker_men) == numbers
        for n, entry in enumerate(tm.players.select_related("person").all()[:2]):
            person = entry.person
            if not person.user:
                person.user = User.objects.create_user(email=f"p{tm.pk}-{n}@example.invalid", password="x-pass-123")
                person.save()
            client.force_login(person.user)
            html = client.get(reverse("my_team")).content.decode()
            shown = [part.split("<")[0] for part in html.split('<div class="room">')[1:]]
            assert shown == [f"Locker room {x}" for x in reversed(numbers) if x], (tm, person)


def test_setup_task_per_team_until_five_minutes_before_the_first_game(client, demo, admin, monkeypatch):
    client.force_login(admin)
    url = reverse("manage_teams", args=[demo.slug])
    teams = list(demo.teams.all())
    data = {"club": [tm.club_id for tm in teams]}
    people = []
    for n, tm in enumerate(teams[:3]):
        data[f"setup_task_{tm.club_id}"] = ["Rink 1:\r\nboards & goals ", "Tape the lines", ""][n]
        entry = tm.players.select_related("person").first()
        user = entry.person.user or User.objects.create_user(email=f"s{n}@example.invalid", password="x-pass-123")
        Person.objects.filter(pk=entry.person_id).update(user=user)
        people.append(user)
    assert client.post(url, data).status_code == 302
    assert "boards &amp; goals</textarea>" in client.get(url).content.decode()

    def shown(user, now):
        monkeypatch.setattr("cup.clock.now", lambda: now)
        client.force_login(user)
        html = client.get(reverse("my_team") + f"?t={demo.slug}").content.decode()
        return html.split('<div class="task">')[1].split("</div>")[0] if '<div class="task">' in html else None

    first = demo.games.exclude(start=None).earliest("start").start
    before = first - timedelta(minutes=5, seconds=1)
    assert [shown(u, before) for u in people] == ["Rink 1:<br>boards &amp; goals", "Tape the lines", None]
    assert [shown(u, first - timedelta(minutes=5)) for u in people] == [None] * 3
    # without a schedule: until the day of the cup is over
    demo.games.update(start=None)
    assert shown(people[1], first) == "Tape the lines"
    assert shown(people[1], first + timedelta(days=1)) is None


# --- reopening and log --------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["admin", "helper"])
def test_reopened_by_an_admin_the_duty_team_can_edit_again(client, demo, admin, helper, who):
    game, official = _duty_game(demo)
    client.force_login(official)
    _act(client, game, action="start")
    _act(client, game, action="end_game")
    Game.objects.filter(pk=game.pk).update(ended_at=timezone.now() - timedelta(minutes=30))
    assert _act(client, game, action="reopen").status_code == 400  # too late for the duty team
    assert _act(client, game, action="goal", uuid="late", team=game.home_team_id, seconds=5).status_code == 400
    client.force_login({"admin": admin, "helper": helper}[who])
    assert _act(client, game, action="reopen").status_code == 200
    client.force_login(official)
    state = client.get(reverse("secretariat_state", args=[game.pk])).json()
    assert state["status"] == "live"
    assert _act(client, game, action="goal", uuid="late", team=game.home_team_id, seconds=5).status_code == 200
    assert _act(client, game, action="end_game").status_code == 200
    game.refresh_from_db()
    assert game.finalized_by == official and game.home_score == 1


def _played(client, demo, official, game):
    client.force_login(official)
    scorer = TeamPlayer.objects.filter(team=game.home_team).select_related("person").first().person
    _act(client, game, action="start")
    for _i in range(2):  # sent twice (bad reception): logged once
        _act(client, game, action="goal", uuid="g1", team=game.home_team_id, player=scorer.pk, seconds=75)
    _act(client, game, action="penalty", uuid="p1", team=game.away_team_id, seconds=90, penalty_type="minor",
         reason="hook")
    _act(client, game, action="set_clock", seconds=200)
    _act(client, game, action="goal", uuid="g2", team=game.home_team_id, seconds=210)
    _act(client, game, action="delete_event", uuid="g2")
    _act(client, game, action="end_game")
    return scorer


def test_log_lists_every_change_with_user(client, demo, admin, helper):
    game, official = _duty_game(demo)
    scorer = _played(client, demo, official, game)
    client.force_login(admin)
    edit = reverse("manage_game", args=[game.pk])
    client.post(edit, {"action": "add_event", "kind": "goal", "team": game.away_team_id, "minute": "03:00"})
    client.post(edit, {"action": "delete_event", "event": GameEvent.objects.get(uuid="p1").pk})
    r = client.get(edit)
    data = {f.html_name: f.value() or "" for f in r.context["form"]} | {
        "action": "save", "start": timezone.localtime(game.start).strftime("%Y-%m-%dT%H:%M"),
        "home": r.context["home_key"], "away": r.context["away_key"], "duty": r.context["duty_key"]}
    client.post(edit, data)  # nothing changed: no line
    client.post(edit, data | {"referee": "Ref One"})
    game.refresh_from_db()
    lines = game_log(game)
    assert [x.score for x in lines] == ["0:0", "1:0", "1:0", "1:0", "2:0", "1:0", "1:0", "1:1", "1:1", "1:1"]
    assert {x.user for x in lines[:7]} == {official.display_name} and {x.user for x in lines[7:]} == {admin.username}
    assert scorer.full_name in lines[1].text and lines[1].clock == "01:15" and not lines[1].removed
    assert "Hooking" in lines[2].text and lines[2].removed  # deleted by the admin afterwards
    assert "03:20" in lines[3].text
    assert lines[4].removed and lines[5].text.startswith("Deleted: Goal")
    assert "Ref One" in lines[9].text and "Status" not in lines[9].text

    page, pdf = reverse("game_log", args=[game.pk]), reverse("game_log_pdf", args=[game.pk])
    for user in (admin, helper):
        client.force_login(user)
        assert scorer.full_name in client.get(page).content.decode()
        r = client.get(pdf)
        assert r.content.startswith(b"%PDF") and "attachment" in r["Content-Disposition"]
        assert page in client.get(reverse("game", args=[game.pk])).content.decode()
    client.force_login(official)
    assert client.get(page).status_code == 403 and client.get(pdf).status_code == 403
    assert page not in client.get(reverse("game", args=[game.pk])).content.decode()
    client.logout()
    assert client.get(page).status_code == 302 and client.get(pdf).status_code == 302


def test_log_page_of_a_game_without_changes(client, demo, admin):
    client.force_login(admin)
    game = demo.games.filter(matchup__isnull=False).first()
    assert client.get(reverse("game_log", args=[game.pk])).status_code == 200
    assert client.get(reverse("game_log_pdf", args=[game.pk])).status_code == 200


def test_who_confirmed_the_result(client, demo, helper):
    game, official = _duty_game(demo)
    _played(client, demo, official, game)
    text = "Result confirmed by: " + official.display_name
    detail, overview = reverse("game", args=[game.pk]), reverse("games", args=[demo.slug])
    assert text in client.get(detail).content.decode()  # any logged-in user
    assert "tile-final" not in client.get(overview).content.decode()
    client.force_login(helper)
    html = client.get(overview).content.decode()
    assert html.count("tile-final") == 1 and f"Confirmed by {official.display_name}" in html
    client.logout()
    assert "Result confirmed by" not in client.get(detail).content.decode()
    assert "tile-final" not in client.get(overview).content.decode()


# --- account: pets and photo -------------------------------------------------------------------------


def _files(root):
    return sorted(p.name for p in root.rglob("*") if p.is_file())


def test_photo_is_scaled_down_shown_to_logged_in_users_and_replaced(client, demo, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tp = TeamPlayer.objects.filter(team__tournament=demo).select_related("person").first()
    person = tp.person
    person.user = User.objects.create_user(email="player@example.invalid", password="x-pass-123")
    person.save()
    GameEvent.objects.create(uuid="g", game=demo.games.first(), kind="goal", team=tp.team, player=person)
    client.force_login(person.user)
    data = {"first_name": person.first_name, "last_name": person.last_name, "language": ""}
    exif = Image.Exif()
    exif[0x0112] = 6  # taken in portrait: stored lying on the side
    exif[0x010F] = "SecretPhone"
    upload = _image((4000, 3000), quality=95, exif=exif)
    assert client.post(reverse("account"), data | {"photo": upload}).status_code == 302
    person.refresh_from_db()
    with Image.open(person.photo.path) as img:
        assert img.size == (750, 1000) and not img.getexif()
    with Image.open(person.photo_small.path) as img:
        assert img.size == (160, 160)
    assert person.photo.size < 400_000 and person.photo_small.size < 20_000
    penalised = demo.games.exclude(pk=demo.games.first().pk).first()
    GameEvent.objects.create(uuid="p", game=penalised, kind="penalty", team=tp.team, player=person,
                             penalty_type="minor", penalty_reason="hook")
    timeline = client.get(reverse("game", args=[penalised.pk])).content.decode().split('class="timeline"')[1]
    assert person.photo_small.url in timeline.split("</ul>")[0]
    pages = [reverse("stats", args=[demo.slug]), reverse("team", args=[tp.team_id]),
             reverse("game", args=[demo.games.first().pk])]
    for url in pages:
        assert person.photo_small.url in client.get(url).content.decode(), url
    assert person.photo.url in client.get(reverse("player", args=[person.pk])).content.decode()
    lineups = [client.get(reverse("game", args=[g.pk])) for g in demo.games.exclude(pk=demo.games.first().pk)]
    lineups = [r for r in lineups if any(team.pk == tp.team_id for team, _players in r.context["lineups"])]
    assert lineups and all(person.photo_small.url in r.content.decode() for r in lineups)
    # a new photo replaces the files of the old one
    with_commit = client.post(reverse("account"), data | {"photo": _image((600, 600), "PNG", "RGBA")})
    assert with_commit.status_code == 302
    person.refresh_from_db()
    client.logout()
    for url in pages + [reverse("player", args=[person.pk])]:
        html = client.get(url).content.decode()
        assert "/media/people/" not in html and "floorball" in html, url


@pytest.mark.django_db(transaction=True)
def test_old_photo_files_are_deleted(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    user = User.objects.create_user(email="player@example.invalid", password="x-pass-123")
    person = Person.objects.create(first_name="Pia", user=user)
    client.force_login(user)
    data = {"first_name": "Pia", "language": ""}
    client.post(reverse("account"), data | {"photo": _image((900, 900))})
    first = _files(tmp_path)
    client.post(reverse("account"), data | {"photo": _image((900, 900), "WEBP")})
    second = _files(tmp_path)
    assert len(first) == len(second) == 2 and not set(first) & set(second)
    client.post(reverse("account"), data)  # saving something else keeps the photo
    assert _files(tmp_path) == second
    # merging keeps the picture of the duplicate if there is no other one
    keep = Person.objects.create(first_name="Pia", last_name="Keep")
    person.refresh_from_db()
    merge_people(keep, person)
    keep.refresh_from_db()
    assert _files(tmp_path) == second and keep.photo_small
    client.force_login(User.objects.get(pk=user.pk))
    client.post(reverse("account"), data | {"remove_photo": "on"})
    assert _files(tmp_path) == []


@pytest.mark.parametrize("content", [b"no picture", b"\x89PNG\r\n\x1a\nbroken", b"\xff\xd8\xff\xe0broken"])
def test_unreadable_photo_gives_a_message(client, db, settings, tmp_path, content):
    settings.MEDIA_ROOT = tmp_path
    user = User.objects.create_user(email="player@example.invalid", password="x-pass-123")
    client.force_login(user)
    r = client.post(reverse("account"), {"first_name": "Pia", "photo": SimpleUploadedFile("x.jpg", content)})
    assert r.status_code == 200 and r.context["form"].errors["photo"]
    assert _files(tmp_path) == []


def test_huge_picture_is_refused(client, db, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    out = io.BytesIO()
    Image.new("1", (9000, 9000)).save(out, "PNG")  # a few KB as a file, 81 megapixels unpacked
    client.force_login(User.objects.create_user(email="player@example.invalid", password="x-pass-123"))
    r = client.post(reverse("account"), {"first_name": "Pia", "photo": SimpleUploadedFile("x.png", out.getvalue())})
    assert "too many pixels" in str(r.context["form"].errors["photo"])


def test_pets_shown_only_if_ticked(client, db):
    user = User.objects.create_user(email="player@example.invalid", password="x-pass-123")
    person = Person.objects.create(first_name="Pia", user=user)
    client.force_login(user)
    page = reverse("player", args=[person.pk])
    assert 'class="pet' not in client.get(page).content.decode()
    client.post(reverse("account"), {"first_name": "Pia", "has_cats": "on"})
    html = client.get(page).content.decode()
    assert "Cat owner" in html and "Dog owner" not in html
    client.post(reverse("account"), {"first_name": "Pia"})
    assert 'class="pet' not in client.get(page).content.decode()


def test_process_photos_command(db, settings, tmp_path):
    from django.core.files.base import ContentFile
    from django.core.management import call_command

    settings.MEDIA_ROOT = tmp_path
    person = Person.objects.create(first_name="Pia")
    person.photo.save("old.png", ContentFile(_image((2000, 1500), "PNG").read()))
    call_command("process_photos")
    person.refresh_from_db()
    assert person.photo.width == 1000 and person.photo_small.width == 160


def test_every_penalty_reason_has_an_icon(admin_client, demo):
    html = admin_client.get(reverse("secretariat", args=[demo.games.first().pk])).content.decode()
    assert [k for k in PENALTY_REASONS if f'id="pen-{k}"' not in html] == []


def test_duty_team_is_told_to_referee_too(client, demo):
    game, official = _duty_game(demo)
    client.force_login(official)
    client.cookies["django_language"] = "de"
    pages = [reverse("games", args=[demo.slug]), reverse("my_team"), reverse("game", args=[game.pk])]
    texts = ["euer Sekretariat/SR", "Sekretariats-/SR-Dienst", "Spielsekretariat/SR"]
    for url, text in zip(pages, texts, strict=True):
        assert text not in client.get(url).content.decode()
    Tournament.objects.filter(pk=demo.pk).update(duty_referees=True)
    Game.objects.filter(pk=game.pk).update(referee="Rita Referee")
    for url, text in zip(pages, texts, strict=True):
        assert text in client.get(url).content.decode()
    assert "Rita Referee" in client.get(pages[2]).content.decode()  # referees of single games stay
