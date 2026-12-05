"""System checks for `NEXT_FRAMEWORK["CONSENT"]`."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Final

from django.conf import settings

from next.checks import NEXT, register
from next.checks.common import errors_for_unknown_keys, raw_scope
from next.conf import import_class_cached
from next.conf.defaults import AUTO
from next.utils import is_int

from .backends import ConsentBackend, CookieConsentBackend
from .codes import (
    E_CONSENT_BACKEND_INVALID,
    E_CONSENT_CATEGORIES_INVALID,
    E_CONSENT_CATEGORY_NAME_UNSAFE,
    E_CONSENT_MAX_AGE_INVALID,
    E_CONSENT_SAMESITE_INVALID,
    E_CONSENT_SERVER_RENDER_INVALID,
    W_CONSENT_COOKIE_NOT_SECURE,
    W_CONSENT_SAMESITE_NONE_NOT_SECURE,
)
from .manager import CONSENT_KEYS
from .markers import NECESSARY


if TYPE_CHECKING:
    from django.core.checks import CheckMessage


_PREFIX: Final = "NEXT_FRAMEWORK['CONSENT']"

_SAMESITE: Final = frozenset({"lax", "strict", "none"})
"""The `SameSite` values a browser accepts, compared without case as Django does."""

_CATEGORY_NAME: Final = re.compile(r"[A-Za-z0-9_.-]+")
"""A category name the consent cookie `2:<a>|<b>:<seconds>` carries intact.

`:` ends the list and `|` separates the names, so a name contains neither. A name
also excludes `,`, the separator of format `1`, which the server still reads.
"""


def _raw_categories() -> object:
    """Return `CONSENT['CATEGORIES']` as written, `None` where it is not."""
    scope = raw_scope("CONSENT")
    return None if scope is None else scope.get("CATEGORIES")


def category_list_problem() -> str | None:
    """Return what makes `CONSENT['CATEGORIES']` unusable, `None` when nothing does.

    Scripts checks reuse it, so `next.consent.E001` adds no `next.scripts.E005`.
    """
    listed = _raw_categories()
    if listed is None:
        return None
    if not isinstance(listed, list | tuple) or not all(
        isinstance(name, str) and name for name in listed
    ):
        return "lists no category names. Write names like ['necessary', 'ads']"
    if NECESSARY not in listed:
        return (
            f"does not list {NECESSARY!r}, the category every visitor grants. "
            f"Add {NECESSARY!r} to the list"
        )
    return None


def _listed_categories() -> list[CheckMessage]:
    """Report a `CONSENT['CATEGORIES']` that lists no names or lacks necessary."""
    problem = category_list_problem()
    if problem is None:
        return []
    return [
        E_CONSENT_CATEGORIES_INVALID.emit(
            f"{_PREFIX}['CATEGORIES'] {problem}.", obj=settings
        )
    ]


def _unsafe_categories() -> list[CheckMessage]:
    """Report a category name the consent cookie cannot carry (`next.consent.E004`)."""
    listed = _raw_categories()
    names = listed if isinstance(listed, list | tuple) else ()
    return [
        E_CONSENT_CATEGORY_NAME_UNSAFE.emit(
            f"{_PREFIX}['CATEGORIES'] lists {name!r}, which the consent cookie cannot "
            "carry, since it writes the granted names between colons, separated by "
            "'|'. Use only letters, digits, '_', '-' and '.'.",
            obj=settings,
        )
        for name in names
        if isinstance(name, str) and name and not _CATEGORY_NAME.fullmatch(name)
    ]


def _backend_errors(scope: Mapping[str, object]) -> list[CheckMessage]:
    path = scope.get("BACKEND")
    if path is None:
        return []
    problem: str | None = None
    if not isinstance(path, str) or not path:
        problem = "is not a dotted path"
    else:
        try:
            backend = import_class_cached(path)
        except ImportError as exc:
            problem = f"does not import: {exc}"
        else:
            if not (isinstance(backend, type) and issubclass(backend, ConsentBackend)):
                problem = "is not a next.consent.ConsentBackend subclass"
    if problem is None:
        return []
    return [
        E_CONSENT_BACKEND_INVALID.emit(
            f"{_PREFIX}['BACKEND'] {path!r} {problem}, so every page treats each "
            "visitor as undecided and denies every category but necessary. Name a "
            "next.consent.ConsentBackend subclass by its dotted path, or remove "
            "BACKEND to read the cookie the runtime writes.",
            obj=settings,
        )
    ]


def _server_render_errors(scope: Mapping[str, object]) -> list[CheckMessage]:
    value = scope.get("SERVER_RENDER", AUTO)
    if isinstance(value, bool) or value == AUTO:
        return []
    return [
        E_CONSENT_SERVER_RENDER_INVALID.emit(
            f"{_PREFIX}['SERVER_RENDER'] is {value!r}. Write 'auto', True or False.",
            obj=settings,
        )
    ]


@register(NEXT)
def check_consent_settings(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Validate the consent keys, render mode and backend."""
    scope = raw_scope("CONSENT")
    if scope is None:
        return []
    return [
        *errors_for_unknown_keys(dict(scope), allowed=CONSENT_KEYS, prefix=_PREFIX),
        *_server_render_errors(scope),
        *_backend_errors(scope),
    ]


@register(NEXT)
def check_consent_categories(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report an unusable category list (`next.consent.E001`) or an unsafe name."""
    return _listed_categories() + _unsafe_categories()


def _cookie_options(scope: Mapping[str, object]) -> Mapping[str, object] | None:
    """Return the `OPTIONS` of a cookie backend, `None` under any other backend.

    A backend that does not import is reported by `next.consent.E002` alone.
    """
    path = scope.get("BACKEND")
    if path is not None:
        try:
            backend = import_class_cached(path) if isinstance(path, str) else None
        except ImportError:
            return None
        cookie = isinstance(backend, type) and issubclass(backend, CookieConsentBackend)
        if not cookie:
            return None
    options = scope.get("OPTIONS")
    return options if isinstance(options, Mapping) else {}


def _samesite_errors(options: Mapping[str, object]) -> list[CheckMessage]:
    """Report an unknown `samesite` or `'None'` without `secure`."""
    samesite = options.get("samesite")
    if samesite is None:
        return []
    if not isinstance(samesite, str) or samesite.lower() not in _SAMESITE:
        return [
            E_CONSENT_SAMESITE_INVALID.emit(
                f"{_PREFIX}['OPTIONS']['samesite'] is {samesite!r}, which the browser "
                "ignores, so the consent cookie takes its default SameSite policy. "
                "Write 'Lax', 'Strict' or 'None', or remove it.",
                obj=settings,
            )
        ]
    if samesite.lower() == "none" and options.get("secure") is not True:
        return [
            W_CONSENT_SAMESITE_NONE_NOT_SECURE.emit(
                f"{_PREFIX}['OPTIONS']['samesite'] is 'None' while 'secure' is not "
                "True, so a browser rejects the consent cookie on every page that is "
                "not served over https and the choice is not kept. Set 'secure' to "
                "True, or write 'Lax'.",
                obj=settings,
            )
        ]
    return []


def _max_age_errors(options: Mapping[str, object]) -> list[CheckMessage]:
    """Report a `max_age` that is not a positive int (`next.consent.E006`)."""
    max_age = options.get("max_age")
    if max_age is None or (is_int(max_age) and max_age > 0):
        return []
    return [
        E_CONSENT_MAX_AGE_INVALID.emit(
            f"{_PREFIX}['OPTIONS']['max_age'] is {max_age!r}. A value that is not an "
            "int is replaced by the default age, and a value of zero or less makes "
            "the browser drop the consent cookie at once, so the choice is not kept. "
            "Write a positive number of seconds, or remove it.",
            obj=settings,
        )
    ]


@register(NEXT)
def check_consent_cookie_options(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Validate the cookie `samesite` and `max_age` options."""
    scope = raw_scope("CONSENT")
    options = None if scope is None else _cookie_options(scope)
    if options is None:
        return []
    return [*_samesite_errors(options), *_max_age_errors(options)]


@register(NEXT, deploy=True)
def check_consent_cookie_secure(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn when only the session cookie is Secure (`next.consent.W001`)."""
    if not getattr(settings, "SESSION_COOKIE_SECURE", False):
        return []
    scope = raw_scope("CONSENT") or {}
    options = scope.get("OPTIONS")
    if not isinstance(options, Mapping) or options.get("secure") is not False:
        return []
    return [
        W_CONSENT_COOKIE_NOT_SECURE.emit(
            f"{_PREFIX}['OPTIONS']['secure'] is False while SESSION_COOKIE_SECURE is "
            "True, so the consent cookie also travels over plain HTTP. Leave it None "
            "to follow the scheme, or set it True.",
            obj=settings,
        )
    ]


__all__ = [
    "category_list_problem",
    "check_consent_categories",
    "check_consent_cookie_options",
    "check_consent_cookie_secure",
    "check_consent_settings",
]
