"""The route table of the file router, one row per page in resolution order."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from django.urls import URLPattern

from next.conf import next_framework_settings
from next.discovery import get_page_roots
from next.intercept import intercepts
from next.pages.loaders import PAGE_MODULE
from next.utils import walk_page_tree

from .backends import FilePageBackend
from .errors import URLParameterError
from .manager import route_manager
from .mount import tree_router
from .parser import default_url_parser
from .urlconf import NOWHERE, mount_in, project_mounts, qualified, tree_mounts


if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path

    from next.intercept import Intercept
    from next.urlconfs import Urlconf
    from next.utils import PageRoot, TreeMount


@dataclass(frozen=True, slots=True)
class Route:
    """One routed page, with its absolute route, its namespaced name and its file.

    An intercept row carries its rule, the URL of its target and no name.
    """

    url: str
    name: str
    file: Path
    urlconf: Urlconf
    intercept: Intercept | None = None


@dataclass(frozen=True, slots=True)
class PageRoute:
    """The full route one page answers and every kwarg a match of it hands the page.

    The URLconf is empty for a page of a tree none includes.
    """

    url: str
    kwargs: frozenset[str]
    urlconf: Urlconf


def page_routes(root: PageRoot, trail: str) -> tuple[PageRoute, ...]:
    """Return the route of a page at `trail` under each address of `root`.

    A refused trail has none, and a tree no URLconf includes routes by the trail alone.
    """
    try:
        pattern, parameters = default_url_parser.parse_url_pattern(trail)
    except URLParameterError:
        return ()
    names = frozenset(parameters)
    return tuple(
        PageRoute(
            url=f"/{at.route}{pattern}", kwargs=at.kwargs | names, urlconf=at.urlconf
        )
        for at in tree_mounts(root) or (NOWHERE,)
    )


def answers_in(directory: Path, urlconf: Urlconf | None) -> bool:
    """Return whether a page tree over `directory` answers in `urlconf`.

    An endpoint of `next.urls` asks, so a tree `next.urls` routes answers beside it.
    """
    resolved = directory.resolve()
    return any(
        resolved.is_relative_to(root.path.resolve())
        and (not root.mounts or mount_in(root, urlconf) is not None)
        for router in route_manager.backends
        for root in get_page_roots(router)
    )


def _page_file(file_path: Path) -> Path:
    """Return the `page.py` of a page, or the `template.djx` of a virtual one."""
    return file_path if file_path.exists() else file_path.with_name("template.djx")


def _rows(at: TreeMount, pages: list[tuple[str, Path]]) -> Iterator[Route]:
    """Yield a row per page of a tree, a trail with its file, under one address."""
    template = next_framework_settings.URL_NAME_TEMPLATE
    for trail, file_path in pages:
        pattern, _parameters = default_url_parser.parse_url_pattern(trail)
        name = template.format(name=default_url_parser.prepare_url_name(trail))
        yield Route(
            url=f"/{at.route}{pattern}",
            name=qualified(at.namespace, name),
            file=_page_file(file_path),
            urlconf=at.urlconf,
        )


def _routed_pages(first: FilePageBackend, mounted: Iterable[Path]) -> frozenset[Path]:
    """Return the page files the built patterns route."""
    patterns = [
        *route_manager,
        *(pattern for tree in mounted for pattern in first.generate_tree_urls(tree)),
    ]
    return frozenset(
        page_path
        for pattern in patterns
        if isinstance(pattern, URLPattern)
        and (page_path := getattr(pattern.callback, "next_page_path", None)) is not None
    )


def collect_routes() -> list[Route]:
    """Return a row per page and address the file routers serve, in resolution order.

    The rows of `ROOT_URLCONF` lead, then the ones of each `URLCONFS` entry.
    """
    first = tree_router()
    if first is None:
        return []
    points = project_mounts().points
    trees = dict.fromkeys(
        point.mount.path for point in points if point.mount is not None
    )
    routed = _routed_pages(first, trees)

    def listed(tree: Path, skip_names: frozenset[str]) -> list[tuple[str, Path]]:
        return [page for page in walk_page_tree(tree, skip_names) if page[1] in routed]

    mounted = {tree: listed(tree, first.skip_dir_names()) for tree in trees}
    auto = [
        page
        for router in route_manager.backends
        if isinstance(router, FilePageBackend)
        for root in router.page_roots()
        if not root.mounts
        for page in listed(root.path, router.skip_dir_names())
    ]
    return [
        route
        for point in points
        for route in _rows(
            point.at, auto if point.mount is None else mounted[point.mount.path]
        )
    ]


def publish_intercepts() -> None:
    """Publish the intercepts of each tree a file router routes that the table lacks."""
    first = tree_router()
    for router in route_manager.backends:
        if isinstance(router, FilePageBackend):
            router.publish_intercepts(mounts=router is first)


def with_intercepts(routes: Iterable[Route]) -> list[Route]:
    """Return `routes` with a row per intercept rule right after its target row."""
    rows: list[Route] = []
    for route in routes:
        rows.append(route)
        rows.extend(
            replace(route, name="", file=_page_file(rule.file), intercept=rule)
            for rule in intercepts.of(route.file.with_name(PAGE_MODULE))
        )
    return rows


__all__ = [
    "PageRoute",
    "Route",
    "answers_in",
    "collect_routes",
    "page_routes",
    "publish_intercepts",
    "with_intercepts",
]
