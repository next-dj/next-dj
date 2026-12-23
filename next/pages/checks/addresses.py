"""The served URLconfs each routed page answers in, read once per check run."""

from __future__ import annotations

from typing import TYPE_CHECKING

from next.checks.common import RunMemo
from next.checks.urlconfs import several_urlconfs
from next.discovery import (
    get_route_manager,
    iter_scanned_intercepts,
    iter_scanned_pages,
)
from next.ports import route_access_slot
from next.urlconfs import served_urlconfs


if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    from next.urlconfs import Urlconf
    from next.urls import PageBackend


def _read_urlconfs(
    routers: Iterable[PageBackend],
) -> Mapping[Path, Mapping[Urlconf, None]]:
    """Return the URLconfs of every page, an intercept under those of its target."""
    access = route_access_slot.get()
    found: dict[Path, dict[Urlconf, None]] = {}
    for router in routers:
        scanned = (*iter_scanned_pages(router), *iter_scanned_intercepts(router))
        for root, trail, page_path in scanned:
            found.setdefault(page_path, {}).update(
                (route.urlconf, None)
                for route in access.page_routes(root, trail)
                if route.urlconf
            )
    return found


_urlconfs: RunMemo[Mapping[Path, Mapping[Urlconf, None]]] = RunMemo()


def _page_urlconfs() -> Mapping[Path, Mapping[Urlconf, None]]:
    route_manager, _errors = get_route_manager()
    routers = () if route_manager is None else route_manager.backends
    return _urlconfs.get(route_manager, lambda: _read_urlconfs(routers))


def urlconfs_of(pages: Iterable[Path]) -> tuple[Urlconf, ...]:
    """Return each URLconf one of `pages` answers in, a lone one for any page."""
    if not several_urlconfs():
        return served_urlconfs()
    held = _page_urlconfs()
    return tuple(dict.fromkeys(name for path in pages for name in held.get(path, ())))


def page_urlconfs() -> tuple[Urlconf, ...]:
    """Return each URLconf some routed page answers in, a lone one without any page."""
    if not several_urlconfs():
        return served_urlconfs()
    return urlconfs_of(_page_urlconfs())


__all__ = ["page_urlconfs", "urlconfs_of"]
