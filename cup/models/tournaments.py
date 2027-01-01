from django.conf import settings
from django.db import models
from django.utils.text import slugify

from ..engine.rules import merge_rules
from ..engine.standings import DEFAULT_TIEBREAKERS, POINT_SYSTEM_LABELS
from .clubs import Club
from .people import Person
from django.utils.translation import get_language, gettext as _, gettext_lazy


class Tournament(models.Model):
    STATS_GAMES, STATS_TOTALS, STATS_NONE = "games", "totals", "none"
    STATS_MODES = [(STATS_GAMES, gettext_lazy("Per game")), (STATS_TOTALS, gettext_lazy("Only totals per player")),
                   (STATS_NONE, gettext_lazy("No statistics"))]

    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=110, unique=True)
    series = models.CharField(max_length=60, blank=True, default="Spital Cup",
                              help_text="Event series, e.g. Spital Cup or USI-Turnier")
    date = models.DateField()
    venue = models.CharField(max_length=150, blank=True)
    locker_men = models.CharField(max_length=20, blank=True)  # not used: see Team.locker_men
    locker_women = models.CharField(max_length=20, blank=True)  # not used: see Team.locker_women
    published = models.BooleanField(default=False, help_text="Visible to everyone, not only admins")
    points_system = models.CharField(max_length=10, default="3-1-0",
                                     choices=list(POINT_SYSTEM_LABELS.items()))
    tiebreakers = models.JSONField(default=list, blank=True)
    rules = models.JSONField(default=dict, blank=True)
    language = models.CharField(max_length=5, default="en", choices=settings.LANGUAGES)
    secretariat_by_players = models.BooleanField(
        default=False, help_text="Players of the duty team may also run the match secretariat")
    duty_referees = models.BooleanField(
        default=False, help_text="The duty team also provides the referees (information only)")
    reopen_minutes = models.PositiveSmallIntegerField(default=2)
    info = models.TextField(blank=True, help_text="Short note shown on the tournament page")
    stats_mode = models.CharField(max_length=10, choices=STATS_MODES, default=STATS_GAMES,
                                  help_text="Player statistics: from the games, entered as totals, or none")
    live_secretariat = models.BooleanField(
        default=True, help_text="Off: only the final result is entered (cups without statistics per game)")
    cup_admins = models.ManyToManyField(
        settings.AUTH_USER_MODEL, blank=True, related_name="cup_admin_of",
        help_text="Game day helpers: every match secretariat, all player lists, sees the cup before it is published")
    version = models.PositiveIntegerField(default=0, help_text="Increases with every change (live updates)")
    legacy_id = models.IntegerField(null=True, blank=True)

    class Meta:
        ordering = ["-date"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.name) or "cup"
            slug, i = base, 2
            while Tournament.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug, i = f"{base}-{i}", i + 1
            self.slug = slug
        if not self.tiebreakers:
            self.tiebreakers = list(DEFAULT_TIEBREAKERS)
        super().save(*args, **kwargs)

    def bump(self):
        Tournament.objects.filter(pk=self.pk).update(version=models.F("version") + 1)

    @property
    def enters_results(self) -> bool:
        """Final results are entered instead of running the match secretariat live."""
        return self.stats_mode != self.STATS_GAMES and not self.live_secretariat

    @property
    def effective_rules(self):
        return merge_rules(self.rules)


class Rink(models.Model):
    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="rinks")
    name = models.CharField(max_length=60)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        return self.name


class Team(models.Model):
    """A club's participation in one tournament."""

    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="teams")
    club = models.ForeignKey(Club, on_delete=models.PROTECT, related_name="teams")
    name = models.CharField(max_length=100, blank=True, help_text="Only if different from the club name")
    logo = models.ImageField(upload_to="logos/teams/", blank=True, help_text="Only if different from the club logo")
    seed = models.PositiveSmallIntegerField(null=True, blank=True)
    pot = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Pot for the group draw (1 = strongest)")
    locker_men = models.CharField(max_length=20, blank=True)  # teams may share a locker room
    locker_women = models.CharField(max_length=20, blank=True)
    setup_task = models.CharField(max_length=500, blank=True)  # before the first game, e.g. setting up a rink
    legacy_id = models.IntegerField(null=True, blank=True)

    class Meta:
        ordering = ["seed", "club__name"]
        unique_together = [("tournament", "club")]

    def __str__(self):
        return self.display_name

    @property
    def display_name(self) -> str:
        return self.name or self.club.name

    @property
    def short(self) -> str:
        return self.club.short_name or self.display_name

    @property
    def logo_url(self) -> str:
        if self.logo:
            return self.logo.url
        if self.club.logo:
            return self.club.logo.url
        return ""


class TeamPlayer(models.Model):
    """A person on a team's player list for one tournament."""

    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="players")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="team_entries")
    number = models.PositiveSmallIntegerField(null=True, blank=True)
    note = models.CharField(max_length=60, blank=True, help_text="e.g. Goalie, Captain")
    # only for cups with stats_mode "totals"; empty = not entered
    total_goals = models.PositiveSmallIntegerField(null=True, blank=True)
    total_assists = models.PositiveSmallIntegerField(null=True, blank=True)
    total_pim = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        unique_together = [("team", "person")]
        ordering = ["number", "person__last_name"]

    def __str__(self):
        return f"{self.number or ''} {self.person}".strip()

    @property
    def has_totals(self) -> bool:
        return any((self.total_goals, self.total_assists, self.total_pim))


class Official(models.Model):
    """Team manager / match secretariat for one team in one tournament."""

    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="officials")
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="officials")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="official_roles")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["tournament", "user"], name="one_team_per_official")]

    def save(self, *args, **kwargs):
        self.tournament_id = self.team.tournament_id
        super().save(*args, **kwargs)


class Stage(models.Model):
    GROUPS, PLAYOFF = "groups", "playoff"
    KINDS = [(GROUPS, gettext_lazy("Groups (round robin)")), (PLAYOFF, gettext_lazy("Playoff (brackets)"))]

    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="stages")
    name = models.CharField(max_length=60)
    kind = models.CharField(max_length=10, choices=KINDS, default=GROUPS)
    order = models.PositiveSmallIntegerField(default=0)
    rules = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        return self.name


class Group(models.Model):
    SCHEDULES = [("single", gettext_lazy("Single round robin")), ("double", gettext_lazy("Double round robin")),
                 ("partial", gettext_lazy("Partial round robin")), ("manual", gettext_lazy("Manual"))]

    stage = models.ForeignKey(Stage, on_delete=models.CASCADE, related_name="groups")
    name = models.CharField(max_length=40)
    order = models.PositiveSmallIntegerField(default=0)
    rink = models.ForeignKey(Rink, null=True, blank=True, on_delete=models.SET_NULL,
                             help_text="Always play on this rink (optional)")
    schedule = models.CharField(max_length=10, choices=SCHEDULES, default="single")
    games_per_team = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="Partial round robin: games per team (opponents follow the seeds)")
    BALANCE = [("seeds", gettext_lazy("Seeds")), ("pots", gettext_lazy("Pots"))]
    balance_by = models.CharField(max_length=10, choices=BALANCE, default="seeds",
                                  help_text="Partial round robin: opponents are balanced by seeds or by pots")
    draw_number = models.PositiveIntegerField(
        null=True, blank=True, help_text="Partial round robin: picks one of the equally fair match-ups (redraw = new number)")
    rules = models.JSONField(default=dict, blank=True)
    manual_order = models.JSONField(default=list, blank=True,
                                    help_text="Team ids in order, only to settle a tie nothing else separates")
    coin_key = models.CharField(max_length=32, blank=True, default="",
                                help_text="Secret for the coin toss, the last tie-breaker (set automatically)")
    first_place = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="Playoff round robin: the winner gets this place, the others the next ones")
    legacy_id = models.IntegerField(null=True, blank=True)

    class Meta:
        ordering = ["stage__order", "order", "name"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.coin_key:
            import secrets

            self.coin_key = secrets.token_hex(16)
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = {*kwargs["update_fields"], "coin_key"}
        super().save(*args, **kwargs)

    @property
    def tournament(self):
        return self.stage.tournament


class Bracket(models.Model):
    """A labelled playoff tree, e.g. "Champions Playoff". Labels are never translated."""

    stage = models.ForeignKey(Stage, on_delete=models.CASCADE, related_name="brackets")
    name = models.CharField(max_length=60)
    order = models.PositiveSmallIntegerField(default=0)
    rules = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["stage__order", "order", "id"]

    def __str__(self):
        return self.name


class Source(models.Model):
    """Who fills a spot: a fixed team, a group position, a ranking, or a result.

    Used for group positions, playoff spots and the match secretariat (duty) team.
    """

    TEAM, SEED, GROUP_RANK, CROSS_RANK, WINNER, LOSER = "team", "seed", "group_rank", "cross_rank", "winner", "loser"
    KINDS = [
        (TEAM, "Team"),
        (SEED, "Group position (draw)"),
        (GROUP_RANK, "Group rank"),
        (CROSS_RANK, "Best n-th placed"),
        (WINNER, "Winner of"),
        (LOSER, "Loser of"),
    ]

    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="sources")
    kind = models.CharField(max_length=12, choices=KINDS)
    team = models.ForeignKey(Team, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    group = models.ForeignKey(Group, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    stage = models.ForeignKey(Stage, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    matchup = models.ForeignKey("Matchup", null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    rank = models.PositiveSmallIntegerField(null=True, blank=True)
    n = models.PositiveSmallIntegerField(null=True, blank=True, help_text="1 = best, 2 = second best …")

    def __str__(self):
        return self.label

    @property
    def label(self) -> str:
        if self.kind == self.TEAM:
            return self.team.display_name if self.team else "?"
        if self.kind == self.SEED:
            return f"{self.group.name} #{self.rank}"
        if self.kind == self.GROUP_RANK:
            name = self.group.name
            return f"{name}{self.rank}" if len(name) <= 2 else f"{name} {self.rank}."
        if self.kind == self.CROSS_RANK:
            return cross_label(self.n, self.rank)
        if self.kind == self.WINNER:
            return _("W %(code)s") % {"code": self.matchup.code}
        if self.kind == self.LOSER:
            return _("L %(code)s") % {"code": self.matchup.code}
        return "?"

    @property
    def long_label(self) -> str:
        if self.kind == self.CROSS_RANK:
            prefix = "" if self.n == 1 else f"{ordinal(self.n)} "
            return f"{prefix}best {ordinal(self.rank)}-placed team".capitalize()
        if self.kind == self.WINNER:
            return f"Winner {self.matchup.code}"
        if self.kind == self.LOSER:
            return f"Loser {self.matchup.code}"
        if self.kind == self.GROUP_RANK:
            return f"{ordinal(self.rank)} {self.group.name}"
        return self.label

    def as_key(self) -> str:
        """Compact text form used by the builder forms, e.g. 'rank:12:1'."""
        if self.kind == self.TEAM:
            return f"team:{self.team_id}"
        if self.kind == self.SEED:
            return f"seed:{self.group_id}:{self.rank}"
        if self.kind == self.GROUP_RANK:
            return f"rank:{self.group_id}:{self.rank}"
        if self.kind == self.CROSS_RANK:
            return f"cross:{self.stage_id}:{self.rank}:{self.n}"
        return f"{self.kind}:{self.matchup_id}"


def cross_label(n, rank, long=False) -> str:
    """'2nd best 3rd' (best of the teams placed `rank` across groups)."""
    if get_language() and get_language().startswith("de"):
        best = "Bester" if n == 1 else f"{n}.-bester"
        words = {1: "Gruppenerster", 2: "Gruppenzweiter", 3: "Gruppendritter", 4: "Gruppenvierter",
                 5: "Gruppenfünfter", 6: "Gruppensechster", 7: "Gruppensiebter", 8: "Gruppenachter"}
        return f"{best} {words.get(rank, f'{rank}.')}"
    if long:
        return f"{'Best' if n == 1 else ordinal(n) + ' best'} {ordinal(rank)}-placed"
    return f"{ordinal(n)} best {ordinal(rank)}"


def ordinal(n) -> str:
    n = int(n or 0)
    if get_language() and get_language().startswith("de"):
        return f"{n}."
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


class GroupSlot(models.Model):
    """Position in a group, filled by a source (a fixed team in the first stage)."""

    group = models.ForeignKey(Group, on_delete=models.CASCADE, related_name="slots")
    position = models.PositiveSmallIntegerField()
    source = models.OneToOneField(Source, on_delete=models.CASCADE, related_name="group_slot")

    class Meta:
        ordering = ["position"]
        unique_together = [("group", "position")]


class Matchup(models.Model):
    """A node in a bracket: one game, or a best-of series."""

    bracket = models.ForeignKey(Bracket, on_delete=models.CASCADE, related_name="matchups")
    code = models.CharField(max_length=20, help_text="Short code, e.g. QF1, SF2, F")
    round_name = models.CharField(max_length=40, blank=True, help_text="e.g. Quarterfinal")
    round = models.PositiveSmallIntegerField(default=1, help_text="Column in the bracket tree")
    order = models.PositiveSmallIntegerField(default=0)
    best_of = models.PositiveSmallIntegerField(default=1)
    home_source = models.ForeignKey(Source, null=True, on_delete=models.SET_NULL, related_name="+")
    away_source = models.ForeignKey(Source, null=True, on_delete=models.SET_NULL, related_name="+")
    winner_place = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Final place of the winner")
    loser_place = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Final place of the loser")
    rules = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["bracket", "round", "order", "id"]

    def __str__(self):
        return self.code

    @property
    def wins_needed(self) -> int:
        return self.best_of // 2 + 1


class Game(models.Model):
    SCHEDULED, LIVE, FINISHED, CANCELLED = "scheduled", "live", "finished", "cancelled"
    STATUSES = [(SCHEDULED, gettext_lazy("Scheduled")), (LIVE, gettext_lazy("Live")), (FINISHED, gettext_lazy("Finished")), (CANCELLED, gettext_lazy("Not needed"))]
    RESULT_TYPES = [("reg", gettext_lazy("Regulation")), ("ot", gettext_lazy("Overtime")), ("so", gettext_lazy("Shootout")), ("forfeit", gettext_lazy("Forfeit"))]
    PHASES = [("reg", gettext_lazy("Regulation")), ("ot", gettext_lazy("Overtime")), ("so", gettext_lazy("Shootout"))]

    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="games")
    group = models.ForeignKey(Group, null=True, blank=True, on_delete=models.CASCADE, related_name="games")
    matchup = models.ForeignKey(Matchup, null=True, blank=True, on_delete=models.CASCADE, related_name="games")
    series_number = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Game number in a series")
    code = models.CharField(max_length=20, blank=True)
    rink = models.ForeignKey(Rink, null=True, blank=True, on_delete=models.SET_NULL, related_name="games")
    start = models.DateTimeField(null=True, blank=True)

    home_source = models.ForeignKey(Source, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    away_source = models.ForeignKey(Source, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    duty_source = models.ForeignKey(Source, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    home_team = models.ForeignKey(Team, null=True, blank=True, on_delete=models.SET_NULL, related_name="home_games")
    away_team = models.ForeignKey(Team, null=True, blank=True, on_delete=models.SET_NULL, related_name="away_games")
    duty_team = models.ForeignKey(Team, null=True, blank=True, on_delete=models.SET_NULL, related_name="duty_games")
    referee = models.CharField(max_length=100, blank=True)

    status = models.CharField(max_length=10, choices=STATUSES, default=SCHEDULED)
    result_type = models.CharField(max_length=8, choices=RESULT_TYPES, default="reg")
    forfeit_winner = models.CharField(max_length=4, blank=True, choices=[("home", gettext_lazy("Home")), ("away", gettext_lazy("Away"))])
    home_score = models.PositiveSmallIntegerField(null=True, blank=True)
    away_score = models.PositiveSmallIntegerField(null=True, blank=True)

    # Match secretariat state
    phase = models.CharField(max_length=3, choices=PHASES, default="reg")
    period = models.PositiveSmallIntegerField(default=1)
    clock_elapsed = models.PositiveIntegerField(default=0, help_text="Seconds played in the current period")
    clock_running_since = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    started_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    ended_at = models.DateTimeField(null=True, blank=True)
    finalized_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="+")
    legacy_id = models.IntegerField(null=True, blank=True)

    class Meta:
        ordering = ["start", "rink__order", "id"]

    def __str__(self):
        return self.code or f"Game {self.pk}"

    @property
    def stage(self):
        if self.group_id:
            return self.group.stage
        if self.matchup_id:
            return self.matchup.bracket.stage
        return None

    @property
    def is_final(self) -> bool:
        return self.status == self.FINISHED

    @property
    def has_score(self) -> bool:
        return self.home_score is not None and self.away_score is not None

    def winner_loser(self):
        if not self.is_final or not self.has_score or self.home_score == self.away_score:
            return None, None
        if self.home_score > self.away_score:
            return self.home_team, self.away_team
        return self.away_team, self.home_team

    def rule_levels(self) -> list[dict]:
        levels = [self.tournament.rules]
        stage = self.stage
        if stage:
            levels.append(stage.rules)
        if self.group_id:
            levels.append(self.group.rules)
        if self.matchup_id:
            levels += [self.matchup.bracket.rules, self.matchup.rules]
        return levels

    @property
    def rules(self):
        return merge_rules(*self.rule_levels())

    @property
    def label(self) -> str:
        """Context label, e.g. 'Group A' or 'Champions Playoff · QF1 (2/3)'."""
        if self.group_id:
            return str(self.group.name if len(self.group.name) > 2 else _("Group %(name)s") % {"name": self.group.name})
        if self.matchup_id:
            m = self.matchup
            text = f"{m.bracket.name} · {_(m.round_name) if m.round_name else m.code}"
            if m.best_of > 1 and self.series_number:
                text += " · " + _("Game %(n)s") % {"n": self.series_number}
            return text
        return self.code


class GameEventQuerySet(models.QuerySet):
    def in_order(self, *before):
        """In playing order: regulation, overtime, shootout; without a time at the end of its phase."""
        phase = models.Case(models.When(phase="reg", then=0), models.When(phase="ot", then=1), default=2)
        return self.order_by(*before, phase, models.F("seconds").asc(nulls_last=True), "created_at", "id")


class GameEvent(models.Model):
    GOAL, PENALTY = "goal", "penalty"
    KINDS = [(GOAL, gettext_lazy("Goal")), (PENALTY, gettext_lazy("Penalty"))]
    ASSIST = [("assisted", gettext_lazy("Assisted")), ("none", gettext_lazy("Unassisted")), ("unknown", gettext_lazy("Unknown"))]

    uuid = models.CharField(max_length=40, unique=True, help_text="Created on the phone; prevents duplicates")
    game = models.ForeignKey(Game, on_delete=models.CASCADE, related_name="events")
    kind = models.CharField(max_length=10, choices=KINDS)
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="+")
    player = models.ForeignKey(Person, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                               help_text="Empty = unknown")
    assist = models.ForeignKey(Person, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    assist_state = models.CharField(max_length=10, choices=ASSIST, blank=True)
    seconds = models.PositiveIntegerField(null=True, blank=True, help_text="Game time; empty = not recorded")
    period = models.PositiveSmallIntegerField(null=True, blank=True)
    phase = models.CharField(max_length=3, choices=Game.PHASES, default="reg")
    strength = models.CharField(max_length=2, blank=True, help_text="pp / sh, computed")
    penalty_shot = models.BooleanField(default=False, help_text="Goal from a penalty shot during play")
    own_goal = models.BooleanField(
        default=False, help_text="Own goal: `team` is the team that gets the goal; no scorer, no assist")
    penalty_type = models.CharField(max_length=10, blank=True)
    penalty_reason = models.CharField(max_length=20, blank=True)
    source = models.CharField(max_length=10, default="live")  # live | manual | import
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")

    objects = GameEventQuerySet.as_manager()

    class Meta:
        ordering = ["seconds", "created_at", "id"]
        indexes = [models.Index(fields=["game", "deleted_at"])]

    @property
    def clock(self) -> str:
        if self.phase == "so":
            return "SO"
        if self.seconds is None:
            return ""
        return f"{self.seconds // 60:02d}:{self.seconds % 60:02d}"


class AuditLog(models.Model):
    tournament = models.ForeignKey(Tournament, null=True, on_delete=models.CASCADE, related_name="+")
    game = models.ForeignKey(Game, null=True, blank=True, on_delete=models.CASCADE, related_name="log")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    action = models.CharField(max_length=40)
    detail = models.JSONField(default=dict, blank=True)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-at"]


class SiteSettings(models.Model):
    """Single row with editable site-wide links."""

    instagram_url = models.URLField(blank=True)
    whatsapp_url = models.URLField(blank=True, help_text="Only shown to logged-in users")
    contact_email = models.EmailField(blank=True)

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj
