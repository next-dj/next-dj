"""Settle lazy request state before parallel jobs share it, then spot their writes."""

import functools
from dataclasses import dataclass
from typing import Final

from django.contrib.messages.api import get_messages
from django.contrib.messages.storage.base import BaseStorage
from django.http import HttpRequest
from django.middleware.csrf import get_token
from django.utils.functional import SimpleLazyObject

from next.csrf import seed_secret, token_secret
from next.defer.markers import Effects
from next.identity import (
    RequestSession,
    SessionView,
    bind_user,
    request_session,
    view_session,
)
from next.transactions.policy import SAFE_METHODS
from next.utils import middleware_installed


AUTHENTICATION: Final = "django.contrib.auth.middleware.AuthenticationMiddleware"
SESSIONS: Final = "django.contrib.sessions.middleware.SessionMiddleware"
MESSAGES: Final = "django.contrib.messages.middleware.MessageMiddleware"
CSRF: Final = "django.middleware.csrf.CsrfViewMiddleware"


@dataclass(frozen=True, slots=True)
class Settled:
    """The request state a side-effect check compares a finished job against."""

    session_key: str | None = None
    session_modified: bool = False
    messages_used: bool = False
    csrf_secret: str | None = None


def _session(request: HttpRequest) -> RequestSession | None:
    return request_session(request) if middleware_installed(SESSIONS) else None


def _messages(request: HttpRequest) -> BaseStorage | None:
    if not middleware_installed(MESSAGES):
        return None
    storage = get_messages(request)
    return storage if isinstance(storage, BaseStorage) else None


def request_state(request: HttpRequest) -> Settled:
    """Return the session key, the flags and the CSRF secret, read without loading.

    The secret is the one `CsrfViewMiddleware` sends back as the cookie.
    """
    session = _session(request)
    storage = _messages(request)
    return Settled(
        session_key=None if session is None else session.session_key,
        session_modified=session is not None and session.modified,
        messages_used=storage is not None and storage.used,
        csrf_secret=token_secret(request),
    )


def _read_user(view: SessionView, user: object) -> object:
    """Count the session read, as resolving the user would have, and return the user."""
    view.accessed = True
    return user


def _settled_user(request: HttpRequest) -> object | None:
    """Load the request's user through whatever set it, None without one to load."""
    if not middleware_installed(AUTHENTICATION):
        return None
    user = getattr(request, "user", None)
    if user is not None:
        getattr(user, "is_authenticated", None)
    return user


def _settle_quietly(request: HttpRequest, session: RequestSession | None) -> None:
    """Load the session and the user beneath a view that counts only the jobs' reads.

    A job that reads either marks it read itself, so `Vary: Cookie` follows a real read.
    A user load that rotated or wrote the session keeps it read, as its cookie changes.
    """
    if session is None:
        return
    if session.accessed:
        session.keys()
        _bind(request, _settled_user(request))
        return
    key = session.session_key
    modified = session.modified
    session.keys()
    user = _settled_user(request)
    wrote = session.session_key != key or session.modified != modified
    view = view_session(request, accessed=wrote)
    if view is not None and user is not None:
        bind_user(request, SimpleLazyObject(functools.partial(_read_user, view, user)))


def _bind(request: HttpRequest, user: object | None) -> None:
    """Hand a loaded user to `request.auser` too, so a job awaits no second load."""
    if user is not None:
        bind_user(request, user)


def settle_request(
    request: HttpRequest, *, stream: bool, shared: bool = False
) -> Settled:
    """Force the lazy request state jobs share, on the request thread before the first.

    A `shared` page loads its session unmarked, and only a stream marks the CSRF cookie.
    """
    session = _session(request)
    if shared:
        _settle_quietly(request, session)
    else:
        _bind(request, _settled_user(request))
        if session is not None:
            session.keys()
        storage = _messages(request)
        if storage is not None:
            len(storage)
    if request.method not in SAFE_METHODS:
        getattr(request, "POST", None)
        getattr(request, "FILES", None)
    if stream and middleware_installed(CSRF):
        get_token(request)
    elif middleware_installed(CSRF):
        seed_secret(request)
    return request_state(request)


def effects(request: HttpRequest, before: Settled) -> Effects:
    """Return the request-state writes a job made since `before`, by attribute reads.

    A CSRF secret first minted by the job is no write, a rotated one is.
    """
    after = request_state(request)
    return Effects(
        session_modified=after.session_modified and not before.session_modified,
        session_key_changed=after.session_key != before.session_key,
        messages_used=after.messages_used and not before.messages_used,
        csrf_changed=before.csrf_secret is not None
        and after.csrf_secret != before.csrf_secret,
    )


__all__ = ["Settled", "effects", "request_state", "settle_request"]
