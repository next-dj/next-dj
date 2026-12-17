"""Helpers giving the SEO checks the page trees and robots module the routes read."""

from __future__ import annotations

from typing import TYPE_CHECKING

from next.conf.scopes import scope_value
from next.discovery import get_route_manager
from next.pages import page
from next.pages.errors import PageMetadataConflictError, PageMetadataShapeError
from next.seo.manager import ROBOTS, SEO_SCOPE, seo_manager, valid_robots
from next.seo.robots import DeclaredRobots


if TYPE_CHECKING:
    import types
    from collections.abc import Iterator
    from pathlib import Path

    from next.seo.discovery import SeoRoot
    from next.seo.robots import RobotsSource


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


def serves_sitemap() -> bool:
    """Whether `/sitemap.xml` is mounted, as the route decides it."""
    return seo_manager.serves_sitemap()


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
    "robots_source",
    "serves_robots",
    "serves_sitemap",
    "sitemap_roots",
]
