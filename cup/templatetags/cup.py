from django import template
from django.utils.html import format_html

from .. import policies
from django.utils.translation import get_language

from ..engine.penalties import PENALTY_REASONS, penalty_label
from ..engine.standings import TIEBREAKERS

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


@register.filter
def tiebreaker(key):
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
