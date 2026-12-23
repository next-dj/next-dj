"""System checks for the router scope, the routes it fetches and the pages it cannot."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from django.conf import settings
from django.core.checks import CheckMessage, Tags
from django.urls import get_script_prefix

from next.checks import NEXT, register
from next.checks.urlconfs import in_urlconf
from next.conf.router import RouterScope, router_enabled, router_settings
from next.partial.keys import ROUTER_ATTR
from next.router.codes import (
    W_ROUTER_SCOPE_ALL_NON_PAGE_ROUTES,
    W_ROUTER_SCOPE_PAGES_STRANDED,
)
from next.router.manager import exclude_prefixes
from next.urlconfs import served_urlconfs
from next.urls.scope import Stranded, route_rows, stranded_pages

from .settings import PREFIX


if TYPE_CHECKING:
    from collections.abc import Iterable

    from next.urlconfs import Urlconf


_SHOWN: Final = 5


def _top(head: str) -> str:
    """Return the first path segment of a literal route start, with its slash."""
    cut = head.find("/")
    return head if cut < 0 else head[: cut + 1]


def _non_page_prefixes(urlconf: Urlconf) -> list[str]:
    """Return the first segment of each route the `all` scope fetches in vain."""
    script = get_script_prefix()
    kept = exclude_prefixes(urlconf)
    return sorted(
        {
            script + top
            for row in route_rows(urlconf)
            if not (row.page or row.framework)
            and (top := _top(row.heads[0]))
            and not (script + top).startswith(kept)
        }
    )


def _listed(found: Iterable[str]) -> str:
    """Return the first of `found` as a message lists them, and how many are left."""
    names = list(found)
    more = f" and {len(names) - _SHOWN} more" if len(names) > _SHOWN else ""
    return ", ".join(names[:_SHOWN]) + more


@register(Tags.urls, NEXT)
def check_router_scope(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about the `all` scope over routes that serve no page (`next.router.W006`).

    The router fetches each such link before it loads it as a document.
    """
    current = router_settings()
    if not router_enabled() or current.scope is not RouterScope.ALL:
        return []
    return [
        W_ROUTER_SCOPE_ALL_NON_PAGE_ROUTES.emit(
            f"{PREFIX}['SCOPE'] is 'all' and the URLconf serves routes that are no "
            f"page under {_listed(map(repr, prefixes))}{in_urlconf(urlconf)}. The "
            "client router fetches each such link before it loads the link as a "
            "document, and prefetches it on hover.",
            hint=f"Drop SCOPE for its default 'pages', or set {PREFIX}['EXCLUDE'] "
            f"to {[*current.exclude, *prefixes]!r}.",
            obj=settings,
        )
        for urlconf in served_urlconfs()
        if (prefixes := _non_page_prefixes(urlconf))
    ]


def _named(page: Stranded) -> str:
    """Return a page loaded as a document, and what keeps the table off it."""
    if page.by is None:
        return f"{page.route!r} (a converter or a regex the table cannot carry)"
    return f"{page.route!r} (behind {page.by!r}, which the table reads wider)"


@register(Tags.urls, NEXT)
def check_stranded_pages(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn about pages the `pages` scope loads as a document (`next.router.W007`)."""
    if not router_enabled() or router_settings().scope is not RouterScope.PAGES:
        return []
    return [
        W_ROUTER_SCOPE_PAGES_STRANDED.emit(
            f"{PREFIX}['SCOPE'] is 'pages' and the route table cannot own the pages "
            f"{_listed(map(_named, found))}{in_urlconf(urlconf)}. The client router "
            "loads each link to them as a document.",
            hint="Use a built-in converter or a regex with ASCII classes such as [0-9] "
            "for \\d, move the page ahead of the route in its way, or mark its links "
            f"with {ROUTER_ATTR}.",
            obj=settings,
        )
        for urlconf in served_urlconfs()
        if (found := stranded_pages(urlconf))
    ]


__all__ = ["check_router_scope", "check_stranded_pages"]
