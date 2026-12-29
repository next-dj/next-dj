"""The router clear on login, logout and a cycled session, and its directives."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from django.conf import settings

from next.conf.router import router_enabled
from next.identity import in_cookie, session_ended
from next.partial.headers import ROUTER
from next.requests import held_next, next_of
from next.router.signals import router_cleared
from next.utils import announce

from .state import Routing


if TYPE_CHECKING:
    from django.http import HttpRequest
    from django.http.response import HttpResponseBase


CLEAR: Final = "clear"
"""The `X-Next-Router` directive that flushes every prefetch and snapshot."""

NO_SNAPSHOT: Final = "no_snapshot"
"""The `X-Next-Router` directive that keeps a page out of history snapshots."""


def _clear_reason(request: HttpRequest) -> str | None:
    """Return the clear reason of `request`, creating no namespace."""
    held = held_next(request)
    return None if held is None else held.router_clear


def router_clear(request: HttpRequest, reason: str = "policy") -> None:
    """Tell the client router to flush every prefetch and snapshot on this response.

    A login, a logout and a session key cycle send it on their own.
    """
    if _clear_reason(request) is not None:
        return
    next_of(request).router_clear = reason
    announce(router_cleared, Routing, reason=reason, request=request)


def clear_on_login(*, request: HttpRequest, **kwargs: object) -> None:
    """Mark the request a user logged in on, as `user_logged_in` reports it."""
    router_clear(request, "login")


def clear_on_logout(*, request: HttpRequest, **kwargs: object) -> None:
    """Mark the request a user logged out on, as `user_logged_out` reports it."""
    router_clear(request, "logout")


def _cycled(request: HttpRequest, session: object) -> bool:
    """Whether `session` changed its key during `request`, or was found ended.

    A signed-cookie session names its data, so its key moves on every write. A login or
    a logout cleared the router already, as its signal came.
    """
    if session_ended(request):
        return True
    sent = request.COOKIES.get(settings.SESSION_COOKIE_NAME)
    if sent is None or getattr(session, "session_key", None) == sent:
        return False
    return not in_cookie(session)


def clearing(request: HttpRequest) -> bool:
    """Whether the response to `request` clears the router, a cycled session too."""
    held = held_next(request)
    if held is not None and held.router_clear is not None:
        return True
    session = getattr(request, "session", None)
    if session is None or not _cycled(request, session):
        return False
    router_clear(request, "session")
    return True


def directives(request: HttpRequest, *, snapshot: bool = True) -> tuple[str, ...]:
    """Return the `X-Next-Router` directives the response to `request` carries."""
    found: list[str] = []
    if clearing(request):
        found.append(CLEAR)
    if not snapshot:
        found.append(NO_SNAPSHOT)
    return tuple(found)


def stamp(
    response: HttpResponseBase, request: HttpRequest, *, snapshot: bool = True
) -> HttpResponseBase:
    """Set `X-Next-Router` on `response` when the router is on and a directive holds."""
    if not router_enabled():
        return response
    found = directives(request, snapshot=snapshot)
    if found:
        response[ROUTER] = ", ".join(found)
    return response


def stamp_action(response: HttpResponseBase, request: HttpRequest) -> HttpResponseBase:
    """Set the `clear` of `request` on the response of an action, the router on or off.

    The runtime reads the end of a session from it, and a form works without the router.
    """
    if clearing(request):
        response[ROUTER] = CLEAR
    return response


__all__ = [
    "CLEAR",
    "NO_SNAPSHOT",
    "clear_on_login",
    "clear_on_logout",
    "clearing",
    "directives",
    "router_clear",
    "stamp",
    "stamp_action",
]
