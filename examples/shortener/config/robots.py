from django.http import HttpRequest

from config.hosts import on_go
from next.seo import RobotsRule


def rules(request: HttpRequest) -> list[RobotsRule]:
    """Fence the redirects, which on their own host start at the root."""
    return [RobotsRule(disallow="/" if on_go(request) else "/s/")]
