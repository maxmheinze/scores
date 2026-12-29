class SecurityHeadersMiddleware:
    """Content-Security-Policy and a few other headers. All scripts and styles are self-hosted."""

    CSP = (
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self'; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
        "base-uri 'self'; form-action 'self'"
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if not request.path.startswith("/django-admin/"):
            response.setdefault("Content-Security-Policy", self.CSP)
        response.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        return response


def client_ip(request) -> str:
    """The visitor's IP for login rate limiting (django-axes). In production gunicorn only listens on
    127.0.0.1 behind nginx, which sets X-Real-IP itself (a visitor can't fake it)."""
    return request.META.get("HTTP_X_REAL_IP") or request.META.get("REMOTE_ADDR", "")


class ChoosePasswordMiddleware:
    """Someone logging in with a password an organiser made (shown once, passed on in the team chat)
    first chooses an own one, like on Zuluru. Everything else waits until then."""

    FREE = ("/account/setup/", "/logout/", "/static/", "/media/", "/jsi18n/", "/i18n/", "/dev/")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if (user is not None and user.is_authenticated and user.must_change_password
                and not request.session.get("act_as") and not request.path.startswith(self.FREE)):
            from django.shortcuts import redirect

            return redirect("account_setup")
        return self.get_response(request)


class ZuluruRedirectMiddleware:
    """Links to the old Zuluru (shared in chats, bookmarks, printouts) keep working after the switch.

    Pages that exist here (cups, teams, players, games) redirect to their new page, found by the
    Zuluru id kept at the import; franchises go to the list of clubs. Everything else Zuluru had
    goes to the start page, so that nobody ends up in the archived Zuluru by accident."""

    # first path segment of Zuluru (CakePHP) pages; none of them is a path of this site
    PREFIXES = {
        "affiliates", "all", "badges", "categories", "contacts", "divisions", "events", "facilities",
        "fields", "franchises", "game_slots", "games", "help", "holidays", "leagues", "locations", "maps",
        "newsletters", "notes", "people", "plugins", "pools", "questionnaires", "questions", "regions",
        "registrations", "rules", "settings", "subscriptions", "task_slots", "tasks", "team_events",
        "teams", "upload", "users", "waivers",
    }
    # Zuluru had one division per league; division id -> league id (old Zuluru is frozen, so fixed)
    DIVISION_LEAGUE = {1: 1, 4: 4, 7: 6, 8: 7, 12: 9, 13: 10, 14: 11}

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        parts = request.path.strip("/").split("/")
        if parts[0] in self.PREFIXES:
            return self.redirect(request, parts)
        return self.get_response(request)

    def redirect(self, request, parts):
        from django.http import HttpResponsePermanentRedirect, HttpResponseRedirect
        from django.urls import reverse

        target = self.new_page(parts[0], parts[1] if len(parts) > 1 else "index", request.GET)
        if target:
            return HttpResponsePermanentRedirect(target)
        return HttpResponseRedirect(reverse("home"))  # temporary: browsers must not remember it

    def new_page(self, controller, action, query):
        from django.urls import reverse

        from .models import Game, Person, Team, Tournament

        def num(key):
            value = query.get(key, "")
            return int(value) if value.isdigit() else None

        if controller == "leagues" and action == "index" and not query:
            return reverse("archive")
        if controller == "franchises":  # Zuluru's clubs; their ids were not kept
            return reverse("club_list")
        if controller in ("leagues", "divisions"):
            league = num("league") if controller == "leagues" else self.DIVISION_LEAGUE.get(num("division"))
            t = Tournament.objects.filter(legacy_id=league).first() if league else None
            if t:
                name = {"standings": "standings", "stats": "stats"}.get(action, "games")
                return reverse(name, args=[t.slug])
        elif controller == "teams" and num("team"):
            team = Team.objects.filter(legacy_id=num("team")).first()
            if team:
                return reverse("team", args=[team.pk])
        elif controller == "people" and num("person"):
            person = Person.objects.filter(legacy_id=num("person")).first()
            if person:
                return reverse("player", args=[person.pk])
        elif controller == "games" and num("game"):
            game = Game.objects.filter(legacy_id=num("game")).first()
            if game:
                return reverse("game", args=[game.pk])
        elif controller == "users" and action == "login":
            return reverse("login")
        elif controller == "users" and action in ("reset_password", "password_reset"):
            return reverse("password_reset")
        return None
