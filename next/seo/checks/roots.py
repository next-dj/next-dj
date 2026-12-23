"""Helpers giving the SEO checks the page trees and robots module the routes read."""

from __future__ import annotations

from typing import TYPE_CHECKING

from next.conf.scopes import scope_value
from next.discovery import get_route_manager
from next.pages import page
from next.pages.errors import PageMetadataConflictError, PageMetadataShapeError
from next.seo.discovery import mounted_roots
from next.seo.manager import ROBOTS, SEO_SCOPE, seo_manager, valid_robots
from next.seo.robots import DeclaredRobots
from next.seo.views import robots_view, sitemap_view
from next.urlconfs import routed_views, served_urlconfs
from next.urls.urlconf import project_mounts


if TYPE_CHECKING:
    import types
    from collections.abc import Iterator
    from pathlib import Path

    from next.seo.discovery import MountedRoot, SeoRoot
    from next.seo.robots import RobotsSource
    from next.urlconfs import Urlconf


def loaded_seo_roots() -> tuple[SeoRoot, ...]:
    """Return every routed page tree with its sources, from the runtime discovery.

    A router that fails to start yields no tree, as `next.urls.E006` already reports it.
    """
    route_manager, init_errors = get_route_manager()
    if route_manager is None or init_errors:
        return ()
    return seo_manager.roots()


def sitemap_roots(
    roots: tuple[SeoRoot, ...],
) -> Iterator[tuple[SeoRoot, types.ModuleType]]:
    """Yield every tree whose `sitemap.py` imported, paired with the module."""
    for root in roots:
        module = root.sitemap_module
        if module is not None:
            yield root, module


def declares_sitemap(roots: tuple[SeoRoot, ...]) -> bool:
    """Whether any tree has a `sitemap.py`, imported or not."""
    return any(root.sitemap is not None for root in roots)


def _reaches_crawlers(urlconf: Urlconf) -> bool:
    """Whether `urlconf` includes a page tree or routes an SEO view."""
    return any(point.at.urlconf == urlconf for point in project_mounts().points) or any(
        view in {robots_view, sitemap_view} for view in routed_views(urlconf)
    )


def seo_urlconfs() -> tuple[Urlconf, ...]:
    """Return `ROOT_URLCONF` and each other URLconf with a page tree or an SEO route.

    A URLconf without either, like the one of an API host, has nothing to check.
    """
    served = served_urlconfs()
    return (*served[:1], *filter(_reaches_crawlers, served[1:]))


def mounted_trees() -> Iterator[tuple[Urlconf, tuple[MountedRoot, ...]]]:
    """Yield every URLconf the SEO checks judge with the page trees it includes."""
    roots = loaded_seo_roots()
    for urlconf in seo_urlconfs():
        yield urlconf, mounted_roots(roots, urlconf)


def serves_sitemap(urlconf: Urlconf | None = None) -> bool:
    """Whether `urlconf` has a sitemap, or the route is mounted at all without one."""
    return seo_manager.serves_sitemap(urlconf)


def serves_robots() -> bool:
    """Whether `/robots.txt` is mounted, a misshapen `SEO["ROBOTS"]` reading as not.

    `next.conf.E005` reports the misshapen value, so the other checks stay silent.
    """
    value = scope_value(SEO_SCOPE, ROBOTS)
    return valid_robots(value) and value is not None


def robots_source() -> RobotsSource | None:
    """Return the source `/robots.txt` serves, `None` while the route is not mounted."""
    return seo_manager.robots_source() if serves_robots() else None


def declared_robots() -> DeclaredRobots | None:
    """Return the robots module when it imported, or `None`."""
    source = robots_source()
    return source if isinstance(source, DeclaredRobots) else None


def items_trails(root: SeoRoot) -> set[str]:
    """Return the trails the `@sitemap.items` callables of the tree list URLs for."""
    return {entry.trail for entry in root.items_entries()}


def checked_noindex(page_path: Path) -> bool:
    """Whether the static metadata of a page sets noindex, read without raising.

    A chain the schema refuses reads as noindex, and the metadata checks report it.
    """
    try:
        return page.metadata_chain(page_path).static.noindex
    except (PageMetadataShapeError, PageMetadataConflictError):
        return True


__all__ = [
    "checked_noindex",
    "declared_robots",
    "declares_sitemap",
    "items_trails",
    "loaded_seo_roots",
    "mounted_trees",
    "robots_source",
    "seo_urlconfs",
    "serves_robots",
    "serves_sitemap",
    "sitemap_roots",
]
