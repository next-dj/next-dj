from __future__ import annotations

from typing import TYPE_CHECKING

from django.urls import reverse


if TYPE_CHECKING:
    from collections.abc import Callable

    from django.http import HttpRequest
    from django.http.response import HttpResponseBase


APP_HOST = "localhost"
GO_HOST = "go.localhost"
GO_URLCONF = "config.go_urls"


def on_go(request: HttpRequest) -> bool:
    """Return whether `request` came to the host of the short links."""
    return request.get_host().partition(":")[0] == GO_HOST


class GoHostMiddleware:
    """Answer the host of the short links from a URLconf of its own."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        """Keep the next handler."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        """Name the URLconf before anything resolves the path."""
        if on_go(request):
            request.urlconf = GO_URLCONF
        return self.get_response(request)


def _origin(request: HttpRequest, host: str) -> str:
    """Return the origin of `host` on the scheme and the port of `request`."""
    port = request.get_host().partition(":")[2]
    return f"{request.scheme}://{host}" + (f":{port}" if port else "")


def app_url(request: HttpRequest) -> str:
    """Return the address of the shortener itself, for a page of the other host."""
    return f"{_origin(request, APP_HOST)}/"


def go_url(request: HttpRequest, slug: str) -> str:
    """Return the short address of `slug`, reversed in the URLconf of its host."""
    path = reverse("slug_redirect", urlconf=GO_URLCONF, kwargs={"slug": slug})
    return f"{_origin(request, GO_HOST)}{path}"


def site_url(request: HttpRequest | None) -> str:
    """Return the published origin of the host `request` came to."""
    if request is not None and on_go(request):
        return "https://go.short.example"
    return "https://short.example"
