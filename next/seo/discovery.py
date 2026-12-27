"""Discovery of the `sitemap.py` at the top of every routed page tree.

It uses its own loader, so an import failure never flags a page as broken.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Final

from django.utils.text import slugify

from next.caches import Memo, rlock
from next.discovery import routed_page_trees
from next.pages.access import routed_pages
from next.pages.responses import cache_control
from next.stamps import all_fresh, snapshot
from next.urls.manager import SEO_ROUTES, route_manager
from next.urls.urlconf import mount_in
from next.utils import TreeSource, app_holding, load_tree_source, walk_page_tree

from .errors import SeoSourceImportError
from .registry import sitemap_items_registry


if TYPE_CHECKING:
    import types
    from collections.abc import Iterable
    from pathlib import Path

    from next.pages.responses import CacheControl
    from next.urlconfs import Urlconf
    from next.urls import RouteManager
    from next.utils import PageRoot, TreeMount

    from .registry import SitemapItemsEntry


SITEMAP_MODULE: Final = "sitemap.py"
SOURCE_NAMES: Final = (SITEMAP_MODULE,)
"""Every file the top of a page tree may hold for the SEO routes."""

SLUG: Final = re.compile(r"[-a-zA-Z0-9_]+")
"""The pattern of a sitemap section name, the one of the Django `slug` converter."""


SeoSource = TreeSource[SeoSourceImportError]
"""One Python SEO source with its loaded module or its import error."""


@dataclass(frozen=True, slots=True)
class BrokenSource:
    """A Python source that failed to import, whose route stays mounted.

    Falling back to another source would serve rules the project did not declare.
    """

    path: Path | None
    """The file that failed, `None` for a robots module without a file."""
    cause: Exception | None = field(default=None, compare=False)
    """What the import raised, `None` when the import system found no module."""
    stamps: tuple[tuple[Path, int | None], ...] = ()
    """Every file the failed import ran through, each with its stamp."""

    def stale(self) -> bool:
        """Whether a file of the failed import changed since, never without one."""
        return bool(self.stamps) and not all_fresh(self.stamps)


@dataclass(frozen=True, slots=True)
class SeoRoot:
    """One page tree with its routed trails and the `sitemap.py` at its top."""

    root: PageRoot
    label: str
    trails: Mapping[str, Path]
    sitemap: SeoSource | None = None
    skip_names: frozenset[str] = frozenset()
    stamps: tuple[tuple[Path, int | None], ...] = ()

    @property
    def path(self) -> Path:
        """Return the directory of the page tree."""
        return self.root.path

    @property
    def sitemap_path(self) -> Path:
        """Return the path of the `sitemap.py` of the tree, whether it exists or not."""
        return self.path / SITEMAP_MODULE

    @property
    def sitemap_module(self) -> types.ModuleType | None:
        """Return the imported `sitemap.py` module of the tree, or `None`."""
        return None if self.sitemap is None else self.sitemap.module

    def items_entries(self) -> tuple[SitemapItemsEntry, ...]:
        """Return the `@sitemap.items` entries the `sitemap.py` of the tree ran."""
        return sitemap_items_registry.entries_for(self.sitemap_path)

    def stale(self) -> bool:
        """Whether a source file was created, deleted or modified since discovery."""
        return not all_fresh(self.stamps)


@dataclass(frozen=True, slots=True)
class MountedRoot:
    """One page tree under its first address in a URLconf, with its section there."""

    root: SeoRoot
    at: TreeMount
    section: str


def source_stamps(tree: Path) -> tuple[tuple[Path, int | None], ...]:
    """Snapshot each SEO source at the top of `tree`, `None` where it is absent."""
    return tuple((tree / name, snapshot(tree / name)) for name in SOURCE_NAMES)


def load_source(path: Path) -> SeoSource | None:
    """Execute the source at `path`, or return `None` when the file does not exist.

    An import error is kept on the result for the checks, so the routes still build.
    """
    if path.is_file():
        sitemap_items_registry.forget(path)
    return load_tree_source(path, f"next_seo_{path.stem}", SeoSourceImportError)


def declared_section(module: types.ModuleType | None) -> str | None:
    """Return the `section` a `sitemap.py` names its tree by, when it is a slug."""
    value = getattr(module, "section", None)
    return value if isinstance(value, str) and SLUG.fullmatch(value) else None


def declared_cache(module: types.ModuleType) -> CacheControl | None:
    """Return the `cache` a source module declares, in any static form a page accepts.

    It follows no visitor, so an age alone is `public`, and `private` where the source
    says `False` under that key. A callable is ignored.
    """
    value = getattr(module, "cache", None)
    control = None if callable(value) else cache_control(value)
    if control is None or control.shared or not control.stores:
        return control
    if isinstance(value, Mapping) and value.get("public") is False:
        return control.private()
    if control.seconds is None:
        return control
    return replace(control, directives=(("public", True), *control.directives))


def tree_label(path: Path) -> str:
    """Return the stable name of a page tree, its app label or else its directory."""
    held = app_holding(path)
    return (slugify(path.name) or "root") if held is None else held[0]


def unique_labels(labels: Iterable[str]) -> list[str]:
    """Return the labels made distinct, each repeat suffixed with a free number.

    A label no other tree shares is kept, and a suffixed label never equals an input.
    """
    wanted = list(labels)
    taken = set(wanted)
    unique: list[str] = []
    handed: set[str] = set()
    for label in wanted:
        candidate = label
        number = 1
        while candidate in handed or (candidate != label and candidate in taken):
            number += 1
            candidate = f"{label}-{number}"
        handed.add(candidate)
        unique.append(candidate)
    return unique


def section_label(path: Path, module: types.ModuleType | None = None) -> str:
    """Return the section name of a page tree in the sitemap index.

    The `section` of its `sitemap.py` comes first, then the app label, then the name.
    """
    return declared_section(module) or tree_label(path)


def discover_seo_roots(manager: RouteManager) -> tuple[SeoRoot, ...]:
    """Return every page tree in router order, each with its `sitemap.py` loaded.

    The trails are sorted, so their order never depends on the directory listing.
    """
    found = routed_page_trees(manager)
    stamps = [source_stamps(root.path) for root, _skip in found]
    sitemaps = [load_source(root.path / SITEMAP_MODULE) for root, _skip in found]
    return tuple(
        SeoRoot(
            root=root,
            label=section_label(root.path, None if sitemap is None else sitemap.module),
            trails=dict(sorted(routed_pages(walk_page_tree(root.path, skip_names)))),
            sitemap=sitemap,
            skip_names=skip_names,
            stamps=stamp,
        )
        for (root, skip_names), stamp, sitemap in zip(
            found, stamps, sitemaps, strict=True
        )
    )


def mounted_roots(
    roots: Iterable[SeoRoot], urlconf: Urlconf | None
) -> tuple[MountedRoot, ...]:
    """Return the trees with an address in `urlconf`, in router order.

    A shared label is numbered among them alone, so no other host moves a section.
    """
    held = [
        (root, at) for root in roots if (at := mount_in(root.root, urlconf)) is not None
    ]
    sections = unique_labels(root.label for root, _at in held)
    return tuple(
        MountedRoot(root, at, section)
        for (root, at), section in zip(held, sections, strict=True)
    )


_roots: Final[Memo[tuple[SeoRoot, ...]]] = Memo(depends=(SEO_ROUTES,))
_discovery: Final = rlock()


def _discovered() -> tuple[SeoRoot, ...]:
    """Discover the trees under the lock, unless a caller it waited on already did."""
    with _discovery:
        return _roots.get(lambda: discover_seo_roots(route_manager))


def page_tree_roots() -> tuple[SeoRoot, ...]:
    """Return every page tree the URL router serves, discovered once per routes version.

    Discovery runs under a lock, so concurrent callers execute each source once.
    """
    return _roots.get(_discovered)


def forget_page_tree_roots() -> None:
    """Clear the discovered trees, so the next call loads every source again."""
    _roots.forget()


__all__ = [
    "SITEMAP_MODULE",
    "SLUG",
    "SOURCE_NAMES",
    "BrokenSource",
    "MountedRoot",
    "SeoRoot",
    "SeoSource",
    "declared_cache",
    "declared_section",
    "discover_seo_roots",
    "forget_page_tree_roots",
    "load_source",
    "mounted_roots",
    "page_tree_roots",
    "section_label",
    "source_stamps",
]
