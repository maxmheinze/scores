from django.conf import settings

from cup import clock
from cup.models import Official, TeamPlayer, User
from cup.services.present import current_tournament


def page_tournament(request):
    """The tournament of the page being viewed (so the bar simulates SC6 on SC6's pages)."""
    from cup.models import Game, Team, Tournament

    match = getattr(request, "resolver_match", None)
    kwargs = match.kwargs if match else {}
    name = match.url_name if match else ""
    try:
        if "slug" in kwargs and name != "club":
            return Tournament.objects.filter(slug=kwargs["slug"]).first()
        if "pk" in kwargs and name in ("game", "game_board", "secretariat", "manage_game"):
            return Tournament.objects.filter(games__pk=kwargs["pk"]).first()
        if "pk" in kwargs and name in ("team", "team_players"):
            return Tournament.objects.filter(teams__pk=kwargs["pk"]).first()
    except (ValueError, TypeError):
        return None
    return None


def devbar(request):
    if not settings.DEV_TOOLS:
        return {}
    t = page_tournament(request) or current_tournament(request.user)
    personas = [("anon", "Visitor (not logged in)")]
    for u in User.objects.filter(is_staff=True, is_active=True)[:3]:
        name = u.person.full_name if hasattr(u, "person") else u.username
        personas.append((str(u.pk), f"Admin · {name}"))
    if t:
        officials = Official.objects.filter(tournament=t).select_related("team__club", "user__person")
        for o in sorted(officials, key=lambda o: o.team.display_name):
            name = o.user.person.full_name if hasattr(o.user, "person") else o.user.username
            personas.append((str(o.user_id), f"Official · {o.team.short} · {name}"))
        for u in t.cup_admins.select_related("person"):
            personas.append((str(u.pk), f"Cup admin · {u.display_name}"))
        official_ids = {o.user_id for o in officials}
        seen = set()
        for tp in TeamPlayer.objects.filter(team__tournament=t, person__user__isnull=False).select_related(
                "team__club", "person__user").order_by("team__club__name"):
            if tp.team_id in seen or tp.person.user_id in official_ids:
                continue
            seen.add(tp.team_id)
            personas.append((str(tp.person.user_id), f"Player · {tp.team.short} · {tp.person.full_name}"))
    from .models import DevState

    state = DevState.load()
    from cup.services.demo import DEMO_NAME

    return {"dev": {"personas": personas, "acting": request.session.get("act_as", ""), "tournament": t,
                    "demo_name": DEMO_NAME,
                    "fake": state.fake_now is not None, "now": clock.now(), "speed": state.speed}}
