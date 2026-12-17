"""System checks on the addresses the SEO routes answer."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from django.conf import settings
from django.core.checks import CheckMessage, Tags
from django.urls import Resolver404, ResolverMatch, resolve

from next.checks import NEXT, SEO, register
from next.seo.codes import (
    E_SEO_ROUTE_SHADOWS_PAGE,
    W_SEO_ROUTE_BEHIND_STATIC_ROOT,
    W_SEO_ROUTE_BEHIND_URLCONF,
)
from next.seo.routes import ROBOTS_ROUTE, SITEMAP_ROUTE
from next.seo.views import robots_view, sitemap_view

from .robots import route_path
from .roots import loaded_seo_roots, serves_robots, serves_sitemap


if TYPE_CHECKING:
    from collections.abc import Callable


_SECTION_TRAIL: Final = re.compile(r"sitemap-[-a-zA-Z0-9_]+\.xml")
_STATIC_ROOT: Final = "WHITENOISE_ROOT"


def _resolved(url: str) -> ResolverMatch | None:
    """Return what `ROOT_URLCONF` resolves `url` to, or `None` for a miss."""
    try:
        return resolve(url)
    except Resolver404:
        return None


def _served() -> list[tuple[str, Callable[..., Any], str]]:
    """Return the served SEO paths, each with its view and a source description."""
    served: list[tuple[str, Callable[..., Any], str]] = []
    if serves_sitemap():
        served.append((SITEMAP_ROUTE, sitemap_view, "a sitemap backend"))
    if serves_robots():
        served.append((ROBOTS_ROUTE, robots_view, "the robots module"))
    return served


def _trail_address(trail: str, served: list[str]) -> str | None:
    """Return the served SEO path a page trail collides with, or `None`."""
    if trail in served:
        return f"/{trail}"
    if SITEMAP_ROUTE in served and _SECTION_TRAIL.fullmatch(trail) is not None:
        return f"/{trail}"
    return None


@register(Tags.urls, NEXT, SEO)
def check_seo_route_collisions(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Flag a page directory named after an address SEO sources serve (`next.seo.E006`).

    The page answers its own path, so a visitor and a crawler reach two documents.
    """
    roots = loaded_seo_roots()
    errors: list[CheckMessage] = []
    routes = [route for route, _view, _source in _served()]
    for root in roots:
        for trail, page_path in root.trails.items():
            address = _trail_address(root.root.route_trail(trail), routes)
            if address is None:
                continue
            routed_at = route_path(trail, root.root) or f"/{trail}/"
            errors.append(
                E_SEO_ROUTE_SHADOWS_PAGE.emit(
                    f"{page_path} routes {routed_at}, beside the {address} the "
                    "framework serves from the SEO sources, so crawlers and visitors "
                    "reach two different documents. Rename the directory.",
                    obj=str(page_path),
                )
            )
    return errors


@register(Tags.urls, NEXT, SEO)
def check_seo_routes_at_host_root(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn when a served SEO path does not reach the framework view (`next.seo.W005`).

    An include of `next.urls` under a prefix or `i18n_patterns()` moves the routes.
    """
    warnings: list[CheckMessage] = []
    urlconf = str(getattr(settings, "ROOT_URLCONF", ""))
    for route, view, source in _served():
        match = _resolved(f"/{route}")
        if match is not None and match.func is view:
            continue
        found = (
            "does not resolve" if match is None else f"resolves to {match.view_name}"
        )
        warnings.append(
            W_SEO_ROUTE_BEHIND_URLCONF.emit(
                f"/{route} {found} under ROOT_URLCONF {urlconf!r} although {source} "
                "declares it, so crawlers never reach the framework route there. "
                "Mount include('next.urls') at the root of the URLconf, or "
                "include('next.seo.urls') there when it sits under a prefix or "
                "i18n_patterns(), ahead of any pattern of your own at that address.",
                obj=settings,
            )
        )
    return warnings


@register(Tags.urls, NEXT, SEO)
def check_seo_routes_behind_static_root(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Warn when a `WHITENOISE_ROOT` file takes a served SEO address (`next.seo.W018`).

    The check reads the setting alone and never imports WhiteNoise.
    """
    static_root = getattr(settings, _STATIC_ROOT, None)
    if not static_root:
        return []
    routes = [route for route, _view, _source in _served()]
    return [
        W_SEO_ROUTE_BEHIND_STATIC_ROOT.emit(
            f"{file_path} under WHITENOISE_ROOT answers {address} before URL "
            f"resolution, so crawlers read it instead of the {address} the framework "
            "serves. Remove the file so the framework route answers.",
            obj=str(file_path),
        )
        for file_path in sorted(Path(static_root).glob("*"))
        if file_path.is_file()
        and (address := _trail_address(file_path.name, routes)) is not None
    ]


__all__ = [
    "check_seo_route_collisions",
    "check_seo_routes_at_host_root",
    "check_seo_routes_behind_static_root",
]
