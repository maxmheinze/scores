"""Admin area: tournament builder, schedule grid, game corrections."""

import re
import secrets
from collections import Counter
from datetime import datetime, time, timedelta
from functools import wraps
from uuid import uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import models, transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .. import clock, policies
from ..engine.penalties import PENALTY_REASONS, penalty_types
from ..engine.rules import merge_rules
from ..engine.standings import TIEBREAKERS
from ..forms import GameEditForm, RulesForm, SiteLinksForm, TournamentForm, tiebreaker_choices
from ..models import (AuditLog, Bracket, Club, Game, GameEvent, Group, GroupSlot, Matchup, Rink, Source, Stage, Team,
                      TeamPlayer, Tournament, User)
from ..services import builder
from ..services.gamelog import record, record_edit, snapshot
from ..services.present import STATS
from ..services.state import TournamentState, compute_score, refresh, update_all_strengths, update_strengths
from .public import bracket_view, playoff_tables
from django.utils.translation import gettext as _, gettext_lazy, ngettext

STEPS = [("basics", gettext_lazy("Basics")), ("teams", gettext_lazy("Teams")), ("groups", gettext_lazy("Groups")),
         ("playoffs", gettext_lazy("Playoffs")), ("schedule", gettext_lazy("Schedule"))]


def admin_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not policies.is_admin(request.user):
            if not request.user.is_authenticated:
                return redirect(f"/login/?next={request.path}")
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapper


def _next_step(request, default: str) -> str:
    """After saving: stay on the step, or go to the step named by the button that was pressed."""
    go = request.POST.get("go")
    return f"manage_{go}" if go in dict(STEPS) else default


def ctx_for(t, step, **extra):
    keys = [k for k, _ in STEPS]
    i = keys.index(step)
    prev = STEPS[i - 1] if i > 0 else None
    return {"t": t, "step": step, "steps": STEPS, "prev_step": prev, "now": clock.now(), "tab": "manage", **extra}


@admin_required
def dashboard(request):
    from ..models import SiteSettings

    links = SiteLinksForm(request.POST if request.POST.get("action") == "links" else None,
                          instance=SiteSettings.load())
    if request.method == "POST" and request.POST.get("action") == "links":
        if links.is_valid():
            links.save()
            messages.success(request, _("Saved."))
            return redirect("manage")
    elif request.method == "POST":
        name = request.POST.get("name", "").strip()
        date = request.POST.get("date")
        if name and date:
            # Copy settings from the latest real tournament built here (never from the demo).
            previous = (Tournament.objects.filter(legacy_id__isnull=True).exclude(series="Demo")
                        .order_by("-date", "-id").first())
            last_imported = Tournament.objects.filter(legacy_id__isnull=False).order_by("-date").first()
            t = Tournament.objects.create(
                name=name, date=date, series=previous.series if previous else "Spital Cup",
                venue=previous.venue if previous else (last_imported.venue if last_imported else ""),
                points_system=previous.points_system if previous else "3-1-0",
                tiebreakers=previous.tiebreakers if previous else [],
                rules=previous.rules if previous else {},
            )
            if previous:
                for rink in previous.rinks.all():
                    Rink.objects.create(tournament=t, name=rink.name, order=rink.order)
            Stage.objects.create(tournament=t, name="Group stage", kind=Stage.GROUPS, order=1)
            Stage.objects.create(tournament=t, name="Playoffs", kind=Stage.PLAYOFF, order=2)
            messages.success(request, _("Tournament created. Start with the basics."))
            return redirect("manage_basics", t.slug)
    return render(request, "cup/manage/dashboard.html", {
        "tournaments": Tournament.objects.order_by("-date"), "now": clock.now(), "tab": "manage", "links": links})


@admin_required
def basics(request, slug):
    t = get_object_or_404(Tournament, slug=slug)
    form = TournamentForm(request.POST or None, instance=t)
    rules_form = RulesForm(request.POST or None, initial_rules=merge_rules(t.rules).as_dict())
    if request.method == "POST" and form.is_valid() and rules_form.is_valid():
        with transaction.atomic():
            t = form.save(commit=False)
            t.rules = rules_form.rules()
            order = [request.POST.get(f"tb{i}") for i in range(len(TIEBREAKERS))]
            t.tiebreakers = [k for i, k in enumerate(order) if k in TIEBREAKERS and k not in order[:i]]
            t.save()
            update_all_strengths(t)
            _save_rinks(t, form.cleaned_data["rinks"])
            if "cup_admins" in request.POST:  # the list was on the page (an empty choice is a choice)
                _save_cup_admins(request, t)
            t.bump()
        messages.success(request, _("Saved."))
        return redirect(_next_step(request, "manage_basics"), t.slug)
    tb_rows = [(i, (t.tiebreakers + [""] * len(TIEBREAKERS))[i]) for i in range(len(TIEBREAKERS))]
    return render(request, "cup/manage/basics.html", ctx_for(
        t, "basics", form=form, rules_form=rules_form, tb_rows=tb_rows, tb_choices=tiebreaker_choices(),
        **_cup_admin_choices(t)))


@login_required
def totals(request, slug):
    """Goals, assists and penalty minutes per player for a cup without statistics per game.
    For admins and the cup's own cup admins."""
    t = get_object_or_404(Tournament, slug=slug)
    if not policies.is_cup_admin(request.user, t):
        raise PermissionDenied
    if t.stats_mode != Tournament.STATS_TOTALS:
        messages.error(request, _('Set the player statistics to "Only totals per player" first.'))
        return redirect("manage_basics" if policies.is_admin(request.user) else "stats", t.slug)
    entries = list(TeamPlayer.objects.filter(team__tournament=t).select_related("person", "team__club"))
    if request.method == "POST":
        with transaction.atomic():
            changed = 0
            for tp in entries:
                before = [getattr(tp, f"total_{s}") for s in STATS]
                for s in STATS:
                    value = request.POST.get(f"{s}_{tp.pk}")
                    if value is not None:  # a player added in the meantime isn't on the page
                        value = value.strip()
                        number = int(value) if value.isdecimal() and len(value) <= 3 else None
                        if value and number is None:
                            messages.error(request, _("%(person)s: please enter whole numbers up to 999.") % {
                                "person": tp.person})
                            continue
                        setattr(tp, f"total_{s}", number)
                if before != [getattr(tp, f"total_{s}") for s in STATS]:
                    tp.save(update_fields=[f"total_{s}" for s in STATS])
                    changed += 1
            if changed:
                AuditLog.objects.create(tournament=t, user=request.user, action="stat_totals", detail={"players": changed})
                t.bump()
        messages.success(request, _("Saved."))
        return redirect("manage_totals", t.slug)
    by_team: dict = {}
    for tp in entries:
        by_team.setdefault(tp.team_id, []).append(tp)
    goals = {}
    for g in Game.objects.filter(tournament=t, status=Game.FINISHED, home_score__isnull=False):
        for team_id, n in ((g.home_team_id, g.home_score), (g.away_team_id, g.away_score)):
            goals[team_id] = goals.get(team_id, 0) + (n or 0)
    rows = [(team, by_team.get(team.pk, []), sum(tp.total_goals or 0 for tp in by_team.get(team.pk, [])),
             goals.get(team.pk, 0)) for team in t.teams.select_related("club")]
    return render(request, "cup/manage/totals.html", ctx_for(t, "basics", rows=rows))


def _cup_admin_choices(t) -> dict:
    """Everyone with a login who isn't an admin anyway; current cup admins first."""
    chosen = set(t.cup_admins.values_list("pk", flat=True))
    users = User.objects.filter(is_active=True, person__isnull=False).filter(
        models.Q(is_staff=False) | models.Q(pk__in=chosen)).select_related("person")
    users = sorted(users, key=lambda u: (u.pk not in chosen, u.person.last_name.lower(), u.person.first_name.lower()))
    return {"cup_admin_users": users, "cup_admin_ids": chosen}


def _save_cup_admins(request, t) -> None:
    before = set(t.cup_admins.values_list("pk", flat=True))
    ids = {int(x) for x in request.POST.getlist("cup_admin") if x.isdigit()}
    after = set(User.objects.filter(pk__in=ids).values_list("pk", flat=True))
    if before != after:
        t.cup_admins.set(after)
        AuditLog.objects.create(tournament=t, user=request.user, action="cup_admins",
                                detail={"added": sorted(after - before), "removed": sorted(before - after)})


def _save_rinks(t, text):
    names = [line.strip() for line in (text or "").splitlines() if line.strip()]
    existing = list(t.rinks.all())
    for i, name in enumerate(names):
        if i < len(existing):
            r = existing[i]
            if r.name != name or r.order != i:
                r.name, r.order = name, i
                r.save()
        else:
            Rink.objects.create(tournament=t, name=name, order=i)
    for r in existing[len(names):]:
        if not r.games.exists():
            r.delete()


@admin_required
def teams(request, slug):
    t = get_object_or_404(Tournament, slug=slug)
    if request.method == "POST":
        with transaction.atomic():
            if request.POST.get("new_club"):
                club, _created = Club.objects.get_or_create(name=request.POST["new_club"].strip(),
                                                     defaults={"short_name": request.POST.get("new_short", "")[:12]})
                Team.objects.get_or_create(tournament=t, club=club)
            else:
                selected = set(map(int, request.POST.getlist("club")))
                for club in Club.objects.all():
                    team = Team.objects.filter(tournament=t, club=club).first()
                    if club.id in selected and not team:
                        team = Team.objects.create(tournament=t, club=club)
                    if team and club.id not in selected:
                        if team.home_games.exists() or team.away_games.exists() or GroupSlot.objects.filter(
                                source__team=team).exists():
                            messages.warning(request, _("%(team)s is still used in groups or games and was kept.") % {"team": team})
                            continue
                        team.delete()
                        continue
                    if team:
                        seed = request.POST.get(f"seed_{club.id}")
                        team.seed = int(seed) if seed and seed.isdigit() else None
                        pot = request.POST.get(f"pot_{club.id}", "").strip()
                        team.pot = min(int(pot), 99) if pot.isdigit() and int(pot) > 0 else None
                        team.name = request.POST.get(f"name_{club.id}", "").strip()
                        for field in ("locker_women", "locker_men"):
                            value = request.POST.get(f"{field}_{club.id}")
                            if value is not None:  # a team ticked just now has no field yet
                                setattr(team, field, value.strip()[:20])
                        task = request.POST.get(f"setup_task_{club.id}")
                        if task is not None:
                            team.setup_task = task.replace("\r\n", "\n").strip()[:500]
                        team.save()
            t.bump()
        messages.success(request, _("Saved."))
        return redirect(_next_step(request, "manage_teams"), t.slug)
    entries = {tm.club_id: tm for tm in Team.objects.filter(tournament=t)}
    clubs = [(c, entries.get(c.id)) for c in Club.objects.all()]
    clubs.sort(key=lambda x: (x[1] is None, not x[0].active, x[0].name))
    from ..engine import predict
    from ..engine.alltime import parse_weights
    from ..services.alltime import seed_suggestions

    weights_text = request.GET.get("w", "").strip()[:200]
    custom_po = request.GET.get("po") == "1"
    weights, weights_error = None, None
    if weights_text:
        try:
            weights = parse_weights(weights_text) or None
        except ValueError:
            weights_error = _("Enter numbers separated by spaces, e.g. 50 30 20.")
    k_text = request.GET.get("k", "").strip()[:10]
    elo_k = None
    if k_text:
        try:
            elo_k = float(k_text.replace(",", "."))
        except ValueError:
            elo_k = -1
        if not 1 <= elo_k <= 400:
            elo_k, weights_error = None, _("K must be a number from 1 to 400.")
    hints = seed_suggestions(t, weights, custom_po, elo_k)
    rows = [(c, team, hints[c.id]) for c, team in clubs]
    pots = sorted({tm.pot for tm in entries.values() if tm.pot})
    pot_sizes = " ".join(str(sum(1 for tm in entries.values() if tm.pot == p)) for p in pots)
    return render(request, "cup/manage/teams.html", ctx_for(
        t, "teams", clubs=rows, count=len(entries), weights=weights, weights_text=weights_text,
        weights_error=weights_error, custom_po=custom_po, pot_sizes=pot_sizes, elo_k=elo_k, k_text=k_text,
        default_k=predict.K))


@admin_required
def groups(request, slug):
    t = get_object_or_404(Tournament, slug=slug)
    # Placement rounds are playoffs now (step 4); drop empty leftover group stages from before.
    for extra in t.stages.filter(kind=Stage.GROUPS).order_by("order")[1:]:
        if not extra.groups.exists():
            extra.delete()
    stages = list(t.stages.filter(kind=Stage.GROUPS).order_by("order"))
    if not stages:
        stages = [Stage.objects.create(tournament=t, name="Group stage", kind=Stage.GROUPS, order=1)]
    first = stages[0]
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            go = None
            with transaction.atomic():
                go = _groups_action(request, t, first, action)
        except ValueError as exc:
            messages.error(request, str(exc))
        return redirect(go or "manage_groups", t.slug)
    state = TournamentState(t)
    blocks = []
    for stage in stages:
        gs = []
        for g in stage.groups.all():
            members = [(slot, state.resolve(slot.source)) for slot in state.slots.get(g.id, [])]
            gs.append({"g": g, "members": members, "games": len(state.games_in_group(g.id)),
                       "opponents": _opponent_mix(state, g, members) if g.schedule == "partial" else None,
                       "rules_form": RulesForm(prefix=f"g{g.id}", inherit=True, initial_rules=g.rules,
                                               inherited=merge_rules(t.rules, stage.rules).as_dict())})
        blocks.append({"stage": stage, "groups": gs})
    assigned = {r.team.id for b in blocks if b["stage"] == first for x in b["groups"] for _, r in x["members"] if r.team}
    all_teams = list(Team.objects.filter(tournament=t).select_related("club"))
    unassigned = [tm for tm in all_teams if tm.id not in assigned]
    group_count = len(blocks[0]["groups"]) if blocks and blocks[0]["groups"] else 2
    counts = _even_pot_counts(all_teams, group_count)
    pots = [{"pot": pot, "counts": " ".join(map(str, counts[pot])),
             "teams": sorted((tm for tm in all_teams if tm.pot == pot), key=lambda tm: (tm.seed or 999, tm.display_name))}
            for pot in counts]
    return render(request, "cup/manage/groups.html", ctx_for(
        t, "groups", blocks=blocks, first=first, unassigned=unassigned, rinks=t.rinks.all(),
        schedules=Group.SCHEDULES, balance=Group.BALANCE, source_options=builder.source_options(t),
        pots=pots, group_count=group_count, no_pot=[tm for tm in all_teams if not tm.pot],
        has_seeds=any(tm.seed for tm in all_teams)))


def _even_pot_counts(teams_, group_count) -> dict:
    """{pot: [teams per group]}, every pot spread as evenly as possible over the groups."""
    sizes = Counter(tm.pot for tm in teams_ if tm.pot)
    out, offset = {}, 0
    for pot in sorted(sizes):
        base, extra = divmod(sizes[pot], group_count)
        out[pot] = [base + (1 if (i - offset) % group_count < extra else 0) for i in range(group_count)]
        offset += extra  # the next pot's extra teams go to the other groups
    return out


def _opponent_mix(state, group, members) -> list:
    """For a partial round robin: per team its opponents' average seed and how many per pot."""
    teams = {r.team.id: r.team for _, r in members if r.team}
    opp: dict = {tid: [] for tid in teams}
    for g in state.games_in_group(group.id):
        if g.home_team_id in teams and g.away_team_id in teams:
            opp[g.home_team_id].append(teams[g.away_team_id])
            opp[g.away_team_id].append(teams[g.home_team_id])
    rows = []
    for tid, tm in sorted(teams.items(), key=lambda x: (x[1].seed or 999, x[1].display_name)):
        o = opp[tid]
        seeds = [x.seed for x in o if x.seed]
        pots: dict = {}
        for x in o:
            pots[x.pot or 0] = pots.get(x.pot or 0, 0) + 1
        rows.append({"team": tm, "games": len(o), "avg_seed": sum(seeds) / len(seeds) if seeds else None,
                     "pots": sorted(pots.items())})
    return rows


def _rebuild_games(request, groups) -> None:
    """Bring the games of these groups in line with their set-up right away (new games have no time yet)."""
    changed = []
    for g in groups:
        if g.stage.kind == Stage.GROUPS and builder.create_group_games(g):
            changed.append(g.name)
    if changed:
        messages.warning(request, _("Games of %(groups)s created again to match the set-up. Set their times on "
                                    "the Schedule step.") % {"groups": ", ".join(changed)})


def _groups_action(request, t, first, action):
    P = request.POST
    if action == "draw":
        count = max(1, min(8, int(P.get("count", 2))))
        if Game.objects.filter(group__stage=first).exclude(status=Game.SCHEDULED).exists():
            raise ValueError(_("Games have already been played"))
        first.groups.all().delete()
        teams_ = list(Team.objects.filter(tournament=t).select_related("club"))
        for i, members in enumerate(builder.snake_draw(teams_, count)):
            g = Group.objects.create(stage=first, name=chr(65 + i), order=i)
            builder.set_group_members(g, [tm.id for tm in members])
        messages.success(request, _("%(count)s groups created by seed. Drag teams to change.") % {"count": count})
        _rebuild_games(request, first.groups.all())
    elif action == "draw_pots":
        count = max(1, min(8, int(P.get("count", 2)) if P.get("count", "").isdigit() else 2))
        if Game.objects.filter(group__stage=first).exclude(status=Game.SCHEDULED).exists():
            raise ValueError(_("Games have already been played"))
        teams_ = list(Team.objects.filter(tournament=t).select_related("club"))
        plan = {}
        even = _even_pot_counts(teams_, count)
        entered = {pot: [int(x) for x in re.split(r"[^0-9]+", P.get(f"pot_{pot}", "")) if x] for pot in even}
        # The numbers on the page were for another number of groups: spread the pots evenly instead.
        if P.get("pots_for", str(count)) != str(count) and any(len(c) != count for c in entered.values()):
            entered = even
        for pot, counts in entered.items():
            members = [tm for tm in teams_ if tm.pot == pot]
            if len(counts) != count:
                raise ValueError(_("Pot %(pot)s: enter one number per group (%(count)s numbers).") % {"pot": pot, "count": count})
            if sum(counts) > len(members):
                raise ValueError(_("Pot %(pot)s has only %(n)s teams.") % {"pot": pot, "n": len(members)})
            plan[pot] = (members, counts)
        if not plan:
            raise ValueError(_("No pots yet: fill them in on the Teams step."))
        groups_ = builder.pot_draw(plan, count, secrets.SystemRandom())
        first.groups.all().delete()
        for i, members in enumerate(groups_):
            g = Group.objects.create(stage=first, name=chr(65 + i), order=i)
            builder.set_group_members(g, [tm.id for tm in members])
        left = len(teams_) - sum(len(m) for m in groups_)
        messages.success(request, _("%(count)s groups drawn from the pots.") % {"count": count})
        _rebuild_games(request, first.groups.all())
        if left:
            messages.warning(request, ngettext("%(n)s team is not in a group yet.", "%(n)s teams are not in a group yet.", left) % {"n": left})
    elif action == "redraw":
        g = get_object_or_404(Group, pk=P.get("group"), stage__tournament=t)
        if g.games.exclude(status=Game.SCHEDULED).exists():
            raise ValueError(_("This group already has results"))
        g.draw_number = secrets.randbelow(10 ** 9) + 1
        g.save(update_fields=["draw_number"])
        builder.create_group_games(g)
        messages.success(request, _("New match-ups drawn for %(name)s. Times are set again on the Schedule step.") % {"name": g.name})
    elif action == "add_group":
        stage = get_object_or_404(Stage, pk=P.get("stage"), tournament=t)
        n = stage.groups.count()
        Group.objects.create(stage=stage, name=P.get("name") or chr(65 + n), order=n)
    elif action == "members":
        # JSON-like payload from the drag & drop board: group_<id> = comma separated team ids
        for g in first.groups.all():
            ids = [int(x) for x in P.get(f"group_{g.id}", "").split(",") if x.strip().isdigit()]
            current = [s.source.team_id for s in g.slots.select_related("source") if s.source.kind == Source.TEAM]
            if ids != current:
                if g.games.exclude(status=Game.SCHEDULED).exists():
                    raise ValueError(_("Group %(name)s already has results") % {"name": g.name})
                builder.set_group_members(g, ids)
                g.games.all().delete()
        messages.success(request, _("Groups saved."))
        _rebuild_games(request, first.groups.all())
    elif action == "settings":
        g = get_object_or_404(Group, pk=P.get("group"), stage__tournament=t)
        g.name = P.get("name", g.name).strip() or g.name
        g.rink_id = int(P["rink"]) if P.get("rink") else None
        g.schedule = P.get("schedule", g.schedule)
        if P.get("balance_by") in dict(Group.BALANCE):
            g.balance_by = P["balance_by"]
        if g.schedule == "partial" and g.balance_by == "pots" and not Team.objects.filter(
                pk__in=[s.source.team_id for s in g.slots.select_related("source") if s.source.kind == Source.TEAM],
                pot__isnull=False).exists():
            raise ValueError(_("No pots yet: fill them in on the Teams step."))
        gpt = P.get("games_per_team", "")
        g.games_per_team = max(1, min(int(gpt), 30)) if gpt.isdigit() else None
        if g.schedule == "partial" and not g.games_per_team:
            raise ValueError(_("Partial round robin: enter how many games each team plays."))
        rules_form = RulesForm(P, prefix=f"g{g.id}", inherit=True)
        if rules_form.is_valid():
            g.rules = rules_form.rules()
        g.save()
        update_all_strengths(t)
        messages.success(request, _("%(name)s saved.") % {"name": g.name})
        _rebuild_games(request, [g])
    elif action == "slots":
        # placement groups: positions filled from sources
        g = get_object_or_404(Group, pk=P.get("group"), stage__tournament=t)
        keys = [k for k in P.getlist("source") if k]
        g.slots.all().delete()
        for pos, key in enumerate(keys, start=1):
            src = builder.source_from_key(t, key)
            if src:
                GroupSlot.objects.create(group=g, position=pos, source=src)
        builder.cleanup_sources(t)
        messages.success(request, _("%(name)s saved.") % {"name": g.name})
    elif action == "delete_group":
        g = get_object_or_404(Group, pk=P.get("group"), stage__tournament=t)
        if g.games.exclude(status=Game.SCHEDULED).exists():
            raise ValueError(_("This group already has results"))
        g.delete()
        builder.cleanup_sources(t)
    elif action == "games":
        n = 0
        for g in Group.objects.filter(stage__tournament=t, stage__kind=Stage.GROUPS):
            n += builder.create_group_games(g)
        total = Game.objects.filter(tournament=t, group__stage__kind=Stage.GROUPS).count()
        messages.success(request, (_("Group games are ready: %(total)s games (%(n)s new or changed).") if n
                                   else _("Group games are ready: %(total)s games, nothing changed."))
                         % {"total": total, "n": n})
        refresh(t)
        return "manage_playoffs"
    refresh(t)


@admin_required
def playoffs(request, slug):
    t = get_object_or_404(Tournament, slug=slug)
    stage = t.stages.filter(kind=Stage.PLAYOFF).first() or Stage.objects.create(
        tournament=t, name="Playoffs", kind=Stage.PLAYOFF, order=max([s.order for s in t.stages.all()] + [0]) + 1)
    if request.method == "POST":
        try:
            go = None
            with transaction.atomic():
                go = _playoffs_action(request, t, stage)
                refresh(t)
        except ValueError as exc:
            messages.error(request, str(exc))
        return redirect(go or "manage_playoffs", t.slug)
    state = TournamentState(t)
    matchups = []
    for b in Bracket.objects.filter(stage__tournament=t).order_by("stage__order", "order"):
        rows = []
        for m in b.matchups.all():
            rows.append({"m": m, "home": m.home_source.as_key() if m.home_source else "",
                         "away": m.away_source.as_key() if m.away_source else "",
                         "games": m.games.count()})
        matchups.append({"b": b, "rows": rows, "rules_form": RulesForm(
            prefix=f"b{b.id}", inherit=True, initial_rules=b.rules,
            inherited=merge_rules(t.rules, b.stage.rules).as_dict())})
    playoff_groups = []
    for g in Group.objects.filter(stage=stage).prefetch_related("slots__source"):
        playoff_groups.append({"g": g, "slots": [(slot, slot.source.as_key()) for slot in g.slots.all()],
                               "games": g.games.count(), "last_place": (g.first_place or 1) + g.slots.count() - 1,
                               "rules_form": RulesForm(prefix=f"g{g.id}", inherit=True, initial_rules=g.rules,
                                                       inherited=merge_rules(t.rules, stage.rules).as_dict())})
    return render(request, "cup/manage/playoffs.html", ctx_for(
        t, "playoffs", stage=stage, matchups=matchups, playoff_groups=playoff_groups,
        playoff_tables=playoff_tables(state), duplicate_codes=builder.duplicate_codes(t), brackets=bracket_view(state),
        source_options=builder.source_options(t), team_count=t.teams.count(),
        remaining=len(builder.remaining_entrants(t)[0]), first_free=builder.remaining_entrants(t)[1]))


def _playoffs_action(request, t, stage):
    P = request.POST
    action = P.get("action")
    if action == "template":
        fmt = P.get("size", "4")
        size = int(fmt[0])
        remaining, first_free = builder.remaining_entrants(t)
        first = int(P["first_place"]) if (P.get("first_place") or "").isdigit() else first_free
        if (P.get("offset") or "").isdigit():
            entrants = builder.default_entrants(t, size, int(P["offset"]))
        else:
            entrants = (remaining + [""] * size)[:size]
            if len(remaining) < size:
                messages.warning(request, _("Only %(n)s teams are not in a playoff yet. Fill the empty spots below.")
                                 % {"n": len(remaining)})
        if fmt.endswith(("rr", "rr2")):
            g = builder.create_playoff_group(t, stage, P.get("name") or "Placement round", entrants, first or 1,
                                             "double" if fmt.endswith("rr2") else "single")
            messages.success(request, _("%(name)s created: %(size)s teams play each other, the table decides "
                                        "places %(a)s–%(b)s.")
                             % {"name": g.name, "size": size, "a": g.first_place, "b": g.first_place + size - 1})
            return
        b = builder.create_bracket(
            t, stage, P.get("name") or "Champions Playoff", size, first, int(P.get("best_of") or 1),
            int(P.get("final_best_of") or P.get("best_of") or 1), placement=P.get("placement") == "1",
            entrants=entrants,
            code_prefix=P.get("prefix", ""))
        if P.get("losers") == "1" and size == 8:
            builder.create_losers_bracket(t, stage, P.get("losers_name") or "Contenders Playoff", b,
                                          (first or 1) + 4, int(P.get("best_of") or 1))
        messages.success(request, _("%(name)s created. Check who plays where below.") % {"name": b.name})
    elif action == "add_matchup":
        b = get_object_or_404(Bracket, pk=P.get("bracket"), stage__tournament=t)
        n = b.matchups.count() + 1
        Matchup.objects.create(bracket=b, code=P.get("code") or f"M{n}", round_name=P.get("round_name", ""),
                               round=int(P.get("round") or 1), order=n)
    elif action == "add_bracket":
        Bracket.objects.create(stage=stage, name=P.get("name") or "Playoff", order=stage.brackets.count())
    elif action == "save":
        for m in Matchup.objects.filter(bracket__stage__tournament=t):
            if f"code_{m.id}" not in P:
                continue
            m.code = P.get(f"code_{m.id}", m.code).strip() or m.code
            m.round_name = P.get(f"round_name_{m.id}", "").strip()
            m.round = int(P.get(f"round_{m.id}") or 1)
            best_of = int(P.get(f"best_of_{m.id}") or 1)
            if best_of != m.best_of and m.games.exclude(status=Game.SCHEDULED).exists():
                raise ValueError(_("%(code)s: games already played, best-of can't change") % {"code": m.code})
            m.best_of = best_of if best_of in (1, 3, 5, 7) else 1
            m.winner_place = int(P[f"wp_{m.id}"]) if P.get(f"wp_{m.id}") else None
            m.loser_place = int(P[f"lp_{m.id}"]) if P.get(f"lp_{m.id}") else None
            m.home_source = builder.source_from_key(t, P.get(f"home_{m.id}"), m.home_source)
            m.away_source = builder.source_from_key(t, P.get(f"away_{m.id}"), m.away_source)
            m.save()
        for b in Bracket.objects.filter(stage__tournament=t):
            if P.get(f"bname_{b.id}"):
                b.name = P[f"bname_{b.id}"].strip()
            rules_form = RulesForm(P, prefix=f"b{b.id}", inherit=True)
            if rules_form.is_valid():
                b.rules = rules_form.rules()
            b.save()
        for g in Group.objects.filter(stage=stage):
            if f"gname_{g.id}" not in P:
                continue
            g.name = P[f"gname_{g.id}"].strip() or g.name
            g.first_place = int(P[f"gfp_{g.id}"]) if (P.get(f"gfp_{g.id}") or "").isdigit() else g.first_place
            schedule = P.get(f"gsched_{g.id}", g.schedule)
            rules_form = RulesForm(P, prefix=f"g{g.id}", inherit=True)
            if rules_form.is_valid():
                g.rules = rules_form.rules()
            g.save()
            for slot in g.slots.select_related("source"):
                key = P.get(f"slot_{slot.id}")
                if key:
                    builder.source_from_key(t, key, slot.source)
            if schedule != g.schedule:
                g.schedule = schedule
                g.save(update_fields=["schedule"])
                builder.create_group_games(g)
        update_all_strengths(t)
        builder.sync_game_codes(t)
        dupes = builder.duplicate_codes(t)
        if dupes:
            raise ValueError(_("Each game code may only be used once in the tournament, otherwise \"Winner/Loser "
                               "of …\" is ambiguous. Used more than once: %(codes)s. Give one of the brackets a "
                               "prefix, e.g. CH-F.") % {"codes": ", ".join(dupes)})
        if P.get("go") == "schedule":
            builder.cleanup_sources(t)
            _create_playoff_games(request, t, stage)
            return "manage_schedule"
        messages.success(request, _("Playoffs saved."))
    elif action == "delete_matchup":
        m = get_object_or_404(Matchup, pk=P.get("matchup"), bracket__stage__tournament=t)
        if m.games.exclude(status=Game.SCHEDULED).exists():
            raise ValueError(_("This matchup has results"))
        m.delete()
    elif action == "delete_group":
        g = get_object_or_404(Group, pk=P.get("group"), stage=stage)
        if g.games.exclude(status=Game.SCHEDULED).exists():
            raise ValueError(_("This round robin has results"))
        g.delete()
        builder.cleanup_sources(t)
    elif action == "delete_bracket":
        b = get_object_or_404(Bracket, pk=P.get("bracket"), stage__tournament=t)
        if Game.objects.filter(matchup__bracket=b).exclude(status=Game.SCHEDULED).exists():
            raise ValueError(_("This bracket has results"))
        b.delete()
    elif action == "games":
        builder.cleanup_sources(t)
        _create_playoff_games(request, t, stage)
        return "manage_schedule"
    builder.cleanup_sources(t)


def _create_playoff_games(request, t, stage):
    """Create missing playoff games; games that are already right (and their times) are kept."""
    n = 0
    for m in Matchup.objects.filter(bracket__stage__tournament=t):
        n += builder.create_matchup_games(m)
    for g in Group.objects.filter(stage=stage):
        n += builder.create_group_games(g)
    total = Game.objects.filter(tournament=t).filter(models.Q(matchup__isnull=False) | models.Q(group__stage=stage)).count()
    messages.success(request, (_("Playoffs saved. %(total)s playoff games (%(n)s new or changed). Now place them "
                                 "on the schedule.") if n else
                               _("Playoffs saved. %(total)s playoff games, nothing changed. Now place them on the "
                                 "schedule.")) % {"total": total, "n": n})


@admin_required
def schedule(request, slug):
    t = get_object_or_404(Tournament, slug=slug)
    rules = t.effective_rules
    if request.method == "POST":
        P = request.POST
        action = P.get("action")
        with transaction.atomic():
            if action == "generate":
                start = timezone.make_aware(datetime.combine(t.date, time.fromisoformat(P.get("start") or "09:00")))
                warnings = builder.generate_schedule(t, start, int(P.get("slot") or rules.slot_minutes),
                                                     assign_duty=P.get("duties") == "1",
                                                     only_unscheduled=P.get("only_new") == "1")
                for w in warnings:
                    messages.warning(request, w)
                messages.success(request, _("Schedule generated. Drag games to adjust."))
            elif action == "rebuild_groups":
                try:
                    _rebuild_games(request, builder.outdated_groups(t))
                except ValueError as exc:
                    messages.error(request, str(exc))
                refresh(t)
            elif action == "duties":
                for w in builder.auto_duties(t, overwrite=P.get("overwrite") == "1"):
                    messages.warning(request, w)
                refresh(t)
                messages.success(request, _("Duty teams assigned."))
            elif action == "shift":
                start = timezone.make_aware(datetime.combine(t.date, time.fromisoformat(P.get("from"))))
                n = builder.shift_from(t, start, int(P.get("minutes") or 0))
                messages.success(request, _("%(n)s games moved.") % {"n": n})
            elif action == "finish":
                if P.get("publish") == "1" and not t.published:
                    t.published = True
                    t.save(update_fields=["published"])
                    AuditLog.objects.create(tournament=t, user=request.user, action="publish")
                messages.success(request, (_("%(name)s is set up and everything is saved. It is visible to everyone.")
                                           if t.published else
                                           _("%(name)s is set up and everything is saved. It is only visible to "
                                             "admins.")) % {"name": t.name})
                return redirect("manage")
            elif action == "add_game":
                g = Game.objects.create(tournament=t, code=P.get("code") or "X")
                return redirect("manage_game", g.pk)
        return redirect("manage_schedule", t.slug)
    outdated = builder.outdated_groups(t)
    state = TournamentState(t)
    rinks, rows, unplaced = builder.grid(t, state)
    problems = builder.conflicts(t, state)
    from ..services.present import game_card

    cards = {g.id: game_card(state, g) for g in state.games}
    first_start = rows[0][0] if rows else None
    if rows:
        next_time = rows[-1][0] + timedelta(minutes=rules.slot_minutes)
    else:
        next_time = timezone.make_aware(datetime.combine(t.date, time(9, 0)))
    return render(request, "cup/manage/schedule.html", ctx_for(
        t, "schedule", rinks=rinks, rows=rows, unplaced=unplaced, problems=problems, cards=cards,
        rules=rules, first_start=first_start, next_time=next_time, outdated=outdated,
        problem_count=sum(len(v) for v in problems.values()),
        no_duty=sum(1 for g in state.games if g.status != Game.CANCELLED and not g.duty_source_id and not g.duty_team_id),
        no_time=len(unplaced)))


@admin_required
@require_POST
def move(request, slug):
    t = get_object_or_404(Tournament, slug=slug)
    game = get_object_or_404(Game, pk=request.POST.get("game"), tournament=t)
    if game.status != Game.SCHEDULED:
        return JsonResponse({"error": "Game already started"}, status=400)
    start = datetime.fromisoformat(request.POST["start"])
    if timezone.is_naive(start):
        start = timezone.make_aware(start)
    builder.move_game(game, start, int(request.POST["rink"]))
    return JsonResponse({"ok": True})


@admin_required
def game_edit(request, pk):
    game = get_object_or_404(Game.objects.select_related("tournament"), pk=pk)
    t = game.tournament
    before = snapshot(game)  # the form changes the game while validating
    form = GameEditForm(request.POST or None, instance=game)
    lang = 1 if (request.LANGUAGE_CODE or "en").startswith("de") else 0
    if request.method == "POST":
        P = request.POST
        action = P.get("action", "save")
        with transaction.atomic():
            if action == "save" and form.is_valid():
                game = form.save(commit=False)
                if not game.matchup_id or game.home_source_id:
                    if "home" in P:
                        game.home_source = builder.source_from_key(t, P.get("home"), game.home_source)
                        game.away_source = builder.source_from_key(t, P.get("away"), game.away_source)
                game.duty_source = builder.source_from_key(t, P.get("duty"), game.duty_source) if P.get("duty") else None
                if game.status == Game.FINISHED and not game.ended_at:
                    game.ended_at = clock.now()
                    game.finalized_by = request.user
                game.save()
                if game.status in (Game.FINISHED, Game.LIVE):
                    _fix_teams(game)
                    game.home_score, game.away_score = compute_score(game)
                    game.save(update_fields=["home_score", "away_score"])
                record_edit(game, request.user, before)
                messages.success(request, _("Saved."))
            elif action == "add_event":
                _fix_teams(game)
                kind = P.get("kind")
                own_goal = kind == "goal" and bool(P.get("own_goal")) and P.get("phase") != "so"
                penalty_shot = kind == "goal" and bool(P.get("penalty_shot")) and P.get("phase") != "so" and not own_goal
                alone = own_goal or penalty_shot
                assist = None if alone else P.get("assist") or None
                team_id = int(P.get("team"))
                seconds = None
                if P.get("minute"):
                    mm, _sep, ss = P["minute"].partition(":")
                    seconds = int(mm) * 60 + int(ss or 0)
                event = GameEvent.objects.create(
                    uuid=str(uuid4()), game=game, kind=kind, team_id=team_id, seconds=seconds,
                    phase=P.get("phase") or "reg", source="manual", created_by=request.user,
                    player_id=None if own_goal else P.get("player") or None, assist_id=assist,
                    assist_state="assisted" if assist else "none" if alone else P.get("assist_state") or "unknown",
                    penalty_shot=penalty_shot, own_goal=own_goal,
                    penalty_type=P.get("penalty_type", "") if kind == "penalty" else "",
                    penalty_reason=P.get("reason", "") if kind == "penalty" else "")
                update_strengths(game)
                game.home_score, game.away_score = compute_score(game)
                game.save(update_fields=["home_score", "away_score"])
                record(game, request.user, kind, uuid=event.uuid)
            elif action == "delete_event":
                event = get_object_or_404(GameEvent, game=game, pk=P.get("event"))
                if event.deleted_at is None:
                    event.deleted_at, event.deleted_by = clock.now(), request.user
                    event.save(update_fields=["deleted_at", "deleted_by"])
                    update_strengths(game)
                    game.home_score, game.away_score = compute_score(game)
                    game.save(update_fields=["home_score", "away_score"])
                    record(game, request.user, "delete_event", uuid=event.uuid)
            elif action == "delete_game":
                if game.status != Game.SCHEDULED:
                    messages.error(request, _("Only games that have not started can be deleted."))
                else:
                    game.delete()
                    refresh(t)
                    return redirect("manage_schedule", t.slug)
            refresh(t)
        return redirect("manage_game", game.pk)
    state = TournamentState(t)
    game = next(g for g in state.games if g.pk == game.pk)
    home, away = state.game_sides(game)
    events = game.events.filter(deleted_at__isnull=True).select_related("player", "assist", "team__club").in_order()
    players = {}
    for side in (home, away):
        if side.team:
            players[side.team.id] = list(TeamPlayer.objects.filter(team=side.team).select_related("person"))
    return render(request, "cup/manage/game.html", ctx_for(
        t, "schedule", game=game, form=form, home=home, away=away, events=events, players=players,
        source_options=builder.source_options(t, exclude_matchup=game.matchup),
        home_key=game.home_source.as_key() if game.home_source else "",
        away_key=game.away_source.as_key() if game.away_source else "",
        duty_key=game.duty_source.as_key() if game.duty_source else "",
        penalty_types=penalty_types(lang, game.rules.minor_minutes, game.rules.major_minutes,
                                    game.rules.personal_minutes),
        penalty_reasons=[(k, v[lang]) for k, v in PENALTY_REASONS.items()]))


def _fix_teams(game: Game):
    """Make sure a game being scored has its teams set (resolved now)."""
    if game.home_team_id and game.away_team_id:
        return
    state = TournamentState(game.tournament)
    g = next(x for x in state.games if x.pk == game.pk)
    home, away = state.game_sides(g)
    game.home_team, game.away_team = home.team, away.team
    game.save(update_fields=["home_team", "away_team"])


@admin_required
def delete_tournament(request, slug):
    t = get_object_or_404(Tournament, slug=slug)
    if request.method == "POST" and request.POST.get("confirm") == t.name:
        t.delete()
        messages.success(request, _("Tournament deleted."))
        return redirect("manage")
    return render(request, "cup/manage/delete.html", ctx_for(t, "basics"))



# --- printouts & export ------------------------------------------------------------------------

EXPORTS = {
    "schedule.pdf": ("application/pdf", "schedule"),
    "scoresheets.pdf": ("application/pdf", "game-reports"),
    "rosters.pdf": ("application/pdf", "teams"),
    "games.csv": ("text/csv; charset=utf-8", "games"),
    "events.csv": ("text/csv; charset=utf-8", "goals-penalties"),
}


def download(data: bytes, content_type: str, filename: str, inline: bool):
    from django.http import HttpResponse

    response = HttpResponse(data, content_type=content_type)
    response["Content-Disposition"] = f'{"inline" if inline else "attachment"}; filename="{filename}"'
    return response


@admin_required
def export(request, slug, kind):
    from django.http import Http404

    from ..services import printouts

    t = get_object_or_404(Tournament, slug=slug)
    if kind not in EXPORTS:
        raise Http404
    content_type, name = EXPORTS[kind]
    base_url = request.build_absolute_uri("/")
    data = {
        "schedule.pdf": lambda: printouts.schedule_pdf(t),
        "scoresheets.pdf": lambda: printouts.scoresheets_pdf(t, base_url),
        "rosters.pdf": lambda: printouts.rosters_pdf(t),
        "games.csv": lambda: printouts.games_csv(t),
        "events.csv": lambda: printouts.events_csv(t),
    }[kind]()
    ext = kind.rsplit(".", 1)[1]
    return download(data, content_type, f"{t.slug}-{name}.{ext}", inline=ext == "pdf")


@admin_required
def game_scoresheet(request, pk):
    from ..services import printouts

    game = get_object_or_404(Game.objects.select_related("tournament"), pk=pk)
    data = printouts.scoresheets_pdf(game.tournament, request.build_absolute_uri("/"), [game.id])
    return download(data, "application/pdf", f"{game.tournament.slug}-{game.code or game.id}.pdf", inline=True)
