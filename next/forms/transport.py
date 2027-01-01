"""The transports a form action admits and the marks that carry the choice.

An action answers over HTTP alone unless it opts in, since a socket sets no cookie.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from http import HTTPStatus
from typing import TYPE_CHECKING, Final, Literal, NoReturn, cast

from django.db import connections
from django.http import HttpResponse

from next.identity import SessionView, session_key, view_session

from .errors import SessionRotationError
from .registration import registration_diagnostics


if TYPE_CHECKING:
    from django.contrib.sessions.backends.base import SessionBase
    from django.http import HttpRequest


type Transport = Literal["http", "any"]

TRANSPORTS: Final[tuple[Transport, ...]] = ("http", "any")
TRANSPORT_ATTR: Final = "data-next-transport"
TRANSPORT_HEADER: Final = "X-Next-Transport"
TRANSPORT_SCOPE_KEY: Final = "next.transport"
ACTION_KIND: Final = "action"
MISDIRECTED: Final = HTTPStatus.MISDIRECTED_REQUEST
ROTATION: Final = "session"
UNGUARDED: Final = "unguarded"
DISPATCHED_SCOPE_KEY: Final = "next.dispatched"


def checked_transport(value: object, owner: str) -> Transport:
    """Return a declared transport, or record an unknown one and fall back to HTTP."""
    for transport in TRANSPORTS:
        if value == transport:
            return transport
    registration_diagnostics.invalid_transport.append((owner, str(value)))
    return "http"


def tunneled(request: "HttpRequest") -> bool:
    """Whether a request reached Django through a tunnel rather than plain HTTP.

    The tunnel marks the ASGI scope it builds, a key no HTTP client can set.
    """
    scope = getattr(request, "scope", None)
    if not isinstance(scope, Mapping):
        return False
    transport: object = scope.get(TRANSPORT_SCOPE_KEY, "http")
    return transport != "http"


@dataclass(slots=True)
class DispatchMark:
    """Whether a tunneled request reached the action dispatch, shared through the scope.

    A reply without it never reached an action, so the client may send it again.
    """

    reached: bool = False


def mark_dispatched(request: "HttpRequest") -> None:
    """Record on the tunnel's mark that the request reached the action dispatch."""
    scope = getattr(request, "scope", None)
    mark = scope.get(DISPATCHED_SCOPE_KEY) if isinstance(scope, Mapping) else None
    if isinstance(mark, DispatchMark):
        mark.reached = True


def dispatches_actions(view: object) -> bool:
    """Whether a resolved view is the form action dispatch, the one tunnel target."""
    return getattr(view, "next_access_kind", None) == ACTION_KIND


def http_only() -> HttpResponse:
    """Refuse a tunneled request to an action that answers over HTTP only.

    Nothing ran, so the client may send the same request again over HTTP.
    """
    return _misdirected("http")


def _misdirected(mark: str) -> HttpResponse:
    """Refuse a tunneled request, its `mark` naming why the tunnel cannot serve it."""
    response = HttpResponse(status=MISDIRECTED)
    response[TRANSPORT_HEADER] = mark
    return response


class SessionPin:
    """The key a tunneled action's session started with and the rotations it refused."""

    __slots__ = ("key", "refused", "request", "view")

    def __init__(self, request: "HttpRequest") -> None:
        """Note the session key the request holds before the action runs."""
        self.request = request
        self.key = session_key(request)
        self.refused = False
        self.view: SessionView | None = None

    @property
    def rotated(self) -> bool:
        """Whether the action tried a rotation or left the request another key."""
        return self.refused or session_key(self.request) != self.key

    def refuse(self) -> NoReturn:
        """Record the attempt and raise before the store writes."""
        self.refused = True
        raise SessionRotationError

    def discard(self) -> None:
        """Put the pinned view back on the request and discard every write it holds.

        A store the action put in its place leaves the request unsaved.
        """
        view = self.view
        if view is not None:
            self.request.session = cast("SessionBase", view)
            view.discard()


def pin_session(request: "HttpRequest") -> SessionPin:
    """Put the session of a request behind a view that raises on any rotation.

    The store keeps its class and salt, and the pin compares the key after the action.
    """
    pin = SessionPin(request)
    pin.view = view_session(request, pin.refuse)
    return pin


def roll_back(request: "HttpRequest") -> None:
    """Mark the `ATOMIC_REQUESTS` transaction of the view for rollback, like a raise."""
    view = getattr(request.resolver_match, "func", None)
    exempt = getattr(view, "_non_atomic_requests", ())
    for connection in connections.all(initialized_only=True):
        if (
            connection.settings_dict["ATOMIC_REQUESTS"]
            and connection.alias not in exempt
            and connection.in_atomic_block
        ):
            connection.set_rollback(True)


def rotation_refused() -> HttpResponse:
    """Answer a tunneled action that rotated the session, so the browser reloads."""
    return _misdirected(ROTATION)


def claim_refused() -> HttpResponse:
    """Refuse a tunneled form no store claimed, as the runtime repeats a lost one.

    Nothing ran, so the client sends it over HTTP, where it repeats none by itself.
    """
    return _misdirected(UNGUARDED)


__all__ = [
    "ACTION_KIND",
    "DISPATCHED_SCOPE_KEY",
    "MISDIRECTED",
    "ROTATION",
    "TRANSPORTS",
    "TRANSPORT_ATTR",
    "TRANSPORT_HEADER",
    "TRANSPORT_SCOPE_KEY",
    "UNGUARDED",
    "DispatchMark",
    "SessionPin",
    "Transport",
    "checked_transport",
    "claim_refused",
    "dispatches_actions",
    "http_only",
    "mark_dispatched",
    "pin_session",
    "roll_back",
    "rotation_refused",
    "tunneled",
]
