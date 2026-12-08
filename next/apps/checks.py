"""System checks for next-dj template engine wiring."""

from __future__ import annotations

from typing import Final

from django.conf import settings
from django.core.checks import CheckMessage, Tags
from django.core.exceptions import ImproperlyConfigured
from django.template import engines

from next.checks import NEXT, CheckCode, declared_codes, register
from next.csrf import csrf_header_name, token_contract
from next.djx import (
    APP_DIRECTORIES_LOADER,
    CACHED_LOADER,
    FILESYSTEM_LOADER,
    Backend,
    DialectLoader,
    backend,
)
from next.pages.checks.responses import shared_page_paths
from next.pages.responses import SHARED_CACHE_GUARD
from next.utils import is_middleware

from .areas import CODE_MODULES
from .codes import (
    E_APPS_CSRF_HEADER_UNSENDABLE,
    E_APPS_CSRF_TOKEN_STATE_UNREADABLE,
    E_APPS_SHARED_CACHE_GUARD_MISPLACED,
    E_APPS_SHARED_CACHE_GUARD_MISSING,
    E_APPS_TEMPLATES_BACKEND_MISSING,
    E_APPS_TEMPLATES_LOADER_FOREIGN,
    W_APPS_SILENCED_CHECK_UNKNOWN,
)


_LOADER_HINT: Final = (
    f"List only {FILESYSTEM_LOADER}, {APP_DIRECTORIES_LOADER} and {CACHED_LOADER}, "
    f"or drop the loaders option. {CACHED_LOADER} may wrap any other loader, as "
    "Django's cached loader does."
)
_UPDATE_CACHE: Final = "django.middleware.cache.UpdateCacheMiddleware"
_GUARD_HINT: Final = (
    f"List {SHARED_CACHE_GUARD} first in settings.MIDDLEWARE, or directly below "
    "UpdateCacheMiddleware where that is listed."
)


@register(Tags.templates, NEXT)
def check_templates_backend(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Require a `TEMPLATES` entry that names the next.dj template backend."""
    try:
        backend()
    except ImproperlyConfigured as error:
        return [E_APPS_TEMPLATES_BACKEND_MISSING.emit(str(error), obj=settings)]
    return []


def _foreign_loaders(configured: Backend) -> list[str]:
    """Return the loaders of `configured` that compile outside the dialect."""
    return [
        f"{type(loader).__module__}.{type(loader).__qualname__}"
        for loader in configured.engine.template_loaders
        if not isinstance(loader, DialectLoader)
    ]


@register(Tags.templates, NEXT)
def check_templates_loaders(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Require every loader of a framework backend to compile in the dialect."""
    return [
        E_APPS_TEMPLATES_LOADER_FOREIGN.emit(
            f"The TEMPLATES entry {configured.name!r} lists the loaders "
            f"{', '.join(foreign)}, which compile outside the next.dj dialect, so a "
            "framework tag they read stays on one line and a {% cache %} around a "
            "deferred call goes unseen.",
            hint=_LOADER_HINT,
            obj=settings,
        )
        for configured in engines.all()
        if isinstance(configured, Backend) and (foreign := _foreign_loaders(configured))
    ]


def _silences_nothing(entry: str) -> CheckMessage:
    """Build the warning for a `SILENCED_SYSTEM_CHECKS` entry that silences nothing."""
    return W_APPS_SILENCED_CHECK_UNKNOWN.emit(
        f"SILENCED_SYSTEM_CHECKS lists {entry!r}, which is no check id of "
        "next-dj, so it silences nothing.",
        hint="Correct the entry or remove it. `manage.py check` prints the id "
        "of every message, and the system checks reference lists them all.",
        obj=settings,
    )


@register(NEXT)
def check_silenced_checks_known(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn on a `SILENCED_SYSTEM_CHECKS` entry that names no declared `next.` id."""
    known = {
        code.id for module in CODE_MODULES for code in declared_codes(module).values()
    }
    unknown = dict.fromkeys(
        str(entry)
        for entry in getattr(settings, "SILENCED_SYSTEM_CHECKS", [])
        if isinstance(entry, str | CheckCode)
        and str(entry).startswith("next.")
        and str(entry) not in known
    )
    return [_silences_nothing(entry) for entry in unknown]


def _guard_position(middleware: list[str]) -> int | None:
    """Return where the shared cache guard or a subclass sits, `None` when unlisted."""
    for index, entry in enumerate(middleware):
        if is_middleware(entry, SHARED_CACHE_GUARD):
            return index
    return None


def _misplaced(middleware: list[str], position: int) -> list[str]:
    """Return what keeps the guard at `position` from settling the final response."""
    above = [
        entry
        for entry in middleware[:position]
        if not is_middleware(entry, _UPDATE_CACHE)
    ]
    below = [
        entry
        for entry in middleware[position + 1 :]
        if is_middleware(entry, _UPDATE_CACHE)
    ]
    problems = []
    if above:
        problems.append(
            f"{', '.join(above)} above it, where a cookie reaches a response the "
            "guard already let a shared cache store"
        )
    if below:
        problems.append(
            f"{', '.join(below)} below it, where no page is shared yet, so it "
            "stores none"
        )
    return problems


@register(NEXT)
def check_shared_cache_guard(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Require the guard on the last seam of the response where a page is shared.

    Only `UpdateCacheMiddleware` may sit above it, to store what the guard settled.
    """
    pages = shared_page_paths()
    if not pages:
        return []
    declared = (
        f"{len(pages)} routed pages declare a cache a CDN may hold, {pages[0]} "
        "among them"
    )
    middleware = list(settings.MIDDLEWARE)
    position = _guard_position(middleware)
    if position is None:
        return [
            E_APPS_SHARED_CACHE_GUARD_MISSING.emit(
                f"{declared}, but settings.MIDDLEWARE does not list "
                f"{SHARED_CACHE_GUARD}. A page only offers its shared cache and "
                "that middleware alone grants it, on the final response, so every "
                "such page is sent with Cache-Control: private.",
                hint=_GUARD_HINT,
                obj=settings,
            )
        ]
    problems = _misplaced(middleware, position)
    if not problems:
        return []
    return [
        E_APPS_SHARED_CACHE_GUARD_MISPLACED.emit(
            f"{declared}, and settings.MIDDLEWARE lists {' and '.join(problems)}. "
            f"The guard is {SHARED_CACHE_GUARD}.",
            hint=_GUARD_HINT,
            obj=settings,
        )
    ]


@register(NEXT)
def check_csrf_token_state(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Require `get_token` to set the request state a read token is told by.

    The guard middleware refuses to load with the same text, where no check runs.
    """
    problem = token_contract()
    if problem is None:
        return []
    return [E_APPS_CSRF_TOKEN_STATE_UNREADABLE.emit(problem, obj=settings)]


@register(NEXT)
def check_csrf_header_name(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Require `CSRF_HEADER_NAME` to be a `META` key a request header sets."""
    if csrf_header_name() is not None:
        return []
    return [
        E_APPS_CSRF_HEADER_UNSENDABLE.emit(
            f"settings.CSRF_HEADER_NAME is {settings.CSRF_HEADER_NAME!r}, a META key "
            "no request header sets, so no client can send the CSRF token in a "
            "header and the runtime posts without one.",
            hint="Name the key as META holds the header, with the HTTP_ prefix, as "
            "in 'HTTP_X_CSRFTOKEN'.",
            obj=settings,
        )
    ]


__all__ = [
    "check_csrf_header_name",
    "check_csrf_token_state",
    "check_shared_cache_guard",
    "check_silenced_checks_known",
    "check_templates_backend",
    "check_templates_loaders",
]
