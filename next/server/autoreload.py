"""Restart the development server when a page joins or leaves the route set.

A `.djx` edit re-reads on render, so only a template that appears or goes restarts.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Final

from next.components import component_watch_roots, refresh_component_files
from next.discovery import get_pages_directories_for_watch
from next.pages.loaders import has_body
from next.urls.dispatcher import scan_pages_tree

from .watcher import iter_all_autoreload_watch_specs


if TYPE_CHECKING:
    from collections.abc import Iterator

    from django.utils.autoreload import BaseReloader

    from next.utils import InterceptPage


logger = logging.getLogger(__name__)

type _Signatures = dict[Path, tuple[float, int]]
type _Routes = set[tuple[str, Path, bool]]

_SENTINEL: Final = "routes"
_STEP_NS: Final = 1_000_000_000


def _tree_dir_signature(root: Path) -> tuple[float, int]:
    """Return `(max mtime, directory count)` across every subdirectory.

    The count catches two renames that preserve the latest mtime.
    """
    try:
        root_st = root.stat()
    except OSError:
        return (0.0, 0)
    latest = root_st.st_mtime
    count = 1
    stack: list[str] = [str(root)]
    while stack:
        current = stack.pop()
        try:
            scanner = os.scandir(current)
        except OSError:
            continue
        with scanner as it:
            for entry in it:
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                latest = max(latest, st.st_mtime)
                count += 1
                stack.append(entry.path)
    return (latest, count)


def _scan_with_intercepts(pages_path: Path) -> Iterator[tuple[str, Path]]:
    """Yield the routed pages of a tree, then its intercept pages by target trail."""
    found: list[InterceptPage] = []
    yield from scan_pages_tree(pages_path, on_intercept=found.append)
    for hit in found:
        yield hit.target_trail, hit.file


def _touch(sentinel: Path) -> None:
    """Move the mtime of `sentinel` a second ahead, past any filesystem resolution."""
    stamp = sentinel.stat().st_mtime_ns + _STEP_NS
    os.utime(sentinel, ns=(stamp, stamp))


class RouteObserver:
    """Compare the route set and the component trees from one pass to the next.

    A change touches a sentinel file the reloader watches, so any Django reloader acts.
    """

    SLEEP_TIME = 1

    def __init__(self) -> None:
        """Start before the first pass, which takes the route set to compare against."""
        self._previous_routes: _Routes | None = None
        self._dir_signatures: _Signatures = {}
        self._cached_routes: _Routes | None = None
        self._component_shape: tuple[_Signatures, _Signatures] | None = None

    def changed(self) -> Path | None:
        """Return a page that joined or left the route set since the last pass.

        A pass also swaps in the component boundary files, which no render stats.
        """
        try:
            routes = self._collect_routes()
        except (OSError, ImportError, ValueError) as e:
            logger.debug("next route set check skipped: %s", e)
            self._refresh_components(None)
            return None
        page = self._diff(routes)
        self._refresh_components(self._dir_signatures)
        return page

    def watch(self, reloader: BaseReloader) -> threading.Thread:
        """Have `reloader` watch a sentinel, then touch it from a thread on a change.

        The first pass runs here, so a page that appears once the reloader runs counts.
        """
        directory = TemporaryDirectory(prefix="next-routes-")
        sentinel = Path(directory.name) / _SENTINEL
        sentinel.touch()
        reloader.watch_dir(sentinel.parent, sentinel.name)
        self.changed()
        thread = threading.Thread(
            target=self._run,
            args=(reloader, directory, sentinel),
            name="next-route-observer",
            daemon=True,
        )
        thread.start()
        return thread

    def _run(
        self, reloader: BaseReloader, directory: TemporaryDirectory[str], sentinel: Path
    ) -> None:
        with directory:
            while not reloader.should_stop:
                time.sleep(self.SLEEP_TIME)
                page = self.changed()
                if page is not None:
                    logger.info("%s joined or left the route set.", page)
                    _touch(sentinel)

    def _diff(self, current: _Routes) -> Path | None:
        """Return a page of the difference from the previous set, none on the first."""
        prev = self._previous_routes
        self._previous_routes = current
        if prev is None or current == prev:
            return None
        diff = (current - prev) or (prev - current)
        return next(iter(diff))[1]

    def _collect_routes(self) -> _Routes:
        """Return the routes and their loader bodies, cached while signatures match.

        A body in `page.py` changes with the file, which the `.py` watch restarts on.
        """
        pages_paths = get_pages_directories_for_watch()
        new_signatures = {p: _tree_dir_signature(p) for p in pages_paths}
        if self._cached_routes is not None and new_signatures == self._dir_signatures:
            return self._cached_routes
        routes = {
            (url_path, file_path.resolve(), has_body(file_path, None))
            for pages_path in pages_paths
            for url_path, file_path in _scan_with_intercepts(pages_path)
        }
        self._dir_signatures = new_signatures
        self._cached_routes = routes
        return routes

    def _refresh_components(self, pages: _Signatures | None) -> None:
        """Swap in the component boundary files once a watched tree changed shape.

        A boundary file that appears or goes moves the mtime of its directory.
        """
        shape = None
        if pages is not None:
            roots = component_watch_roots()
            shape = (pages, {root: _tree_dir_signature(root) for root in roots})
            if shape == self._component_shape:
                return
        self._component_shape = shape
        refresh_component_files()


def watch_next_filesystem(sender: BaseReloader, **kwargs: object) -> None:
    """Hand a starting reloader the next-dj watch specs and a route observer.

    Both ride `autoreload_started`, so any reloader Django picks serves them.
    """
    for path, glob in iter_all_autoreload_watch_specs():
        sender.watch_dir(path, glob)
    RouteObserver().watch(sender)


__all__ = ["RouteObserver", "watch_next_filesystem"]
