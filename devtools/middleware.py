"""Local testing only: act as any user without a password (see the bar at the top)."""

from django.contrib.auth.models import AnonymousUser

from cup.models import User


class ActAsMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        act_as = request.session.get("act_as")
        if act_as == "anon":
            request.user = AnonymousUser()
        elif act_as:
            user = User.objects.filter(pk=act_as).first()
            if user:
                request.user = user
        return self.get_response(request)
