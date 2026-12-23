"""Pluggable sitemap backends, each contributing Django sitemaps keyed by section."""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any, override

from next.pages.loaders import module_version
from next.permissions.access import login_by_default
from next.urlconfs import current_urlconf
from next.urls.urlconf import mount_in

from .discovery import mounted_roots, page_tree_roots
from .sitemaps import PageTreeSitemap, SitemapOptions, is_excluded, listed_trails


if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping
    from pathlib import Path

    from django.contrib.sitemaps import Sitemap
    from django.http import HttpRequest

    from next.pages import CacheControl
    from next.urlconfs import Urlconf

    from .discovery import MountedRoot, SeoRoot
    from .registry import SitemapItemsEntry


def _freshness(control: CacheControl) -> tuple[bool, float]:
    """Return the sort key ordering no-store first, then by age, with no age last."""
    seconds = control.seconds
    return control.stores, math.inf if seconds is None else seconds


def shortest_cache(controls: Iterable[CacheControl | None]) -> CacheControl | None:
    """Return the cache control with the shortest lifetime, no-store first."""
    return min(
        (control for control in controls if control is not None),
        key=_freshness,
        default=None,
    )


def backend_path(backend: object) -> str:
    """Return the dotted path of the class of `backend`, for log and check messages."""
    kind = type(backend)
    return f"{kind.__module__}.{kind.__qualname__}"


class SitemapBackend(ABC):
    """One source of sitemap sections, configured by a `SITEMAP_BACKENDS` entry."""

    def __init__(self, config: Mapping[str, Any]) -> None:
        """Store the entry and its `OPTIONS` mapping."""
        self.config = config
        self.options: Mapping[str, Any] = config.get("OPTIONS") or {}

    @abstractmethod
    def sections(self, request: HttpRequest | None) -> Mapping[str, Sitemap[Any]]:
        """Return new Django sitemaps by slug, `request` being `None` in a check."""

    def serves(self) -> bool:
        """Whether the backend has sections to serve, which mounts `/sitemap.xml`."""
        return True

    def serves_in(self, urlconf: Urlconf) -> bool:
        """Whether the backend has sections under `urlconf`, by default as `serves()`.

        A `robots.txt` names the sitemap only under a URLconf that has one.
        """
        del urlconf
        return self.serves()

    def cache_control(self) -> CacheControl | None:
        """Return the cache control of the sitemap responses, `None` for no caching."""
        return None


class PageTreeSitemapBackend(SitemapBackend):
    """Serve the sections the `sitemap.py` at the top of each routed tree declares."""

    def __init__(self, config: Mapping[str, Any]) -> None:
        """Create the backend with an empty static trail memo."""
        super().__init__(config)
        self._static: dict[Path, tuple[tuple[int, bool], tuple[str, ...]]] = {}

    def roots(self) -> tuple[SeoRoot, ...]:
        """Return the routed page trees with their sources."""
        return page_tree_roots()

    @override
    def serves(self) -> bool:
        """Whether a page tree has a `sitemap.py`, including one failing to import."""
        return any(root.sitemap is not None for root in self.roots())

    @override
    def serves_in(self, urlconf: Urlconf) -> bool:
        """Whether `urlconf` includes a page tree with a `sitemap.py`.

        Without such a tree anywhere the sections are a subclass's own, as `serves()`.
        """
        trees = [root.root for root in self.roots() if root.sitemap is not None]
        if not trees:
            return self.serves()
        return any(mount_in(tree, urlconf) is not None for tree in trees)

    @override
    def cache_control(self) -> CacheControl | None:
        """Return the shortest `cache` declared by the trees of the active URLconf."""
        return shortest_cache(
            SitemapOptions.read(module).cache
            for tree in mounted_roots(self.roots(), current_urlconf())
            if (module := tree.root.sitemap_module) is not None
        )

    @override
    def sections(self, request: HttpRequest | None) -> dict[str, Sitemap[Any]]:
        """Return a section per tree of the active URLconf and per `section=` of items.

        Excluded trails are dropped, and so is a static route an items callable claims.
        """
        sections: dict[str, Sitemap[Any]] = {}
        for tree in mounted_roots(self.roots(), current_urlconf()):
            for name, section in self._tree_sections(tree, request):
                sections.setdefault(name, section)
        return sections

    def _tree_sections(
        self, tree: MountedRoot, request: HttpRequest | None
    ) -> Iterator[tuple[str, PageTreeSitemap]]:
        """Yield every named section the `sitemap.py` of one tree declares."""
        root = tree.root
        module = root.sitemap_module
        if module is None:
            return
        options = SitemapOptions.read(module)
        grouped: dict[str, list[SitemapItemsEntry]] = {tree.section: []}
        for entry in root.items_entries():
            if not is_excluded(entry.trail, options.exclude):
                grouped.setdefault(entry.section or tree.section, []).append(entry)
        for name, entries in grouped.items():
            static = self.static_trails(root, options) if name == tree.section else ()
            yield (
                name,
                PageTreeSitemap(
                    root,
                    options,
                    at=tree.at,
                    static=static,
                    items=entries,
                    request=request,
                ),
            )

    def static_trails(self, root: SeoRoot, options: SitemapOptions) -> tuple[str, ...]:
        """Return the static trails of `root` that no items callable claims.

        Memoised per module version and default login, as noindex resolves all metadata.
        """
        version = (module_version(), login_by_default())
        held = self._static.get(root.path)
        if held is not None and held[0] == version:
            return held[1]
        claimed = {entry.trail for entry in root.items_entries()}
        trails = tuple(
            trail
            for trail in listed_trails(root.trails, options.exclude)
            if trail not in claimed
        )
        self._static[root.path] = (version, trails)
        return trails


__all__ = ["PageTreeSitemapBackend", "SitemapBackend", "backend_path", "shortest_cache"]
