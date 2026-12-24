"""The URLconfs a project serves, the active one of them and the walk of its routes."""

from __future__ import annotations

from types import ModuleType
from typing import TYPE_CHECKING, cast

from django.conf import settings
from django.conf.urls.i18n import is_language_prefix_patterns_used
from django.urls import URLResolver, get_resolver, get_script_prefix, get_urlconf
from django.utils.translation import get_language

from next.caches import SETTINGS, memo
from next.conf.settings import next_framework_settings


if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from django.contrib.admin import AdminSite
    from django.urls import URLPattern


type Urlconf = str
"""The dotted path of a URLconf, or the module `request.urlconf` holds, kept as it is.

Django types both as a string, so every call that takes one checks without a cast.
"""

type UrlPlace = tuple[Urlconf | None, str, str | None]
"""The URLconf, the script prefix and the language, by which a name reverses."""


@memo(SETTINGS)
def _root() -> Urlconf | None:
    """Return `ROOT_URLCONF`, `None` while the project sets none."""
    return getattr(settings, "ROOT_URLCONF", None) or None


def served_urlconfs() -> tuple[Urlconf, ...]:
    """Return `ROOT_URLCONF` and then each of `URLCONFS`, empty without a root."""
    root = _root()
    if root is None:
        return ()
    listed = next_framework_settings.URLCONFS
    return tuple(dict.fromkeys((root, *listed))) if listed else (root,)


def dotted_path(urlconf: Urlconf | ModuleType) -> str:
    """Return the dotted path of a URLconf, one name for a module and its path."""
    return urlconf.__name__ if isinstance(urlconf, ModuleType) else urlconf


def current_urlconf() -> Urlconf | None:
    """Return the active URLconf, the root one outside a request, `None` without any."""
    return get_urlconf() or _root()


def url_place(urlconf: Urlconf | None = None) -> UrlPlace:
    """Return what an address depends on here, the key of a cache of reversed URLs.

    A `urlconf` stands in for the active one, as a request may carry its own.
    """
    return urlconf or get_urlconf() or _root(), get_script_prefix(), get_language()


def language_prefixes(urlconf: Urlconf | None) -> tuple[bool, bool]:
    """Return whether `urlconf` uses `i18n_patterns()`, and for the default language."""
    if urlconf is None:
        return False, False
    return is_language_prefix_patterns_used(urlconf)


def walk[S](
    resolver: URLResolver, state: S, enter: Callable[[S, URLResolver], S | None]
) -> Iterator[tuple[S, URLPattern | URLResolver]]:
    """Yield each view of `resolver` and each include `enter` refuses, in route order.

    `enter` answers the state inside an include or `None`, before its patterns are read.
    """
    for entry in resolver.url_patterns:
        if isinstance(entry, URLResolver):
            inner = enter(state, entry)
            if inner is not None:
                yield from walk(entry, inner, enter)
                continue
        yield state, entry


def routed_views(urlconf: Urlconf) -> Iterator[Callable[..., object]]:
    """Yield every view `urlconf` routes at any depth, in route order."""
    for _state, entry in walk(get_resolver(urlconf), (), lambda state, _: state):
        # No include is refused here, so every entry is a view.
        yield cast("URLPattern", entry).callback


def in_protocol(view: object) -> bool:
    """Return whether `view` is no page a `page.protocol(enabled=False)` hides."""
    return bool(getattr(view, "next_protocol", True))


def admin_site(view: object) -> AdminSite | None:
    """Return the `AdminSite` that wraps `view`, `None` for a view of no admin."""
    return cast("AdminSite | None", getattr(view, "admin_site", None))


__all__ = [
    "UrlPlace",
    "Urlconf",
    "admin_site",
    "current_urlconf",
    "dotted_path",
    "in_protocol",
    "language_prefixes",
    "routed_views",
    "served_urlconfs",
    "url_place",
    "walk",
]
