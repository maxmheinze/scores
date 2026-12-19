"""Import history, people and logins from a Zuluru database dump.

Run with: ./manage.py import_zuluru /path/to/zuluru-db.sql [--logos /path/to/webroot/img/logos]

The import is repeatable: it removes everything it created before (rows with a
legacy_id) and imports again. Tournaments created in the new platform are kept.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from django.core.files import File
from django.db import transaction

from ..hashers import ZuluruBcryptHasher
from ..models import (
    Bracket, Club, ClubMembership, Game, GameEvent, Group, GroupSlot, Matchup, Official, Person, Rink,
    Source, Stage, Team, TeamPlayer, Tournament, User,
)
from .dump import load_dump

VIENNA = ZoneInfo("Europe/Vienna")
STAT_GOALS, STAT_ASSISTS, STAT_PIM = 191, 194, 202
ADMIN_GROUP = 7
OFFICIAL_ROLES = {"captain", "assistant", "coach"}
FINAL_CODES = {"F", "FIN", "FINAL"}
BRONZE_CODES = {"BR", "BRZ", "3RD", "BRONZE"}
PENALTY_REASONS = {"bodenspiel": "floor_play", "repeated offense": "repeated", "other": "other"}


class Report:
    def __init__(self):
        self.lines: list[str] = []
        self.counts: Counter = Counter()

    def add(self, line: str):
        self.lines.append(line)

    def text(self) -> str:
        counts = "\n".join(f"  {k}: {v}" for k, v in sorted(self.counts.items()))
        return "Imported:\n" + counts + ("\n\nNotes:\n- " + "\n- ".join(self.lines) if self.lines else "")


def login_from_zuluru(u: dict, is_admin: bool, aware=None) -> "User":
    """Create a login from a Zuluru users row: same user name and password, the email if it is free
    (logins without email were made by organisers for players who never signed up)."""
    from ..models.people import make_username

    email = (u["email"] or "").strip().lower() or None
    if email and User.objects.filter(email=email).exists():
        email = None
    username = clean_username(u["user_name"])
    if not username or User.objects.filter(username__iexact=username).exists():
        username = make_username(fallback=email or "")
    user = User(email=email, username=username, legacy_id=u["id"], is_staff=is_admin, is_superuser=is_admin,
                must_change_password=bool(u["force_password_change"]))
    user.password = ZuluruBcryptHasher.from_php_hash(u["password"]) if u["password"] else "!"
    if u["last_login"] and aware:
        user.last_login = aware(u["last_login"])
    user.save()
    return user


def clean_username(name) -> str | None:
    """Zuluru user names become a second way to log in (people have them in their password managers)."""
    name = (name or "").strip()
    return name if name and "@" not in name and len(name) <= 40 else None


class ZuluruImporter:
    def __init__(self, dump_path, logos_dir=None, aliases_path=None):
        self.db = load_dump(dump_path)
        self.logos_dir = Path(logos_dir) if logos_dir else None
        aliases_path = aliases_path or Path(__file__).with_name("club_aliases.json")
        self.aliases = {k: v for k, v in json.loads(Path(aliases_path).read_text()).items() if not k.startswith("_")}
        self.report = Report()
        self.person_map: dict[int, Person] = {}
        self.user_map: dict[int, User] = {}
        self.team_map: dict[int, Team] = {}
        self.club_map: dict[str, Club] = {}
        self.game_map: dict[int, Game] = {}

    def q(self, sql, *args):
        return self.db.execute(sql, args).fetchall()

    def translated(self, table, row_id, column):
        rows = self.q(f'SELECT "{column}" FROM {table}_translations WHERE id=? AND locale="en"', row_id)
        return rows[0][0] if rows and rows[0][0] else None

    # ------------------------------------------------------------------------------

    @transaction.atomic
    def run(self) -> Report:
        self.clear_previous()
        self.import_people()
        for league in self.q("SELECT * FROM leagues ORDER BY open"):
            divisions = self.q("SELECT * FROM divisions WHERE league_id=?", league["id"])
            for division in divisions:
                if self.q("SELECT 1 FROM teams WHERE division_id=? LIMIT 1", division["id"]):
                    self.import_tournament(league, division)
        return self.report

    def clear_previous(self):
        Tournament.objects.filter(legacy_id__isnull=False).delete()
        Club.objects.filter(teams__isnull=True).delete()
        Person.objects.filter(legacy_id__isnull=False).delete()
        User.objects.filter(legacy_id__isnull=False).delete()

    # --- people & logins -----------------------------------------------------------

    def import_people(self):
        admins = {r["person_id"] for r in self.q("SELECT person_id FROM groups_people WHERE group_id=?", ADMIN_GROUP)}
        users = {u["id"]: u for u in self.q("SELECT * FROM users")}
        for p in self.q("SELECT * FROM people"):
            person = Person.objects.create(first_name=(p["first_name"] or "").strip(),
                                           last_name=(p["last_name"] or "").strip(), legacy_id=p["id"])
            self.person_map[p["id"]] = person
            u = users.get(p["user_id"])
            if not u:
                continue
            user = login_from_zuluru(u, p["id"] in admins, self.aware)
            if user.email is None and (u["email"] or "").strip():
                self.report.add(f"Email of person #{p['id']} already used by another login: kept without email")
            person.user = user
            person.save(update_fields=["user"])
            self.user_map[u["id"]] = user
            self.report.counts["logins"] += 1
        self.report.counts["people"] = len(self.person_map)

    # --- tournaments -----------------------------------------------------------------

    def import_tournament(self, league, division):
        name = self.translated("leagues", league["id"], "name") or league["name"] or f"League {league['id']}"
        games = self.q("""SELECT g.*, s.game_date, s.game_start, s.game_end, s.field_id FROM games g
                          LEFT JOIN game_slots s ON s.id = g.game_slot_id WHERE g.division_id=? ORDER BY g.id""",
                       division["id"])
        venue = self.venue_for(games)
        t = Tournament.objects.create(
            name=name, series=re.sub(r"\s*\d+$", "", name).replace(" 2026", ""), date=league["open"],
            venue=venue, published=True, points_system="3-1-0",
            tiebreakers=self.tiebreakers_for(league, games), rules=self.rules_for(games), legacy_id=league["id"],
        )
        self.report.counts["tournaments"] += 1
        rinks = self.import_rinks(t, games)
        self.import_teams(t, division)
        self.import_structure(t, division, games, rinks)
        self.import_events(t, games)

    def venue_for(self, games) -> str:
        fields = {g["field_id"] for g in games if g["field_id"]}
        names = set()
        for fid in fields:
            row = self.q("SELECT facility_id FROM fields WHERE id=?", fid)
            if row:
                names.add(self.translated("facilities", row[0][0], "name") or "")
        return ", ".join(sorted(n for n in names if n))

    def tiebreakers_for(self, league, games) -> list[str]:
        if any(g["type"] == 2 for g in games):
            # Zuluru ranked pools by: points, fewer losses, goal difference, goals scored, seed.
            return ["fewer_losses", "gd", "gf", "seed"]
        mapping = {"pm": "gd", "gf": "gf", "hth": "h2h_points", "hthpm": "h2h_gd"}
        configured = [mapping[k] for k in (league["tie_breaker"] or "").split(",") if k in mapping]
        return configured + ["seed"]

    def rules_for(self, games) -> dict:
        rules = {}
        types = {g["score_type"] for g in games}
        if types & {"OT", "SO"}:
            rules["overtime"] = True
        if "SO" in types:
            rules["shootout"] = True
        lengths = Counter()
        for g in games:
            if g["game_start"] and g["game_end"]:
                a = datetime.strptime(g["game_start"], "%H:%M:%S")
                b = datetime.strptime(g["game_end"], "%H:%M:%S")
                lengths[int((b - a).total_seconds() // 60)] += 1
        if lengths:
            rules["slot_minutes"] = lengths.most_common(1)[0][0]
        ends = Counter(r[0] for r in self.q(
            "SELECT seconds FROM game_events WHERE event_type='end' AND game_id IN (%s)" % ",".join(
                str(g["id"]) for g in games) if games else "SELECT 1 WHERE 0"))
        if ends:
            rules.update(periods=1, period_minutes=ends.most_common(1)[0][0] // 60)
        return rules

    def import_rinks(self, t, games) -> dict:
        rinks = {}
        for i, fid in enumerate(sorted({g["field_id"] for g in games if g["field_id"]})):
            name = self.translated("fields", fid, "num") or f"Rink {i + 1}"
            rinks[fid] = Rink.objects.create(tournament=t, name=name, order=i)
        return rinks

    def club_for(self, team_name: str, short: str | None) -> Club:
        club_name = self.aliases.get(team_name, team_name)
        if club_name not in self.club_map:
            club, _ = Club.objects.get_or_create(name=club_name)
            self.club_map[club_name] = club
        club = self.club_map[club_name]
        if short and not club.short_name:
            club.short_name = short
            club.save(update_fields=["short_name"])
        return club

    def import_teams(self, t, division):
        for row in self.q("SELECT * FROM teams WHERE division_id=? ORDER BY id", division["id"]):
            club = self.club_for(row["name"], row["short_name"])
            team = Team.objects.create(tournament=t, club=club, legacy_id=row["id"],
                                       name=row["name"] if row["name"] != club.name else "",
                                       seed=row["initial_seed"] or row["seed"] or None)
            self.team_map[row["id"]] = team
            self.attach_logo(team, club, row["id"])
            for tp in self.q("SELECT * FROM teams_people WHERE team_id=? AND status=1", row["id"]):
                person = self.person_map.get(tp["person_id"])
                if not person:
                    continue
                TeamPlayer.objects.get_or_create(team=team, person=person,
                                                 defaults={"number": self.int_or_none(tp["number"]),
                                                           "note": "Captain" if tp["role"] == "captain" else ""})
                ClubMembership.objects.get_or_create(club=club, person=person, defaults={"since": t.date})
                user = person.user
                if tp["role"] in OFFICIAL_ROLES and user and not Official.objects.filter(tournament=t, user=user).exists():
                    Official.objects.create(tournament=t, team=team, user=user)
            self.report.counts["teams"] += 1

    def attach_logo(self, team, club, zuluru_id):
        if not self.logos_dir:
            return
        for ext in ("png", "jpg", "jpeg", "gif", "webp"):
            path = self.logos_dir / f"team_{zuluru_id}.{ext}"
            if path.exists():
                with path.open("rb") as fh:
                    club.logo.save(f"{club.slug}.{ext}", File(fh), save=True)  # latest tournament wins
                return

    # --- structure: groups, brackets, games -----------------------------------------------

    def import_structure(self, t, division, games, rinks):
        pools = {p["id"]: p for p in self.q("SELECT * FROM pools WHERE division_id=?", division["id"])}
        by_pool: dict = defaultdict(list)
        for g in games:
            by_pool[g["pool_id"]].append(g)

        def teams_in(gs):
            seen = []
            for g in gs:
                for tid in (g["home_team_id"], g["away_team_id"]):
                    if tid and tid not in seen:
                        seen.append(tid)
            return seen

        group_units, series_units, bracket_games = [], [], []
        for pool_id, gs in by_pool.items():
            singles = [g for g in gs if g["type"] == 4]
            others = [g for g in gs if g["type"] != 4]
            if pool_id and len(singles) > 1 and len(teams_in(singles)) == 2 and not others:
                others, singles = singles, []  # a best-of series stored as bracket games
            bracket_games += singles
            if not others:
                continue
            pool = pools.get(pool_id)
            stage_no = pool["stage"] if pool else 1
            pool_name = (self.translated("pools", pool_id, "name") or pool["name"]) if pool else ""
            if len(teams_in(others)) == 2 and pool:
                series_units.append((stage_no, pool_name or f"M{pool_id}", others))
            else:
                group_units.append((stage_no, pool_name, pool_id, others))

        stage_cache = {}

        def stage(kind, number):
            key = (kind, number)
            if key not in stage_cache:
                name = "Group stage" if kind == Stage.GROUPS else "Playoffs"
                if kind == Stage.GROUPS and number > 1:
                    name = "Placement round"
                stage_cache[key] = Stage.objects.create(tournament=t, name=name, kind=kind, order=number * 2 +
                                                        (0 if kind == Stage.GROUPS else 1))
            return stage_cache[key]

        for i, (stage_no, pool_name, pool_id, gs) in enumerate(sorted(group_units, key=lambda u: (u[0], u[1]))):
            group = Group.objects.create(stage=stage(Stage.GROUPS, stage_no), name=pool_name or "Table", order=i,
                                         schedule="manual", legacy_id=pool_id)
            seeds = {r["team_id"]: r["dependency_id"] or n for n, r in enumerate(
                self.q("SELECT * FROM pools_teams WHERE pool_id=? ORDER BY id", pool_id), start=1) if r["team_id"]}
            ordered = sorted(teams_in(gs), key=lambda tid: (seeds.get(tid, 99), tid))
            for pos, tid in enumerate(ordered, start=1):
                src = Source.objects.create(tournament=t, kind=Source.TEAM, team=self.team_map[tid])
                GroupSlot.objects.create(group=group, position=pos, source=src)
            for g in gs:
                self.create_game(t, g, rinks, group=group)

        brackets = {}

        def bracket(stage_no):
            if stage_no not in brackets:
                brackets[stage_no] = Bracket.objects.create(stage=stage(Stage.PLAYOFF, stage_no), name="Playoffs")
            return brackets[stage_no]

        # Best-of series (and single playoff games) stored as two-team pools (e.g. SC5).
        for order, (stage_no, code, gs) in enumerate(sorted(series_units, key=lambda u: (u[0], u[1]))):
            first = sorted(gs, key=lambda g: g["id"])[0]
            places = self.places_for(code, None)
            m = Matchup.objects.create(
                bracket=bracket(min(s for s, _, _ in series_units)), code=code, round=stage_no, order=order,
                best_of=len(gs), winner_place=places[0], loser_place=places[1],
                home_source=Source.objects.create(tournament=t, kind=Source.TEAM, team=self.team_map[first["home_team_id"]]),
                away_source=Source.objects.create(tournament=t, kind=Source.TEAM, team=self.team_map[first["away_team_id"]]),
            )
            for n, g in enumerate(sorted(gs, key=lambda g: g["id"]), start=1):
                self.create_game(t, g, rinks, matchup=m, series_number=n if len(gs) > 1 else None)

        # Classic Zuluru bracket games (type 4) with winner/loser dependencies.
        matchup_for_game = {}
        if bracket_games:
            last_group_stage = max([s for s, *_ in group_units] or [1])
            b = bracket(last_group_stage)
            rounds = sorted({int(g["round"] or 1) for g in bracket_games})
            for order, g in enumerate(sorted(bracket_games, key=lambda g: (int(g["round"] or 1), g["id"]))):
                code = g["name"] or f"P{order + 1}"
                places = self.places_for(code, g["placement"])
                m = Matchup.objects.create(bracket=b, code=code, round=rounds.index(int(g["round"] or 1)) + 1,
                                           order=order, best_of=1, winner_place=places[0], loser_place=places[1])
                matchup_for_game[g["id"]] = m
            for g in bracket_games:
                m = matchup_for_game[g["id"]]
                m.home_source = self.dependency_source(t, g, "home", matchup_for_game)
                m.away_source = self.dependency_source(t, g, "away", matchup_for_game)
                m.save()
                self.create_game(t, g, rinks, matchup=m)

        for g in games:
            if g["id"] not in self.game_map:
                self.report.add(f"{t.name}: game {g['name'] or g['id']} could not be placed")

    def places_for(self, code: str, placement):
        if placement not in (None, ""):
            p = int(placement)
            return p, p + 1
        upper = (code or "").upper().replace(".", "")
        if upper in FINAL_CODES:
            return 1, 2
        if upper in BRONZE_CODES:
            return 3, 4
        return None, None

    def dependency_source(self, t, g, side, matchup_for_game) -> Source:
        kind, dep = g[f"{side}_dependency_type"], g[f"{side}_dependency_id"]
        if kind in ("game_winner", "game_loser") and dep in matchup_for_game:
            return Source.objects.create(tournament=t, kind=Source.WINNER if kind == "game_winner" else Source.LOSER,
                                         matchup=matchup_for_game[dep])
        team = self.team_map.get(g[f"{side}_team_id"])
        return Source.objects.create(tournament=t, kind=Source.TEAM, team=team) if team else None

    def create_game(self, t, g, rinks, group=None, matchup=None, series_number=None):
        start = None
        if g["game_date"] and g["game_start"]:
            start = datetime.strptime(f"{g['game_date']} {g['game_start']}", "%Y-%m-%d %H:%M:%S").replace(tzinfo=VIENNA)
        home, away = self.team_map.get(g["home_team_id"]), self.team_map.get(g["away_team_id"])
        status = Game.SCHEDULED
        if g["status"] == "cancelled":
            status = Game.CANCELLED
        elif g["home_score"] is not None and g["away_score"] is not None:
            status = Game.FINISHED
        result_type = {"OT": "ot", "SO": "so"}.get(g["score_type"], "reg")
        forfeit = ""
        if g["status"] in ("home_default", "away_default"):
            result_type, forfeit = "forfeit", "away" if g["status"] == "home_default" else "home"
        suffix = (g["referee_suffix"] or "").strip()
        duty = self.team_map.get(g["referee_team_id"])
        game = Game.objects.create(
            tournament=t, group=group, matchup=matchup, series_number=series_number, code=g["name"] or "",
            rink=rinks.get(g["field_id"]), start=start,
            home_source=None if matchup else Source.objects.create(tournament=t, kind=Source.TEAM, team=home) if home else None,
            away_source=None if matchup else Source.objects.create(tournament=t, kind=Source.TEAM, team=away) if away else None,
            home_team=home, away_team=away, duty_team=duty,
            referee=suffix.lstrip("/ ").strip() if duty or not suffix.replace(" ", "").isdigit() else f"Duty: {suffix}",
            status=status, result_type=result_type, forfeit_winner=forfeit,
            home_score=g["home_score"], away_score=g["away_score"],
            started_at=start if status == Game.FINISHED else None, ended_at=start if status == Game.FINISHED else None,
            legacy_id=g["id"],
        )
        self.game_map[g["id"]] = game
        self.report.counts["games"] += 1
        return game

    # --- events -----------------------------------------------------------------------

    def import_events(self, t, games):
        for g in games:
            game = self.game_map.get(g["id"])
            if not game or game.status != Game.FINISHED:
                continue
            timed = self.q("SELECT * FROM game_events WHERE game_id=? ORDER BY seconds, id", g["id"])
            if timed:
                self.import_timed(game, timed)
            else:
                self.import_stats(game, g)
            self.reconcile(game)

    def import_timed(self, game, rows):
        reg_end = next((r["seconds"] for r in rows if r["event_type"] == "end"), None)
        for n, r in enumerate(rows):
            team = self.team_map.get(r["team_id"])
            if r["event_type"] not in ("goal", "penalty") or not team:
                continue
            phase = "ot" if reg_end is not None and r["seconds"] > reg_end else "reg"
            common = dict(uuid=f"zuluru-ev-{r['id']}", game=game, team=team, seconds=r["seconds"], period=1,
                          phase=phase, source="import", player=self.person_map.get(r["person1_id"]))
            if r["event_type"] == "goal":
                assist = self.person_map.get(r["person2_id"])
                GameEvent.objects.create(kind=GameEvent.GOAL, assist=assist,
                                         assist_state="assisted" if assist else "none", **common)
            else:
                reason = PENALTY_REASONS.get((r["penalty_type"] or "").strip().lower(), "unknown")
                GameEvent.objects.create(kind=GameEvent.PENALTY, penalty_type="minor", penalty_reason=reason, **common)
            self.report.counts["timed events"] += 1
        from ..services.state import update_strengths

        update_strengths(game)

    def import_stats(self, game, g):
        stats = self.q("SELECT * FROM stats WHERE game_id=?", g["id"])
        n = 0
        for team_id in (g["home_team_id"], g["away_team_id"]):
            team = self.team_map.get(team_id)
            if not team:
                continue
            rows = [s for s in stats if s["team_id"] == team_id]
            goals = []
            for s in rows:
                if s["stat_type_id"] == STAT_GOALS:
                    goals += [s["person_id"]] * int(s["value"] or 0)
            assists = []
            for s in rows:
                if s["stat_type_id"] == STAT_ASSISTS:
                    assists += [s["person_id"]] * int(s["value"] or 0)
            pairs = []
            for scorer in goals:
                helper = next((a for a in assists if a != scorer), None)
                if helper is not None:
                    assists.remove(helper)
                pairs.append((scorer, helper))
            if assists:
                self.report.counts["assists without a matching goal (dropped)"] += len(assists)
            for scorer, helper in pairs:
                n += 1
                GameEvent.objects.create(
                    uuid=f"zuluru-stat-{g['id']}-{n}", game=game, kind=GameEvent.GOAL, team=team, source="import",
                    player=self.person_map.get(scorer), assist=self.person_map.get(helper),
                    assist_state="assisted" if helper else "unknown")
            for s in rows:
                if s["stat_type_id"] != STAT_PIM:
                    continue
                for kind in self.split_pim(int(s["value"] or 0)):
                    n += 1
                    GameEvent.objects.create(
                        uuid=f"zuluru-stat-{g['id']}-{n}", game=game, kind=GameEvent.PENALTY, team=team,
                        source="import", player=self.person_map.get(s["person_id"]), penalty_type=kind,
                        penalty_reason="unknown")
        self.report.counts["untimed events (from stats)"] += n

    @staticmethod
    def split_pim(minutes: int) -> list[str]:
        kinds = []
        while minutes >= 10:
            kinds.append("personal")
            minutes -= 10
        if minutes >= 5 and minutes % 2:
            kinds.append("major")
            minutes -= 5
        kinds += ["minor"] * (minutes // 2)
        return kinds

    def reconcile(self, game):
        """Official score stays authoritative; add unknown scorers where stats are missing."""
        if game.result_type == "forfeit":
            return
        for team, official in ((game.home_team, game.home_score), (game.away_team, game.away_score)):
            if not team or official is None:
                continue
            have = game.events.filter(kind=GameEvent.GOAL, team=team).count()
            for i in range(have, official):
                GameEvent.objects.create(uuid=f"zuluru-fill-{game.legacy_id}-{team.id}-{i}", game=game,
                                         kind=GameEvent.GOAL, team=team, source="import", assist_state="unknown")
                self.report.counts["goals added with unknown scorer"] += 1
            if have > official:
                self.report.add(f"{game.tournament.name} {game.code}: {have} goals in stats for {team} "
                                f"but official score {official} (score kept)")

    # --- helpers ---------------------------------------------------------------------------

    @staticmethod
    def int_or_none(value):
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def aware(value):
        try:
            return datetime.strptime(str(value), "%Y-%m-%d %H:%M:%S").replace(tzinfo=VIENNA)
        except ValueError:
            return None
