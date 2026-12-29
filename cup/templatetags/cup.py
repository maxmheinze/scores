from django import template
from django.templatetags.static import static
from django.utils.html import format_html

from .. import policies
from django.utils.translation import get_language, gettext_lazy

from ..engine.penalties import PENALTY_REASONS, penalty_label
from ..models.tournaments import ordinal
from ..engine.standings import COIN_TOSS, TIEBREAKERS

register = template.Library()


@register.simple_tag
def logo(team=None, url="", name="", size="md"):
    """Team logo or a neutral placeholder with initials."""
    if team is not None:
        url = url or team.logo_url
        name = name or team.display_name
    if url:
        return format_html('<img class="logo logo-{}" src="{}" alt="" loading="lazy">', size, url)
    initials = "".join(w[0] for w in (name or "?").split()[:2]).upper() if name else ""
    return format_html('<span class="logo logo-{} logo-empty" aria-hidden="true">{}</span>', size, initials)


@register.simple_tag(takes_context=True)
def avatar(context, person, size="sm"):
    """Profile picture, or a grey floorball for people without one (visitors always see the ball)."""
    request = context.get("request")
    user = request.user if request else None
    photo = None
    if person is not None and policies.can_see_photos(user):
        photo = person.photo if size == "lg" else (person.photo_small or person.photo)
    url = photo.url if photo else static("cup/img/floorball.svg")
    return format_html('<img class="avatar avatar-{}{}" src="{}" alt="" loading="lazy">', size,
                       "" if photo else " avatar-none", url)


@register.filter(name="ordinal")
def ordinal_filter(n):
    """3 -> 3rd, German 3."""
    return ordinal(n)


@register.filter
def mmss(seconds):
    if seconds is None or seconds == "":
        return ""
    seconds = int(seconds)
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


@register.filter
def pct(value):
    if value is None:
        return ""
    return f"{round(value * 100)}%"


@register.filter
def chance(value):
    """A simulated chance: never a hard 0 % or 100 %, as the simulation can't be sure."""
    if value is None:
        return ""
    if value >= 0.995:
        return ">99%"
    if value <= 0.005:
        return "<1%"
    return f"{round(value * 100)}%"


@register.filter
def get(mapping, key):
    try:
        return mapping.get(key)
    except AttributeError:
        return None


def _lang() -> int:
    return 1 if (get_language() or "en").startswith("de") else 0


@register.filter
def penalty_type(key, game=None):
    """Penalty label with the minutes of the game's rules: {{ e.penalty_type|penalty_type:game }}."""
    if game is not None:
        r = game.rules
        return penalty_label(key, _lang(), r.minor_minutes, r.major_minutes, r.personal_minutes)
    return penalty_label(key, _lang())


@register.filter
def penalty_reason(key):
    return PENALTY_REASONS.get(key, (key, key))[_lang()]


TIEBREAKER_SHORT = {
    "h2h_points": gettext_lazy("H2H Pts"), "h2h_gd": gettext_lazy("H2H GD"), "h2h_gf": gettext_lazy("H2H GF"),
    "gd": gettext_lazy("GD"), "gf": gettext_lazy("GF"), "wins": gettext_lazy("W"),
    "fewer_losses": gettext_lazy("L"), "pim": gettext_lazy("PIM"), "seed": gettext_lazy("Seed"),
    "opp_pts": gettext_lazy("SOS"), "opp_gd": gettext_lazy("Opp. GD"), "opp_gf": gettext_lazy("Opp. GF"),
    "coin": gettext_lazy("Coin"),
}


@register.filter
def tiebreaker_short(key):
    return TIEBREAKER_SHORT.get(key, key)


@register.filter
def tiebreaker(key):
    if key == "coin":
        return COIN_TOSS
    return TIEBREAKERS.get(key, key)


@register.simple_tag(takes_context=True)
def person_name(context, person):
    if person is None:
        return "Unknown"
    user = context.get("request").user if context.get("request") else None
    return person.full_name if policies.can_see_full_names(user) else person.public_name


@register.filter
def is_admin(user):
    return policies.is_admin(user)


@register.filter
def is_cup_admin(user, tournament):
    return policies.is_cup_admin(user, tournament)
