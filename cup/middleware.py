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
